from collections import Counter
from datetime import datetime, timezone
from time import monotonic
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query
from pydantic import ValidationError

from .business_store import BusinessConflict, BusinessLimit, BusinessNotFound
from .contract_diff import ContractDiff, DiffUnavailable, InvalidSpec
from .intelligence import AnalysisLimit, evidence_window
from .lifecycle_diff import compare_lifecycle, component_key
from .lifecycle_intelligence import MIGRATION_STATES, observe_component, readiness, scope_for, verify_replacement
from .lifecycle_models import (
    Channel, ConsumerExposure, DeliveryStatus, HistoryEvent, LifecycleCreate, LifecyclePatch, LifecyclePreview, LifecycleQuery,
    LifecycleRecord, LifecycleStatus, MigrationCreate, MigrationPatch, MigrationRecord, MigrationStatus, Notification,
    NotificationSettings, Overview, Page, PublicLifecycleFinding, PublicLifecyclePreview, ReadinessIndexItem, ReadinessReport,
    ReportRequest, VerificationRequest, VerificationResult,
)
from .lifecycle_notify import EmailAdapter, WebhookAdapter, retry_delivery, validate_settings
from .lifecycle_store import LifecycleStore
from .models import Environment, IsoTimestamp, OpaqueId
from .store import EvidenceStore


PageSize = Annotated[int, Query(ge=1, le=100)]


def _compare(diff: ContractDiff, query: LifecycleQuery) -> LifecyclePreview:
    try:
        return compare_lifecycle(diff, query)
    except InvalidSpec as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except DiffUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc), headers={"Retry-After": "5"}) from None


def _record_snapshot(
    store: LifecycleStore, tenant: str, identifier: UUID, request: ReportRequest, *, save: bool = False,
) -> ReadinessReport:
    record = store.record(tenant, identifier)
    billing = store.report(tenant, request.business_report_id) if request.business_report_id else None
    if billing and (billing.service_id, billing.environment) != (record.service_id, record.environment):
        raise BusinessLimit("Choose a business report for the same service and environment.")
    migrations, mappings = store.cohort(tenant, record)
    report = readiness(store.evidence, record, migrations, mappings, request, datetime.now(timezone.utc), billing)
    if save:
        store.save_readiness(report, mappings)
    return report


def add_lifecycle_routes(
    router: APIRouter, evidence: EvidenceStore, diff: ContractDiff, role, admin,
    adapters: dict[Channel, EmailAdapter | WebhookAdapter] | None = None,
) -> None:
    store = LifecycleStore(evidence)

    @router.post("/lifecycle/deprecations", status_code=201, dependencies=[Depends(admin)])
    def create(tenant_id: OpaqueId, request: LifecycleCreate) -> LifecycleRecord:
        return store.create_record(tenant_id, request)

    @router.post("/lifecycle/deprecations/detect", dependencies=[Depends(admin)])
    def detect(tenant_id: OpaqueId, service_id: OpaqueId, request: LifecycleQuery, applied_contract: bool = False) -> LifecyclePreview:
        store.service(tenant_id, service_id)
        result = _compare(diff, request)
        if applied_contract:
            try:
                result.applied = store.apply_preview(tenant_id, service_id, request.environment, result)
            except ValidationError:
                raise BusinessLimit("The comparison conflicts with an existing lifecycle record.") from None
        return result

    @router.get("/lifecycle/deprecations", dependencies=[Depends(role)])
    def deprecations(
        tenant_id: OpaqueId, status: LifecycleStatus | None = None, service_id: OpaqueId | None = None,
        environment: Environment | None = None, limit: PageSize = 25, after: UUID | None = None,
    ) -> Page[LifecycleRecord]:
        return store.records(tenant_id, limit, after, status, service_id, environment)

    @router.get("/lifecycle/deprecations/{deprecation_id}", dependencies=[Depends(role)])
    def get_record(tenant_id: OpaqueId, deprecation_id: UUID) -> LifecycleRecord:
        return store.record(tenant_id, deprecation_id)

    @router.patch("/lifecycle/deprecations/{deprecation_id}", dependencies=[Depends(admin)])
    def patch_record(tenant_id: OpaqueId, deprecation_id: UUID, request: LifecyclePatch) -> LifecycleRecord:
        try:
            return store.patch_record(tenant_id, deprecation_id, request)
        except ValidationError:
            raise BusinessLimit("The resulting lifecycle record is invalid.") from None

    @router.get("/lifecycle/deprecations/{deprecation_id}/history", dependencies=[Depends(role)])
    def record_history(
        tenant_id: OpaqueId, deprecation_id: UUID, limit: PageSize = 25, before: UUID | None = None,
    ) -> Page[HistoryEvent]:
        store.record(tenant_id, deprecation_id)
        return store.history(tenant_id, deprecation_id, limit, before)

    @router.get("/lifecycle/deprecations/{deprecation_id}/consumers", dependencies=[Depends(role)])
    def consumers(
        tenant_id: OpaqueId, deprecation_id: UUID, limit: PageSize = 25, after: OpaqueId | None = None,
        lookback_days: Annotated[int, Query(ge=1, le=90)] = 14, status: MigrationStatus | None = None,
    ) -> Page[ConsumerExposure]:
        result = _record_snapshot(store, tenant_id, deprecation_id, ReportRequest(lookback_days=lookback_days))
        rows = sorted((row for row in result.consumers if (status is None or row.migration_status == status)
                       and (after is None or row.consumer_id > after)), key=lambda row: row.consumer_id)
        return Page(items=rows[:limit], next_after=rows[limit - 1].consumer_id if len(rows) > limit else None)

    @router.post("/migrations", status_code=201, dependencies=[Depends(admin)])
    def create_migration(tenant_id: OpaqueId, request: MigrationCreate) -> MigrationRecord:
        return store.create_migration(tenant_id, request)

    @router.get("/migrations", dependencies=[Depends(role)])
    def migrations(
        tenant_id: OpaqueId, status: MigrationStatus | None = None, deprecation_id: UUID | None = None,
        overdue: bool = False, limit: PageSize = 25, after: UUID | None = None,
    ) -> Page[MigrationRecord]:
        return store.migrations(tenant_id, limit, after, status, deprecation_id, None, overdue)

    @router.get("/migrations/{migration_id}", dependencies=[Depends(role)])
    def migration(tenant_id: OpaqueId, migration_id: UUID) -> MigrationRecord:
        return store.migration(tenant_id, migration_id)

    @router.patch("/migrations/{migration_id}", dependencies=[Depends(admin)])
    def patch_migration(tenant_id: OpaqueId, migration_id: UUID, request: MigrationPatch) -> MigrationRecord:
        return store.patch_migration(tenant_id, migration_id, request)

    @router.get("/migrations/{migration_id}/history", dependencies=[Depends(role)])
    def migration_history(
        tenant_id: OpaqueId, migration_id: UUID, limit: PageSize = 25, before: UUID | None = None,
    ) -> Page[HistoryEvent]:
        store.migration(tenant_id, migration_id)
        return store.history(tenant_id, migration_id, limit, before)

    @router.post("/migrations/{migration_id}/verify", dependencies=[Depends(admin)])
    def verify(tenant_id: OpaqueId, migration_id: UUID, request: VerificationRequest) -> VerificationResult:
        progress = store.migration(tenant_id, migration_id)
        if progress.status != "migration_reported_complete":
            raise BusinessConflict("Report completion before running verification.")
        record = store.record(tenant_id, progress.deprecation_id)
        try:
            result = verify_replacement(evidence, record, progress, datetime.now(timezone.utc))
        except AnalysisLimit:
            raise
        except ValueError as exc:
            raise BusinessLimit(str(exc)) from None
        return store.apply_verification(tenant_id, result, request.attestation)

    @router.get("/customers/{customer_id}/migrations", dependencies=[Depends(role)])
    def customer_migrations(
        tenant_id: OpaqueId, customer_id: OpaqueId, status: MigrationStatus | None = None,
        overdue: bool = False, limit: PageSize = 25, after: UUID | None = None,
    ) -> Page[MigrationRecord]:
        store.customer(tenant_id, customer_id)
        return store.migrations(tenant_id, limit, after, status, None, customer_id, overdue)

    @router.get("/lifecycle/sunset-readiness", dependencies=[Depends(role)])
    def overview(tenant_id: OpaqueId) -> Overview:
        return store.overview(tenant_id, datetime.now(timezone.utc).date())

    @router.post("/lifecycle/sunset-readiness/{deprecation_id}", status_code=201, dependencies=[Depends(admin)])
    def save_snapshot(tenant_id: OpaqueId, deprecation_id: UUID, request: ReportRequest) -> ReadinessReport:
        return _record_snapshot(store, tenant_id, deprecation_id, request, save=True)

    @router.get("/lifecycle/sunset-readiness/{deprecation_id}", dependencies=[Depends(role)])
    def latest(tenant_id: OpaqueId, deprecation_id: UUID) -> ReadinessReport:
        store.record(tenant_id, deprecation_id)
        snapshots = store.readiness_reports(tenant_id, deprecation_id, 1, None).items
        if not snapshots:
            raise BusinessNotFound
        return snapshots[0]

    @router.get("/lifecycle/sunset-readiness/{deprecation_id}/history", dependencies=[Depends(role)])
    def readiness_history(
        tenant_id: OpaqueId, deprecation_id: UUID, limit: Annotated[int, Query(ge=1, le=10)] = 5, before: UUID | None = None,
    ) -> Page[ReadinessIndexItem]:
        store.record(tenant_id, deprecation_id)
        return store.readiness_index(tenant_id, deprecation_id, limit, before)

    @router.get("/lifecycle/readiness-reports/{report_id}", dependencies=[Depends(role)])
    def get_report(tenant_id: OpaqueId, report_id: UUID) -> ReadinessReport:
        return store.readiness_report(tenant_id, report_id)

    @router.delete("/lifecycle/snapshots", dependencies=[Depends(admin)])
    def expire(tenant_id: OpaqueId, before: IsoTimestamp) -> dict[str, int]:
        if before >= datetime.now(timezone.utc):
            raise BusinessLimit("The retention cutoff must be in the past.")
        return store.prune(tenant_id, before)

    @router.get("/notifications", dependencies=[Depends(role)])
    def notifications(
        tenant_id: OpaqueId, status: DeliveryStatus | None = None, limit: PageSize = 25, after: UUID | None = None,
    ) -> Page[Notification]:
        return store.notifications(tenant_id, limit, after, status)

    @router.get("/notifications/settings", dependencies=[Depends(admin)])
    def settings(tenant_id: OpaqueId) -> NotificationSettings:
        return store.settings(tenant_id)

    @router.put("/notifications/settings", dependencies=[Depends(admin)])
    def configure(tenant_id: OpaqueId, request: NotificationSettings) -> NotificationSettings:
        try:
            validate_settings(request)
        except ValueError as exc:
            raise BusinessLimit("The notification template uses invalid placeholders or channels.") from exc
        store.set_settings(tenant_id, request)
        return request

    @router.get("/notifications/{notification_id}", dependencies=[Depends(role)])
    def notification(tenant_id: OpaqueId, notification_id: UUID) -> Notification:
        return store.notification(tenant_id, notification_id)

    @router.post("/notifications/{notification_id}/retry", dependencies=[Depends(admin)])
    def retry(tenant_id: OpaqueId, notification_id: UUID) -> Notification:
        return retry_delivery(store, tenant_id, notification_id, adapters or {})


def add_service_lifecycle_preview(app: FastAPI, evidence: EvidenceStore, diff: ContractDiff, authorize_report) -> None:
    store = LifecycleStore(evidence)

    @app.post("/v2/services/{service_id}/lifecycle-preview", dependencies=[Depends(authorize_report)])
    def preview(service_id: OpaqueId, request: LifecycleQuery) -> PublicLifecyclePreview:
        result = _compare(diff, request)
        # This service credential returns technical counts only. The tenant route owns customer and financial data.
        if len({component_key(change.component) for change in result.changes}) > 16:
            raise BusinessLimit("Split the lifecycle preview into groups of at most 16 components.")
        deadline = monotonic() + 12
        tenant = store.tenant_for(service_id)
        window = evidence_window(None, 14, 7)
        cache = {}
        findings = []
        for change in result.changes:
            key = component_key(change.component)
            if key not in cache:
                if monotonic() > deadline:
                    raise AnalysisLimit("The lifecycle preview exceeded its processing budget.")
                observed = observe_component(evidence, service_id, request.environment, change.component, window)
                evidence_counts = Counter(row.evidence.snapshot(consumer, window).classification for consumer, row in observed.items())
                record = store.match(tenant, service_id, request.environment, change.component) if tenant else None
                progress, latest = ({}, None)
                if record:
                    progress = store.migration_counts(tenant, record.deprecation_id)
                    latest = store.latest_status(tenant, record.deprecation_id)
                cache[key] = evidence_counts, record, progress, latest
            counts, record, progress, latest = cache[key]
            findings.append(PublicLifecycleFinding(
                change=change, deprecation_id=record.deprecation_id if record else None,
                confirmed=counts["confirmed_dependency"], observed=counts["observed_in_response"],
                unknown=counts["unknown"], no_recent_evidence=counts["not_observed"],
                evidence_scope=scope_for(change.component), migrations={state: progress.get(state, 0) for state in MIGRATION_STATES},
                outstanding_migrations=sum(progress.values()) - progress.get("migration_verified", 0),
                readiness=latest,
                action="Review the replacement and verify consumer migrations before any removal.",
            ))
        return PublicLifecyclePreview(baseline_git_sha=result.baseline_git_sha, candidate_git_sha=result.candidate_git_sha,
                                      findings=findings)
