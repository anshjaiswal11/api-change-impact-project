from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from time import monotonic
from uuid import uuid4

from .confidence import ConsumerEvidence, EvidenceWindow, TelemetryScope, assess
from .contract_diff import ContractDiff
from .models import (
    ConsumerEvidenceSnapshot, ConsumerImpactDelta, FindingDelta, HistoricalImpactReport,
    NormalizedChange, ReportAnalysisRequest, ReportComparison, ReportFinding,
)
from .normalization import normalize
from .store import EvidenceStore


MAX_EVENTS = 250_000
MAX_CONSUMER_ROWS = 25_000
MIN_TIMESTAMP = datetime(1970, 1, 1, tzinfo=timezone.utc)


class AnalysisLimit(ValueError):
    pass


@dataclass(frozen=True)
class EvidenceScope:
    status: int | None
    field: str | None
    telemetry: TelemetryScope

    @classmethod
    def for_change(cls, change: NormalizedChange) -> "EvidenceScope":
        status = change.status_code or ""
        if not (status.isdecimal() and 200 <= int(status) <= 299
                and change.media_type in (None, "application/json")):
            return cls(None, None, "endpoint_only")
        if change.field_path is None or change.metadata.get("array_item_depth"):
            return cls(int(status), None, "response")
        return cls(int(status), change.field_path, "response_field")


def create_report(
    service_id: str, request: ReportAnalysisRequest, store: EvidenceStore, diff: ContractDiff,
) -> HistoricalImpactReport:
    analyzed_at = datetime.now(timezone.utc)
    end = request.as_of or analyzed_at
    window = EvidenceWindow(max(MIN_TIMESTAMP, end - timedelta(days=request.lookback_days)), end, request.freshness_days)
    raw, baseline_digest, candidate_digest = diff.structured_diff(request.baseline, request.candidate, validate=True)
    changes = normalize(raw, request.baseline, request.candidate)
    findings, consumers, total_known, observed_consumers, last_ingestion = _join_evidence(
        store, service_id, changes, window,
    )
    report = HistoricalImpactReport(
        report_id=uuid4(), service_id=service_id, analyzed_at=analyzed_at,
        window_start=window.start, window_end=window.end, freshness_days=window.freshness_days,
        baseline_digest=baseline_digest, candidate_digest=candidate_digest,
        baseline_version=request.baseline_version or request.baseline["info"]["version"],
        candidate_version=request.candidate_version or request.candidate["info"]["version"],
        baseline_git_sha=request.baseline_git_sha, candidate_git_sha=request.candidate_git_sha,
        total_known_consumers=total_known, observed_consumers_in_window=observed_consumers,
        last_successful_ingestion_at=last_ingestion,
        finding_count=len(findings), findings=findings,
    )
    store.save_report(report, consumers)
    return report


def _join_evidence(
    store: EvidenceStore, service_id: str, changes: list[NormalizedChange], window: EvidenceWindow,
) -> tuple[list[ReportFinding], dict[str, list[ConsumerEvidenceSnapshot]], int, int, datetime | None]:
    scopes = defaultdict(set)
    for change in changes:
        scopes[(change.method, change.path_template)].add(EvidenceScope.for_change(change))

    accounts: dict[tuple[str, str, EvidenceScope], dict[str, ConsumerEvidence]] = defaultdict(dict)
    deadline = monotonic() + 10
    state_count = 0
    with store.analysis_evidence(service_id, sorted(scopes), window.start, window.end) as evidence:
        total_known, observed_consumers, last_ingestion, rows = evidence
        for scanned, (method, path, status, event) in enumerate(rows, 1):
            if scanned > MAX_EVENTS:
                raise AnalysisLimit("Too much retained evidence for a synchronous report. Split the contract by operation.")
            if scanned % 256 == 0 and monotonic() > deadline:
                raise AnalysisLimit("The evidence analysis exceeded its processing budget.")
            timestamp = datetime.fromisoformat(event["observed_at"])
            consumer_id = event["consumer_id"]
            observation = event["kind"] == "response_seen"
            fields = set(event["fields"]) if observation else {event["field"]}
            for scope in scopes[(method, path)]:
                if scope.status not in (None, status) or (not observation and scope.field not in fields):
                    continue
                by_consumer = accounts[(method, path, scope)]
                if consumer_id not in by_consumer:
                    state_count += 1
                    if state_count > MAX_CONSUMER_ROWS:
                        raise AnalysisLimit("Too many consumer evidence rows for a synchronous report.")
                    by_consumer[consumer_id] = ConsumerEvidence()
                account = by_consumer[consumer_id]
                if observation:
                    account.observe(timestamp, timestamp >= window.start, scope.field in fields)
                else:
                    account.confirm(event["source"], timestamp)

    findings = []
    consumers = {}
    snapshots = {}
    snapshot_rows = 0
    for change in changes:
        scope = EvidenceScope.for_change(change)
        key = (change.method, change.path_template, scope)
        if key not in snapshots:
            snapshots[key] = [
                account.snapshot(consumer, window) for consumer, account in accounts[key].items()
            ]
        rows = snapshots[key]
        snapshot_rows += len(rows)
        if snapshot_rows > MAX_CONSUMER_ROWS or monotonic() > deadline:
            raise AnalysisLimit("The evidence snapshot exceeds the synchronous reporting budget.")
        coverage, confidence = assess(rows, window, scope.telemetry, total_known, last_ingestion)
        findings.append(ReportFinding(change=change, coverage=coverage, confidence=confidence))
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
