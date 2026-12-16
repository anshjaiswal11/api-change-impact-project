import hashlib
import json
import os
import re
import secrets
import shutil
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import TypeAdapter

from .contract_diff import ContractDiff, DiffUnavailable, InvalidSpec
from .models import (
    CredentialRegistration, EvidenceBatch, ImpactReport, IngestionResult, OpaqueId, ReportRequest, ResponseObservation,
)
from .reports import build_report
from .store import CredentialConflict, EventIdConflict, EvidenceStore


_GENERATED_TOKEN = re.compile(rb"[A-Za-z0-9_-]{43}")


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
    database_url: str | None = None,
) -> FastAPI:
    token = api_token if api_token is not None else os.environ.get("API_IMPACT_TOKEN", "")
    if not _valid_token(token):
        raise RuntimeError("Set API_IMPACT_TOKEN to at least 16 visible ASCII characters.")
    operator_token = token.encode()
    collector_tokens = _service_tokens("API_IMPACT_INGEST_TOKENS", token)
    report_tokens = _service_tokens("API_IMPACT_REPORT_TOKENS", token)
    if set(collector_tokens.values()) & set(report_tokens.values()):
        raise RuntimeError("Ingest and report tokens must be distinct.")
    environment_digests = {
        hashlib.sha256(value).hexdigest()
        for value in [operator_token, *collector_tokens.values(), *report_tokens.values()]
    }
    binary = shutil.which(oasdiff_path or os.environ.get("OASDIFF_BIN", "oasdiff"))
    if binary is None:
        raise RuntimeError("Install oasdiff 1.45.0 or set OASDIFF_BIN to its executable.")
    contract_diff = ContractDiff(str(Path(binary).resolve()))
    if database_url is None and db_path is None:
        database_url = os.environ.get("API_IMPACT_DATABASE_URL")
    store = EvidenceStore(db_path or Path(os.environ.get("API_IMPACT_DB", "data/evidence.sqlite3")), database_url)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        store.initialize()
        yield

    app = FastAPI(
        title="API Change Impact",
        version="0.3.0",
        description="Join OpenAPI response changes with customer integration evidence.",
        lifespan=lifespan,
    )

    bearer = HTTPBearer(auto_error=False)
    Credentials = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]

    def unauthorized() -> HTTPException:
        return HTTPException(
            status_code=401, detail="A valid bearer token is required.", headers={"WWW-Authenticate": "Bearer"}
        )

    def require_operator(credentials: Credentials) -> None:
        if credentials is None or not secrets.compare_digest(credentials.credentials.encode(), operator_token):
            raise unauthorized()

    def matches_service_token(service_id: str, purpose: str, supplied: bytes, configured: bytes | None) -> bool:
        if configured is not None:
            return secrets.compare_digest(supplied, configured)
        return bool(_GENERATED_TOKEN.fullmatch(supplied)) and store.matches_service_credential(
            service_id, purpose, hashlib.sha256(supplied).hexdigest(),
        )

    def authorize_report(service_id: OpaqueId, credentials: Credentials) -> None:
        if credentials is None:
            raise unauthorized()
        supplied = credentials.credentials.encode()
        if secrets.compare_digest(supplied, operator_token):
            return
        if not matches_service_token(service_id, "report", supplied, report_tokens.get(service_id)):
            raise unauthorized()

    def authorize_ingestion(service_id: OpaqueId, credentials: Credentials) -> bool:
        if credentials is None:
            raise unauthorized()
        supplied = credentials.credentials.encode()
        if secrets.compare_digest(supplied, operator_token):
            return True
        if not matches_service_token(service_id, "ingest", supplied, collector_tokens.get(service_id)):
            raise unauthorized()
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

    @app.get("/healthz")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.put("/v1/services/{service_id}/credentials", dependencies=[Depends(require_operator)])
    def register_service(service_id: OpaqueId, request: CredentialRegistration) -> dict[str, bool]:
        digests = {request.ingest_sha256, request.report_sha256}
        if len(digests) != 2 or digests & environment_digests:
            raise HTTPException(status_code=409, detail="Use two new, distinct service credentials.")
        if service_id in collector_tokens or service_id in report_tokens:
            raise HTTPException(status_code=409, detail="The service ID is reserved by existing credentials.")
        try:
            return {"created": store.register_credentials(service_id, request.ingest_sha256, request.report_sha256)}
        except CredentialConflict:
            raise HTTPException(status_code=409, detail="The service ID or credentials are already in use.") from None

    @app.delete("/v1/services/{service_id}/credentials", dependencies=[Depends(require_operator)])
    def revoke_service(service_id: OpaqueId) -> dict[str, bool]:
        return {"revoked": store.revoke_credentials(service_id)}

    @app.post("/v1/services/{service_id}/evidence")
    def ingest(
        service_id: OpaqueId, batch: EvidenceBatch, is_operator: Annotated[bool, Depends(authorize_ingestion)]
    ) -> IngestionResult:
        if not is_operator and any(not isinstance(event, ResponseObservation) for event in batch.events):
            raise HTTPException(status_code=403, detail="Collector tokens can submit only response observations.")
        try:
            inserted = store.save(service_id, batch.events)
        except EventIdConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        return IngestionResult(inserted=inserted, duplicates=len(batch.events) - inserted)

    @app.post("/v1/services/{service_id}/impact-reports", dependencies=[Depends(authorize_report)])
    def analyze(service_id: OpaqueId, request: ReportRequest) -> ImpactReport:
        try:
            return build_report(service_id, request, store, contract_diff)
        except InvalidSpec as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except DiffUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from None

    return app
