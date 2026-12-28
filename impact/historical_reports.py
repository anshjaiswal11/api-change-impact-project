from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from time import monotonic
from uuid import uuid4

from .confidence import ConsumerEvidence, EvidenceWindow, TelemetryScope, assess
from .contract_diff import ContractDiff
from .intelligence import AnalysisLimit, MAX_EVENTS, Signal, evidence_window
from .models import (
    ConsumerEvidenceSnapshot, ConsumerImpactDelta, Direction, FindingDelta, FindingFieldEvidence, HistoricalImpactReport,
    NormalizedChange, ReportAnalysisRequest, ReportComparison, ReportFinding,
)
from .normalization import normalize, operations
from .models import ReviewCounts
from .store import EvidenceStore


MAX_CONSUMER_ROWS = 25_000


@dataclass(frozen=True)
class EvidenceScope:
    status: int | None
    field: str | None
    telemetry: TelemetryScope
    direction: Direction | None = None
    confirms_operation: bool = False

    @classmethod
    def for_change(cls, change: NormalizedChange, field_level: bool = False) -> "EvidenceScope":
        if field_level and change.change_type in ("endpoint_removed", "method_removed"):
            return cls(None, None, "endpoint_only", confirms_operation=True)
        status = change.status_code or ""
        pointer = change.field_path
        if field_level and pointer and pointer.split("/").count("*") > change.metadata.get("array_item_depth", 0):
            pointer = None
        if (field_level and change.schema_location == "request" and change.media_type == "application/json"
                and pointer is not None):
            return cls(None, pointer, "request_field", "request")
        if not (status.isdecimal() and 200 <= int(status) <= 299
                and change.media_type in (None, "application/json")):
            return cls(None, None, "endpoint_only")
        if pointer is None or (not field_level and change.metadata.get("array_item_depth")):
            return cls(int(status), None, "response")
        return cls(int(status), pointer, "response_field", "response" if field_level else None)


def create_report(
    service_id: str, request: ReportAnalysisRequest, store: EvidenceStore, diff: ContractDiff,
) -> HistoricalImpactReport:
    analyzed_at = datetime.now(timezone.utc)
    window = evidence_window(request.as_of or analyzed_at, request.lookback_days, request.freshness_days)
    environment = request.environment or ("production" if request.field_level else None)
    raw, baseline_digest, candidate_digest = diff.structured_diff(request.baseline, request.candidate, validate=True)
    gaps, rules = [], {}
    changes = normalize(raw, request.baseline, request.candidate, gaps=gaps, rules=rules)
    findings, consumers, total_known, observed_consumers, last_ingestion = _join_evidence(
        store, service_id, changes, window, environment,
    )
    senders, recipients, confirmed = set(), set(), set()
    evidence_gaps = 0
    for finding in findings:
        if not finding.change.breaking:
            continue
        field = finding.field_evidence
        if not field or not field.captured_interactions or field.captured_interactions < field.endpoint_interactions:
            evidence_gaps += 1
        for row in consumers[finding.change.change_id]:
            if row.field_observations_in_window:
                group = senders if finding.change.schema_location == "request" else recipients
                group.add(row.consumer_id)
            if row.classification == "confirmed_dependency":
                confirmed.add(row.consumer_id)
    report = HistoricalImpactReport(
        analysis_status="partial" if gaps else "complete", analysis_gaps=gaps, compatibility_rules=rules,
        operations=operations(request.baseline)[:500],
        review_counts=ReviewCounts(request_senders=len(senders), response_recipients=len(recipients),
                                   confirmed_consumers=len(confirmed), evidence_gaps=evidence_gaps),
        report_id=uuid4(), service_id=service_id, analyzed_at=analyzed_at,
        window_start=window.start, window_end=window.end, freshness_days=window.freshness_days,
        baseline_digest=baseline_digest, candidate_digest=candidate_digest,
        baseline_version=request.baseline_version or request.baseline["info"]["version"],
        candidate_version=request.candidate_version or request.candidate["info"]["version"],
        baseline_git_sha=request.baseline_git_sha, candidate_git_sha=request.candidate_git_sha,
        total_known_consumers=total_known, observed_consumers_in_window=observed_consumers,
        last_successful_ingestion_at=last_ingestion,
        finding_count=len(findings), findings=findings, environment=environment,
    )
    store.save_report(report, consumers)
    return report


def _join_evidence(
    store: EvidenceStore, service_id: str, changes: list[NormalizedChange], window: EvidenceWindow,
    environment: str | None = None,
) -> tuple[list[ReportFinding], dict[str, list[ConsumerEvidenceSnapshot]], int, int, datetime | None]:
    scopes = defaultdict(set)
    for change in changes:
        scopes[(change.method, change.path_template)].add(EvidenceScope.for_change(change, environment is not None))

    accounts: dict[tuple[str, str, EvidenceScope], dict[str, ConsumerEvidence]] = defaultdict(dict)
    deadline = monotonic() + 10
    state_count = 0
    with store.analysis_evidence(service_id, sorted(scopes), window.start, window.end, environment or "legacy") as evidence:
        total_known, observed_consumers, last_ingestion, rows = evidence
        for scanned, (method, path, status, event) in enumerate(rows, 1):
            if scanned > MAX_EVENTS:
                raise AnalysisLimit("Too much retained evidence for a synchronous report. Split the contract by operation.")
            if scanned % 256 == 0 and monotonic() > deadline:
                raise AnalysisLimit("The evidence analysis exceeded its processing budget.")
            signal = Signal.from_event(event)
            for scope in scopes[(method, path)]:
                direction = scope.direction or ("response" if scope.field is not None else None)
                if scope.status not in (None, status) or (
                    signal.confirmation and not scope.confirms_operation
                    and not signal.confirms(direction, scope.field, schema_match=scope.direction is not None)
                ):
                    continue
                by_consumer = accounts[(method, path, scope)]
                if signal.consumer not in by_consumer:
                    state_count += 1
                    if state_count > MAX_CONSUMER_ROWS:
                        raise AnalysisLimit("Too many consumer evidence rows for a synchronous report.")
                    by_consumer[signal.consumer] = ConsumerEvidence()
                account = by_consumer[signal.consumer]
                if scope.confirms_operation and signal.confirmation and signal.confirmation_schema is not None:
                    account.confirm_endpoint_from_field(
                        signal.source, signal.time, signal.identity,
                        f"{signal.confirmation[0]}:{signal.confirmation_schema}",
                    )
                else:
                    signal.add(account, window, direction, scope.field, schema_match=scope.direction is not None)

    findings = []
    consumers = {}
    snapshots = {}
    snapshot_rows = 0
    for change in changes:
        scope = EvidenceScope.for_change(change, environment is not None)
        key = (change.method, change.path_template, scope)
        if key not in snapshots:
            snapshots[key] = [
                account.snapshot(consumer, window, direction=scope.direction, environment=environment or "legacy")
                for consumer, account in accounts[key].items()
            ]
        rows = snapshots[key]
        snapshot_rows += len(rows)
        if snapshot_rows > MAX_CONSUMER_ROWS or monotonic() > deadline:
            raise AnalysisLimit("The evidence snapshot exceeds the synchronous reporting budget.")
        coverage, confidence = assess(rows, window, scope.telemetry, total_known, last_ingestion)
        details = None
        if scope.direction:
            observations = [row.field_evidence.evidence for row in rows]
            request_usage = sum(row.field_observations_in_window > 0 for row in rows) if scope.direction == "request" else 0
            if coverage.consumers_with_confirmed_dependencies:
                next_action = "Coordinate a compatibility or migration plan with confirmed consumers."
            elif coverage.consumers_with_field_exposure or request_usage:
                next_action = "Verify consumer behavior and compatibility with integration tests."
            else:
                next_action = "Review capture coverage and ask consumer owners to validate the change."
            captured = sum(item.captured_interactions for item in observations)
            interactions = sum(item.endpoint_interactions for item in observations)
            details = FindingFieldEvidence(
                direction=scope.direction, captured_interactions=captured, endpoint_interactions=interactions,
                observed_in_request=request_usage, strongest_score=max((item.score for item in observations), default=0),
                next_action=next_action,
                coverage_limitation=(
                    "No matching field capture in the monitoring window." if not captured
                    else "Some observed interactions lack capture for this side." if captured < interactions
                    else "Counts describe sampled, allowlisted observations in the selected environment."
                ),
            )
        findings.append(ReportFinding(change=change, coverage=coverage, confidence=confidence, field_evidence=details))
        consumers[change.change_id] = rows
    return findings, consumers, total_known, observed_consumers, last_ingestion


def compare_reports(
    previous: HistoricalImpactReport, current: HistoricalImpactReport, store: EvidenceStore,
) -> ReportComparison:
    previous_changes = {finding.change.change_id: finding.change for finding in previous.findings}
    current_changes = {finding.change.change_id: finding.change for finding in current.findings}
    before = store.affected_consumers(previous.service_id, previous.report_id)
    after = store.affected_consumers(current.service_id, current.report_id)
    changed = []
    for change_id in sorted(previous_changes.keys() | current_changes.keys()):
        old_accounts, new_accounts = before.get(change_id, {}), after.get(change_id, {})
        consumers = [
            ConsumerImpactDelta(consumer_id=consumer, previous=old_accounts.get(consumer), current=new_accounts.get(consumer))
            for consumer in sorted(old_accounts.keys() | new_accounts.keys())
            if old_accounts.get(consumer) != new_accounts.get(consumer)
        ]
        contract_changed = (
            change_id in previous_changes and change_id in current_changes
            and previous_changes[change_id] != current_changes[change_id]
        )
        if consumers or contract_changed:
            changed.append(FindingDelta(change_id=change_id, contract_changed=contract_changed, consumers=consumers))
    return ReportComparison(
        previous_report_id=previous.report_id, current_report_id=current.report_id,
        introduced=sorted(current_changes.keys() - previous_changes.keys()),
        resolved=sorted(previous_changes.keys() - current_changes.keys()), changed=changed,
    )
