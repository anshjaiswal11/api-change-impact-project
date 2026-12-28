from collections import Counter, defaultdict
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Iterable
from uuid import uuid4

from .business_models import (
    BusinessComparison, BusinessReport, BusinessReportHeader, CurrencyExposureDelta, CurrencySummary, CustomerAccount, CustomerExposureDelta,
    CustomerImpact, EvidenceReference, ExecutiveSummary,
    Exposure, ExposureAmounts, ConsumerMapping, ScenarioRequest, ScenarioResult, ScenarioStage,
)
from .models import ConsumerEvidenceSnapshot, HistoricalImpactReport, ReportFinding, ReportMetadata


EXPOSURES: tuple[Exposure, ...] = (
    "confirmed", "observed", "unknown", "no_recent_evidence", "no_breaking_changes", "protected_by_scenario",
)
AFFECTED = {"confirmed", "observed"}
ASSESSMENT = {"confirmed", "observed", "unknown", "no_recent_evidence"}
_PRIORITY_ORDER = ("critical", "high", "medium", "low", "insufficient_evidence")
_SEGMENT_ORDER = ("enterprise", "mid_market", "small_business", "individual", "other", "unknown")


def classify(
    finding: ReportFinding, observation: ConsumerEvidenceSnapshot, technical: HistoricalImpactReport,
) -> Exposure:
    fresh_from = max(technical.window_start, technical.window_end - timedelta(days=technical.freshness_days))
    if (observation.classification == "confirmed_dependency" and observation.active_confirmation_sources
            and observation.confirmation_freshness == "fresh" and observation.last_confirmation_at is not None
            and observation.last_confirmation_at >= fresh_from):
        return "confirmed"
    if (observation.classification in ("observed_in_response", "observed_in_request")
            and observation.field_observation_freshness == "fresh"):
        return "observed"
    latest = max(
        (time for time in (observation.last_observation_at, observation.last_confirmation_at) if time is not None),
        default=None,
    )
    if latest is None or latest < fresh_from:
        return "no_recent_evidence"
    return "observed" if finding.change.field_path is None and observation.last_observation_at and (
        observation.last_observation_at >= fresh_from
    ) else "unknown"


def _billing(account: CustomerAccount, now: datetime, max_age: int):
    if account.account_status != "active":
        return "inactive", "inactive", None, None, "unavailable"
    if account.billing_as_of is None or (account.mrr is None and account.arr is None):
        return "missing", "unknown", None, None, "unavailable"
    age = (now.date() - account.billing_as_of).days
    if not 0 <= age <= max_age:
        return "stale", "unknown", None, None, "unavailable"
    mrr, arr = account.mrr, account.arr
    basis = "reported" if arr is not None else "unavailable"
    if arr is None and mrr is not None:
        arr, basis = mrr * 12, "annualized_mrr"
    paying = "known_paying" if (mrr or 0) > 0 or (arr or 0) > 0 else (
        "known_zero" if mrr is not None and arr is not None else "unknown"
    )
    return "fresh", paying, mrr, arr, basis


def _priority(exposure: Exposure, evidence: list[EvidenceReference], findings: dict[str, ReportFinding]):
    strongest = [item for item in evidence if item.exposure == exposure]
    exact = {
        (change.method, change.path_template, change.field_path, change.schema_location)
        for item in strongest if (change := findings[item.change_id].change).field_path is not None
    }
    if exposure == "confirmed":
        direct = any(findings[item.change_id].change.severity == "breaking" for item in strongest)
        priority = "critical" if direct or len(exact) >= 2 else "high"
        if direct:
            reason = "Fresh explicit dependency evidence matches a breaking finding."
        elif len(exact) >= 2:
            reason = "Fresh explicit confirmations cover multiple potentially breaking field changes."
        else:
            reason = "Fresh explicit dependency evidence matches a potentially breaking finding."
        recommendation = "Contact confirmed consumers and validate a compatible release or migration."
    elif exposure == "observed":
        high = len(exact) >= 2 and len({item.consumer.consumer_id for item in strongest}) >= 2
        priority = "high" if high else "medium"
        reason = "Observed field or endpoint activity intersects a breaking or potentially breaking finding."
        recommendation = "Verify consumer behavior with integration tests and prepare migration guidance."
    elif exposure == "unknown":
        priority, reason = "insufficient_evidence", "Recent activity leaves the changed dependency unknown."
        recommendation = "Request dependency confirmation and review field capture coverage."
    elif exposure == "no_recent_evidence":
        priority, reason = "insufficient_evidence", "The saved monitoring window lacks qualifying recent evidence."
        recommendation = "Check instrumented coverage and contact the account to verify current usage."
    else:
        priority, reason = "low", "The source report contains no breaking or potentially breaking findings."
        recommendation = "Review the technical report before scheduling routine release communication."
    technical_reasons = [reason]
    if strongest:
        changes = len({item.change_id for item in strongest})
        consumers = len({item.consumer.consumer_id for item in strongest})
        technical_reasons.append(f"{changes} findings and {consumers} mapped consumers support this classification.")
    return priority, technical_reasons, recommendation


def _percent(numerator: Decimal | int, denominator: Decimal | int) -> Decimal | None:
    if not denominator:
        return None
    return (Decimal(numerator) * 100 / Decimal(denominator)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _evidence_time(item: EvidenceReference) -> datetime | None:
    consumer = item.consumer
    if item.exposure == "confirmed":
        return consumer.last_confirmation_at
    field_time = consumer.field_evidence.last_field_observation_at if consumer.field_evidence else consumer.last_response_with_field_at
    return field_time or consumer.last_observation_at


def summarize(customers: Iterable[CustomerImpact], protected: set[str] | None = None) -> ExecutiveSummary:
    counts: Counter[Exposure] = Counter()
    groups: dict[str, dict[Exposure, ExposureAmounts]] = defaultdict(lambda: defaultdict(ExposureAmounts))
    missing: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    known_paying = affected_paying = stale_billing = missing_mrr = missing_arr = 0
    for customer in customers:
        account = customer.account
        exposure = "protected_by_scenario" if protected and account.customer_id in protected else customer.exposure
        counts[exposure] += 1
        if customer.paying_status == "known_paying":
            known_paying += 1
            affected_paying += exposure in AFFECTED
        if account.account_status != "active":
            continue
        stale_billing += customer.billing_freshness == "stale"
        missing_mrr += customer.counted_mrr is None
        missing_arr += customer.counted_arr is None
        if account.billing_currency:
            amounts = groups[account.billing_currency][exposure]
            amounts.mrr += customer.counted_mrr or Decimal(0)
            amounts.arr += customer.counted_arr or Decimal(0)
            missing[account.billing_currency][0] += customer.counted_mrr is None
            missing[account.billing_currency][1] += customer.counted_arr is None

    def amounts(buckets, classifications):
        return ExposureAmounts(
            mrr=sum((buckets[item].mrr for item in classifications), Decimal(0)),
            arr=sum((buckets[item].arr for item in classifications), Decimal(0)),
        )

    currencies = []
    for currency, buckets in sorted(groups.items()):
        total = amounts(buckets, EXPOSURES)
        exposed = amounts(buckets, AFFECTED)
        currencies.append(CurrencySummary(
            currency=currency, total_customer_revenue=total,
            confirmed=buckets["confirmed"], potential=buckets["observed"], unknown=buckets["unknown"],
            no_recent_evidence=buckets["no_recent_evidence"], estimated_exposure=exposed,
            requiring_assessment=amounts(buckets, ASSESSMENT),
            percent_known_mrr_exposed=_percent(exposed.mrr, total.mrr),
            percent_known_arr_exposed=_percent(exposed.arr, total.arr),
            accounts_missing_counted_mrr=missing[currency][0], accounts_missing_counted_arr=missing[currency][1],
        ))
    return ExecutiveSummary(
        total_accounts=sum(counts.values()), accounts_by_exposure={name: counts[name] for name in EXPOSURES},
        percent_accounts_affected=_percent(sum(counts[name] for name in AFFECTED), sum(counts.values())),
        known_paying_accounts=known_paying, affected_known_paying_accounts=affected_paying,
        stale_billing_accounts=stale_billing, accounts_missing_counted_mrr=missing_mrr,
        accounts_missing_counted_arr=missing_arr, currencies=currencies,
    )


def calculate_report(
    tenant: str, technical: HistoricalImpactReport, accounts: dict[str, tuple[CustomerAccount, list[ConsumerMapping]]],
    inputs: Iterable[tuple[str, ConsumerEvidenceSnapshot]], now: datetime, max_age: int,
) -> BusinessReport:
    findings = {finding.change.change_id: finding for finding in technical.findings if finding.change.breaking}
    owners = {mapping.consumer_id: customer for customer, (_, mappings) in accounts.items() for mapping in mappings}
    grouped: dict[str, list[EvidenceReference]] = defaultdict(list)
    unlinked: set[str] = set()
    for change_id, observation in inputs:
        finding = findings.get(change_id)
        if not finding:
            continue
        customer = owners.get(observation.consumer_id)
        if customer is None:
            unlinked.add(observation.consumer_id)
            continue
        grouped[customer].append(EvidenceReference(
            change_id=change_id, consumer=observation, exposure=classify(finding, observation, technical),
        ))

    ranked = []
    for customer, (account, mappings) in accounts.items():
        evidence = sorted(grouped[customer], key=lambda item: (item.change_id, item.consumer.consumer_id))
        exposure = min((item.exposure for item in evidence), key=EXPOSURES.index,
                       default="no_recent_evidence" if findings else "no_breaking_changes")
        priority, reasons, recommendation = _priority(exposure, evidence, findings)
        freshness, paying, mrr, arr, basis = _billing(account, now, max_age)
        renews_soon = account.contract_renewal is not None and 0 <= (account.contract_renewal - now.date()).days <= 30
        if renews_soon:
            reasons.append("The recorded contract renewal is within 30 days.")
        if account.segment != "unknown":
            reasons.append(f"Recorded segment is {account.segment.replace('_', ' ')}.")
        if mrr is not None or arr is not None:
            reasons.append("Current revenue informs ordering within the same currency and technical priority.")
        relevant = [item for item in evidence if item.exposure in AFFECTED]
        latest = max((time for item in relevant if (time := _evidence_time(item)) is not None), default=None)
        impacted = CustomerImpact(
            account=account, mappings=mappings, evidence=evidence, exposure=exposure, priority=priority,
            priority_reasons=reasons, recommendation=recommendation, billing_freshness=freshness,
            paying_status=paying, counted_mrr=mrr, counted_arr=arr, arr_basis=basis,
        )
        key = (_PRIORITY_ORDER.index(priority), EXPOSURES.index(exposure),
               -len({item.change_id for item in relevant}), -len({item.consumer.consumer_id for item in relevant}),
               (technical.window_end - latest).total_seconds() if latest else float("inf"),
               not renews_soon, _SEGMENT_ORDER.index(account.segment), account.billing_currency or "~",
               mrr is None, -(mrr or 0), arr is None, -(arr or 0), customer)
        ranked.append((key, impacted))
    customers = [item for _, item in sorted(ranked, key=lambda pair: pair[0])]
    return BusinessReport(
        report_id=uuid4(), tenant_id=tenant, service_id=technical.service_id,
        environment=technical.environment or "legacy", calculated_at=now,
        technical_report=ReportMetadata.model_validate(technical.model_dump(include=set(ReportMetadata.model_fields))),
        max_billing_age_days=max_age, customers=customers, summary=summarize(customers),
        breaking_findings=list(findings.values()), unlinked_evidence_consumers=len(unlinked),
    )


def calculate_scenario(report: BusinessReport, request: ScenarioRequest) -> ScenarioResult:
    all_accounts = {item.account.customer_id for item in report.customers}
    migrated = set(request.migrated_customer_ids)
    if migrated - all_accounts:
        raise ValueError("Every migrated account must belong to the saved service and environment cohort.")
    if request.planned_date and request.planned_date < report.calculated_at.date():
        raise ValueError("The scenario date cannot precede the business assessment.")

    def stage(protected: set[str]) -> ScenarioStage:
        return ScenarioStage(
            summary=summarize(report.customers, protected),
            accounts_requiring_assessment=[
                item.account.customer_id for item in report.customers
                if item.exposure in ASSESSMENT and item.account.customer_id not in protected
            ],
        )

    immediate, later = stage(set()), None
    actions = ["Review confirmed dependencies and validate compatibility before shipping the change."]
    if request.scenario != "deploy_now":
        immediate = stage(all_accounts)
        if request.scenario == "backward_compatible":
            actions = ["Keep the existing contract available and test its behavior alongside the new version."]
        elif request.scenario in ("delay", "migration_period"):
            later = stage(set())
            actions = ["Keep the existing contract through the planned date and reassess exposure before cutting over."]
        else:
            later = stage(migrated)
            actions = ["Verify the listed migrations with contract tests and review the remaining account exposure."]
    return ScenarioResult(
        assumptions=request, immediate=immediate, at_deprecation=later,
        breaking_findings=report.breaking_findings, engineering_actions=actions,
    )


def compare_business_reports(previous: BusinessReport, current: BusinessReport, after: str | None, limit: int) -> BusinessComparison:
    if (previous.tenant_id, previous.service_id, previous.environment) != (
        current.tenant_id, current.service_id, current.environment,
    ):
        raise ValueError("Compare reports for the same service and environment.")
    older = {item.account.customer_id: item for item in previous.customers}
    newer = {item.account.customer_id: item for item in current.customers}
    no_longer_confirmed: dict[str, ExposureAmounts] = defaultdict(ExposureAmounts)
    for customer, item in older.items():
        currency = item.account.billing_currency
        latest = newer.get(customer)
        if currency and item.exposure == "confirmed" and (latest is None or latest.exposure != "confirmed"):
            no_longer_confirmed[currency].mrr += item.counted_mrr or Decimal(0)
            no_longer_confirmed[currency].arr += item.counted_arr or Decimal(0)
    before_currency = {item.currency: item for item in previous.summary.currencies}
    after_currency = {item.currency: item for item in current.summary.currencies}

    def difference(code: str, bucket: str) -> ExposureAmounts:
        before = getattr(before_currency.get(code), bucket, ExposureAmounts())
        after = getattr(after_currency.get(code), bucket, ExposureAmounts())
        return ExposureAmounts(mrr=after.mrr - before.mrr, arr=after.arr - before.arr)

    currencies = [CurrencyExposureDelta(
        currency=code, confirmed_change=difference(code, "confirmed"), potential_change=difference(code, "potential"),
        prior_revenue_no_longer_confirmed=no_longer_confirmed[code],
    ) for code in sorted(before_currency.keys() | after_currency.keys() | no_longer_confirmed.keys())]

    def revenue(item):
        if item is None:
            return None
        return (item.account.billing_currency, item.account.mrr, item.account.arr, item.account.billing_as_of,
                item.billing_freshness, item.counted_mrr, item.counted_arr, item.arr_basis)

    changes = []
    for customer in sorted(older.keys() | newer.keys()):
        if after and customer <= after:
            continue
        before, now = older.get(customer), newer.get(customer)
        previous_exposure, current_exposure = before.exposure if before else None, now.exposure if now else None
        previous_versions = sorted({link.api_version for link in before.mappings if link.api_version}) if before else []
        current_versions = sorted({link.api_version for link in now.mappings if link.api_version}) if now else []
        revenue_changed = revenue(before) != revenue(now)
        if previous_exposure != current_exposure or previous_versions != current_versions or revenue_changed:
            changes.append(CustomerExposureDelta(
                customer_id=customer, previous=previous_exposure, current=current_exposure,
                revenue_inputs_changed=revenue_changed, previous_api_versions=previous_versions,
                current_api_versions=current_versions,
            ))
            if len(changes) > limit:
                break
    excluded = {"customers", "breaking_findings", "unlinked_evidence_consumers"}
    return BusinessComparison(
        previous=BusinessReportHeader.model_validate(previous.model_dump(exclude=excluded)),
        current=BusinessReportHeader.model_validate(current.model_dump(exclude=excluded)),
        currencies=currencies, changes=changes[:limit], next_after=changes[limit - 1].customer_id if len(changes) > limit else None,
    )
