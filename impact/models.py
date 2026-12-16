from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field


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
