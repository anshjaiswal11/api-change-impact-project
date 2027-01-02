import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated
from uuid import UUID

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import TypeAdapter
from starlette.types import ASGIApp, Receive, Scope, Send

from .business_api import add_business_routes
from .contract_diff import ContractDiff, DiffUnavailable, InvalidSpec
from .historical_reports import compare_reports, create_report
from .intelligence import AnalysisLimit, coverage, evidence_window, inventory, inventory_page, paginate, relationships
from .lifecycle_api import add_service_lifecycle_preview
from .models import (
    ConsumerEvidencePage, ContentDigest, CredentialRegistration, Direction, EvidenceBatch, FindingPage,
    HistoricalImpactReport, ImpactReport, IngestionResult, IntelligenceQuery, InteractionBatch, InteractionObservation,
    InventoryPage, IsoTimestamp, JsonPointer, Method, OpaqueId, RelationshipPage, ReportAnalysisRequest,
    ReportComparison, ReportPage, ReportRequest, ResponseObservation, Route, RuntimeBatch, ServiceCoverage,
)
from .reports import build_report
from .runtime_notify import RuntimeAdapter
from .runtime_store import RuntimeRateLimit, RuntimeStore
from .workspaces import add_workspace_routes, limit_workspace_write
from .store import CredentialConflict, EventIdConflict, EvidenceExpired, EvidenceStore, ReportNotFound


_GENERATED_TOKEN = re.compile(rb"[A-Za-z0-9_-]{43}")
_MAX_BODY_BYTES = 4 * 1024 * 1024
_LOG = logging.getLogger(__name__)


class RequestBodyLimit:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"].startswith(("/v1/", "/v2/", "/v3/", "/readyz")):
            send_response = send

            async def no_store(message):
                if message["type"] == "http.response.start":
                    headers = [(name, value) for name, value in message.get("headers", []) if name.lower() != b"cache-control"]
                    message = {**message, "headers": [*headers, (b"cache-control", b"no-store")]}
                await send_response(message)

            send = no_store
        if (scope["type"] != "http" or scope["method"] not in ("POST", "PUT", "PATCH")
                or not scope["path"].startswith(("/v1/", "/v2/", "/v3/"))):
            await self.app(scope, receive, send)
            return
        declared = dict(scope["headers"]).get(b"content-length")
        if declared is not None and (not declared.isdigit() or len(declared) > 20):
            await JSONResponse({"detail": "Invalid Content-Length."}, status_code=400)(scope, receive, send)
            return
        auth = scope["path"].startswith("/v3/console/")
        maximum = 2048 if auth else _MAX_BODY_BYTES
        detail = "Workspace request exceeds 2 KiB." if auth else "Request body exceeds 4 MiB."
        too_large = JSONResponse({"detail": detail}, status_code=413)
        if declared is not None and int(declared) > maximum:
            await too_large(scope, receive, send)
            return
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            if len(body) + len(chunk) > maximum:
                await too_large(scope, receive, send)
                return
            body.extend(chunk)
            if not message.get("more_body"):
                break

        pending = True

        async def replay():
            nonlocal pending
            if not pending:
                return await receive()
            pending = False
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        await self.app(scope, replay, send)


def _valid_token(token: str) -> bool:
    return isinstance(token, str) and len(token) >= 16 and token.isascii() and all(33 <= ord(c) <= 126 for c in token)


def _service_tokens(variable: str, operator_token: str) -> dict[str, bytes]:
    try:
        tokens = TypeAdapter(dict[OpaqueId, str]).validate_python(
            json.loads(os.environ.get(variable, "{}")), strict=True
        )
    except ValueError:
        raise RuntimeError(f"{variable} must be a JSON object mapping service IDs to tokens.") from None
    if (
        not all(_valid_token(token) for token in tokens.values())
        or operator_token in tokens.values()
        or len(set(tokens.values())) != len(tokens)
    ):
        raise RuntimeError(f"Give each service in {variable} a distinct token with at least 16 visible ASCII characters.")
    return {service: token.encode() for service, token in tokens.items()}


def create_app(
    *, db_path: Path | None = None, oasdiff_path: str | None = None, api_token: str | None = None,
    database_url: str | None = None, runtime_adapters: dict[str, dict[str, RuntimeAdapter]] | None = None,
    partner_destinations: dict | None = None,
) -> FastAPI:
    token = api_token if api_token is not None else os.environ.get("API_IMPACT_TOKEN", "")
    if not _valid_token(token):
        raise RuntimeError("Set API_IMPACT_TOKEN to at least 16 visible ASCII characters.")
    operator_token = token.encode()
    operator_digest = hashlib.sha256(operator_token).digest()
    collector_tokens = _service_tokens("API_IMPACT_INGEST_TOKENS", token)
    report_tokens = _service_tokens("API_IMPACT_REPORT_TOKENS", token)
    if set(collector_tokens.values()) & set(report_tokens.values()):
        raise RuntimeError("Ingest and report tokens must be distinct.")
    environment_digests = {
        hashlib.sha256(value).hexdigest()
        for value in [operator_token, *collector_tokens.values(), *report_tokens.values()]
    }
    worker_digest = os.getenv("SPECFERRY_WORKER_SHA256", "")
    if worker_digest:
        if not re.fullmatch("[0-9a-f]{64}", worker_digest) or worker_digest in environment_digests:
            raise RuntimeError("Configure a separate SHA-256 digest for the scheduled worker.")
        environment_digests.add(worker_digest)
    binary = shutil.which(oasdiff_path or os.environ.get("OASDIFF_BIN", "oasdiff"))
    if binary is None:
        raise RuntimeError("Install oasdiff 1.45.0 or set OASDIFF_BIN to its executable.")
    contract_diff = ContractDiff(str(Path(binary).resolve()))
    if database_url is None and db_path is None:
        database_url = os.environ.get("API_IMPACT_DATABASE_URL")
    store = EvidenceStore(db_path or Path(os.environ.get("API_IMPACT_DB", "data/evidence.sqlite3")), database_url)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            if os.getenv("SPECFERRY_MIGRATIONS") == "verify":
                if not store.schema_ready():
                    raise RuntimeError("Run python -m impact.migrate before starting this release.")
            else:
                store.initialize()
        except (sqlite3.Error, psycopg.Error):
            raise RuntimeError("Could not initialize the impact database.") from None
        yield

    app = FastAPI(
        title="SpecFerry · API Change Impact",
        version="0.10.0",
        description="Join OpenAPI changes with service-scoped request, response, and dependency evidence.",
        lifespan=lifespan,
    )
    app.add_middleware(RequestBodyLimit)

    bearer = HTTPBearer(auto_error=False)
    Credentials = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]

    def unauthorized() -> HTTPException:
        return HTTPException(
            status_code=401, detail="A valid bearer token is required.", headers={"WWW-Authenticate": "Bearer"}
        )

    def require_operator(credentials: Credentials) -> None:
        if credentials is None or not secrets.compare_digest(
            hashlib.sha256(credentials.credentials.encode()).digest(), operator_digest,
        ):
            raise unauthorized()

    @app.post("/v3/internal/worker/run", include_in_schema=False)
    def scheduled_worker(credentials: Credentials, request: Request):
        if not worker_digest or not credentials or not secrets.compare_digest(
            hashlib.sha256(credentials.credentials.encode()).hexdigest(), worker_digest
        ):
            raise unauthorized()
        if request.query_params or request.headers.get("content-length", "0") != "0":
            raise HTTPException(400, "This job accepts no parameters.")
        from .worker import scheduled_sweep

        stats = scheduled_sweep(app)
        if stats is None:
            raise HTTPException(409, "Worker already running.")
        return stats

    def matches_service_token(service_id: str, purpose: str, supplied: bytes, configured: bytes | None) -> bool:
        supplied_digest = hashlib.sha256(supplied)
        if configured is not None:
            return secrets.compare_digest(supplied_digest.digest(), hashlib.sha256(configured).digest())
        return bool(_GENERATED_TOKEN.fullmatch(supplied)) and store.matches_service_credential(
            service_id, purpose, supplied_digest.hexdigest(),
        )

    def authorize_report(service_id: OpaqueId, credentials: Credentials, request: Request) -> None:
        if credentials is None:
            if service_id not in report_tokens and app.state.workspace_role(request,service_id,"report"):
                return None
            raise unauthorized()
        supplied = credentials.credentials.encode()
        if secrets.compare_digest(hashlib.sha256(supplied).digest(), operator_digest):
            return
        if not matches_service_token(service_id, "report", supplied, report_tokens.get(service_id)):
            raise unauthorized()
        limit_workspace_write(store, request, service_id)

    def authorize_ingestion(service_id: OpaqueId, credentials: Credentials, request: Request) -> bool:
        if credentials is None:
            if service_id not in collector_tokens and app.state.workspace_role(request,service_id,"ingest"):
                return False
            raise unauthorized()
        supplied = credentials.credentials.encode()
        if secrets.compare_digest(hashlib.sha256(supplied).digest(), operator_digest):
            return True
        if not matches_service_token(service_id, "ingest", supplied, collector_tokens.get(service_id)):
            raise unauthorized()
        limit_workspace_write(store, request, service_id)
        return False

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={"detail": [
                {"loc": error["loc"], "type": error["type"]}
                for error in exc.errors()
            ]},
        )

    @app.exception_handler(ReportNotFound)
    async def missing_report(request: Request, exc: ReportNotFound) -> JSONResponse:
        return JSONResponse({"detail": "Report, finding, or page cursor not found."}, status_code=404)

    @app.exception_handler(AnalysisLimit)
    async def analysis_limit(request: Request, exc: AnalysisLimit) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(sqlite3.Error)
    @app.exception_handler(psycopg.Error)
    async def database_error(request: Request, exc: Exception) -> JSONResponse:
        _LOG.error("Impact database operation failed (%s).", type(exc).__name__)
        return JSONResponse(
            {"detail": "The impact database is temporarily unavailable."}, status_code=503,
            headers={"Retry-After": "5"},
        )

    console = Path(__file__).with_name("console")

    def console_page(filename: str):
        return FileResponse(console / filename, headers={
            "Content-Security-Policy": "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; "
                                       "object-src 'none'; form-action 'none'; connect-src 'self' https://api.github.com",
            "Referrer-Policy": "no-referrer", "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        })

    @app.get("/", include_in_schema=False)
    def landing_page():
        return console_page("landing.html")

    @app.get("/app", include_in_schema=False)
    def dashboard_index():
        return console_page("index.html")

    @app.get("/console/specferry-node.tgz", include_in_schema=False)
    def node_package():
        from onboarding.build_kit import node_archive
        return Response(content=node_archive(), media_type="application/gzip", headers={
            "Content-Disposition": 'attachment; filename="specferry-node.tgz"',
            "Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff",
        })

    @app.get("/console/collectors.zip", include_in_schema=False)
    def collectors():
        from onboarding.build_kit import collector_archive
        return Response(content=collector_archive(), media_type="application/zip",
                        headers={"Content-Disposition": 'attachment; filename="collectors.zip"'})

    @app.get("/console/{asset}", include_in_schema=False)
    def dashboard_asset(asset: str):
        if asset not in {
            "app.js", "style.css", "foundation.css", "sandbox.js", "connect.js", "github.js",
            "visuals.js", "preview.js", "reviews.js", "insights.js", "landing.js", "landing.css", "session.js", "monitor.js",
            "ferry780.webp", "ferry1600.webp", "dm.woff2", "news.woff2",
            "dm-sans-license.txt", "newsreader-license.txt", "mark.svg",
        }:
            raise HTTPException(status_code=404, detail="Asset not found.")
        return FileResponse(console / asset, headers={"Cache-Control": "no-cache"})

    @app.get("/healthz")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    def readiness() -> dict[str, str]:
        try:
            ready = os.access(binary, os.X_OK) and store.schema_ready()
        except (sqlite3.Error, psycopg.Error):
            ready = False
        if not ready:
            raise HTTPException(status_code=503, detail="Service unavailable.")
        return {"status": "ready"}

    def validate_credentials(service_id: str, request: CredentialRegistration) -> None:
        digests = {request.ingest_sha256, request.report_sha256}
        if len(digests) != 2 or digests & environment_digests:
            raise HTTPException(status_code=409, detail="Use two new, distinct service credentials.")
        if service_id in collector_tokens or service_id in report_tokens:
            raise HTTPException(status_code=409, detail="The service ID is reserved by existing credentials.")

    @app.put("/v1/services/{service_id}/credentials", dependencies=[Depends(require_operator)])
    def register_service(service_id: OpaqueId, request: CredentialRegistration) -> dict[str, bool]:
        validate_credentials(service_id, request)
        try:
            return {"created": store.register_credentials(service_id, request.ingest_sha256, request.report_sha256)}
        except CredentialConflict:
            raise HTTPException(status_code=409, detail="The service ID or credentials are already in use.") from None

    @app.delete("/v1/services/{service_id}/credentials", dependencies=[Depends(require_operator)])
    def revoke_service(service_id: OpaqueId) -> dict[str, bool]:
        return {"revoked": store.revoke_credentials(service_id)}

    runtime = RuntimeStore(store)

    @app.post("/v1/services/{service_id}/telemetry", dependencies=[Depends(authorize_ingestion)])
    def ingest_runtime(service_id: OpaqueId, batch: RuntimeBatch) -> IngestionResult:
        try:
            inserted = runtime.ingest(service_id, batch.events)
        except RuntimeRateLimit:
            raise HTTPException(status_code=429, detail="Runtime ingestion quota reached.",
                                headers={"Retry-After": "60"}) from None
        return IngestionResult(inserted=inserted, duplicates=len(batch.events) - inserted)

    @app.post("/v1/services/{service_id}/evidence")
    def ingest(
        service_id: OpaqueId, batch: EvidenceBatch, is_operator: Annotated[bool, Depends(authorize_ingestion)]
    ) -> IngestionResult:
        if not is_operator and any(not isinstance(event, ResponseObservation) for event in batch.events):
            raise HTTPException(status_code=403, detail="Collector tokens can submit only response observations.")
        try:
            inserted = store.save(service_id, batch.events)
        except (EventIdConflict, EvidenceExpired) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        return IngestionResult(inserted=inserted, duplicates=len(batch.events) - inserted)

    @app.post("/v2/services/{service_id}/evidence")
    def ingest_interactions(
        service_id: OpaqueId, batch: InteractionBatch, is_operator: Annotated[bool, Depends(authorize_ingestion)],
    ) -> IngestionResult:
        if not is_operator and any(not isinstance(event, InteractionObservation) for event in batch.events):
            raise HTTPException(status_code=403, detail="Collector tokens can submit only interaction observations.")
        try:
            inserted = store.save(service_id, batch.events)
        except (EventIdConflict, EvidenceExpired) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        return IngestionResult(inserted=inserted, duplicates=len(batch.events) - inserted)

    def intelligence_filter(query: IntelligenceQuery, consumer: str | None = None) -> dict:
        return dict(environment=query.environment, method=query.method, path=query.path_template, consumer=consumer)

    def load_inventory(service_id: str, query: IntelligenceQuery, consumer: str | None = None) -> InventoryPage:
        rows = inventory(
            store, service_id, evidence_window(query.as_of, query.lookback_days, query.freshness_days),
            pointer=query.field, direction=query.direction, **intelligence_filter(query, consumer),
        )
        if consumer and not rows:
            raise HTTPException(status_code=404, detail="Consumer not found in this service and scope.")
        return inventory_page(rows, query.limit, query.after)

    @app.get("/v2/services/{service_id}/consumers", dependencies=[Depends(authorize_report)])
    def list_consumers(service_id: OpaqueId, query: Annotated[IntelligenceQuery, Query()]) -> InventoryPage:
        return load_inventory(service_id, query)

    @app.get("/v2/services/{service_id}/consumers/{consumer_id}", dependencies=[Depends(authorize_report)])
    def get_consumer(
        service_id: OpaqueId, consumer_id: OpaqueId, query: Annotated[IntelligenceQuery, Query()],
    ) -> InventoryPage:
        return load_inventory(service_id, query, consumer_id)

    @app.get("/v2/services/{service_id}/consumers/{consumer_id}/dependencies", dependencies=[Depends(authorize_report)])
    def consumer_dependencies(
        service_id: OpaqueId, consumer_id: OpaqueId, query: Annotated[IntelligenceQuery, Query()],
    ) -> RelationshipPage:
        return relationships(
            store, service_id, evidence_window(query.as_of, query.lookback_days, query.freshness_days),
            query.direction, query.field, query.limit, query.after, **intelligence_filter(query, consumer_id),
        )

    @app.get("/v2/services/{service_id}/fields/consumers", dependencies=[Depends(authorize_report)])
    def field_consumers(service_id: OpaqueId, query: Annotated[IntelligenceQuery, Query()]) -> RelationshipPage:
        if query.field is None or query.method is None or query.path_template is None:
            raise HTTPException(status_code=422, detail="Specify field, method, and path_template.")
        return relationships(
            store, service_id, evidence_window(query.as_of, query.lookback_days, query.freshness_days),
            query.direction, query.field, query.limit, query.after, **intelligence_filter(query),
        )

    @app.get("/v2/services/{service_id}/coverage", dependencies=[Depends(authorize_report)])
    def evidence_coverage(service_id: OpaqueId, query: Annotated[IntelligenceQuery, Query()]) -> ServiceCoverage:
        window = evidence_window(query.as_of, query.lookback_days, query.freshness_days)
        rows = inventory(store, service_id, window, pointer=query.field, direction=query.direction, **intelligence_filter(query))
        return coverage(rows, window)

    @app.get("/v2/services/{service_id}/fields/impact", dependencies=[Depends(authorize_report)])
    def field_impact(
        service_id: OpaqueId, report_id: UUID, field: JsonPointer, direction: Direction,
        method: Method | None = None, path_template: Route | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 25, after: Annotated[str | None, Query(max_length=3500)] = None,
    ) -> FindingPage:
        report = store.get_report(service_id, report_id)
        items, cursor = paginate((
            ((row.change.change_id,), row) for row in report.findings
            if row.change.field_path == field and row.change.schema_location == direction
            and (method is None or row.change.method == method) and (path_template is None or row.change.path_template == path_template)
        ), limit, after)
        return FindingPage(items=items, next_after=cursor)

    @app.post("/v1/services/{service_id}/impact-reports", dependencies=[Depends(authorize_report)])
    def analyze(service_id: OpaqueId, request: ReportRequest) -> ImpactReport:
        try:
            return build_report(service_id, request, store, contract_diff)
        except InvalidSpec as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except DiffUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc), headers={"Retry-After": "5"}) from None

    @app.post("/v2/services/{service_id}/impact-reports", status_code=201, dependencies=[Depends(authorize_report)])
    def analyze_and_save(service_id: OpaqueId, request: ReportAnalysisRequest) -> HistoricalImpactReport:
        try:
            return create_report(service_id, request, store, contract_diff)
        except (InvalidSpec, AnalysisLimit) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except DiffUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc), headers={"Retry-After": "5"}) from None

    @app.get("/v2/services/{service_id}/impact-reports", dependencies=[Depends(authorize_report)])
    def report_history(
        service_id: OpaqueId, limit: Annotated[int, Query(ge=1, le=100)] = 25, before: UUID | None = None,
    ) -> ReportPage:
        return store.list_reports(service_id, limit, before)

    @app.get("/v2/services/{service_id}/impact-reports/compare", dependencies=[Depends(authorize_report)])
    def compare_history(service_id: OpaqueId, previous: UUID, current: UUID) -> ReportComparison:
        return compare_reports(store.get_report(service_id, previous), store.get_report(service_id, current), store)

    @app.get("/v2/services/{service_id}/impact-reports/{report_id}", dependencies=[Depends(authorize_report)])
    def get_report(service_id: OpaqueId, report_id: UUID) -> HistoricalImpactReport:
        return store.get_report(service_id, report_id)

    @app.get(
        "/v2/services/{service_id}/impact-reports/{report_id}/findings/{change_id}/consumers",
        dependencies=[Depends(authorize_report)],
    )
    def get_consumers(
        service_id: OpaqueId, report_id: UUID, change_id: ContentDigest,
        limit: Annotated[int, Query(ge=1, le=100)] = 25, after: OpaqueId | None = None,
    ) -> ConsumerEvidencePage:
        return store.list_report_consumers(service_id, report_id, change_id, limit, after)

    @app.post("/v2/services/{service_id}/credentials/rotate", dependencies=[Depends(require_operator)])
    def rotate_credentials(service_id: OpaqueId, request: CredentialRegistration) -> dict[str, bool]:
        validate_credentials(service_id, request)
        try:
            return {"rotated": store.rotate_credentials(service_id, request.ingest_sha256, request.report_sha256)}
        except CredentialConflict:
            raise HTTPException(status_code=409, detail="Use two new credentials for an enrolled service.") from None

    @app.delete("/v2/services/{service_id}/evidence", dependencies=[Depends(require_operator)])
    def expire_evidence(service_id: OpaqueId, before: IsoTimestamp) -> dict[str, int | str]:
        if before > datetime.now(timezone.utc):
            raise HTTPException(status_code=422, detail="The retention cutoff cannot be in the future.")
        deleted, cutoff = store.expire_evidence(service_id, before)
        return {"deleted": deleted, "retained_since": cutoff}

    app.state.evidence = store
    add_workspace_routes(app, store, operator_digest)
    add_business_routes(app, store, bearer, require_operator, environment_digests, contract_diff, authorize_ingestion, runtime_adapters, partner_destinations)
    add_service_lifecycle_preview(app, store, contract_diff, authorize_report)
    return app
