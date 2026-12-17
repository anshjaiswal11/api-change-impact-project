import base64
import json
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from time import monotonic
from typing import TypeVar

from .confidence import ConsumerEvidence, EvidenceWindow
from .models import (
    ConfirmationSource, ConsumerEndpoint, Direction, IdentityKind, InventoryPage, ObservationSource,
    Relationship, RelationshipPage, ServiceCoverage,
)
from .store import EvidenceStore


MIN_TIMESTAMP = datetime(1970, 1, 1, tzinfo=timezone.utc)
MAX_EVENTS = 250_000
MAX_RELATIONSHIPS = 25_000


class AnalysisLimit(ValueError):
    pass


def evidence_window(as_of: datetime | None, lookback_days: int, freshness_days: int) -> EvidenceWindow:
    end = as_of or datetime.now(timezone.utc)
    return EvidenceWindow(max(MIN_TIMESTAMP, end - timedelta(days=lookback_days)), end, freshness_days)


def _schema_path(field: dict) -> str:
    path = field["path"]
    if not field["array_positions"]:
        return path
    segments = path[1:].split("/")
    for index in field["array_positions"]:
        segments[index] = "*"
    return "/" + "/".join(segments)


def _paths(field: dict) -> set[str]:
    return {field["path"], _schema_path(field)}


@dataclass(frozen=True)
class Signal:
    consumer: str
    time: datetime
    identity: IdentityKind
    source: ObservationSource | ConfirmationSource
    request: set[str] | None = None
    response: set[str] | None = None
    confirmation: tuple[Direction, set[str]] | None = None
    request_schema: set[str] | None = None
    response_schema: set[str] | None = None
    confirmation_schema: str | None = None

    @classmethod
    def from_event(cls, event: dict) -> "Signal":
        values = (event["consumer_id"], datetime.fromisoformat(event["observed_at"]), event.get("identity_kind", "legacy"))
        if event["kind"] == "interaction_seen":
            request = event["request_fields"]
            response = event["response_fields"]
            return cls(
                *values, event["source"],
                request=None if request is None else {path for item in request for path in _paths(item)},
                response=None if response is None else {path for item in response for path in _paths(item)},
                request_schema=None if request is None else {_schema_path(item) for item in request},
                response_schema=None if response is None else {_schema_path(item) for item in response},
            )
        if event["kind"] == "response_seen":
            fields = set(event["fields"])
            return cls(*values, "legacy", response=fields, response_schema=fields)
        if event["kind"] == "dependency_confirmed":
            return cls(*values, event["source"], confirmation=("response", {event["field"]}), confirmation_schema=event["field"])
        return cls(*values, event["source"], confirmation=(event["direction"], _paths(event["field"])),
                   confirmation_schema=_schema_path(event["field"]))

    def fields(self, direction: Direction) -> set[str] | None:
        return self.request if direction == "request" else self.response

    def confirms(self, direction: Direction | None, pointer: str | None, *, schema_match: bool = False) -> bool:
        return bool(self.confirmation and direction == self.confirmation[0] and pointer is not None and (
            pointer == self.confirmation_schema if schema_match else pointer in self.confirmation[1]
        ))

    def add(
        self, account: ConsumerEvidence, window: EvidenceWindow, direction: Direction | None, pointer: str | None,
        *, schema_match: bool = False,
    ) -> None:
        if self.confirmation:
            if self.confirms(direction, pointer, schema_match=schema_match):
                account.confirm(self.source, self.time, self.identity)
            return
        fields = self.fields(direction) if direction else None
        if direction and schema_match:
            fields = self.request_schema if direction == "request" else self.response_schema
        account.observe(
            self.time, self.time >= window.start, pointer is not None and fields is not None and pointer in fields,
            captured=fields is not None, source=self.source, identity=self.identity,
        )


@dataclass
class EndpointEvidence:
    activity: ConsumerEvidence = field(default_factory=ConsumerEvidence)
    requests: int = 0
    responses: int = 0
    sources: set[ObservationSource] = field(default_factory=set)
    identities: set[IdentityKind] = field(default_factory=set)

    def observe(self, signal: Signal, window: EvidenceWindow):
        in_window = signal.time >= window.start
        self.activity.observe(signal.time, in_window, True, source=signal.source, identity=signal.identity)
        self.sources.add(signal.source)
        self.identities.add(signal.identity)
        self.requests += in_window and signal.request is not None
        self.responses += in_window and signal.response is not None


T = TypeVar("T")


def paginate(items: Iterable[tuple[tuple[str, ...], T]], limit: int, after: str | None) -> tuple[list[T], str | None]:
    candidates = []
    for key, value in items:
        encoded_key = json.dumps(key, ensure_ascii=False, separators=(",", ":")).encode()
        cursor = base64.urlsafe_b64encode(encoded_key).decode().rstrip("=")
        if after is None or cursor > after:
            candidates.append((cursor, value))
    candidates.sort(key=lambda item: item[0])
    page = candidates[:limit]
    return [value for _, value in page], page[-1][0] if len(candidates) > limit else None


def scoped_signals(store: EvidenceStore, service_id: str, window: EvidenceWindow, **filters):
    with store.intelligence_events(service_id, window.end, **filters) as events:
        deadline = monotonic() + 10
        for index, (environment, method, path, status, event) in enumerate(events, 1):
            if index > MAX_EVENTS or (index % 256 == 0 and monotonic() > deadline):
                raise AnalysisLimit("Narrow the operation, consumer, or environment for this evidence query.")
            yield environment, method, path, status, Signal.from_event(event)


def _bounded_size(size: int) -> None:
    if size > MAX_RELATIONSHIPS:
        raise AnalysisLimit("Narrow the operation, consumer, or environment for this evidence query.")


def inventory(
    store: EvidenceStore, service_id: str, window: EvidenceWindow, *,
    pointer: str | None = None, direction: Direction = "response", **filters,
) -> list[ConsumerEndpoint]:
    accounts: dict[tuple[str, str, str, str], EndpointEvidence] = {}
    for env, method, path, _, signal in scoped_signals(store, service_id, window, **filters):
        if signal.confirmation or (pointer is not None and pointer not in (signal.fields(direction) or ())):
            continue
        key = (signal.consumer, env, method, path)
        accounts.setdefault(key, EndpointEvidence()).observe(signal, window)
        _bounded_size(len(accounts))
    rows = []
    for (consumer, env, method, path), endpoint in accounts.items():
        activity = endpoint.activity
        rows.append(ConsumerEndpoint(
            service_id=service_id, consumer_id=consumer, environment=env, method=method, path_template=path,
            first_observed_at=activity.first_observation, last_observed_at=activity.last_observation,
            status="active" if window.freshness(activity.last_observation) == "fresh" else "stale",
            request_captures=endpoint.requests, response_captures=endpoint.responses,
            observation_sources=sorted(endpoint.sources), identity_kinds=sorted(endpoint.identities),
            confidence=activity.score(window, False),
        ))
    return rows


def inventory_page(rows: list[ConsumerEndpoint], limit: int, after: str | None) -> InventoryPage:
    page, cursor = paginate(
        (((row.consumer_id, row.environment, row.method, row.path_template), row) for row in rows), limit, after,
    )
    return InventoryPage(items=page, next_after=cursor)


def coverage(rows: list[ConsumerEndpoint], window: EvidenceWindow) -> ServiceCoverage:
    consumers = {(row.consumer_id, row.environment) for row in rows}
    active = {(row.consumer_id, row.environment) for row in rows if row.status == "active"}
    observed = {(row.consumer_id, row.environment) for row in rows if row.confidence.endpoint_interactions}
    return ServiceCoverage(
        window_start=window.start, window_end=window.end,
        consumers=len(consumers), active_consumers=len(active), stale_consumers=len(consumers - active),
        observed_consumers=len(observed), interactions=sum(row.confidence.endpoint_interactions for row in rows),
        request_captures=sum(row.request_captures for row in rows), response_captures=sum(row.response_captures for row in rows),
    )


def relationships(
    store: EvidenceStore, service_id: str, window: EvidenceWindow, direction: Direction,
    pointer: str | None, limit: int, after: str | None, **filters,
) -> RelationshipPage:
    # Collect the cohort per endpoint and replay summarized field state for the selected consumer or field.
    cohorts: dict[tuple[str, str, str, str], ConsumerEvidence] = {}
    fields: dict[tuple[tuple[str, str, str, str], str], ConsumerEvidence] = {}
    for env, method, path, _, signal in scoped_signals(store, service_id, window, **filters):
        cohort = (signal.consumer, env, method, path)
        if signal.confirmation:
            if signal.confirmation[0] != direction:
                continue
            seen = signal.confirmation[1]
        else:
            seen = signal.fields(direction)
            activity = cohorts.setdefault(cohort, ConsumerEvidence())
            activity.observe(signal.time, signal.time >= window.start, False, captured=seen is not None)
        targets = {pointer} & (seen or set()) if pointer is not None else seen or set()
        for name in targets:
            match = fields.setdefault((cohort, name), ConsumerEvidence())
            signal.add(match, window, direction, name)
        _bounded_size(len(fields) + len(cohorts))
    if pointer is not None:
        for cohort in cohorts:
            fields.setdefault((cohort, pointer), ConsumerEvidence())
        _bounded_size(len(fields))

    def rows() -> Iterator[tuple[tuple[str, ...], Relationship]]:
        for (cohort, name), evidence in fields.items():
            consumer, env, method, path = cohort
            activity = cohorts.get(cohort)
            if activity:
                evidence.last_observation = activity.last_observation
                evidence.observations_in_window = activity.observations_in_window
                evidence.captures_in_window = activity.captures_in_window
            yield (*cohort, name), Relationship(
                method=method, path_template=path, environment=env, field=name,
                evidence=evidence.snapshot(consumer, window, direction=direction, environment=env),
            )

    page, cursor = paginate(rows(), limit, after)
    return RelationshipPage(items=page, next_after=cursor, window_start=window.start, window_end=window.end)
