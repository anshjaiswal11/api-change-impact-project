import hashlib
import re
from datetime import datetime, timezone
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from .business import calculate_scenario, compare_business_reports
from .business_import import MAX_CSV_BYTES, parse_customers_csv
from .business_models import (
    AccountMappings, AccountStatus, AssessmentCustomerPage, BusinessAuditPage, BusinessComparison, BusinessHistoryPage,
    BusinessReport, BusinessReportHeader, BusinessRequest, ConsumerMapping, Currency, CustomerAccount, CustomerHistoryPage,
    CustomerInput, CustomerPage, CustomerUpdate, Exposure, ImportResult, Priority, ScenarioRequest, ScenarioResult,
    Segment, TenantCredentials,
)
from .business_store import BusinessConflict, BusinessLimit, BusinessNotFound, BusinessStore
from .contract_diff import ContractDiff
from .connections import add_connections
from .github_app import add_github_routes
from .lifecycle_api import add_lifecycle_routes
from .models import Environment, IsoTimestamp, OpaqueId
from .store import EvidenceStore
from .runtime_api import add_runtime_routes
from .releases import add_release_routes
from .partners import add_partner_routes
from .validation import add_validation_routes
from .workspaces import limit_workspace_write


_BUSINESS_TOKEN = re.compile(rb"biz_[A-Za-z0-9_-]{43}")
PageSize = Annotated[int, Query(ge=1, le=100)]
MappingCursor = Annotated[str | None, Query(pattern=r"^[A-Za-z0-9_-]{1,64}/[a-z][a-z0-9_-]{0,31}/[A-Za-z0-9_-]{1,64}$")]


def add_business_routes(
    app: FastAPI, evidence: EvidenceStore, bearer: HTTPBearer, require_operator, environment_digests: set[str],
    diff: ContractDiff, ingestion, runtime_adapters=None, partner_destinations=None,
) -> None:
    store = BusinessStore(evidence)
    router = APIRouter(prefix="/v3/tenants/{tenant_id}", tags=["Business intelligence"])
    Credentials = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]

    def role(tenant_id: OpaqueId, credentials: Credentials, request: Request):
        if credentials is None:
            browser_role = app.state.workspace_role(request,tenant_id,"tenant")
            if browser_role:
                return browser_role
        supplied = credentials.credentials.encode() if credentials else b""
        if _BUSINESS_TOKEN.fullmatch(supplied):
            authorized = store.role_for(tenant_id, hashlib.sha256(supplied).hexdigest())
            if authorized:
                limit_workspace_write(evidence, request, tenant_id)
                return authorized
        raise HTTPException(status_code=401, detail="A valid tenant bearer token is required.",
                            headers={"WWW-Authenticate": "Bearer"})

    def admin(authorized: Annotated[str, Depends(role)]) -> None:
        if authorized != "admin":
            raise HTTPException(status_code=403, detail="A tenant admin credential is required.")

    @app.exception_handler(BusinessNotFound)
    async def missing(request: Request, exc: BusinessNotFound) -> JSONResponse:
        return JSONResponse({"detail": "Requested tenant resource was not found."}, status_code=404)

    @app.exception_handler(BusinessConflict)
    async def conflict(request: Request, exc: BusinessConflict) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(BusinessLimit)
    async def invalid(request: Request, exc: BusinessLimit) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @router.put("/credentials", dependencies=[Depends(require_operator)])
    def provision(tenant_id: OpaqueId, credentials: TenantCredentials) -> dict[str, bool]:
        pair = {credentials.admin_sha256, credentials.reader_sha256}
        if len(pair) != 2 or pair & environment_digests:
            raise BusinessConflict("Use two new tenant credentials.")
        return {"updated": store.set_credentials(tenant_id, credentials)}

    @router.put("/services/{service_id}", dependencies=[Depends(require_operator)])
    def assign_service(tenant_id: OpaqueId, service_id: OpaqueId) -> dict[str, bool]:
        return {"created": store.bind_service(tenant_id, service_id)}

    @router.post("/customers", status_code=201, dependencies=[Depends(admin)])
    def add_customer(tenant_id: OpaqueId, account: CustomerInput, response: Response) -> CustomerAccount:
        result, accounts = store.import_customers(tenant_id, [account])
        if not result.inserted:
            response.status_code = 200
        return accounts[0]

    @router.post("/customers/import", dependencies=[Depends(admin)],
                 openapi_extra={"requestBody": {"required": True, "content": {"text/csv": {"schema": {"type": "string"}}}}})
    async def import_customers(tenant_id: OpaqueId, request: Request) -> ImportResult:
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "text/csv":
            raise HTTPException(status_code=415, detail="Supply a text/csv body.")
        body = await request.body()
        if len(body) > MAX_CSV_BYTES:
            raise HTTPException(status_code=413, detail="CSV exceeds 256 KiB.")
        try:
            customers = await run_in_threadpool(parse_customers_csv, body)
        except ValueError as exc:
            raise BusinessLimit(str(exc)) from None
        result, _ = await run_in_threadpool(store.import_customers, tenant_id, customers)
        return result

    @router.get("/customers", dependencies=[Depends(role)])
    def customers(
        tenant_id: OpaqueId, limit: PageSize = 25, after: OpaqueId | None = None, status: AccountStatus | None = None,
        segment: Segment | None = None, currency: Currency | None = None,
    ) -> CustomerPage:
        return store.customers(tenant_id, limit, after, status=status, segment=segment, currency=currency)

    @router.get("/customers/{customer_id}", dependencies=[Depends(role)])
    def customer(tenant_id: OpaqueId, customer_id: OpaqueId) -> CustomerAccount:
        return store.customer(tenant_id, customer_id)

    @router.patch("/customers/{customer_id}", dependencies=[Depends(admin)])
    def change_customer(tenant_id: OpaqueId, customer_id: OpaqueId, patch: CustomerUpdate) -> CustomerAccount:
        try:
            return store.update_customer(tenant_id, customer_id, patch)
        except ValidationError:
            raise BusinessLimit("The resulting customer account is invalid.") from None

    @router.post("/customers/{customer_id}/consumers", dependencies=[Depends(admin)])
    def link_consumer(tenant_id: OpaqueId, customer_id: OpaqueId, mapping: ConsumerMapping) -> dict[str, bool]:
        return {"created": store.map_consumer(tenant_id, customer_id, mapping)}

    @router.get("/customers/{customer_id}/consumers", dependencies=[Depends(role)])
    def list_consumers(
        tenant_id: OpaqueId, customer_id: OpaqueId, limit: PageSize = 25, after: MappingCursor = None,
    ) -> AccountMappings:
        return store.mappings(tenant_id, customer_id, limit, after)

    @router.delete("/customers/{customer_id}/consumers/{consumer_id}", dependencies=[Depends(admin)])
    def unlink_consumer(
        tenant_id: OpaqueId, customer_id: OpaqueId, consumer_id: OpaqueId, service_id: OpaqueId, environment: Environment,
    ) -> dict[str, bool]:
        return {"removed": store.unmap_consumer(tenant_id, customer_id, service_id, environment, consumer_id)}

    @router.get("/customers/{customer_id}/impact", dependencies=[Depends(role)])
    def impact_history(
        tenant_id: OpaqueId, customer_id: OpaqueId, limit: PageSize = 25, before: UUID | None = None,
    ) -> CustomerHistoryPage:
        return store.customer_reports(tenant_id, customer_id, limit, before)

    @router.post("/business-impact/reports", status_code=201, dependencies=[Depends(admin)])
    def save_assessment(tenant_id: OpaqueId, request: BusinessRequest) -> BusinessReport:
        return store.assess(tenant_id, request)[0]

    @router.get("/business-impact/summary", dependencies=[Depends(role)])
    def summary(tenant_id: OpaqueId, service_id: OpaqueId, environment: Environment | None = None) -> BusinessReportHeader:
        reports = store.reports(tenant_id, service_id, 1, None, environment).reports
        if not reports:
            raise BusinessNotFound
        return reports[0]

    @router.get("/business-impact/reports", dependencies=[Depends(role)])
    def reports(
        tenant_id: OpaqueId, service_id: OpaqueId | None = None, environment: Environment | None = None,
        limit: PageSize = 25, before: UUID | None = None,
    ) -> BusinessHistoryPage:
        return store.reports(tenant_id, service_id, limit, before, environment)

    @router.get("/business-impact/reports/compare", dependencies=[Depends(role)])
    def compare(tenant_id: OpaqueId, previous: UUID, current: UUID, limit: PageSize = 25,
                after: OpaqueId | None = None) -> BusinessComparison:
        baseline, candidate = store.report(tenant_id, previous), store.report(tenant_id, current)
        try:
            return compare_business_reports(baseline, candidate, after, limit)
        except ValueError as exc:
            raise BusinessLimit(str(exc)) from None

    @router.get("/business-impact/reports/{report_id}", dependencies=[Depends(role)])
    def get_assessment(tenant_id: OpaqueId, report_id: UUID) -> BusinessReport:
        return store.report(tenant_id, report_id)

    @router.get("/business-impact/reports/{report_id}/customers", dependencies=[Depends(role)])
    def customers_in_assessment(
        tenant_id: OpaqueId, report_id: UUID, limit: PageSize = 25, after: Annotated[int, Query(ge=0)] = 0,
        exposure: Exposure | None = None, priority: Priority | None = None,
    ) -> AssessmentCustomerPage:
        return store.assessment_customers(tenant_id, report_id, limit, after, exposure, priority)

    @router.post("/business-impact/scenarios", dependencies=[Depends(role)])
    def scenario(tenant_id: OpaqueId, request: ScenarioRequest) -> ScenarioResult:
        try:
            return calculate_scenario(store.report(tenant_id, request.report_id), request)
        except ValueError as exc:
            raise BusinessLimit(str(exc)) from None

    @router.get("/business-impact/audit", dependencies=[Depends(admin)])
    def audit_log(tenant_id: OpaqueId, limit: PageSize = 25, before: UUID | None = None) -> BusinessAuditPage:
        return store.audit(tenant_id, limit, before)

    @router.delete("/business-impact/reports", dependencies=[Depends(admin)])
    def expire_reports(tenant_id: OpaqueId, before: IsoTimestamp) -> dict[str, int]:
        if before > datetime.now(timezone.utc):
            raise BusinessLimit("The retention cutoff cannot be in the future.")
        return {"deleted": store.prune_reports(tenant_id, before)}

    add_release_routes(app, router, evidence, role, admin, ingestion, diff)
    add_partner_routes(router, evidence, role, admin, bearer, partner_destinations)
    add_validation_routes(app, router, store, admin, role, ingestion)
    add_lifecycle_routes(router, evidence, diff, role, admin)
    add_connections(router, store, admin)
    add_github_routes(app, router, store, admin, diff)
    app.state.runtime_tasks = add_runtime_routes(router, evidence, role, admin, runtime_adapters)
    app.include_router(router)
