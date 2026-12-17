from datetime import date
from typing import Annotated, Generic, Literal, TypeVar
from urllib.parse import urlsplit
from uuid import UUID
from decimal import Decimal

from pydantic import AfterValidator, Field, StringConstraints, model_validator

from .business_models import AccountStatus, Currency, ExecutiveSummary, Exposure, Label
from .models import ConsumerEvidenceSnapshot, Environment, GitSHA, IsoTimestamp, JsonPointer, Method, OpaqueId, Route, StrictModel, Timestamp


ComponentKind = Literal["api_version", "endpoint", "request_parameter", "response_field", "header", "schema_component"]
LifecycleStatus = Literal["active", "deprecated", "sunset_scheduled", "sunset_reached", "removed"]
ChangeKind = Literal["deprecated", "sunset_announced", "sunset_cancelled", "removed", "replacement_introduced"]
MigrationStatus = Literal[
    "migration_not_started", "migration_in_progress", "migration_reported_complete",
    "migration_verified", "migration_blocked", "migration_unknown",
]
ReadinessStatus = Literal["ready", "ready_with_warnings", "at_risk", "blocked", "insufficient_evidence"]
Channel = Literal["in_app", "email", "webhook"]
DeliveryStatus = Literal["pending", "delivering", "delivered", "failed"]
NotificationKind = Literal[
    "api_deprecated", "sunset_announced", "sunset_cancelled", "deadline_approaching", "migration_overdue", "migration_verified",
    "readiness_at_risk", "usage_after_deadline",
]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=3000)]


def documentation_url(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        url = urlsplit(value)
        if (len(value) > 1024 or any(c.isspace() or ord(c) < 33 or c in "\\<>" for c in value)
                or url.scheme != "https" or not url.hostname or url.username is not None or url.query
                or url.port not in (None, 443)):
            raise ValueError
    except ValueError:
        raise ValueError("Use an HTTPS documentation URL without credentials, a query, or a custom port.") from None
    return value


SafeDocumentationURL = Annotated[str | None, AfterValidator(documentation_url)]


class Component(StrictModel):
    kind: ComponentKind
    api_version: Label
    path_template: Route | None = None
    method: Method | None = None
    pointer: JsonPointer | None = None
    location: Literal["path", "query", "cookie", "request", "response"] | None = None
    response_status: Annotated[str, Field(pattern=r"^(?:[1-5](?:[0-9]{2}|XX)|default)$")] | None = None
    media_type: Label | None = None

    @model_validator(mode="after")
    def scope(self):
        if self.kind in ("api_version", "schema_component"):
            if self.path_template is not None or self.method is not None:
                raise ValueError("Version and schema scopes do not specify an HTTP operation.")
        elif self.path_template is None or self.method is None:
            raise ValueError("Specify the path and method for an operation scope.")
        if (self.pointer is not None) != (self.kind not in ("api_version", "endpoint")):
            raise ValueError("Specify a pointer only for a parameter, header, field, or schema.")
        expected = {
            "request_parameter": {"path", "query", "cookie"}, "header": {"request", "response"},
            "response_field": {None},
        }
        if self.location not in expected.get(self.kind, {None}):
            raise ValueError("The location does not match the component kind.")
        if self.response_status and not (self.kind == "response_field" or self.location == "response"):
            raise ValueError("A response status requires a response component.")
        if self.media_type and self.kind != "response_field":
            raise ValueError("A media type requires a response field.")
        return self


class VerificationRules(StrictModel):
    min_replacement_observations: int = Field(default=2, strict=True, ge=1, le=100)
    min_days_after_report: int = Field(default=1, strict=True, ge=0, le=30)


class MigrationPlan(StrictModel):
    replacement: Component
    instructions: Text
    documentation_url: SafeDocumentationURL = None
    notes: Text | None = None
    configuration_changes: Text | None = None
    compatibility_limits: Text | None = None
    deadline: date | None = None
    source: Literal["manual", "suggestion"] = "manual"
    verification: VerificationRules = Field(default_factory=VerificationRules)

class LifecycleDetails(StrictModel):
    status: LifecycleStatus = "active"
    announced_on: date | None = None
    sunset_on: date | None = None
    removed_on: date | None = None
    replacement: Component | None = None
    documentation_url: SafeDocumentationURL = None
    reason: Text | None = None
    plan: MigrationPlan | None = None

    @model_validator(mode="after")
    def dates(self):
        if self.status in ("sunset_scheduled", "sunset_reached") and self.sunset_on is None:
            raise ValueError("A sunset state requires a planned sunset date.")
        if (self.status == "removed") != (self.removed_on is not None):
            raise ValueError("Only removal records have an actual removal date.")
        if self.announced_on and ((self.sunset_on and self.sunset_on < self.announced_on)
                                  or (self.removed_on and self.removed_on < self.announced_on)):
            raise ValueError("Sunset and removal cannot precede the announcement.")
        if self.status == "active" and (self.announced_on or self.sunset_on):
            raise ValueError("An active component cannot have an announced deprecation or scheduled sunset.")
        if self.status == "deprecated" and self.sunset_on:
            raise ValueError("Use sunset_scheduled when a sunset date is planned.")
        return self


class LifecycleCreate(LifecycleDetails):
    service_id: OpaqueId
    environment: Environment = "production"
    component: Component


class LifecyclePatch(StrictModel):
    status: LifecycleStatus | None = None
    announced_on: date | None = None
    sunset_on: date | None = None
    removed_on: date | None = None
    replacement: Component | None = None
    documentation_url: SafeDocumentationURL = None
    reason: Text | None = None
    plan: MigrationPlan | None = None


class LifecycleRecord(LifecycleCreate):
    deprecation_id: UUID
    tenant_id: OpaqueId
    created_at: Timestamp
    updated_at: Timestamp
    revision: int

    def effective_status(self, day: date) -> LifecycleStatus:
        if self.status == "sunset_scheduled" and self.sunset_on and self.sunset_on <= day:
            return "sunset_reached"
        return self.status


class LifecycleQuery(StrictModel):
    baseline: dict
    candidate: dict
    api_version: Label | None = None
    environment: Environment = "production"
    baseline_git_sha: GitSHA | None = None
    candidate_git_sha: GitSHA | None = None


class LifecycleChange(StrictModel):
    event: ChangeKind
    component: Component
    announced_on: date | None = None
    sunset_on: date | None = None
    previous_sunset_on: date | None = None
    replacement: Component | None = None
    documentation_url: SafeDocumentationURL = None


class LifecyclePreview(StrictModel):
    changes: list[LifecycleChange]
    baseline_sha256: str
    candidate_sha256: str
    baseline_git_sha: GitSHA | None
    candidate_git_sha: GitSHA | None
    applied: int = 0


class MigrationCreate(StrictModel):
    deprecation_id: UUID
    consumer_id: OpaqueId
    owner: OpaqueId | None = None
    target_on: date | None = None
    note: Text | None = None


class MigrationPatch(StrictModel):
    status: MigrationStatus | None = None
    owner: OpaqueId | None = None
    target_on: date | None = None
    blocker: Text | None = None
    note: Text | None = None


class MigrationRecord(MigrationCreate):
    migration_id: UUID
    tenant_id: OpaqueId
    customer_id: OpaqueId | None = None
    status: MigrationStatus = "migration_not_started"
    blocker: Text | None = None
    started_at: Timestamp | None = None
    reported_at: Timestamp | None = None
    verified_at: Timestamp | None = None
    created_at: Timestamp
    updated_at: Timestamp
    revision: int


class VerificationRequest(StrictModel):
    attestation: OpaqueId


class VerificationResult(StrictModel):
    migration: MigrationRecord
    verified: bool
    replacement_observations: int
    old_observations: int
    incomplete_old_captures: int = 0
    last_replacement_observed_at: Timestamp | None
    last_old_observed_at: Timestamp | None
    minimum_replacement_observations: int
    minimum_days_after_report: int
    deprecation_revision: int
    replacement: Component
    checked_at: Timestamp
    reasons: list[str]


class HistoryEvent(StrictModel):
    event_id: UUID
    object_id: UUID
    event_type: str
    actor_role: Literal["admin"]
    occurred_at: Timestamp
    snapshot: dict


class ReportRequest(StrictModel):
    lookback_days: int = Field(default=14, strict=True, ge=1, le=90)
    freshness_days: int = Field(default=7, strict=True, ge=1, le=90)
    business_report_id: UUID | None = None


class ConsumerExposure(StrictModel):
    consumer_id: OpaqueId
    customer_id: OpaqueId | None = None
    component: Component
    evidence: ConsumerEvidenceSnapshot | None = None
    migration_status: MigrationStatus
    overdue: bool
    deadline: date | None = None
    observations_after_deprecation: int
    observations_after_sunset: int
    resumed_after_verification: bool = False


class ReadinessReport(StrictModel):
    report_id: UUID
    tenant_id: OpaqueId
    deprecation: LifecycleRecord
    lifecycle_status: LifecycleStatus
    created_at: Timestamp
    window_start: Timestamp
    freshness_cutoff: Timestamp
    status: ReadinessStatus
    reasons: list[str]
    actions: list[str]
    consumers: list[ConsumerExposure]
    migrations: list[MigrationRecord]
    migration_counts: dict[MigrationStatus, int]
    affected_customers: int
    customers_outstanding: int
    verified_percentage: float | None
    overdue_migrations: int
    average_migration_days: float | None
    days_to_sunset: int | None
    evidence_scope: Literal["field", "endpoint", "endpoint_activity_only", "unsupported"]
    observations_after_deprecation: int
    observations_after_sunset: int
    revenue_inputs_report: UUID | None
    revenue_inputs_calculated_at: Timestamp | None
    revenue: ExecutiveSummary | None
    revenue_basis: list["RevenueBasis"]
    snapshot_policy: Literal["1.0"] = "1.0"


class NotificationSettings(StrictModel):
    channels: list[Channel] = Field(default_factory=lambda: ["in_app"], min_length=1, max_length=3)
    template: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=900)] = (
        "{event}: {component}. Announced: {announcement}. Sunset: {sunset}. Action: {action}. Documentation: {documentation}."
    )


class Notification(StrictModel):
    notification_id: UUID
    tenant_id: OpaqueId
    deprecation_id: UUID
    event: NotificationKind
    channel: Channel
    status: DeliveryStatus
    attempts: int
    message: str
    customer_id: OpaqueId | None = None
    consumer_id: OpaqueId | None = None
    last_error: str | None = None
    created_at: Timestamp
    updated_at: Timestamp


T = TypeVar("T")


class Page(StrictModel, Generic[T]):
    items: list[T]
    next_after: str | None = None


class Overview(StrictModel):
    lifecycle: dict[LifecycleStatus, int]
    deprecated_endpoints: int
    upcoming_migration_deadlines: int
    upcoming_lifecycle_deadlines: int
    snapshot_coverage: int
    readiness: dict[ReadinessStatus, int]
    migration: dict[MigrationStatus, int]
    overdue_migrations: int
    tracked_customers: int
    customers_with_overdue_migrations: int
    latest_assessments: list["ReadinessIndexItem"]


class ReadinessIndexItem(StrictModel):
    report_id: UUID
    deprecation_id: UUID
    created_at: Timestamp
    status: ReadinessStatus
    affected_customers: int
    customers_outstanding: int
    verified_percentage: float | None
    overdue_migrations: int
    revenue: ExecutiveSummary | None


class RevenueBasis(StrictModel):
    customer_id: OpaqueId
    exposure: Exposure
    account_status: AccountStatus
    billing_currency: Currency | None
    billing_freshness: str
    paying_status: str
    counted_mrr: Decimal | None
    counted_arr: Decimal | None


class PublicLifecycleFinding(StrictModel):
    change: LifecycleChange
    deprecation_id: UUID | None
    confirmed: int
    observed: int
    unknown: int
    no_recent_evidence: int
    evidence_scope: str
    migrations: dict[MigrationStatus, int]
    outstanding_migrations: int
    readiness: ReadinessStatus | None
    action: str


class PublicLifecyclePreview(StrictModel):
    baseline_git_sha: GitSHA | None
    candidate_git_sha: GitSHA | None
    findings: list[PublicLifecycleFinding]
