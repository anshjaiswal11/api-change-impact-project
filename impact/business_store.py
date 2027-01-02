import json
import secrets
from collections.abc import Iterable
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from uuid import UUID, uuid4

from .business_models import (
    AccountMappings, AssessmentCustomerPage, BusinessAuditEvent, BusinessAuditPage, BusinessHistoryPage,
    BusinessReport, BusinessReportHeader,
    ConsumerMapping, CustomerAccount, CustomerHistoryPage, CustomerImpact, CustomerImpactRecord, CustomerInput,
    CustomerPage, CustomerUpdate, ImportResult, Role, TenantCredentials,
)
from .models import ConsumerEvidenceSnapshot, HistoricalImpactReport, utc_timestamp
from .store import EvidenceStore


MAX_MAPPINGS = 10_000
MAX_ACCOUNTS = 2_500
MAX_SNAPSHOT_BYTES = 3_500_000


class BusinessNotFound(LookupError):
    pass


class BusinessConflict(ValueError):
    pass


class BusinessLimit(ValueError):
    pass


class BusinessStore:
    def __init__(self, evidence: EvidenceStore):
        self.evidence = evidence
        self._execute = evidence._execute

    @contextmanager
    def _write(self, tenant: str):
        with self.evidence._connection() as connection:
            self.evidence._lock_service_write(connection, f"business:{tenant}")
            yield connection

    def _audit(self, connection, tenant: str, actor: str, action: str, target: str, fields: Iterable[str] = ()) -> None:
        event = BusinessAuditEvent(
            event_id=uuid4(), actor_role=actor, action=action, target=target, changed_fields=sorted(fields),
            occurred_at=datetime.now(timezone.utc),
        )
        self._execute(connection, """INSERT INTO business_audit (tenant_id, event_id, occurred_at, event_json)
                VALUES (?, ?, ?, ?)""",
            (tenant, str(event.event_id), utc_timestamp(event.occurred_at), event.model_dump_json()),
        )

    def set_credentials(self, tenant: str, credentials: TenantCredentials) -> bool:
        desired = {"admin": credentials.admin_sha256, "reader": credentials.reader_sha256}
        with self._write(tenant) as connection:
            existing = dict(self._execute(connection, "SELECT role, digest FROM business_credentials WHERE tenant_id = ?", (tenant,)))
            if existing == desired:
                return False
            self._execute(connection, """INSERT INTO business_tenants VALUES (?, ?)
                          ON CONFLICT (tenant_id) DO NOTHING""", (tenant, utc_timestamp(datetime.now(timezone.utc))))
            self._execute(connection, "DELETE FROM business_credentials WHERE tenant_id = ?", (tenant,))
            for role, digest in desired.items():
                result = self._execute(connection, """INSERT INTO business_credentials VALUES (?, ?, ?)
                        ON CONFLICT DO NOTHING""", (tenant, role, digest))
                if not result.rowcount:
                    raise BusinessConflict("A credential is already assigned.")
            self._audit(connection, tenant, "operator", "tenant_credentials_set", tenant)
            return True

    def role_for(self, tenant: str, digest: str) -> Role | None:
        with self.evidence._connection() as connection:
            roles = dict(self._execute(connection, "SELECT role, digest FROM business_credentials WHERE tenant_id = ?", (tenant,)))
        admin = secrets.compare_digest(digest, roles.get("admin", "0" * 64)) and "admin" in roles
        reader = secrets.compare_digest(digest, roles.get("reader", "0" * 64)) and "reader" in roles
        return "admin" if admin else "reader" if reader else None

    def bind_service(self, tenant: str, service: str) -> bool:
        with self._write(tenant) as connection:
            if not self._execute(connection, "SELECT 1 FROM business_tenants WHERE tenant_id = ?", (tenant,)).fetchone():
                raise BusinessNotFound
            result = self._execute(connection, """INSERT INTO business_services (service_id, tenant_id)
                       VALUES (?, ?) ON CONFLICT (service_id) DO NOTHING""", (service, tenant))
            if result.rowcount:
                self._audit(connection, tenant, "operator", "service_bound", service)
                return True
            if not self._execute(
                connection, "SELECT 1 FROM business_services WHERE tenant_id = ? AND service_id = ?", (tenant, service),
            ).fetchone():
                raise BusinessConflict("The service is already assigned.")
            return False

    def _account(self, connection, tenant: str, customer: str) -> CustomerAccount | None:
        row = self._execute(connection, """SELECT account_json FROM business_accounts
                            WHERE tenant_id = ? AND customer_id = ?""", (tenant, customer)).fetchone()
        return CustomerAccount.model_validate_json(row[0]) if row else None

    def customer(self, tenant: str, customer: str) -> CustomerAccount:
        with self.evidence._connection() as connection:
            account = self._account(connection, tenant, customer)
            if account is None:
                raise BusinessNotFound
            return account

    @staticmethod
    def _check_billing(account: CustomerInput) -> None:
        if account.billing_as_of and account.billing_as_of > datetime.now(timezone.utc).date():
            raise BusinessLimit("Billing dates cannot be in the future.")

    def _check_crm(self, connection, tenant: str, account: CustomerInput) -> None:
        if account.external_crm_id and self._execute(
            connection, """SELECT 1 FROM business_accounts WHERE tenant_id = ? AND external_crm_id = ?
                           AND customer_id <> ?""", (tenant, account.external_crm_id, account.customer_id),
        ).fetchone():
            raise BusinessConflict("That external CRM reference is already assigned.")

    def import_customers(self, tenant: str, accounts: list[CustomerInput]) -> tuple[ImportResult, list[CustomerAccount]]:
        saved = []
        inserted = 0
        with self._write(tenant) as connection:
            for account in accounts:
                existing = self._account(connection, tenant, account.customer_id)
                if existing:
                    if existing.model_dump(exclude={"created_at", "updated_at"}) != account.model_dump():
                        raise BusinessConflict("An existing customer has different values. Use PATCH to update it.")
                    saved.append(existing)
                    continue
                self._check_billing(account)
                self._check_crm(connection, tenant, account)
                now = datetime.now(timezone.utc)
                row = CustomerAccount(**account.model_dump(), created_at=now, updated_at=now)
                self._execute(connection, "INSERT INTO business_accounts VALUES (?, ?, ?, ?, ?, ?, ?)", (
                    tenant, row.customer_id, row.external_crm_id, row.account_status, row.segment,
                    row.billing_currency, row.model_dump_json(),
                ))
                self._audit(connection, tenant, "admin", "customer_created", row.customer_id, account.model_fields_set)
                saved.append(row)
                inserted += 1
        return ImportResult(inserted=inserted, unchanged=len(accounts) - inserted), saved

    def update_customer(self, tenant: str, customer: str, patch: CustomerUpdate) -> CustomerAccount:
        with self._write(tenant) as connection:
            old = self._account(connection, tenant, customer)
            if old is None:
                raise BusinessNotFound
            before = old.model_dump(exclude={"created_at", "updated_at"})
            after = CustomerInput.model_validate(before | patch.model_dump(exclude_unset=True))
            changed = {key for key, value in after.model_dump().items() if before[key] != value}
            if not changed:
                return old
            self._check_billing(after)
            self._check_crm(connection, tenant, after)
            row = CustomerAccount(**after.model_dump(), created_at=old.created_at, updated_at=datetime.now(timezone.utc))
            self._execute(connection, """UPDATE business_accounts SET external_crm_id = ?, status = ?,
                    segment = ?, currency = ?, account_json = ? WHERE tenant_id = ? AND customer_id = ?""",
                (row.external_crm_id, row.account_status, row.segment, row.billing_currency, row.model_dump_json(), tenant, customer),
            )
            self._audit(connection, tenant, "admin", "customer_updated", customer, changed)
            return row

    def customers(self, tenant: str, limit: int, after: str | None, **filters) -> CustomerPage:
        query = "SELECT account_json FROM business_accounts WHERE tenant_id = ? AND customer_id > ?"
        params = [tenant, after or ""]
        for column in ("status", "segment", "currency"):
            if filters.get(column) is not None:
                query += f" AND {column} = ?"
                params.append(filters[column])
        with self.evidence._connection() as connection:
            rows = self._execute(connection, query + " ORDER BY customer_id LIMIT ?", (*params, limit + 1)).fetchall()
        result = [CustomerAccount.model_validate_json(row[0]) for row in rows[:limit]]
        return CustomerPage(customers=result, next_after=result[-1].customer_id if len(rows) > limit else None)

    def map_consumer(self, tenant: str, customer: str, mapping: ConsumerMapping) -> bool:
        key = (tenant, mapping.service_id, mapping.environment, mapping.consumer_id)
        with self._write(tenant) as connection:
            if self._account(connection, tenant, customer) is None or not self._execute(
                connection, "SELECT 1 FROM business_services WHERE tenant_id = ? AND service_id = ?", key[:2],
            ).fetchone():
                raise BusinessNotFound
            row = self._execute(connection, """SELECT customer_id, mapping_json FROM business_consumer_mappings
                                WHERE tenant_id = ? AND service_id = ? AND environment = ? AND consumer_id = ?""", key).fetchone()
            if row and row[0] != customer:
                raise BusinessConflict("That service consumer is already mapped to another account.")
            if row and ConsumerMapping.model_validate_json(row[1]) == mapping:
                return False
            self._execute(connection, """INSERT INTO business_consumer_mappings VALUES (?, ?, ?, ?, ?, ?)
                           ON CONFLICT (tenant_id, service_id, environment, consumer_id)
                           DO UPDATE SET mapping_json = excluded.mapping_json""",
                (*key, customer, mapping.model_dump_json()),
            )
            self._audit(connection, tenant, "admin", "consumer_mapped", customer, mapping.model_fields_set)
            return row is None

    def unmap_consumer(self, tenant: str, customer: str, service: str, environment: str, consumer: str) -> bool:
        with self._write(tenant) as connection:
            row = self._execute(connection, """DELETE FROM business_consumer_mappings WHERE tenant_id = ?
                        AND customer_id = ? AND service_id = ? AND environment = ? AND consumer_id = ?""",
                (tenant, customer, service, environment, consumer),
            )
            if row.rowcount:
                self._audit(connection, tenant, "admin", "consumer_unmapped", customer)
            return bool(row.rowcount)

    def mappings(self, tenant: str, customer: str, limit: int, after: str | None) -> AccountMappings:
        cursor = tuple(after.split("/")) if after else ("", "", "")
        with self.evidence._connection() as connection:
            if self._account(connection, tenant, customer) is None:
                raise BusinessNotFound
            rows = self._execute(connection, """SELECT mapping_json FROM business_consumer_mappings
                    WHERE tenant_id = ? AND customer_id = ? AND (service_id, environment, consumer_id) > (?, ?, ?)
                    ORDER BY service_id, environment, consumer_id LIMIT ?""",
                (tenant, customer, *cursor, limit + 1),
            ).fetchall()
        items = [ConsumerMapping.model_validate_json(item[0]) for item in rows[:limit]]
        tail = items[-1] if len(rows) > limit else None
        return AccountMappings(mappings=items, next_after=f"{tail.service_id}/{tail.environment}/{tail.consumer_id}" if tail else None)

    def assessment_inputs(self, tenant: str, service: str, report_id: UUID):
        with self.evidence._connection() as connection:
            self.evidence._begin_read_snapshot(connection)
            report = self._execute(connection, """SELECT r.report_json FROM business_services s
                       JOIN impact_reports r ON r.service_id = s.service_id
                       WHERE s.tenant_id = ? AND s.service_id = ? AND r.report_id = ?""",
                (tenant, service, str(report_id)),
            ).fetchone()
            if report is None:
                raise BusinessNotFound
            technical = HistoricalImpactReport.model_validate_json(report[0])
            rows = self._execute(connection, """SELECT a.customer_id, a.account_json, m.mapping_json
                    FROM business_consumer_mappings m JOIN business_accounts a
                    ON m.tenant_id = a.tenant_id AND m.customer_id = a.customer_id
                    WHERE m.tenant_id = ? AND m.service_id = ? AND m.environment = ?
                    ORDER BY a.customer_id, m.consumer_id LIMIT ?""",
                (tenant, service, technical.environment or "legacy", MAX_MAPPINGS + 1),
            )
            accounts: dict[str, tuple[CustomerAccount, list[ConsumerMapping]]] = {}
            for count, (customer, account, mapping) in enumerate(rows, 1):
                if count > MAX_MAPPINGS:
                    raise BusinessLimit("The service has too many mapped consumers for one assessment.")
                if customer not in accounts:
                    if len(accounts) >= MAX_ACCOUNTS:
                        raise BusinessLimit("The service has too many mapped accounts for one assessment.")
                    accounts[customer] = CustomerAccount.model_validate_json(account), []
                accounts[customer][1].append(ConsumerMapping.model_validate_json(mapping))
            cohorts = self._execute(connection, """SELECT change_id, snapshot_json FROM impact_report_consumers
                            WHERE service_id = ? AND report_id = ?""", (service, str(report_id)))
            breaking = {item.change.change_id for item in technical.findings if item.change.breaking}
            evidence = [(change_id, ConsumerEvidenceSnapshot.model_validate_json(payload))
                        for change_id, payload in cohorts if change_id in breaking]
            return technical, accounts, evidence

    def assess(self, tenant: str, request, *, source: str = "manual", pull: int | None = None):
        from .business import calculate_report
        technical, accounts, signals = self.assessment_inputs(tenant, request.service_id, request.technical_report_id)
        report = calculate_report(tenant, technical, accounts, signals, datetime.now(timezone.utc), request.max_billing_age_days)
        return report, self.save_report(report, source, pull)

    def save_report(self, report: BusinessReport, source="manual", pull=None) -> dict:
        from .validation import revision_snapshots
        tenant, report_id = report.tenant_id, str(report.report_id)
        payload = report.model_dump_json()
        if len(payload.encode()) > MAX_SNAPSHOT_BYTES:
            raise BusinessLimit("The assessment snapshot exceeds the synchronous export limit.")
        header = report.model_dump_json(exclude={"customers", "breaking_findings", "unlinked_evidence_consumers"})
        now = utc_timestamp(report.calculated_at)
        with self._write(tenant) as connection:
            samples = revision_snapshots(self, connection, report)
            rejection = self._execute(connection,
                "SELECT rejected_at FROM capture_interruptions WHERE tenant_id=?", (tenant,)).fetchone()
            snapshot = {"last_quota_rejection":rejection[0] if rejection else None, "source": source, "pull": pull, "validation": samples[0] if samples else None,
                        "other_validations": samples[1:]}
            encoded = json.dumps(snapshot)
            if len(encoded) > MAX_SNAPSHOT_BYTES:
                raise BusinessLimit("Validation snapshot exceeds the synchronous export limit.")
            self._execute(connection, "INSERT INTO business_reports VALUES (?, ?, ?, ?, ?, ?, ?)",
                          (tenant, report_id, report.service_id, report.environment, now, header, payload))
            self._execute(connection, "INSERT INTO release_reviews VALUES (?,?,?,?)",
                          (tenant, report_id, str(report.technical_report.report_id), encoded))
            statement = "INSERT INTO business_report_accounts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
            if self.evidence.database_url:
                statement = statement.replace("?", "%s")
            with closing(connection.cursor()) as cursor:
                cursor.executemany(statement, (
                    (tenant, item.account.customer_id, report_id, report.service_id, now, position,
                     item.exposure, item.priority, item.model_dump_json())
                    for position, item in enumerate(report.customers, 1)
                ))

        return snapshot

    def review(self, tenant: str, review_id: UUID) -> tuple[BusinessReport, dict]:
        with self.evidence._connection() as conn:
            row = self._execute(conn, """SELECT b.report_json, r.snapshot FROM business_reports b
                JOIN release_reviews r ON r.tenant_id=b.tenant_id AND r.review_id=b.report_id
                WHERE r.tenant_id=? AND r.review_id=?""", (tenant, str(review_id))).fetchone()
            if not row:
                raise BusinessNotFound
            return BusinessReport.model_validate_json(row[0]), json.loads(row[1])

    def report(self, tenant: str, report_id: UUID) -> BusinessReport:
        with self.evidence._connection() as connection:
            row = self._execute(connection,
                "SELECT report_json FROM business_reports WHERE tenant_id = ? AND report_id = ?",
                (tenant, str(report_id)),
            ).fetchone()
            if row is None:
                raise BusinessNotFound
            return BusinessReport.model_validate_json(row[0])

    def _history(
        self, tenant: str, table: str, column: str, selection: str, limit: int, before: UUID | None,
        constraints: tuple[tuple[str, str], ...] = (), *, date_column: str = "created_at",
    ):
        conditions = " WHERE tenant_id = ?"
        parameters = [tenant]
        for name, value in constraints:
            conditions += f" AND {name} = ?"
            parameters.append(value)
        with self.evidence._connection() as connection:
            if before:
                row = self._execute(connection,
                    f"SELECT {date_column} FROM {table}{conditions} AND {column} = ?",
                    (*parameters, str(before)),
                ).fetchone()
                if row is None:
                    raise BusinessNotFound
                conditions += f" AND ({date_column}, {column}) < (?, ?)"
                parameters.extend((row[0], str(before)))
            return self._execute(connection,
                f"""SELECT {selection} FROM {table}{conditions}
                    ORDER BY {date_column} DESC, {column} DESC LIMIT ?""", (*parameters, limit + 1),
            ).fetchall()

    def reports(
        self, tenant: str, service: str | None, limit: int, before: UUID | None, environment: str | None = None,
    ) -> BusinessHistoryPage:
        constraints = tuple((key, value) for key, value in (("service_id", service), ("environment", environment))
                            if value is not None)
        rows = self._history(tenant, "business_reports", "report_id", "header_json", limit, before, constraints)
        reports = [BusinessReportHeader.model_validate_json(header) for (header,) in rows[:limit]]
        return BusinessHistoryPage(reports=reports, next_before=reports[-1].report_id if len(rows) > limit else None)

    def customer_reports(self, tenant: str, customer: str, limit: int, before: UUID | None) -> CustomerHistoryPage:
        self.customer(tenant, customer)
        rows = self._history(
            tenant, "business_report_accounts", "report_id", "report_id, service_id, created_at, impact_json",
            limit, before, (("customer_id", customer),),
        )
        reports = [CustomerImpactRecord(
            report_id=UUID(report_id), service_id=service, calculated_at=datetime.fromisoformat(created),
            impact=CustomerImpact.model_validate_json(payload),
        ) for report_id, service, created, payload in rows[:limit]]
        return CustomerHistoryPage(reports=reports, next_before=reports[-1].report_id if len(rows) > limit else None)

    def assessment_customers(
        self, tenant: str, report_id: UUID, limit: int, after: int, exposure: str | None, priority: str | None,
    ) -> AssessmentCustomerPage:
        with self.evidence._connection() as connection:
            self.evidence._begin_read_snapshot(connection)
            if not self._execute(connection, "SELECT 1 FROM business_reports WHERE tenant_id = ? AND report_id = ?",
                                 (tenant, str(report_id))).fetchone():
                raise BusinessNotFound
            sql = """SELECT position, impact_json FROM business_report_accounts
                WHERE tenant_id = ? AND report_id = ? AND position > ?"""
            params = [tenant, str(report_id), after]
            for name, value in (("exposure", exposure), ("priority", priority)):
                if value is not None:
                    sql += f" AND {name} = ?"
                    params.append(value)
            rows = self._execute(connection, sql + " ORDER BY position LIMIT ?", (*params, limit + 1)).fetchall()
        return AssessmentCustomerPage(
            customers=[CustomerImpact.model_validate_json(payload) for _, payload in rows[:limit]],
            next_after=rows[limit - 1][0] if len(rows) > limit else None,
        )

    def audit(self, tenant: str, limit: int, before: UUID | None) -> BusinessAuditPage:
        rows = self._history(tenant, "business_audit", "event_id", "event_json", limit, before, date_column="occurred_at")
        events = [BusinessAuditEvent.model_validate_json(payload) for (payload,) in rows[:limit]]
        return BusinessAuditPage(events=events, next_before=events[-1].event_id if len(rows) > limit else None)

    def prune_reports(self, tenant: str, before: datetime) -> int:
        with self._write(tenant) as connection:
            rows = self._execute(connection, """DELETE FROM business_reports WHERE tenant_id = ? AND report_id IN (
                    SELECT b.report_id FROM business_reports b WHERE b.tenant_id = ? AND b.created_at < ?
                    AND NOT EXISTS (SELECT 1 FROM partner_tasks t WHERE t.tenant_id=b.tenant_id AND t.review_id=b.report_id)
                    AND NOT EXISTS (SELECT 1 FROM release_decisions d WHERE d.tenant_id=b.tenant_id AND d.review_id=b.report_id)
                    ORDER BY b.created_at, b.report_id LIMIT 100)""",
                (tenant, tenant, utc_timestamp(before)),
            )
            self._audit(connection, tenant, "admin", "reports_pruned", utc_timestamp(before))
            return rows.rowcount
