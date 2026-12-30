from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import Field, model_validator

from .lifecycle_models import Channel, DeliveryStatus
from .models import ApiVersion, Environment, GitSHA, IsoTimestamp, Method, OpaqueId, Route, StrictModel


Window = Literal["1m", "5m", "15m", "1h", "24h", "7d"]
SECONDS = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "24h": 86400, "7d": 604800}
Group = Literal["service", "endpoint", "method", "version", "consumer", "customer"]
Severity = Literal["critical", "high", "medium", "low"]
IncidentState = Literal["detected", "investigating", "identified", "monitoring", "resolved", "closed"]
Note = Annotated[str, Field(min_length=1, max_length=800, pattern=r"\S")]
Ratio = Annotated[float, Field(strict=True, ge=0, le=1)]
Positive = Annotated[float, Field(strict=True, gt=0, le=86_400_000)]


class Scope(StrictModel):
    service_id: OpaqueId
    environment: Environment = "production"


class MetricsQuery(Scope):
    window: Window = "5m"
    end: IsoTimestamp | None = None
    method: Method | None = None
    path_template: Route | None = None
    api_version: ApiVersion | None = None
    consumer_id: OpaqueId | None = None
    customer_id: OpaqueId | None = None
    group_by: Group = "service"
    limit: int = Field(25, ge=1, le=100)
    offset: int = Field(0, ge=0, le=250000)


class IssueQuery(MetricsQuery):
    search: str = Field("", max_length=120)
    category: Literal["all", "server", "client", "new", "unrecovered"] = "all"
    sort: Literal["events", "customers", "last_seen"] = "events"


class EndpointQuery(MetricsQuery):
    sort: Literal["name", "requests", "failed", "latency"] = "name"


class Weights(StrictModel):
    success: Ratio = 0.30
    server_errors: Ratio = 0.20
    p95: Ratio = 0.15
    p99: Ratio = 0.10
    traffic: Ratio = 0.10
    incidents: Ratio = 0.10
    coverage: Ratio = 0.05

    @model_validator(mode="after")
    def total(self):
        if abs(sum(self.model_dump().values()) - 1) > 1e-8:
            raise ValueError("Health weights must sum to one.")
        return self


class Objectives(StrictModel):
    kind: Literal["internal_slo", "customer_sla_reference"] = "internal_slo"
    window: Window = "24h"
    availability: Ratio = 0.999
    max_5xx_rate: Ratio = 0.01
    max_p95_ms: Positive = 500
    max_p99_ms: Positive = 1000


class Policy(StrictModel):
    window: Window = "5m"
    min_samples: int = Field(20, strict=True, ge=2, le=100000)
    error_increase: Positive = 0.05
    latency_increase: Positive = 0.50
    traffic_change: Positive = 0.50
    min_health: float = Field(75, strict=True, ge=0, le=100)
    cooldown_minutes: int = Field(30, strict=True, ge=0, le=10080)
    retention_days: int = Field(30, strict=True, ge=1, le=365)
    weights: Weights = Field(default_factory=Weights)
    objectives: Objectives = Field(default_factory=Objectives)
    channels: list[Channel] = Field(default_factory=lambda: ["in_app"], min_length=1, max_length=3)

    @model_validator(mode="after")
    def valid(self):
        if len(set(self.channels)) != len(self.channels) or self.error_increase > 1:
            raise ValueError("Invalid delivery channels or rate threshold.")
        if self.retention_days * 86400 < max(2 * SECONDS[self.window], SECONDS[self.objectives.window]):
            raise ValueError("Retention must cover the baseline and objective windows.")
        return self


class Deployment(StrictModel):
    deployment_id: OpaqueId
    version: ApiVersion
    commit_sha: GitSHA
    deployed_at: IsoTimestamp
    status: Literal["pending", "success", "failed", "cancelled"]
    contract_revision: ApiVersion | None = None
    technical_report_id: UUID | None = None


class Anomaly(Scope):
    anomaly_id: UUID = Field(default_factory=uuid4)
    group: Group
    subject: str
    metric: str
    observed: float
    baseline: float
    threshold: float
    severity: Severity
    started_at: datetime
    last_detected_at: datetime
    window_start: datetime
    baseline_start: datetime
    samples: int
    baseline_samples: int
    detection_method: Literal["previous_window", "peer_comparison"]
    status: Literal["active", "acknowledged", "resolved"] = "active"


class IncidentInput(StrictModel):
    summary: Note
    severity: Severity
    anomaly_ids: list[UUID] = Field(default_factory=list, max_length=100)
    affected_endpoints: list[Route] = Field(default_factory=list, max_length=100)
    affected_consumers: list[OpaqueId] = Field(default_factory=list, max_length=500)


class Incident(IncidentInput):
    tenant_id: OpaqueId
    service_id: OpaqueId
    environment: Environment
    incident_id: UUID = Field(default_factory=uuid4)
    status: IncidentState = "detected"
    detected_at: datetime
    updated_at: datetime
    resolved_at: datetime | None = None
    resolution_notes: Note | None = None
    evidence: dict


class IncidentPatch(StrictModel):
    status: IncidentState | None = None
    severity: Severity | None = None
    summary: Note | None = None
    resolution_notes: Note | None = None


class Resolve(StrictModel):
    resolution_notes: Note


class Review(StrictModel):
    status: Literal["acknowledged", "resolved"]


class Alert(StrictModel):
    alert_id: UUID = Field(default_factory=uuid4)
    condition: str
    subject: str
    severity: Severity
    status: Literal["active", "acknowledged", "resolved"] = "active"
    triggered_at: datetime
    updated_at: datetime
    evidence: dict


class Delivery(Scope):
    notification_id: UUID = Field(default_factory=uuid4)
    tenant_id: OpaqueId
    alert_id: UUID
    event: Literal["triggered", "severity_changed", "resolved"]
    channel: Channel
    status: DeliveryStatus
    attempts: int = 0
    message: str
    updated_at: datetime
    last_error: str | None = None
