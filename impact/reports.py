from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .contract_diff import ContractDiff, FieldChange, ResponseKey
from .models import ConsumerImpact, Coverage, FieldImpact, ImpactReport, ReportRequest, utc_timestamp
from .store import EvidenceStore


@dataclass
class ConsumerEvidence:
    response_seen: bool = False
    fields_seen: dict[str, str] = field(default_factory=dict)
    confirmations: dict[str, dict[str, str]] = field(default_factory=dict)

    def add(self, event: dict, changed_fields: set[str]) -> None:
        timestamp = event["observed_at"]
        if event["kind"] == "response_seen":
            self.response_seen = True
            for pointer in changed_fields.intersection(event["fields"]):
                self.fields_seen[pointer] = max(timestamp, self.fields_seen.get(pointer, ""))
        elif event["field"] in changed_fields:
            sources = self.confirmations.setdefault(event["field"], {})
            source = event["source"]
            sources[source] = max(timestamp, sources.get(source, ""))


def _field_impact(
    response: ResponseKey, change: FieldChange, evidence: dict[str, ConsumerEvidence]
) -> FieldImpact:
    consumers = []
    for consumer_id, account in sorted(evidence.items()):
        confirmations = account.confirmations.get(change.field, {})
        last_observed = account.fields_seen.get(change.field)
        if confirmations:
            classification = "confirmed_dependency"
        elif last_observed:
            classification = "observed_in_response"
        elif account.response_seen:
            classification = "unknown"
        else:
            continue
        consumers.append(ConsumerImpact(
            consumer_id=consumer_id,
            classification=classification,
            last_response_with_field_at=last_observed,
            last_confirmed_at=max(confirmations.values(), default=None),
            confirmation_sources=sorted(confirmations),
        ))

    return FieldImpact(
        method=response.method,
        path_template=response.path_template,
        status_code=response.status_code,
        field=change.field,
        change=change.change,
        types_added=list(change.types_added),
        types_removed=list(change.types_removed),
        coverage=Coverage(
            response_consumers=sum(account.response_seen for account in evidence.values()),
            consumers_sent_field=sum(consumer.last_response_with_field_at is not None for consumer in consumers),
            confirmed_consumers=sum(consumer.classification == "confirmed_dependency" for consumer in consumers),
            unknown_consumers=sum(consumer.classification == "unknown" for consumer in consumers),
        ),
        consumers=consumers,
    )


def build_report(
    service_id: str, request: ReportRequest, store: EvidenceStore, contract_diff: ContractDiff
) -> ImpactReport:
    end = request.as_of or datetime.now(timezone.utc)
    window_end = utc_timestamp(end)
    window_start = utc_timestamp(end - timedelta(days=request.lookback_days))
    changes = contract_diff.compare(request.baseline, request.candidate)
    changed_fields = {response: {change.field for change in fields} for response, fields in changes.items()}
    accounts = defaultdict(dict)
    for response, event in store.read_window(service_id, sorted(changes), window_start, window_end):
        account = accounts[response].setdefault(event["consumer_id"], ConsumerEvidence())
        account.add(event, changed_fields[response])

    return ImpactReport(
        service_id=service_id,
        window_start=window_start,
        window_end=window_end,
        changes=[
            _field_impact(response, change, accounts[response])
            for response, fields in sorted(changes.items())
            for change in fields
        ],
    )
