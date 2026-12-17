from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal

from .models import (
    ConfirmationSource, ConsumerEvidenceSnapshot, EvidenceClassification, EvidenceConfidence,
    Direction, EvidenceCoverage, EvidenceScore, FieldEvidenceDetail, Freshness, IdentityKind, ObservationSource,
)


TelemetryScope = Literal["request_field", "response_field", "response", "endpoint_only"]


def _latest(previous: datetime | None, current: datetime) -> datetime:
    return current if previous is None else max(previous, current)


@dataclass
class ConsumerEvidence:
    first_observation: datetime | None = None
    last_observation: datetime | None = None
    last_field_observation: datetime | None = None
    confirmations: dict[ConfirmationSource, datetime] = field(default_factory=dict)
    observations_in_window: int = 0
    field_observations_in_window: int = 0
    captures_in_window: int = 0
    sources: set[ObservationSource] = field(default_factory=set)
    identities: set[IdentityKind] = field(default_factory=set)
    confirmation_identities: dict[ConfirmationSource, IdentityKind] = field(default_factory=dict)
    endpoint_confirmations: list[tuple[datetime, str]] = field(default_factory=list)

    def observe(
        self, timestamp: datetime, in_window: bool, field_seen: bool, *, captured: bool = True,
        source: ObservationSource = "legacy", identity: IdentityKind = "legacy",
    ) -> None:
        self.first_observation = min(self.first_observation or timestamp, timestamp)
        self.last_observation = _latest(self.last_observation, timestamp)
        self.observations_in_window += in_window
        self.captures_in_window += in_window and captured
        if in_window and field_seen:
            self.sources.add(source)
            self.identities.add(identity)
        if field_seen:
            self.last_field_observation = _latest(self.last_field_observation, timestamp)
            self.field_observations_in_window += in_window

    def confirm(self, source: ConfirmationSource, timestamp: datetime, identity: IdentityKind = "legacy") -> None:
        last = self.confirmations.get(source)
        if last is None or timestamp > last or (timestamp == last and identity < self.confirmation_identities[source]):
            self.confirmations[source] = timestamp
            self.confirmation_identities[source] = identity

    def confirm_endpoint_from_field(
        self, source: ConfirmationSource, timestamp: datetime, identity: IdentityKind, path: str,
    ) -> None:
        self.confirm(source, timestamp, identity)
        samples = [(when, name) for when, name in self.endpoint_confirmations if name != path or when > timestamp]
        if all(name != path for _, name in samples):
            samples.append((timestamp, path))
        self.endpoint_confirmations = sorted(samples, reverse=True)[:16]

    def score(self, window: "EvidenceWindow", active_confirmation: bool) -> EvidenceScore:
        count = self.field_observations_in_window
        supported = count > 0 or active_confirmation
        identities = self.identities | {
            self.confirmation_identities[source] for source, when in self.confirmations.items() if when >= window.fresh_cutoff
        }
        factors = {
            "confirmation": 55 if active_confirmation else 0,
            "frequency": 20 if count >= 5 else 14 if count >= 2 else 8 if count else 0,
            "recency": 15 if window.freshness(self.last_field_observation) == "fresh" or active_confirmation else 0,
            "capture_coverage": (10 if self.captures_in_window == self.observations_in_window else 5)
            if supported and self.captures_in_window else 0,
            "identity_provenance": (7 if "application_account" in identities else 5 if "pseudonymous" in identities else 0)
            if supported else 0,
            "source_provenance": (3 if self.sources & {"fastapi", "express"} else 1 if "application" in self.sources else 0)
            if supported else 0,
        }
        score = min(100, sum(factors.values()))
        return EvidenceScore(
            score=score, strength="strong" if score >= 60 else "moderate" if score >= 30 else "limited" if score else "none",
            factors=factors, observation_sources=sorted(self.sources), identity_kinds=sorted(identities),
            captured_interactions=self.captures_in_window, endpoint_interactions=self.observations_in_window,
        )

    def snapshot(
        self, consumer_id: str, window: "EvidenceWindow", *, direction: Direction | None = None,
        environment: str = "legacy",
    ) -> ConsumerEvidenceSnapshot:
        last_confirmation = max(self.confirmations.values(), default=None)
        sources = sorted(source for source, time in self.confirmations.items() if time >= window.fresh_cutoff)
        if sources:
            classification: EvidenceClassification = "confirmed_dependency"
        elif self.field_observations_in_window:
            classification = "observed_in_request" if direction == "request" else "observed_in_response"
        elif self.observations_in_window or (last_confirmation and last_confirmation >= window.start):
            classification = "unknown"
        else:
            classification = "not_observed"
        detail = FieldEvidenceDetail(
            direction=direction, environment=environment, last_field_observation_at=self.last_field_observation,
            evidence=self.score(window, bool(sources)),
        ) if direction else None
        return ConsumerEvidenceSnapshot(
            consumer_id=consumer_id, classification=classification,
            last_observation_at=self.last_observation,
            last_response_with_field_at=None if direction == "request" else self.last_field_observation,
            last_confirmation_at=last_confirmation, confirmations_by_source=self.confirmations,
            active_confirmation_sources=sources, field_observation_freshness=window.freshness(self.last_field_observation),
            confirmation_freshness=window.freshness(last_confirmation), responses_in_window=self.observations_in_window,
            field_observations_in_window=self.field_observations_in_window,
            field_evidence=detail,
            endpoint_confirmation_path_sample=[path for when, path in self.endpoint_confirmations if when >= window.fresh_cutoff],
        )


@dataclass(frozen=True)
class EvidenceWindow:
    start: datetime
    end: datetime
    freshness_days: int

    @property
    def fresh_cutoff(self) -> datetime:
        return max(self.start, self.end - timedelta(days=self.freshness_days))

    def freshness(self, when: datetime | None) -> Freshness:
        if when is None:
            return "missing"
        return "fresh" if when >= self.fresh_cutoff else "stale"


def assess(
    consumers: list[ConsumerEvidenceSnapshot], window: EvidenceWindow, scope: TelemetryScope,
    total_known: int, last_ingestion: datetime | None,
) -> tuple[EvidenceCoverage, EvidenceConfidence]:
    classifications = Counter(row.classification for row in consumers)
    sources = Counter(source for row in consumers for source in row.active_confirmation_sources)
    exposed = sum(row.field_observations_in_window > 0 for row in consumers)
    stale = sum(
        "stale" in (row.field_observation_freshness, row.confirmation_freshness) for row in consumers
    )
    fresh = sum(row.field_observation_freshness == "fresh" for row in consumers)
    confirmed = classifications["confirmed_dependency"]
    responses = sum(row.responses_in_window for row in consumers)
    captured = sum(
        row.field_evidence.evidence.captured_interactions if row.field_evidence else row.responses_in_window for row in consumers
    )
    coverage = EvidenceCoverage(
        total_known_consumers=total_known, known_consumers_in_change_scope=len(consumers),
        consumers_observed_in_window=len(consumers) - classifications["not_observed"],
        consumers_with_field_exposure=0 if scope == "request_field" else exposed,
        consumers_with_confirmed_dependencies=confirmed,
        consumers_with_unknown_dependencies=classifications["unknown"],
        consumers_with_no_field_observation=len(consumers) - exposed,
        consumers_classified_not_observed=classifications["not_observed"], stale_evidence_count=stale,
        last_successful_ingestion_at=last_ingestion, window_start=window.start, window_end=window.end,
    )
    confidence = EvidenceConfidence(
        assessment="confirmed_for_some" if confirmed else "exposure_only" if fresh else "insufficient_telemetry",
        telemetry_scope=scope,
        evidence_sources=[
            name for name, present in (
                ("request_observation" if scope == "request_field" else "response_observation", captured),
                ("dependency_confirmation", confirmed),
            )
            if present
        ],
        freshness_days=window.freshness_days, consumers_with_fresh_field_evidence=fresh,
        consumers_with_stale_evidence=stale, responses_in_window=responses,
        field_observations_in_window=sum(row.field_observations_in_window for row in consumers),
        consumers_with_repeated_field_observations=sum(row.field_observations_in_window > 1 for row in consumers),
        confirmation_quality=dict(sources),
    )
    return coverage, confidence
