from datetime import datetime, timedelta, timezone
from contextlib import closing
from hashlib import sha256
from uuid import UUID, uuid4

from .business_store import BusinessConflict, BusinessLimit, BusinessNotFound, BusinessStore
from .lifecycle_diff import component_key
from .lifecycle_models import (
    HistoryEvent, LifecycleCreate, LifecycleDetails, LifecyclePatch, LifecyclePreview, LifecycleRecord, MigrationCreate,
    MigrationPatch, MigrationRecord, Notification, NotificationSettings, Overview, Page, ReadinessIndexItem, ReadinessReport,
    VerificationResult,
)
from .lifecycle_intelligence import MIGRATION_STATES, READINESS_STATES
from .lifecycle_notify import MAX_ATTEMPTS, build_notifications
from .models import utc_timestamp


_MIGRATION_TRANSITIONS = {
    "migration_not_started": {"migration_in_progress", "migration_reported_complete", "migration_blocked", "migration_unknown"},
    "migration_in_progress": {"migration_reported_complete", "migration_blocked", "migration_unknown"},
    "migration_reported_complete": {"migration_in_progress", "migration_blocked", "migration_unknown"},
    "migration_verified": {"migration_in_progress", "migration_blocked"},
    "migration_blocked": {"migration_in_progress", "migration_reported_complete", "migration_unknown"},
    "migration_unknown": {"migration_not_started", "migration_in_progress", "migration_reported_complete", "migration_blocked"},
}


class LifecycleStore(BusinessStore):
    def _one(self, connection, table, key, tenant, identifier, model):
        row = self._execute(
            connection, f"SELECT record_json FROM {table} WHERE tenant_id = ? AND {key} = ?", (tenant, str(identifier)),
        ).fetchone()
        if row is None:
            raise BusinessNotFound
        return model.model_validate_json(row[0])

    def _read(self, table, key, tenant, identifier, model):
        with self.evidence._connection() as connection:
            return self._one(connection, table, key, tenant, identifier, model)

    def record(self, tenant, identifier) -> LifecycleRecord:
        return self._read("lifecycle_records", "deprecation_id", tenant, identifier, LifecycleRecord)

    def migration(self, tenant, identifier) -> MigrationRecord:
        return self._read("lifecycle_migrations", "migration_id", tenant, identifier, MigrationRecord)

    def notification(self, tenant, identifier) -> Notification:
        return self._read("lifecycle_notifications", "notification_id", tenant, identifier, Notification)

    def tenant_for(self, service: str) -> str | None:
        with self.evidence._connection() as connection:
            row = self._execute(connection, "SELECT tenant_id FROM business_services WHERE service_id = ?", (service,)).fetchone()
            return row[0] if row else None

    def _service(self, connection, tenant, service):
        if not self._execute(connection, "SELECT 1 FROM business_services WHERE tenant_id = ? AND service_id = ?",
                             (tenant, service)).fetchone():
            raise BusinessNotFound

    def service(self, tenant, service):
        with self.evidence._connection() as connection:
            self._service(connection, tenant, service)

    def _match(self, connection, tenant, service, environment, component):
        row = self._execute(connection, """SELECT record_json FROM lifecycle_records
            WHERE tenant_id = ? AND service_id = ? AND environment = ? AND component_key = ?""",
            (tenant, service, environment, component_key(component))).fetchone()
        return LifecycleRecord.model_validate_json(row[0]) if row else None

    def match(self, tenant, service, environment, component):
        with self.evidence._connection() as connection:
            return self._match(connection, tenant, service, environment, component)

    def _journal(self, connection, tenant, identifier, kind, snapshot, key=None):
        event = HistoryEvent(
            event_id=uuid4(), object_id=identifier, event_type=kind, actor_role="admin",
            occurred_at=datetime.now(timezone.utc), snapshot=snapshot,
        )
        self._execute(connection, """INSERT INTO lifecycle_history VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT (tenant_id, object_id, event_key) DO NOTHING""",
            (tenant, str(identifier), str(event.event_id), key or str(event.event_id), utc_timestamp(event.occurred_at),
             event.model_dump_json()))

    @staticmethod
    def _validate_record(record: LifecycleCreate, now):
        if (record.announced_on and record.announced_on > now.date()) or (record.removed_on and record.removed_on > now.date()):
            raise BusinessLimit("Announcement and actual removal dates cannot be in the future.")
        if record.status == "sunset_reached" and record.sunset_on > now.date():
            raise BusinessLimit("The scheduled sunset date has not arrived.")
        if record.plan and record.replacement and record.plan.replacement != record.replacement:
            raise BusinessLimit("The plan and lifecycle record must identify the same replacement.")
        if record.replacement == record.component or (record.plan and record.plan.replacement == record.component):
            raise BusinessLimit("The replacement must differ from the deprecated component.")

    @staticmethod
    def _verification_requirements(record: LifecycleRecord):
        plan = record.plan
        return (plan.replacement, plan.verification) if plan and plan.source == "manual" else None

    def _persist_record(self, connection, record: LifecycleRecord, prior: LifecycleRecord | None = None):
        if prior and self._verification_requirements(record) != self._verification_requirements(prior):
            # Reopen progress in the same transaction as the plan change. Preserve past attestations in history.
            rows = self._execute(connection, """SELECT record_json FROM lifecycle_migrations
                WHERE tenant_id = ? AND deprecation_id = ? AND status IN ('migration_verified', 'migration_reported_complete')""",
                (record.tenant_id, str(record.deprecation_id))).fetchall()
            for (payload,) in rows:
                progress = MigrationRecord.model_validate_json(payload)
                reopened = progress.model_copy(update={
                    "status": "migration_in_progress", "verified_at": None, "reported_at": None,
                    "updated_at": record.updated_at, "revision": progress.revision + 1,
                })
                self._persist_migration(connection, reopened)
                self._journal(connection, record.tenant_id, progress.migration_id, "verification_invalidated",
                              {"migration": reopened.model_dump(mode="json"), "deprecation_revision": record.revision})

        self._execute(connection, """INSERT INTO lifecycle_records VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (tenant_id, deprecation_id) DO UPDATE SET status = excluded.status,
            sunset_on = excluded.sunset_on, plan_deadline = excluded.plan_deadline, record_json = excluded.record_json""",
            (record.tenant_id, str(record.deprecation_id), record.service_id, record.environment, component_key(record.component),
             record.status, record.sunset_on.isoformat() if record.sunset_on else None,
             record.plan.deadline.isoformat() if record.plan and record.plan.deadline else None, record.model_dump_json()))

    def _settings(self, connection, tenant):
        row = self._execute(connection, "SELECT settings_json FROM lifecycle_notification_settings WHERE tenant_id = ?",
                            (tenant,)).fetchone()
        return NotificationSettings.model_validate_json(row[0]) if row else NotificationSettings()

    def settings(self, tenant: str) -> NotificationSettings:
        with self.evidence._connection() as connection:
            return self._settings(connection, tenant)

    def set_settings(self, tenant, settings):
        with self._write(tenant) as connection:
            self._execute(connection, """INSERT INTO lifecycle_notification_settings VALUES (?, ?)
                ON CONFLICT (tenant_id) DO UPDATE SET settings_json = excluded.settings_json""",
                (tenant, settings.model_dump_json()))
            self._audit(connection, tenant, "admin", "lifecycle_notification_settings", tenant)

    def _notify(self, connection, record, event, key, action, *, consumer=None, customer=None, settings=None):
        settings = settings or self._settings(connection, record.tenant_id)
        self._insert_notifications(connection, build_notifications(
            record, settings, event, key, action, consumer=consumer, customer=customer,
        ))

    def _insert_notifications(self, connection, notifications):
        sql = """INSERT INTO lifecycle_notifications VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                 ON CONFLICT (tenant_id, dedupe_key) DO NOTHING"""
        if self.evidence.database_url:
            sql = sql.replace("?", "%s")
        with closing(connection.cursor()) as cursor:
            cursor.executemany(sql, (
                (note.tenant_id, str(note.notification_id), str(note.deprecation_id), dedupe,
                 note.status, 0, utc_timestamp(note.created_at), note.model_dump_json())
                for dedupe, note in notifications
            ))

    def _notify_declaration(self, connection, before, record):
        if record.status not in ("active", "removed") and (before is None or before.status == "active"):
            self._notify(connection, record, "api_deprecated", str(record.announced_on), "Review the replacement and migration plan.")
        if record.sunset_on and (before is None or record.sunset_on != before.sunset_on):
            self._notify(connection, record, "sunset_announced", f"{record.sunset_on}:{record.revision}",
                         "Review the sunset date and prepare migration.")
        if before and before.sunset_on and not record.sunset_on and record.status != "removed":
            self._notify(connection, record, "sunset_cancelled", f"{before.sunset_on}:{record.revision}",
                         "Review the postponed sunset and confirm the next migration milestone.")

    def create_record(self, tenant: str, data: LifecycleCreate) -> LifecycleRecord:
        now = datetime.now(timezone.utc)
        self._validate_record(data, now)
        with self._write(tenant) as connection:
            self._service(connection, tenant, data.service_id)
            prior = self._match(connection, tenant, data.service_id, data.environment, data.component)
            if prior:
                if all(getattr(prior, name) == value for name, value in data):
                    return prior
                raise BusinessConflict("This lifecycle component is already registered.")
            record = LifecycleRecord(**data.model_dump(), tenant_id=tenant, deprecation_id=uuid4(), revision=1,
                                     created_at=now, updated_at=now)
            self._persist_record(connection, record)
            self._journal(connection, tenant, record.deprecation_id, "created", record.model_dump(mode="json"))
            self._notify_declaration(connection, None, record)
            return record

    def patch_record(self, tenant, identifier, patch: LifecyclePatch):
        with self._write(tenant) as connection:
            record = self._one(connection, "lifecycle_records", "deprecation_id", tenant, identifier, LifecycleRecord)
            changes = patch.model_dump(exclude_unset=True)
            if not changes:
                return record
            if record.status == "removed" and changes.get("status", "removed") != "removed":
                raise BusinessConflict("A removed lifecycle record cannot be reopened.")
            if changes.get("status") == "removed" and record.status == "active":
                raise BusinessConflict("Record deprecation before recording removal.")
            now = datetime.now(timezone.utc)
            updated = LifecycleRecord.model_validate(record.model_dump() | changes | {
                "revision": record.revision + 1, "updated_at": now,
            })
            self._validate_record(updated, now)
            self._persist_record(connection, updated, record)
            self._journal(connection, tenant, identifier, "updated", updated.model_dump(mode="json"))
            self._notify_declaration(connection, record, updated)
            return updated

    def apply_preview(self, tenant: str, service: str, environment: str, preview: LifecyclePreview) -> int:
        count = 0
        now = datetime.now(timezone.utc)
        with self._write(tenant) as connection:
            self._service(connection, tenant, service)
            for change in preview.changes:
                prior = self._match(connection, tenant, service, environment, change.component)
                fingerprint = sha256(f"{preview.baseline_sha256}:{preview.candidate_sha256}:{change.model_dump_json()}".encode()).hexdigest()
                if prior and self._execute(connection, """SELECT 1 FROM lifecycle_history
                    WHERE tenant_id = ? AND object_id = ? AND event_key = ?""", (tenant, str(prior.deprecation_id), fingerprint)).fetchone():
                    continue
                if prior and prior.status == "removed":
                    continue
                sunset = None if change.event == "sunset_cancelled" else change.sunset_on or (prior.sunset_on if prior else None)
                state = ("removed" if change.event == "removed" else "sunset_reached" if sunset and sunset <= now.date()
                         else "sunset_scheduled" if sunset else "deprecated")
                base = prior.model_dump() if prior else dict(
                    service_id=service, environment=environment, component=change.component,
                    tenant_id=tenant, deprecation_id=uuid4(), created_at=now, revision=0,
                )
                base.update(
                    status=state, sunset_on=sunset, removed_on=now.date() if state == "removed" else None,
                    announced_on=change.announced_on or base.get("announced_on"),
                    replacement=change.replacement or base.get("replacement"),
                    documentation_url=change.documentation_url or base.get("documentation_url"),
                    updated_at=now, revision=base["revision"] + 1,
                )
                record = LifecycleRecord.model_validate(base)
                self._validate_record(record, now)
                self._persist_record(connection, record, prior)
                self._journal(connection, tenant, record.deprecation_id, change.event, {
                    "record": record.model_dump(mode="json"), "baseline_sha256": preview.baseline_sha256,
                    "candidate_sha256": preview.candidate_sha256, "baseline_git_sha": preview.baseline_git_sha,
                    "candidate_git_sha": preview.candidate_git_sha,
                }, key=fingerprint)
                self._notify_declaration(connection, prior, record)
                count += 1
        return count

    def _page(self, tenant, table, identifier, model, limit, after, columns=(), *, overdue=False):
        join = (" JOIN lifecycle_records d ON d.tenant_id = r.tenant_id AND d.deprecation_id = r.deprecation_id"
                if overdue else "")
        sql = f"SELECT r.{identifier}, r.record_json FROM {table} r{join} WHERE r.tenant_id = ? AND r.{identifier} > ?"
        params = [tenant, str(after) if after else ""]
        for field, value in columns:
            if value is not None:
                sql += f" AND r.{field} = ?"
                params.append(str(value))
        if overdue:
            sql += " AND r.status <> 'migration_verified' AND COALESCE(r.target_on, d.plan_deadline, d.sunset_on) < ?"
            params.append(datetime.now(timezone.utc).date().isoformat())
        with self.evidence._connection() as connection:
            rows = self._execute(connection, sql + f" ORDER BY r.{identifier} LIMIT ?", (*params, limit + 1)).fetchall()
        return Page[model](items=[model.model_validate_json(payload) for _, payload in rows[:limit]],
                           next_after=rows[limit - 1][0] if len(rows) > limit else None)

    def records(self, tenant, limit, after, status, service, environment):
        return self._page(tenant, "lifecycle_records", "deprecation_id", LifecycleRecord, limit, after,
                          (("status", status), ("service_id", service), ("environment", environment)))

    def migrations(self, tenant, limit, after, status, deprecation, customer, overdue):
        return self._page(tenant, "lifecycle_migrations", "migration_id", MigrationRecord, limit, after,
                          (("status", status), ("deprecation_id", deprecation), ("customer_id", customer)), overdue=overdue)

    def notifications(self, tenant, limit, after, status):
        return self._page(tenant, "lifecycle_notifications", "notification_id", Notification, limit, after, (("status", status),))

    def history(self, tenant, identifier, limit, before):
        rows = self._history(tenant, "lifecycle_history", "event_id", "event_json", limit, before,
                             (("object_id", str(identifier)),), date_column="occurred_at")
        events = [HistoryEvent.model_validate_json(row[0]) for row in rows[:limit]]
        return Page[HistoryEvent](items=events, next_after=str(events[-1].event_id) if len(rows) > limit else None)

    def create_migration(self, tenant, data: MigrationCreate):
        with self._write(tenant) as connection:
            record = self._one(connection, "lifecycle_records", "deprecation_id", tenant, data.deprecation_id, LifecycleRecord)
            previous = self._execute(connection, """SELECT record_json FROM lifecycle_migrations
                WHERE tenant_id = ? AND deprecation_id = ? AND consumer_id = ?""",
                (tenant, str(data.deprecation_id), data.consumer_id)).fetchone()
            if previous:
                migration = MigrationRecord.model_validate_json(previous[0])
                if all(getattr(migration, name) == value for name, value in data):
                    return migration
                raise BusinessConflict("This consumer already has migration progress for the component.")
            linked = self._execute(connection, """SELECT customer_id FROM business_consumer_mappings
                WHERE tenant_id = ? AND service_id = ? AND environment = ? AND consumer_id = ?""",
                (tenant, record.service_id, record.environment, data.consumer_id)).fetchone()
            now = datetime.now(timezone.utc)
            migration = MigrationRecord(**data.model_dump(), tenant_id=tenant, migration_id=uuid4(),
                                        customer_id=linked[0] if linked else None, created_at=now, updated_at=now, revision=1)
            self._persist_migration(connection, migration)
            self._journal(connection, tenant, migration.migration_id, "created", migration.model_dump(mode="json"))
            return migration

    def _persist_migration(self, connection, migration):
        self._execute(connection, """INSERT INTO lifecycle_migrations VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (tenant_id, migration_id) DO UPDATE SET status = excluded.status,
            target_on = excluded.target_on, record_json = excluded.record_json""",
            (migration.tenant_id, str(migration.migration_id), str(migration.deprecation_id), migration.consumer_id,
             migration.customer_id, migration.status, migration.target_on.isoformat() if migration.target_on else None,
             migration.model_dump_json()))

    def patch_migration(self, tenant, identifier, patch: MigrationPatch):
        with self._write(tenant) as connection:
            record = self._one(connection, "lifecycle_migrations", "migration_id", tenant, identifier, MigrationRecord)
            fields = patch.model_dump(exclude_unset=True)
            status = fields.get("status", record.status)
            if status != record.status and status not in _MIGRATION_TRANSITIONS[record.status]:
                raise BusinessConflict("This migration transition is invalid. Verification requires the verification endpoint.")
            now = datetime.now(timezone.utc)
            data = record.model_dump() | fields
            if status == "migration_blocked" and not data["blocker"]:
                raise BusinessLimit("A blocked migration requires a blocker description.")
            if status != "migration_blocked":
                data["blocker"] = None
            if status in ("migration_in_progress", "migration_blocked", "migration_reported_complete"):
                data["started_at"] = record.started_at or now
            if status == "migration_reported_complete" and record.status != status:
                data["reported_at"] = now
            elif status not in ("migration_reported_complete", "migration_verified"):
                data["reported_at"] = None
            if status != "migration_verified":
                data["verified_at"] = None
            updated = MigrationRecord.model_validate(data | {"revision": record.revision + 1, "updated_at": now})
            self._persist_migration(connection, updated)
            self._journal(connection, tenant, identifier, "updated", updated.model_dump(mode="json"))
            return updated

    def apply_verification(self, tenant, result: VerificationResult, attestation: str):
        with self._write(tenant) as connection:
            identifier = result.migration.migration_id
            before = self._one(connection, "lifecycle_migrations", "migration_id", tenant, identifier, MigrationRecord)
            record = self._one(connection, "lifecycle_records", "deprecation_id", tenant, before.deprecation_id, LifecycleRecord)
            if before.revision != result.migration.revision or record.revision != result.deprecation_revision:
                raise BusinessConflict("The migration or plan changed during verification. Run verification again.")
            updated = before
            if result.verified:
                updated = before.model_copy(update={
                    "status": "migration_verified", "verified_at": result.checked_at, "updated_at": result.checked_at,
                    "revision": before.revision + 1,
                })
                self._persist_migration(connection, updated)
                self._notify(connection, record, "migration_verified", str(identifier) + str(updated.revision),
                             "Review the new status and check readiness.", consumer=updated.consumer_id, customer=updated.customer_id)
            final = result.model_copy(update={"migration": updated})
            self._journal(connection, tenant, identifier, "verification_passed" if result.verified else "verification_failed",
                          final.model_dump(mode="json") | {"attestation": attestation})
            return final

    def cohort(self, tenant, record):
        with self.evidence._connection() as connection:
            self.evidence._begin_read_snapshot(connection)
            return self._cohort(connection, tenant, record)

    def _cohort(self, connection, tenant, record):
        rows = self._execute(connection, """SELECT record_json FROM lifecycle_migrations
            WHERE tenant_id = ? AND deprecation_id = ? ORDER BY migration_id LIMIT 25001""",
            (tenant, str(record.deprecation_id))).fetchall()
        mappings = dict(self._execute(connection, """SELECT consumer_id, customer_id FROM business_consumer_mappings
            WHERE tenant_id = ? AND service_id = ? AND environment = ? LIMIT 25001""",
            (tenant, record.service_id, record.environment)))
        if max(len(rows), len(mappings)) > 25000:
            raise BusinessLimit("The lifecycle cohort exceeds the synchronous report limit.")
        return [MigrationRecord.model_validate_json(row[0]) for row in rows], mappings

    def save_readiness(self, report: ReadinessReport, mappings: dict[str, str]):
        payload = report.model_dump_json()
        if len(payload.encode()) > 3_500_000:
            raise BusinessLimit("The lifecycle snapshot exceeds the synchronous export limit.")
        tenant, record = report.tenant_id, report.deprecation
        with self._write(tenant) as connection:
            current = self._one(connection, "lifecycle_records", "deprecation_id", tenant, record.deprecation_id, LifecycleRecord)
            if current.revision != record.revision:
                raise BusinessConflict("The lifecycle record changed during the readiness calculation. Run it again.")
            if self._cohort(connection, tenant, record) != (report.migrations, mappings):
                raise BusinessConflict("Consumer mappings or migration progress changed. Run readiness again.")
            index = ReadinessIndexItem(
                deprecation_id=record.deprecation_id,
                **report.model_dump(include=set(ReadinessIndexItem.model_fields) - {"deprecation_id"}),
            )
            self._execute(connection, "INSERT INTO lifecycle_readiness VALUES (?, ?, ?, ?, ?, ?, ?)",
                          (tenant, str(report.report_id), str(record.deprecation_id), utc_timestamp(report.created_at),
                           report.status, index.model_dump_json(), payload))
            settings = self._settings(connection, tenant)
            if report.days_to_sunset is not None and 0 <= report.days_to_sunset <= 14:
                self._notify(connection, record, "deadline_approaching", str(record.sunset_on),
                             "Review the outstanding migration tasks.", settings=settings)
            if report.status in ("at_risk", "blocked"):
                self._notify(connection, record, "readiness_at_risk", f"{record.sunset_on}:{report.status}",
                             "Review the readiness report before removal.", settings=settings)
            def consumer_notifications():
                for row in report.consumers:
                    scope = {"consumer": row.consumer_id, "customer": row.customer_id}
                    if record.status not in ("active", "removed") and row.evidence and (
                        row.evidence.classification in ("confirmed_dependency", "observed_in_response", "unknown")
                    ) and row.migration_status != "migration_verified":
                        yield from build_notifications(record, settings, "api_deprecated", str(record.announced_on),
                            "Review the migration plan for this consumer.", **scope)
                        if record.sunset_on:
                            yield from build_notifications(record, settings, "sunset_announced", str(record.sunset_on),
                                "Review this consumer's sunset date.", **scope)
                    outstanding = row.migration_status != "migration_verified" or row.resumed_after_verification
                    if outstanding and row.deadline and 0 <= (row.deadline - report.created_at.date()).days <= 14:
                        yield from build_notifications(record, settings, "deadline_approaching", str(row.deadline),
                            f"Complete migration by {row.deadline} or contact the migration owner.", **scope)
                    if row.overdue:
                        yield from build_notifications(record, settings, "migration_overdue", str(row.deadline),
                            "Contact the migration owner and review the target date.", **scope)
                    if row.observations_after_sunset:
                        yield from build_notifications(record, settings, "usage_after_deadline", str(record.sunset_on),
                            "Investigate traffic after sunset before making any API change.", **scope)

            self._insert_notifications(connection, consumer_notifications())

    def readiness_reports(self, tenant, deprecation, limit, before):
        rows = self._history(tenant, "lifecycle_readiness", "report_id", "report_json", limit, before,
                             (("deprecation_id", str(deprecation)),))
        result = [ReadinessReport.model_validate_json(row[0]) for row in rows[:limit]]
        return Page[ReadinessReport](items=result, next_after=str(result[-1].report_id) if len(rows) > limit else None)

    def readiness_report(self, tenant, report_id):
        with self.evidence._connection() as connection:
            row = self._execute(connection, "SELECT report_json FROM lifecycle_readiness WHERE tenant_id = ? AND report_id = ?",
                                (tenant, str(report_id))).fetchone()
            if row is None:
                raise BusinessNotFound
            return ReadinessReport.model_validate_json(row[0])

    def readiness_index(self, tenant, identifier, limit, before):
        rows = self._history(tenant, "lifecycle_readiness", "report_id", "summary_json", limit, before,
                             (("deprecation_id", str(identifier)),))
        result = [ReadinessIndexItem.model_validate_json(row[0]) for row in rows[:limit]]
        return Page[ReadinessIndexItem](items=result, next_after=str(result[-1].report_id) if len(rows) > limit else None)

    def latest_status(self, tenant, identifier):
        with self.evidence._connection() as connection:
            row = self._execute(connection, """SELECT status FROM lifecycle_readiness WHERE tenant_id = ?
                AND deprecation_id = ? ORDER BY created_at DESC, report_id DESC LIMIT 1""", (tenant, str(identifier))).fetchone()
            return row[0] if row else None

    def migration_counts(self, tenant, identifier):
        with self.evidence._connection() as connection:
            return dict(self._execute(connection, """SELECT status, COUNT(*) FROM lifecycle_migrations
                WHERE tenant_id = ? AND deprecation_id = ? GROUP BY status""", (tenant, str(identifier))))

    def overview(self, tenant, today):
        with self.evidence._connection() as connection:
            self.evidence._begin_read_snapshot(connection)
            counts = {key: 0 for key in ("active", "deprecated", "sunset_scheduled", "sunset_reached", "removed")}
            deadlines = deprecated_endpoints = 0
            for (payload,) in self._execute(connection, "SELECT record_json FROM lifecycle_records WHERE tenant_id = ?", (tenant,)):
                row = LifecycleRecord.model_validate_json(payload)
                status = row.effective_status(today)
                counts[status] += 1
                deprecated_endpoints += row.component.kind == "endpoint" and status in ("deprecated", "sunset_scheduled", "sunset_reached")
                deadline = row.plan.deadline if row.plan and row.plan.deadline else row.sunset_on
                deadlines += bool(deadline and status != "removed" and 0 <= (deadline - today).days <= 30)
            readiness = dict.fromkeys(READINESS_STATES, 0)
            for state, count in self._execute(connection, """SELECT status, COUNT(*) FROM (
                    SELECT status, ROW_NUMBER() OVER (PARTITION BY deprecation_id ORDER BY created_at DESC, report_id DESC) AS rank
                    FROM lifecycle_readiness WHERE tenant_id = ?
                ) latest WHERE rank = 1 GROUP BY status""", (tenant,)):
                readiness[state] = count
            migration = dict.fromkeys(MIGRATION_STATES, 0)
            overdue = 0
            upcoming = 0
            for state, count, late, soon in self._execute(connection, """SELECT m.status, COUNT(*),
                    SUM(CASE WHEN m.status <> 'migration_verified' AND COALESCE(m.target_on, d.plan_deadline, d.sunset_on) < ?
                        THEN 1 ELSE 0 END),
                    SUM(CASE WHEN m.status <> 'migration_verified' AND COALESCE(m.target_on, d.plan_deadline, d.sunset_on)
                        BETWEEN ? AND ?
                        THEN 1 ELSE 0 END)
                FROM lifecycle_migrations m JOIN lifecycle_records d
                  ON m.tenant_id = d.tenant_id AND m.deprecation_id = d.deprecation_id
                WHERE m.tenant_id = ? GROUP BY m.status""",
                (today.isoformat(), today.isoformat(), (today + timedelta(days=30)).isoformat(), tenant)):
                migration[state] = count
                overdue += late
                upcoming += soon
            tracked, overdue_customers = self._execute(connection, """SELECT COUNT(DISTINCT m.customer_id),
                    COUNT(DISTINCT CASE WHEN m.status <> 'migration_verified'
                        AND COALESCE(m.target_on, d.plan_deadline, d.sunset_on) < ? THEN m.customer_id END)
                FROM lifecycle_migrations m JOIN lifecycle_records d
                  ON m.tenant_id = d.tenant_id AND m.deprecation_id = d.deprecation_id
                WHERE m.tenant_id = ?""", (today.isoformat(), tenant)).fetchone()
            latest = self._execute(connection, """SELECT summary_json FROM (
                    SELECT summary_json, created_at, report_id,
                       ROW_NUMBER() OVER (PARTITION BY deprecation_id ORDER BY created_at DESC, report_id DESC) AS rank
                    FROM lifecycle_readiness WHERE tenant_id = ?
                ) recent WHERE rank = 1 ORDER BY created_at DESC, report_id DESC LIMIT 20""", (tenant,))
            return Overview(lifecycle=counts, deprecated_endpoints=deprecated_endpoints, upcoming_migration_deadlines=upcoming,
                            upcoming_lifecycle_deadlines=deadlines,
                            snapshot_coverage=sum(readiness.values()), readiness=readiness, migration=migration,
                            overdue_migrations=overdue, tracked_customers=tracked, customers_with_overdue_migrations=overdue_customers,
                            latest_assessments=[ReadinessIndexItem.model_validate_json(row[0]) for row in latest])

    def claim_notification(self, tenant, identifier):
        now = datetime.now(timezone.utc)
        with self._write(tenant) as connection:
            note = self._one(connection, "lifecycle_notifications", "notification_id", tenant, identifier, Notification)
            expired = note.status == "delivering" and now - note.updated_at >= timedelta(minutes=5)
            if expired and note.attempts >= MAX_ATTEMPTS:
                failed = note.model_copy(update={
                    "status": "failed", "updated_at": now, "last_error": "The final delivery attempt expired.",
                })
                self._save_delivery(connection, failed)
                self._audit(connection, tenant, "admin", "notification_delivery_expired", str(note.notification_id))
                return failed
            if (note.channel == "in_app" or note.status == "delivered" or note.attempts >= MAX_ATTEMPTS
                    or (note.status == "delivering" and not expired)):
                raise BusinessConflict("This notification is not eligible for retry.")
            claim = note.model_copy(update={"status": "delivering", "attempts": note.attempts + 1, "updated_at": now})
            self._save_delivery(connection, claim)
            return claim

    def _save_delivery(self, connection, note):
        self._execute(connection, """UPDATE lifecycle_notifications SET status = ?, attempts = ?, record_json = ?
            WHERE tenant_id = ? AND notification_id = ?""",
            (note.status, note.attempts, note.model_dump_json(), note.tenant_id, str(note.notification_id)))

    def finish_delivery(self, claim, error):
        with self._write(claim.tenant_id) as connection:
            current = self._one(connection, "lifecycle_notifications", "notification_id", claim.tenant_id, claim.notification_id, Notification)
            if current.attempts != claim.attempts or current.status != "delivering":
                raise BusinessConflict("This delivery claim expired.")
            note = current.model_copy(update={
                "status": "failed" if error else "delivered", "last_error": error, "updated_at": datetime.now(timezone.utc),
            })
            self._save_delivery(connection, note)
            self._audit(connection, note.tenant_id, "admin", "notification_delivery_attempt", str(note.notification_id))
            return note

    def prune(self, tenant, before):
        with self._write(tenant) as connection:
            counts = {}
            for table, identifier, condition in (
                ("lifecycle_readiness", "report_id", ""),
                ("lifecycle_notifications", "notification_id", " AND status IN ('delivered', 'failed')"),
            ):
                deleted = self._execute(connection, f"""DELETE FROM {table} WHERE tenant_id = ? AND {identifier} IN (
                    SELECT {identifier} FROM {table} WHERE tenant_id = ? AND created_at < ?{condition}
                    ORDER BY created_at, {identifier} LIMIT 100)""", (tenant, tenant, utc_timestamp(before)))
                counts[table] = deleted.rowcount
            self._audit(connection, tenant, "admin", "lifecycle_snapshots_pruned", utc_timestamp(before))
            return counts
