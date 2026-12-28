import re
from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field, JsonValue, model_validator


OpaqueId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
TokenDigest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Method = Literal["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE"]
Route = Annotated[str, Field(max_length=512, pattern=r"^/[^\s?#\x00-\x1F\x7F]*$")]
Status = Annotated[int, Field(strict=True, ge=200, le=299)]
JsonPointer = Annotated[str, Field(max_length=512, pattern=r"^/(?:[^~\x00-\x1F]|~[01])*$")]
ConfirmationSource = Literal["client_test", "sdk_signal", "customer_confirmation"]
Classification = Literal["confirmed_dependency", "observed_in_response", "unknown"]


def utc_timestamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _normalize_timestamp(value: datetime) -> datetime:
    try:
        normalized = value.astimezone(timezone.utc)
    except OverflowError:
        raise ValueError("Timestamp is outside the supported UTC range.") from None
    if normalized.year < 1970:
        raise ValueError("Timestamp must be in 1970 or later.")
    return normalized


Timestamp = Annotated[AwareDatetime, AfterValidator(_normalize_timestamp)]


def _iso_timestamp(value: object) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            pass
    raise ValueError("Use an ISO 8601 timestamp with a UTC offset.")


IsoTimestamp = Annotated[Timestamp, BeforeValidator(_iso_timestamp)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CredentialRegistration(StrictModel):
    ingest_sha256: TokenDigest
    report_sha256: TokenDigest


class Event(StrictModel):
    event_id: UUID
    consumer_id: OpaqueId
    observed_at: Timestamp
    method: Method
    path_template: Route
    status_code: Status


class ResponseObservation(Event):
    kind: Literal["response_seen"]
    fields: list[JsonPointer] = Field(max_length=256)


class DependencyConfirmation(Event):
    kind: Literal["dependency_confirmed"]
    field: JsonPointer
    source: ConfirmationSource


Evidence = Annotated[ResponseObservation | DependencyConfirmation, Field(discriminator="kind")]


class EvidenceBatch(StrictModel):
    events: list[Evidence] = Field(min_length=1, max_length=500)


Environment = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,31}$")]
Direction = Literal["request", "response"]
IdentityKind = Literal["application_account", "pseudonymous", "legacy"]
ObservationSource = Literal["fastapi", "express", "application", "legacy"]
_BLOCKED_SEGMENTS = {
    "authorization", "authentication", "proxyauthorization", "cookie", "setcookie", "password", "passwd",
    "passphrase", "secret", "clientsecret", "privatekey", "apikey", "token", "accesstoken", "refreshtoken", "idtoken",
    "credentials", "credential", "sessiontoken",
}


def approve_pointer(pointer: str) -> str:
    for item in pointer[1:].split("/"):
        segment = item.replace("~1", "/").replace("~0", "~")
        if re.sub(r"[^a-z0-9]", "", segment.lower()) in _BLOCKED_SEGMENTS:
            raise ValueError("A configured field points to credential material.")
    return pointer


class ObservedField(StrictModel):
    path: JsonPointer
    array_positions: list[Annotated[int, Field(strict=True, ge=0, le=63)]] = Field(default_factory=list, max_length=32)

    @model_validator(mode="after")
    def check_arrays(self):
        approve_pointer(self.path)
        parts = self.path[1:].split("/")
        positions = set(self.array_positions)
        if len(parts) > 64 or len(positions) != len(self.array_positions) or any(
            index >= len(parts) or re.fullmatch(r"(?:0|[1-9][0-9]{0,8}|\*)", parts[index]) is None
            for index in positions
        ) or any(part == "*" and index not in positions for index, part in enumerate(parts)):
            raise ValueError("Array positions must refer to numeric or wildcard segments.")
        return self

    @property
    def schema_path(self) -> str:
        parts = self.path[1:].split("/")
        for index in self.array_positions:
            parts[index] = "*"
        return "/" + "/".join(parts)


class ScopedEvidence(Event):
    observed_at: IsoTimestamp
    environment: Environment
    identity_kind: Literal["application_account", "pseudonymous"]

    @model_validator(mode="after")
    def reserve_legacy(self):
        if self.environment == "legacy":
            raise ValueError("The legacy environment is reserved for v1 evidence.")
        return self


class InteractionObservation(ScopedEvidence):
    kind: Literal["interaction_seen"]
    source: Literal["fastapi", "express", "application"]
    request_fields: list[ObservedField] | None = Field(default=None, max_length=256)
    response_fields: list[ObservedField] | None = Field(default=None, max_length=256)

    @model_validator(mode="after")
    def require_capture(self):
        if self.request_fields is None and self.response_fields is None:
            raise ValueError("An interaction must capture at least one side.")
        return self


class ScopedConfirmation(ScopedEvidence):
    kind: Literal["field_dependency_confirmed"]
    direction: Direction
    field: ObservedField
    source: ConfirmationSource


FieldEvidenceEvent = Annotated[InteractionObservation | ScopedConfirmation, Field(discriminator="kind")]


ApiVersion = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.+-]{1,80}$")]
FailureKind = Literal["timeout", "connection", "application"]


ContentDigest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class DependencyCall(StrictModel):
    # Operator-assigned label, never the target URL.
    alias: OpaqueId
    status_code: int | None = Field(default=None, strict=True, ge=100, le=599)
    duration_ms: float = Field(strict=True, ge=0, le=86_400_000, allow_inf_nan=False)
    error: Literal["connection", "timeout"] | None = None

    @model_validator(mode="after")
    def one_result(self):
        if (self.error is None) == (self.status_code is None):
            raise ValueError("Provide an HTTP result or a transport failure.")
        return self


class RuntimeDiagnostics(StrictModel):
    framework: Literal["express", "fastify", "node"]
    route_source: Literal["template", "unmatched", "unsupported"]
    exception: Literal["TypeError", "RangeError", "ReferenceError", "SyntaxError", "Error"] | None = None
    fingerprint: ContentDigest | None = None
    dependencies: list[DependencyCall] = Field(default_factory=list, max_length=8)
    omitted_calls: int = Field(default=0, strict=True, ge=0, le=65535)
    tracking: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def valid_context(self):
        if bool(self.fingerprint) != bool(self.exception):
            raise ValueError("Exception grouping needs both type and fingerprint.")
        if not self.tracking and (self.dependencies or self.omitted_calls):
            raise ValueError("Dependency capture must be declared.")
        return self


class RuntimeEvent(StrictModel):
    diagnostics: RuntimeDiagnostics | None = None
    event_id: UUID
    service_id: OpaqueId | None = None
    environment: Environment
    consumer_id: OpaqueId | None = None
    method: Method
    path_template: Route
    api_version: ApiVersion | None = None
    observed_at: IsoTimestamp
    status_code: int | None = Field(default=None, strict=True, ge=100, le=599)
    duration_ms: float = Field(strict=True, ge=0, le=86_400_000, allow_inf_nan=False)
    error: FailureKind | None = None
    sample_rate: float = Field(default=1, strict=True, gt=0, le=1, allow_inf_nan=False)

    @model_validator(mode="after")
    def require_outcome(self):
        if self.status_code is None and self.error is None:
            raise ValueError("Provide the final HTTP status or a failure category.")
        return self


class RuntimeBatch(StrictModel):
    events: list[RuntimeEvent] = Field(min_length=1, max_length=500)


class InteractionBatch(StrictModel):
    events: list[FieldEvidenceEvent] = Field(min_length=1, max_length=500)


class IngestionResult(StrictModel):
    inserted: int
    duplicates: int


class ReportRequest(StrictModel):
    baseline: dict
    candidate: dict
    lookback_days: int = Field(default=14, strict=True, ge=1, le=90)
    as_of: Timestamp | None = None


class ConsumerImpact(StrictModel):
    consumer_id: OpaqueId
    classification: Classification
    last_response_with_field_at: str | None
    last_confirmed_at: str | None
    confirmation_sources: list[ConfirmationSource]


class Coverage(StrictModel):
    response_consumers: int
    consumers_sent_field: int
    confirmed_consumers: int
    unknown_consumers: int


class FieldImpact(StrictModel):
    method: Method
    path_template: str
    status_code: Status
    field: str
    change: Literal["field_removed", "field_type_changed"]
    types_added: list[str]
    types_removed: list[str]
    coverage: Coverage
    consumers: list[ConsumerImpact]


class ImpactReport(StrictModel):
    service_id: OpaqueId
    window_start: str
    window_end: str
    evidence_scope: Literal["observed_traffic_only"] = "observed_traffic_only"
    changes: list[FieldImpact]


class V2Model(StrictModel):
    model_config = ConfigDict(strict=True)



GitSHA = Annotated[str, Field(pattern=r"^(?:[a-f0-9]{40}|[a-f0-9]{64})$")]
EvidenceClassification = Literal["confirmed_dependency", "observed_in_response", "observed_in_request", "unknown", "not_observed"]
Freshness = Literal["fresh", "stale", "missing"]


class ReportAnalysisRequest(ReportRequest):
    model_config = ConfigDict(strict=True)

    as_of: IsoTimestamp | None = None
    freshness_days: int = Field(default=14, ge=1, le=90)
    baseline_version: str | None = Field(default=None, min_length=1, max_length=128)
    candidate_version: str | None = Field(default=None, min_length=1, max_length=128)
    baseline_git_sha: GitSHA | None = None
    candidate_git_sha: GitSHA | None = None
    field_level: bool = False
    environment: Environment | None = None


class NormalizedChange(V2Model):
    change_id: ContentDigest
    change_type: Literal[
        "endpoint_removed", "endpoint_added", "method_removed", "method_added",
        "response_status_removed", "response_status_added", "content_type_removed", "content_type_added",
        "request_body_required_changed", "request_body_removed", "request_body_added",
        "property_removed", "property_added", "type_changed", "required_changed", "nullable_changed",
        "schema_added", "schema_removed", "enum_changed", "array_items_changed", "composition_changed",
        "parameter_required", "max_length_changed", "minimum_changed", "compatibility_rule",
    ]
    severity: Literal["breaking", "potentially_breaking", "non_breaking"]
    breaking: bool
    method: Method
    path_template: str
    field_path: str | None
    schema_location: Literal["operation", "request", "response"]
    status_code: str | None = None
    media_type: str | None = None
    old_type: list[str] = Field(default_factory=list)
    new_type: list[str] = Field(default_factory=list)
    description: str
    metadata: dict[str, JsonValue] = Field(default_factory=dict)


class ConsumerEvidenceSnapshot(V2Model):
    consumer_id: OpaqueId
    classification: EvidenceClassification
    last_observation_at: Timestamp | None
    last_response_with_field_at: Timestamp | None
    last_confirmation_at: Timestamp | None
    confirmations_by_source: dict[ConfirmationSource, Timestamp]
    active_confirmation_sources: list[ConfirmationSource]
    field_observation_freshness: Freshness
    confirmation_freshness: Freshness
    responses_in_window: int
    field_observations_in_window: int
    field_evidence: "FieldEvidenceDetail | None" = Field(default=None, exclude_if=lambda value: value is None)
    endpoint_confirmation_path_sample: list[str] = Field(default_factory=list, exclude_if=lambda value: not value)


class EvidenceCoverage(V2Model):
    total_known_consumers: int
    known_consumers_in_change_scope: int
    consumers_observed_in_window: int
    consumers_with_field_exposure: int
    consumers_with_confirmed_dependencies: int
    consumers_with_unknown_dependencies: int
    consumers_with_no_field_observation: int
    consumers_classified_not_observed: int
    stale_evidence_count: int
    last_successful_ingestion_at: Timestamp | None
    window_start: Timestamp
    window_end: Timestamp


class EvidenceConfidence(V2Model):
    assessment: Literal["confirmed_for_some", "exposure_only", "insufficient_telemetry"]
    telemetry_scope: Literal["request_field", "response_field", "response", "endpoint_only"]
    evidence_sources: list[Literal["request_observation", "response_observation", "dependency_confirmation"]]
    freshness_days: int
    consumers_with_fresh_field_evidence: int
    consumers_with_stale_evidence: int
    responses_in_window: int
    field_observations_in_window: int
    consumers_with_repeated_field_observations: int
    confirmation_quality: dict[ConfirmationSource, int]
    safety_assessment: Literal["undetermined"] = "undetermined"


class ReportFinding(V2Model):
    change: NormalizedChange
    coverage: EvidenceCoverage
    confidence: EvidenceConfidence
    field_evidence: "FindingFieldEvidence | None" = Field(default=None, exclude_if=lambda value: value is None)


class ReviewCounts(V2Model):
    request_senders: int
    response_recipients: int
    confirmed_consumers: int
    evidence_gaps: int


class ReportMetadata(V2Model):
    analysis_status: Literal["partial", "complete", "unassessed"] = "unassessed"
    analysis_gaps: list[str] = Field(default_factory=list)
    review_counts: ReviewCounts | None = None
    report_id: UUID
    service_id: OpaqueId
    schema_version: Literal[2] = 2
    analyzed_at: Timestamp
    window_start: Timestamp
    window_end: Timestamp
    freshness_days: int
    baseline_digest: ContentDigest
    candidate_digest: ContentDigest
    baseline_version: str | None
    candidate_version: str | None
    baseline_git_sha: GitSHA | None
    candidate_git_sha: GitSHA | None
    total_known_consumers: int
    observed_consumers_in_window: int
    last_successful_ingestion_at: Timestamp | None
    finding_count: int
    safety_assessment: Literal["undetermined"] = "undetermined"
    environment: Environment | None = Field(default=None, exclude_if=lambda value: value is None)


class HistoricalImpactReport(ReportMetadata):
    compatibility_rules: dict[str, list[str]] = Field(default_factory=dict)
    operations: list[tuple[Method, Route, int]] = Field(default_factory=list)
    findings: list[ReportFinding]


class ReportPage(V2Model):
    reports: list[ReportMetadata]
    next_report_id: UUID | None


class ConsumerEvidencePage(V2Model):
    consumers: list[ConsumerEvidenceSnapshot]
    next_consumer_id: OpaqueId | None


AffectedClassification = Literal["confirmed_dependency", "observed_in_response", "observed_in_request"]


class ConsumerImpactDelta(V2Model):
    consumer_id: OpaqueId
    previous: AffectedClassification | None
    current: AffectedClassification | None


class FindingDelta(V2Model):
    change_id: ContentDigest
    contract_changed: bool
    consumers: list[ConsumerImpactDelta]


class ReportComparison(V2Model):
    previous_report_id: UUID
    current_report_id: UUID
    introduced: list[ContentDigest]
    resolved: list[ContentDigest]
    changed: list[FindingDelta]


class EvidenceScore(V2Model):
    score: int
    strength: Literal["none", "limited", "moderate", "strong"]
    factors: dict[str, int]
    observation_sources: list[ObservationSource]
    identity_kinds: list[IdentityKind]
    captured_interactions: int
    endpoint_interactions: int


class FieldEvidenceDetail(V2Model):
    direction: Direction
    environment: Environment
    last_field_observation_at: Timestamp | None
    evidence: EvidenceScore


class FindingFieldEvidence(V2Model):
    direction: Direction
    captured_interactions: int
    endpoint_interactions: int
    observed_in_request: int
    strongest_score: int
    next_action: str
    coverage_limitation: str


class ConsumerEndpoint(V2Model):
    consumer_id: OpaqueId
    service_id: OpaqueId
    environment: Environment
    method: Method
    path_template: Route
    first_observed_at: Timestamp
    last_observed_at: Timestamp
    status: Literal["active", "stale"]
    request_captures: int
    response_captures: int
    observation_sources: list[ObservationSource]
    identity_kinds: list[IdentityKind]
    confidence: EvidenceScore


class InventoryPage(V2Model):
    items: list[ConsumerEndpoint]
    next_after: str | None


class Relationship(V2Model):
    method: Method
    path_template: Route
    environment: Environment
    field: JsonPointer
    evidence: ConsumerEvidenceSnapshot


class RelationshipPage(V2Model):
    items: list[Relationship]
    next_after: str | None
    window_start: Timestamp
    window_end: Timestamp


class ServiceCoverage(V2Model):
    window_start: Timestamp
    window_end: Timestamp
    consumers: int
    active_consumers: int
    stale_consumers: int
    observed_consumers: int
    interactions: int
    request_captures: int
    response_captures: int


class IntelligenceQuery(StrictModel):
    environment: Environment | None = None
    method: Method | None = None
    path_template: Route | None = None
    field: JsonPointer | None = None
    direction: Direction = "response"
    as_of: IsoTimestamp | None = None
    lookback_days: int = Field(default=14, ge=1, le=90)
    freshness_days: int = Field(default=14, ge=1, le=90)
    limit: int = Field(default=25, ge=1, le=100)
    after: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,6500}$")


class FindingPage(V2Model):
    items: list[ReportFinding]
    next_after: str | None
