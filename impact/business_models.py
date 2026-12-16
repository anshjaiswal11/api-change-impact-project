import re
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BeforeValidator, Field, StringConstraints, model_validator

from .models import (
    ConsumerEvidenceSnapshot, ContentDigest, Environment, OpaqueId, ReportFinding, ReportMetadata, StrictModel,
    Timestamp, TokenDigest,
)


Role = Literal["admin", "reader"]
Segment = Literal["enterprise", "mid_market", "small_business", "individual", "other", "unknown"]
AccountStatus = Literal["active", "trial", "paused", "churned", "unknown"]
Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120,
                                         pattern=r"^[^\x00-\x1F\x7F]+$")]
Exposure = Literal["confirmed", "observed", "unknown", "no_recent_evidence", "no_breaking_changes", "protected_by_scenario"]
Priority = Literal["critical", "high", "medium", "low", "insufficient_evidence"]
Scenario = Literal["deploy_now", "delay", "backward_compatible", "migration_period", "migrate_before_deprecation"]


def _money(value: object) -> Decimal:
    if isinstance(value, Decimal):
        value = str(value)
    if isinstance(value, str) and re.fullmatch(r"(?:0|[1-9][0-9]{0,13})(?:\.[0-9]{1,4})?", value):
        return Decimal(value).quantize(Decimal("0.0001"))
    raise ValueError("Supply a non-negative decimal string with up to four fractional digits.")


Money = Annotated[Decimal, BeforeValidator(_money, json_schema_input_type=str)]


class TenantCredentials(StrictModel):
    admin_sha256: TokenDigest
    reader_sha256: TokenDigest


class CustomerInput(StrictModel):
    customer_id: OpaqueId
    organization_name: Label
    external_crm_id: Label | None = None
    segment: Segment = "unknown"
    subscription_plan: Label | None = None
    account_status: AccountStatus = "unknown"
    billing_currency: Currency | None = None
    mrr: Money | None = None
    arr: Money | None = None
    billing_as_of: date | None = None
    contract_start: date | None = None
    contract_renewal: date | None = None

    @model_validator(mode="after")
    def validate_dates(self):
        if (self.mrr is not None or self.arr is not None) and (self.billing_currency is None or self.billing_as_of is None):
            raise ValueError("Amounts require a billing currency and billing_as_of date.")
        if self.contract_start and self.contract_renewal and self.contract_start > self.contract_renewal:
            raise ValueError("The renewal date cannot precede the contract start.")
        return self


class CustomerUpdate(StrictModel):
    organization_name: Label | None = None
    external_crm_id: Label | None = None
    segment: Segment | None = None
    subscription_plan: Label | None = None
    account_status: AccountStatus | None = None
    billing_currency: Currency | None = None
    mrr: Money | None = None
    arr: Money | None = None
    billing_as_of: date | None = None
    contract_start: date | None = None
    contract_renewal: date | None = None


class CustomerAccount(CustomerInput):
    created_at: Timestamp
    updated_at: Timestamp


class ConsumerMapping(StrictModel):
    service_id: OpaqueId
    consumer_id: OpaqueId
    environment: Environment = "legacy"
    source: Literal["manual", "customer_provided", "configured_pseudonym", "internal_import"] = "manual"
    api_version: Label | None = None


class AccountMappings(StrictModel):
    mappings: list[ConsumerMapping]
    next_after: str | None


class CustomerPage(StrictModel):
    customers: list[CustomerAccount]
    next_after: OpaqueId | None


class ImportResult(StrictModel):
    inserted: int
    unchanged: int


class BusinessRequest(StrictModel):
    service_id: OpaqueId
    technical_report_id: UUID
    max_billing_age_days: int = Field(default=45, strict=True, ge=1, le=365)


class EvidenceReference(StrictModel):
    change_id: ContentDigest
    consumer: ConsumerEvidenceSnapshot
    exposure: Exposure


class CustomerImpact(StrictModel):
    account: CustomerAccount
    mappings: list[ConsumerMapping]
    evidence: list[EvidenceReference]
    exposure: Exposure
    priority: Priority
    priority_reasons: list[str]
    recommendation: str
    billing_freshness: Literal["fresh", "stale", "missing", "inactive"]
    paying_status: Literal["known_paying", "known_zero", "unknown", "inactive"]
    counted_mrr: Decimal | None
    counted_arr: Decimal | None
    arr_basis: Literal["reported", "annualized_mrr", "unavailable"]


class ExposureAmounts(StrictModel):
    mrr: Decimal = Decimal(0)
    arr: Decimal = Decimal(0)


class CurrencySummary(StrictModel):
    currency: Currency
    total_customer_revenue: ExposureAmounts
    confirmed: ExposureAmounts
    potential: ExposureAmounts
    unknown: ExposureAmounts
    no_recent_evidence: ExposureAmounts
    estimated_exposure: ExposureAmounts
    requiring_assessment: ExposureAmounts
    percent_known_mrr_exposed: Decimal | None
    percent_known_arr_exposed: Decimal | None
    accounts_missing_counted_mrr: int
    accounts_missing_counted_arr: int


class ExecutiveSummary(StrictModel):
    total_accounts: int
    accounts_by_exposure: dict[Exposure, int]
    percent_accounts_affected: Decimal | None
    known_paying_accounts: int
    affected_known_paying_accounts: int
    stale_billing_accounts: int
    accounts_missing_counted_mrr: int
    accounts_missing_counted_arr: int
    currencies: list[CurrencySummary]


class BusinessReportHeader(StrictModel):
    report_id: UUID
    tenant_id: OpaqueId
    service_id: OpaqueId
    environment: Environment
    calculated_at: Timestamp
    technical_report: ReportMetadata
    max_billing_age_days: int
    methodology_version: Literal["1.0"] = "1.0"
    schema_version: Literal[1] = 1
    summary: ExecutiveSummary


class BusinessReport(BusinessReportHeader):
    customers: list[CustomerImpact]
    breaking_findings: list[ReportFinding]
    unlinked_evidence_consumers: int


class BusinessHistoryPage(StrictModel):
    reports: list[BusinessReportHeader]
    next_before: UUID | None


class CustomerImpactRecord(StrictModel):
    report_id: UUID
    service_id: OpaqueId
    calculated_at: Timestamp
    impact: CustomerImpact


class CustomerHistoryPage(StrictModel):
    reports: list[CustomerImpactRecord]
    next_before: UUID | None


class AssessmentCustomerPage(StrictModel):
    customers: list[CustomerImpact]
    next_after: int | None


class BusinessAuditEvent(StrictModel):
    event_id: UUID
    actor_role: Literal["operator", "admin"]
    action: str
    target: str
    changed_fields: list[str]
    occurred_at: Timestamp


class BusinessAuditPage(StrictModel):
    events: list[BusinessAuditEvent]
    next_before: UUID | None


class ScenarioRequest(StrictModel):
    report_id: UUID
    scenario: Scenario
    planned_date: date | None = None
    migrated_customer_ids: list[OpaqueId] = Field(default_factory=list, max_length=2500)

    @model_validator(mode="after")
    def validate_assumptions(self):
        needs_date = self.scenario in ("delay", "migration_period")
        if needs_date != (self.planned_date is not None):
            raise ValueError("Supply a planned date for a delay or migration period.")
        if bool(self.migrated_customer_ids) != (self.scenario == "migrate_before_deprecation"):
            raise ValueError("Supply migrated customers only for migration before deprecation.")
        if len(set(self.migrated_customer_ids)) != len(self.migrated_customer_ids):
            raise ValueError("A migrated customer must be listed once.")
        return self


class ScenarioStage(StrictModel):
    summary: ExecutiveSummary
    accounts_requiring_assessment: list[OpaqueId]


class ScenarioResult(StrictModel):
    assumptions: ScenarioRequest
    methodology_version: Literal["1.0"] = "1.0"
    immediate: ScenarioStage
    at_deprecation: ScenarioStage | None
    breaking_findings: list[ReportFinding]
    engineering_actions: list[str]


class CustomerExposureDelta(StrictModel):
    customer_id: OpaqueId
    previous: Exposure | None
    current: Exposure | None
    revenue_inputs_changed: bool
    previous_api_versions: list[str]
    current_api_versions: list[str]


class CurrencyExposureDelta(StrictModel):
    currency: Currency
    confirmed_change: ExposureAmounts
    potential_change: ExposureAmounts
    prior_revenue_no_longer_confirmed: ExposureAmounts


class BusinessComparison(StrictModel):
    previous: BusinessReportHeader
    current: BusinessReportHeader
    currencies: list[CurrencyExposureDelta]
    changes: list[CustomerExposureDelta]
    next_after: OpaqueId | None
