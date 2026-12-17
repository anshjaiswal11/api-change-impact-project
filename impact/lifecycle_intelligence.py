from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from uuid import uuid4

from .business import EXPOSURES, summarize
from .business_models import BusinessReport, ExecutiveSummary, Exposure
from .confidence import ConsumerEvidence, EvidenceWindow
from .intelligence import AnalysisLimit, MAX_RELATIONSHIPS, Signal, evidence_window, scoped_signals
from .lifecycle_models import (
    Component, ConsumerExposure, LifecycleRecord, MigrationRecord, MigrationStatus, ReadinessReport,
    ReadinessStatus, ReportRequest, RevenueBasis, VerificationResult,
)
from .store import EvidenceStore


MIGRATION_STATES: tuple[MigrationStatus, ...] = (
    "migration_not_started", "migration_in_progress", "migration_reported_complete", "migration_verified",
    "migration_blocked", "migration_unknown",
)
READINESS_STATES: tuple[ReadinessStatus, ...] = (
    "ready", "ready_with_warnings", "at_risk", "blocked", "insufficient_evidence",
)
_EXPOSURE_RANK = {value: index for index, value in enumerate((
    "confirmed", "observed", "unknown", "no_recent_evidence", "no_breaking_changes",
))}


def scope_for(component: Component):
    if component.kind == "endpoint":
        return "endpoint"
    if (component.kind == "response_field" and component.media_type in (None, "application/json")
            and (component.response_status is None or (component.response_status.isdecimal()
                 and 200 <= int(component.response_status) <= 299))):
        return "field"
    return "endpoint_activity_only" if component.method else "unsupported"


@dataclass
class Activity:
    evidence: ConsumerEvidence = field(default_factory=ConsumerEvidence)
    last_use: datetime | None = None
    observed_since: int = 0
    after_deprecation: int = 0
    after_sunset: int = 0


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time.min, timezone.utc)


def observe_component(
    store: EvidenceStore, service: str, environment: str, component: Component, window: EvidenceWindow, *,
    consumer: str | None = None, since: datetime | None = None, announced: date | None = None,
    sunset: date | None = None,
) -> dict[str, Activity]:
    scope = scope_for(component)
    if scope == "unsupported":
        return {}
    announced_at = _midnight(announced) if announced else None
    sunset_at = _midnight(sunset) if sunset else None
    result: dict[str, Activity] = {}
    for _, _, _, status, signal in scoped_signals(
        store, service, window, environment=environment, consumer=consumer,
        method=component.method, path=component.path_template,
    ):
        if scope == "field" and component.response_status and str(status) != component.response_status:
            continue
        if signal.confirmation:
            if scope == "endpoint":
                matches = True
            elif scope == "field":
                matches = signal.confirms("response", component.pointer, schema_match=True)
            else:
                matches = False
            if not matches:
                continue
        activity = result.setdefault(signal.consumer, Activity())
        if len(result) > MAX_RELATIONSHIPS:
            raise AnalysisLimit("Narrow the lifecycle evidence scope.")
        if signal.confirmation:
            activity.evidence.confirm(signal.source, signal.time, signal.identity)
            continue
        seen = scope == "endpoint" or (scope == "field" and component.pointer in (signal.response_schema or ()))
        activity.evidence.observe(
            signal.time, signal.time >= window.start, seen,
            captured=scope == "endpoint" or (scope == "field" and signal.response is not None),
            source=signal.source, identity=signal.identity,
        )
        if seen:
            activity.last_use = max(activity.last_use or signal.time, signal.time)
            activity.observed_since += since is not None and signal.time >= since
            activity.after_deprecation += announced_at is not None and signal.time >= announced_at
            activity.after_sunset += sunset_at is not None and signal.time >= sunset_at
    return result


def verify_replacement(
    store: EvidenceStore, deprecation: LifecycleRecord, migration: MigrationRecord, now: datetime,
) -> VerificationResult:
    plan = deprecation.plan
    if plan is None or plan.source != "manual" or migration.reported_at is None:
        raise ValueError("Verification requires a manual plan and a recorded completion report.")
    if scope_for(deprecation.component) not in ("endpoint", "field") or scope_for(plan.replacement) not in ("endpoint", "field"):
        raise ValueError("Verification requires observable old and replacement endpoints or JSON response fields.")
    old_scope = deprecation.component
    replacement = plan.replacement
    old_key = (old_scope.method, old_scope.path_template, old_scope.kind, old_scope.pointer)
    new_key = (replacement.method, replacement.path_template, replacement.kind, replacement.pointer)
    if old_key == new_key:
        raise ValueError("The replacement must have a distinguishable operation or response field.")
    if old_key[:2] == new_key[:2] and (old_scope.kind == "endpoint" or replacement.kind == "endpoint"):
        raise ValueError("Replacement traffic on the same operation must identify a distinct replacement field.")
    if old_key[:2] == new_key[:2] and old_scope.pointer and replacement.pointer and (
        old_scope.pointer.startswith(replacement.pointer + "/") or replacement.pointer.startswith(old_scope.pointer + "/")
    ):
        raise ValueError("Overlapping parent and child response fields cannot independently verify replacement.")
    window = EvidenceWindow(migration.reported_at, now, 7)
    scope = {"consumer": migration.consumer_id, "since": migration.reported_at}
    new = observe_component(store, deprecation.service_id, deprecation.environment, replacement, window, **scope).get(migration.consumer_id, Activity())
    old = observe_component(store, deprecation.service_id, deprecation.environment, old_scope, window, **scope).get(migration.consumer_id, Activity())
    limits = plan.verification
    reasons = []
    if now - migration.reported_at < timedelta(days=limits.min_days_after_report):
        reasons.append("The minimum observation period after reported completion has not elapsed.")
    if new.observed_since < limits.min_replacement_observations:
        reasons.append("There are too few observed interactions with the replacement after reported completion.")
    if window.freshness(new.last_use) != "fresh":
        reasons.append("Replacement evidence is missing or older than seven days.")
    incomplete = old.evidence.observations_in_window - old.evidence.captures_in_window
    if incomplete:
        reasons.append("Old response field capture is incomplete after reported completion.")
    if old.observed_since or any(when >= migration.reported_at for when in old.evidence.confirmations.values()):
        reasons.append("The old component has observations or new explicit dependency evidence after reported completion.")
    return VerificationResult(
        migration=migration, verified=not reasons, replacement_observations=new.observed_since,
        old_observations=old.observed_since, incomplete_old_captures=incomplete,
        checked_at=now, replacement=replacement,
        last_replacement_observed_at=new.last_use, last_old_observed_at=old.last_use,
        minimum_replacement_observations=limits.min_replacement_observations,
        minimum_days_after_report=limits.min_days_after_report, deprecation_revision=deprecation.revision,
        reasons=reasons or ["Admin attestation and positive replacement traffic satisfy the configured verification criteria."],
    )


def _customer_exposure(consumer: ConsumerExposure) -> Exposure:
    latest = consumer.evidence
    if consumer.migration_status == "migration_verified" and not consumer.resumed_after_verification:
        return "no_breaking_changes"
    if latest is None or latest.classification == "not_observed":
        return "no_recent_evidence"
    if latest.classification == "confirmed_dependency":
        return "confirmed"
    if latest.classification in ("observed_in_response", "observed_in_request") and latest.field_observation_freshness == "fresh":
        return "observed"
    return "unknown"


def _revenue(billing: BusinessReport, exposures: list[ConsumerExposure]) -> tuple[ExecutiveSummary, list[RevenueBasis]]:
    clients: dict[str, dict[str, Exposure]] = defaultdict(dict)
    for consumer in exposures:
        if consumer.customer_id:
            clients[consumer.customer_id][consumer.consumer_id] = _customer_exposure(consumer)
    ranked: tuple[Exposure, ...] = ("confirmed", "observed", "unknown", "no_recent_evidence", "no_breaking_changes")
    accounts = []
    for row in billing.customers:
        matches = clients.get(row.account.customer_id, {})
        exposure = min((matches[link.consumer_id] for link in row.mappings if link.consumer_id in matches),
                       key=ranked.index, default="no_recent_evidence")
        accounts.append(row.model_copy(update={"exposure": exposure}))
    basis = [RevenueBasis(
        customer_id=row.account.customer_id, exposure=row.exposure, account_status=row.account.account_status,
        billing_currency=row.account.billing_currency, billing_freshness=row.billing_freshness,
        paying_status=row.paying_status, counted_mrr=row.counted_mrr, counted_arr=row.counted_arr,
    ) for row in accounts]
    return summarize(accounts), basis


def readiness(
    store: EvidenceStore, record: LifecycleRecord, migrations: list[MigrationRecord],
    mappings: dict[str, str], request: ReportRequest, now: datetime, billing: BusinessReport | None = None,
) -> ReadinessReport:
    window = evidence_window(now, request.lookback_days, request.freshness_days)
    scope = scope_for(record.component)
    observations = observe_component(
        store, record.service_id, record.environment, record.component, window,
        announced=record.announced_on, sunset=record.sunset_on,
    )
    tracked = {migration.consumer_id: migration for migration in migrations}
    consumers = []
    durations = []
    today = now.date()
    if len(observations.keys() | tracked.keys() | mappings.keys()) > MAX_RELATIONSHIPS:
        raise AnalysisLimit("The lifecycle cohort exceeds the synchronous report limit.")
    for consumer in sorted(observations.keys() | tracked.keys() | mappings.keys()):
        migration = tracked.get(consumer)
        seen = observations.get(consumer)
        status = migration.status if migration else (
            "migration_not_started" if seen and scope in ("endpoint", "field") else "migration_unknown"
        )
        snapshot = seen.evidence.snapshot(
            consumer, window, direction="response" if scope == "field" else None, environment=record.environment,
        ) if seen else None
        previous_verification = migration.verified_at if migration else None
        latest_use = max((when for when in [seen.last_use, *seen.evidence.confirmations.values()] if when is not None),
                         default=None) if seen else None
        resumed = bool(previous_verification and latest_use and latest_use > previous_verification)
        if migration and previous_verification and migration.started_at:
            durations.append((previous_verification - migration.started_at).total_seconds() / 86400)
        deadline = (migration.target_on if migration else None) or (record.plan.deadline if record.plan else None) or record.sunset_on
        consumers.append(ConsumerExposure(
            component=record.component, consumer_id=consumer, customer_id=mappings.get(consumer, migration.customer_id if migration else None),
            evidence=snapshot, migration_status=status,
            deadline=deadline, overdue=bool(deadline and deadline < today and (status != "migration_verified" or resumed)),
            resumed_after_verification=resumed,
            observations_after_deprecation=seen.after_deprecation if seen else 0,
            observations_after_sunset=seen.after_sunset if seen else 0,
        ))

    not_verified = [row for row in consumers if row.migration_status != "migration_verified" or row.resumed_after_verification]
    confirmed = sum(_customer_exposure(row) == "confirmed" for row in not_verified)
    fresh_observed = sum(_customer_exposure(row) == "observed" for row in not_verified)
    blocked = sum(row.migration_status == "migration_blocked" for row in not_verified)
    resumed = sum(row.resumed_after_verification for row in consumers)
    overdue = sum(row.overdue for row in consumers)
    overdue_usage = sum(row.observations_after_sunset for row in not_verified)
    days_to_sunset = (record.sunset_on - today).days if record.sunset_on else None
    effective_status = record.effective_status(today)
    deadline_near = days_to_sunset is not None and days_to_sunset <= 14
    evidence_quality = scope in ("endpoint", "field")
    revenue, basis = _revenue(billing, consumers) if billing else (None, [])
    priced_scope = {row.customer_id for row in basis if row.counted_mrr is not None or row.counted_arr is not None}
    financial_gap = billing is None or billing.calculated_at < window.fresh_cutoff or any(
        row.customer_id not in priced_scope for row in consumers
    )
    reasons = []
    actions = []
    if blocked or resumed or (confirmed and days_to_sunset is not None and days_to_sunset <= 0):
        status = "blocked"
        reasons.append("An open blocker, resumed usage, or a confirmed dependency at sunset needs review.")
        actions.append("Resolve blockers and reverify affected migrations before removal.")
    elif confirmed or overdue or (fresh_observed and deadline_near) or overdue_usage:
        status = "at_risk"
        reasons.append("Confirmed dependencies, overdue migrations, or recent usage close to or after sunset remain.")
        actions.append("Contact affected consumers and review the migration deadline.")
    elif effective_status == "active" or not evidence_quality or not consumers or not_verified:
        status = "insufficient_evidence"
        reasons.append("An active component, empty cohort, limited telemetry, or incomplete verification prevents a readiness judgment.")
        actions.append("Review instrumentation and obtain positive replacement evidence.")
    elif financial_gap or days_to_sunset is None:
        status = "ready_with_warnings"
        if days_to_sunset is None:
            reasons.append("Tracked migrations are verified. A sunset date has yet to be scheduled.")
        if financial_gap:
            reasons.append("Scoped revenue coverage is missing, stale, or incomplete.")
        actions.append("Review commercial exposure and authorize removal through the normal review process.")
    else:
        status = "ready"
        reasons.append("Tracked consumers have verified migrations and a scoped billing snapshot is available.")
        actions.append("Review the snapshot, then obtain normal approval for any production removal.")
    counts = Counter(row.migration_status for row in consumers)
    verified = len(consumers) - len(not_verified)
    customer_rank = {row.account.customer_id: index for index, row in enumerate(billing.customers)} if billing else {}
    consumers.sort(key=lambda row: (
        _EXPOSURE_RANK[_customer_exposure(row)], customer_rank.get(row.customer_id, len(customer_rank)), row.consumer_id,
    ))
    return ReadinessReport(
        report_id=uuid4(), tenant_id=record.tenant_id, deprecation=record, lifecycle_status=effective_status,
        created_at=now, window_start=window.start, freshness_cutoff=window.fresh_cutoff, status=status,
        reasons=reasons, actions=actions, consumers=consumers, migrations=migrations,
        migration_counts={name: counts[name] for name in MIGRATION_STATES},
        affected_customers=len({row.customer_id for row in consumers if row.customer_id}),
        customers_outstanding=len({row.customer_id for row in not_verified if row.customer_id}),
        verified_percentage=round(100 * verified / len(consumers), 2) if consumers else None,
        overdue_migrations=overdue, average_migration_days=round(sum(durations) / len(durations), 2) if durations else None,
        days_to_sunset=days_to_sunset, evidence_scope=scope,
        observations_after_deprecation=sum(row.observations_after_deprecation for row in consumers),
        observations_after_sunset=sum(row.observations_after_sunset for row in consumers),
        revenue_inputs_report=billing.report_id if billing else None,
        revenue_inputs_calculated_at=billing.calculated_at if billing else None,
        revenue=revenue, revenue_basis=basis,
    )
