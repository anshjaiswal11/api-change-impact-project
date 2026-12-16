from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal

from .models import (
    ConfirmationSource, ConsumerEvidenceSnapshot, EvidenceClassification, EvidenceConfidence,
    EvidenceCoverage, Freshness,
)


TelemetryScope = Literal["response_field", "response", "endpoint_only"]


def _latest(previous: datetime | None, current: datetime) -> datetime:
    return current if previous is None else max(previous, current)


@dataclass
class ConsumerEvidence:
    last_observation: datetime | None = None
    last_field_observation: datetime | None = None
    confirmations: dict[ConfirmationSource, datetime] = field(default_factory=dict)
    observations_in_window: int = 0
    field_observations_in_window: int = 0

    def observe(self, timestamp: datetime, in_window: bool, field_seen: bool) -> None:
        self.last_observation = _latest(self.last_observation, timestamp)
        self.observations_in_window += in_window
        if field_seen:
            self.last_field_observation = _latest(self.last_field_observation, timestamp)
            self.field_observations_in_window += in_window

    def confirm(self, source: ConfirmationSource, timestamp: datetime) -> None:
        self.confirmations[source] = _latest(self.confirmations.get(source), timestamp)

    def snapshot(self, consumer_id: str, window: "EvidenceWindow") -> ConsumerEvidenceSnapshot:
        last_confirmation = max(self.confirmations.values(), default=None)
        sources = sorted(source for source, time in self.confirmations.items() if time >= window.fresh_cutoff)
        if sources:
            classification: EvidenceClassification = "confirmed_dependency"
        elif self.field_observations_in_window:
            classification = "observed_in_response"
        elif self.observations_in_window or (last_confirmation and last_confirmation >= window.start):
            classification = "unknown"
        else:
            classification = "not_observed"
        return ConsumerEvidenceSnapshot(
            consumer_id=consumer_id, classification=classification,
            last_observation_at=self.last_observation, last_response_with_field_at=self.last_field_observation,
            last_confirmation_at=last_confirmation, confirmations_by_source=self.confirmations,
            active_confirmation_sources=sources, field_observation_freshness=window.freshness(self.last_field_observation),
            confirmation_freshness=window.freshness(last_confirmation), responses_in_window=self.observations_in_window,
            field_observations_in_window=self.field_observations_in_window,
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
    coverage = EvidenceCoverage(
        total_known_consumers=total_known, known_consumers_in_change_scope=len(consumers),
        consumers_observed_in_window=len(consumers) - classifications["not_observed"],
        consumers_with_field_exposure=exposed, consumers_with_confirmed_dependencies=confirmed,
        consumers_with_unknown_dependencies=classifications["unknown"],
        consumers_with_no_field_observation=len(consumers) - exposed,
        consumers_classified_not_observed=classifications["not_observed"], stale_evidence_count=stale,
        last_successful_ingestion_at=last_ingestion, window_start=window.start, window_end=window.end,
    )
    confidence = EvidenceConfidence(
        assessment="confirmed_for_some" if confirmed else "exposure_only" if fresh else "insufficient_telemetry",
        telemetry_scope=scope,
        evidence_sources=[
            name for name, present in (("response_observation", responses), ("dependency_confirmation", confirmed))
            if present
        ],
        freshness_days=window.freshness_days, consumers_with_fresh_field_evidence=fresh,
        consumers_with_stale_evidence=stale, responses_in_window=responses,
        field_observations_in_window=sum(row.field_observations_in_window for row in consumers),
        consumers_with_repeated_field_observations=sum(row.field_observations_in_window > 1 for row in consumers),
        confirmation_quality=dict(sources),
    )
    return coverage, confidence
