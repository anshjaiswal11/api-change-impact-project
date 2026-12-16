from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field, JsonValue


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


ContentDigest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
GitSHA = Annotated[str, Field(pattern=r"^(?:[a-f0-9]{40}|[a-f0-9]{64})$")]
EvidenceClassification = Literal["confirmed_dependency", "observed_in_response", "unknown", "not_observed"]
Freshness = Literal["fresh", "stale", "missing"]


class ReportAnalysisRequest(ReportRequest):
    model_config = ConfigDict(strict=True)

    as_of: IsoTimestamp | None = None
    freshness_days: int = Field(default=14, ge=1, le=90)
    baseline_version: str | None = Field(default=None, min_length=1, max_length=128)
    candidate_version: str | None = Field(default=None, min_length=1, max_length=128)
    baseline_git_sha: GitSHA | None = None
    candidate_git_sha: GitSHA | None = None


class NormalizedChange(V2Model):
    change_id: ContentDigest
    change_type: Literal[
        "endpoint_removed", "endpoint_added", "method_removed", "method_added",
        "response_status_removed", "response_status_added", "content_type_removed", "content_type_added",
        "request_body_required_changed", "request_body_removed", "request_body_added",
        "property_removed", "property_added", "type_changed", "required_changed", "nullable_changed",
        "schema_added", "schema_removed", "enum_changed", "array_items_changed", "composition_changed",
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
    telemetry_scope: Literal["response_field", "response", "endpoint_only"]
    evidence_sources: list[Literal["response_observation", "dependency_confirmation"]]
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


class ReportMetadata(V2Model):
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


class HistoricalImpactReport(ReportMetadata):
    findings: list[ReportFinding]


class ReportPage(V2Model):
    reports: list[ReportMetadata]
    next_report_id: UUID | None


class ConsumerEvidencePage(V2Model):
    consumers: list[ConsumerEvidenceSnapshot]
    next_consumer_id: OpaqueId | None


AffectedClassification = Literal["confirmed_dependency", "observed_in_response"]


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
