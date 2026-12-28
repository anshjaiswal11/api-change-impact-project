import json
import secrets
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic, sleep
from typing import Iterable, Iterator
from uuid import UUID

from .contract_diff import ResponseKey
from .migrate import MIGRATIONS, apply_migrations
from .models import (
    AffectedClassification, ConsumerEvidencePage, ConsumerEvidenceSnapshot, Evidence,
    FieldEvidenceEvent, HistoricalImpactReport, InteractionObservation, ReportMetadata, ReportPage,
    ResponseObservation, ScopedEvidence, utc_timestamp,
)


class EventIdConflict(ValueError):
    pass


class CredentialConflict(ValueError):
    pass


class EvidenceExpired(ValueError):
    pass


class ReportNotFound(LookupError):
    pass


class EvidenceStore:
    def __init__(self, path: Path, database_url: str | None = None):
        self.path = path
        self.database_url = database_url
        self._bound = None

    @contextmanager
    def provisioning_transaction(self):
        # Give the existing writers a short-lived store sharing a single transaction.
        with self._connection() as connection:
            self._lock_service_write(connection, "console:provision")
            yield self.bound(connection)

    def bound(self, connection) -> "EvidenceStore":
        scoped = EvidenceStore(self.path, self.database_url)
        scoped._bound = connection
        return scoped

    @contextmanager
    def _connection(self):
        if self._bound is not None:
            yield self._bound
        elif self.database_url:
            import psycopg

            with psycopg.connect(self.database_url, connect_timeout=8) as connection:
                yield connection
        else:
            with closing(sqlite3.connect(self.path, timeout=8)) as connection, connection:
                connection.execute("PRAGMA foreign_keys = ON")
                yield connection

    def _execute(self, connection, sql: str, parameters: tuple):
        if self.database_url:
            sql = sql.replace("?", "%s")
        return connection.execute(sql, parameters)

    def schema_ready(self) -> bool:
        """Check the migration ledger without running migrations or reading customer data."""
        with self._connection() as connection:
            rows = connection.execute("SELECT revision FROM schema_migrations ORDER BY revision")
            return [row[0] for row in rows] == list(range(1, len(MIGRATIONS) + 1))

    def initialize(self) -> int:
        if not self.database_url:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as connection:
            if self.database_url:
                connection.execute("SELECT pg_advisory_xact_lock(3119442810)")
            else:
                self._enable_wal(connection)
                connection.execute("BEGIN IMMEDIATE")
            return apply_migrations(connection, postgres=bool(self.database_url))

    @staticmethod
    def _enable_wal(connection: sqlite3.Connection) -> None:
        # Switching journal mode can fail immediately during simultaneous first starts.
        deadline = monotonic() + 8
        while True:
            try:
                mode = connection.execute("PRAGMA journal_mode").fetchone()[0]
                if mode != "wal":
                    mode = connection.execute("PRAGMA journal_mode = WAL").fetchone()[0]
                if mode == "wal":
                    return
            except sqlite3.OperationalError as exc:
                code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
                if code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or monotonic() >= deadline:
                    raise
            if monotonic() >= deadline:
                raise sqlite3.OperationalError("Could not enable SQLite write-ahead logging.")
            sleep(0.05)

    def _lock_service_write(self, connection, service_id: str) -> None:
        if self.database_url:
            connection.execute("SET LOCAL lock_timeout = '8s'")
            connection.execute("SET LOCAL statement_timeout = '15s'")
            self._execute(connection, "SELECT pg_advisory_xact_lock(311944281, hashtext(?))", (service_id,))
        elif self._bound is None:
            connection.execute("BEGIN IMMEDIATE")

    def _begin_read_snapshot(self, connection) -> None:
        if self.database_url:
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            connection.execute("SET LOCAL statement_timeout = '10s'")
        else:
            connection.execute("BEGIN")

    def register_credentials(self, service_id: str, ingest_digest: str, report_digest: str) -> bool:
        desired = {"ingest": ingest_digest, "report": report_digest}
        with self._connection() as connection:
            self._lock_service_write(connection, service_id)
            existing = self._execute(
                connection,
                """SELECT 1 FROM service_evidence_state WHERE service_id = ? AND has_evidence = 1
                   UNION ALL SELECT 1 FROM evidence WHERE service_id = ?
                   UNION ALL SELECT 1 FROM impact_reports WHERE service_id = ?
                   UNION ALL SELECT 1 FROM runtime_events WHERE service_id = ? LIMIT 1""",
                (service_id, service_id, service_id, service_id),
            ).fetchone()
            if existing:
                current = self._credential_digests(connection, service_id)
                if current == desired:
                    return False
                raise CredentialConflict

            inserted = 0
            for purpose, digest in desired.items():
                result = self._execute(
                    connection, """
                    INSERT INTO service_credentials (service_id, purpose, digest)
                    VALUES (?, ?, ?) ON CONFLICT DO NOTHING
                    """, (service_id, purpose, digest),
                )
                inserted += result.rowcount
            if self._credential_digests(connection, service_id) != desired:
                raise CredentialConflict
            return inserted > 0

    def _credential_digests(self, connection, service_id: str) -> dict[str, str]:
        rows = self._execute(
            connection,
            "SELECT purpose, digest FROM service_credentials WHERE service_id = ?",
            (service_id,),
        )
        return dict(rows)

    def matches_service_credential(self, service_id: str, purpose: str, digest: str) -> bool:
        with self._connection() as connection:
            row = self._execute(
                connection,
                "SELECT digest FROM service_credentials WHERE service_id = ? AND purpose = ?",
                (service_id, purpose),
            ).fetchone()
            stored = row[0] if row else "0" * 64
            return secrets.compare_digest(stored, digest) and row is not None

    def rotate_credentials(self, service_id: str, ingest_digest: str, report_digest: str) -> bool:
        desired = {"ingest": ingest_digest, "report": report_digest}
        with self._connection() as connection:
            self._lock_service_write(connection, service_id)
            existing = self._credential_digests(connection, service_id)
            if existing == desired:
                return False
            if len(existing) != 2 or set(existing.values()) & set(desired.values()):
                raise CredentialConflict
            self._execute(connection, "DELETE FROM service_credentials WHERE service_id = ?", (service_id,))
            for purpose, digest in desired.items():
                added = self._execute(
                    connection, """INSERT INTO service_credentials (service_id, purpose, digest)
                    VALUES (?, ?, ?) ON CONFLICT DO NOTHING""", (service_id, purpose, digest),
                )
                if not added.rowcount:
                    raise CredentialConflict
            return True

    def revoke_credentials(self, service_id: str) -> bool:
        with self._connection() as connection:
            self._lock_service_write(connection, service_id)
            result = self._execute(
                connection, "DELETE FROM service_credentials WHERE service_id = ?", (service_id,),
            )
            return result.rowcount > 0

    def save(self, service_id: str, events: Iterable[Evidence | FieldEvidenceEvent]) -> int:
        inserted = 0
        with self._connection() as connection:
            self._lock_service_write(connection, service_id)
            _, retained_since = self._evidence_state(connection, service_id)
            for event in events:
                observed_at = utc_timestamp(event.observed_at)
                if retained_since is not None and observed_at < retained_since:
                    raise EvidenceExpired("Evidence predates this service's retention cutoff.")
                data = event.model_dump(
                    mode="json", exclude={"event_id", "method", "path_template", "status_code"}
                )
                data["observed_at"] = observed_at
                if isinstance(event, ResponseObservation):
                    data["fields"] = sorted(set(event.fields))
                elif isinstance(event, InteractionObservation):
                    for direction in ("request_fields", "response_fields"):
                        if data[direction] is not None:
                            canonical = {(item["path"], tuple(sorted(item["array_positions"]))) for item in data[direction]}
                            data[direction] = [{"path": path, "array_positions": positions} for path, positions in sorted(canonical)]
                elif isinstance(event, ScopedEvidence):
                    data["field"]["array_positions"].sort()
                payload = json.dumps(data, sort_keys=True, separators=(",", ":"))
                keys = (event.method, event.path_template, event.status_code, observed_at, payload)
                result = self._execute(
                    connection,
                    """
                    INSERT INTO evidence (
                        service_id, event_id, method, path_template, status_code, observed_at, event_json
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (service_id, event_id) DO NOTHING
                    """,
                    (service_id, str(event.event_id), *keys),
                )
                if result.rowcount:
                    inserted += 1
                    continue

                previous = self._execute(
                    connection,
                    """
                    SELECT method, path_template, status_code, observed_at, event_json
                    FROM evidence WHERE service_id = ? AND event_id = ?
                    """,
                    (service_id, str(event.event_id)),
                ).fetchone()
                if previous != keys:
                    raise EventIdConflict("An event ID already belongs to different evidence in this service.")
            if inserted:
                self._execute(
                    connection,
                    """INSERT INTO service_evidence_state (service_id, has_evidence, last_ingested_at)
                        VALUES (?, 1, ?)
                        ON CONFLICT (service_id) DO UPDATE SET has_evidence = 1, last_ingested_at =
                        CASE WHEN service_evidence_state.last_ingested_at > excluded.last_ingested_at
                            THEN service_evidence_state.last_ingested_at ELSE excluded.last_ingested_at END""",
                    (service_id, utc_timestamp(datetime.now(timezone.utc))),
                )
        return inserted

    def _evidence_state(self, connection, service_id: str) -> tuple[str | None, str | None]:
        return self._execute(
            connection, "SELECT last_ingested_at, retained_since FROM service_evidence_state WHERE service_id = ?",
            (service_id,),
        ).fetchone() or (None, None)

    def read_window(
        self, service_id: str, responses: Iterable[ResponseKey], start: str, end: str
    ) -> Iterator[tuple[ResponseKey, dict]]:
        with self._connection() as connection:
            self._begin_read_snapshot(connection)
            _, retained_since = self._evidence_state(connection, service_id)
            start = max(start, retained_since or start)
            for response in responses:
                rows = self._stream(
                    connection,
                    """
                    SELECT e.event_json FROM evidence e
                    JOIN evidence_context c ON e.service_id = c.service_id AND e.event_id = c.event_id
                    WHERE e.service_id = ? AND e.method = ? AND e.path_template = ? AND e.status_code = ?
                        AND e.observed_at BETWEEN ? AND ? AND c.environment = 'legacy'
                    """,
                    (service_id, *response, start, end),
                )
                for (payload,) in rows:
                    yield response, json.loads(payload)

    @contextmanager
    def analysis_evidence(
        self, service_id: str, operations: list[tuple[str, str]], start: datetime, end: datetime,
        environment: str = "legacy",
    ):
        with self._connection() as connection:
            self._begin_read_snapshot(connection)
            if not self.database_url:
                deadline = monotonic() + 10
                connection.set_progress_handler(lambda: monotonic() > deadline, 10_000)
            ingested_at, retained_since = self._evidence_state(connection, service_id)
            cutoff = retained_since or ""
            end_at = utc_timestamp(end)
            total, observed = self._execute(
                connection,
                """SELECT COUNT(DISTINCT consumer_id),
                    COUNT(DISTINCT CASE WHEN observed_at >= ? THEN consumer_id END) FROM evidence_context
                    WHERE service_id = ? AND environment = ? AND observed_at BETWEEN ? AND ?""",
                (utc_timestamp(start), service_id, environment, cutoff, end_at),
            ).fetchone()
            rows = self._operation_events(connection, service_id, operations, cutoff, end_at, environment)
            with closing(rows):
                yield total, observed, datetime.fromisoformat(ingested_at) if ingested_at else None, rows

    def _operation_events(
        self, connection, service_id: str, operations: list[tuple[str, str]], cutoff: str, end: str, environment: str,
    ) -> Iterator[tuple[str, str, int, dict]]:
        for method, path in operations:
            for _, _, _, status, event in self._context_events(
                connection, service_id, cutoff, end, environment=environment, method=method, path=path,
            ):
                yield method, path, status, event

    @contextmanager
    def intelligence_events(
        self, service_id: str, end: datetime, *, environment: str | None = None, consumer: str | None = None,
        method: str | None = None, path: str | None = None,
    ):
        with self._connection() as connection:
            self._begin_read_snapshot(connection)
            if not self.database_url:
                deadline = monotonic() + 10
                connection.set_progress_handler(lambda: monotonic() > deadline, 10_000)
            _, cutoff = self._evidence_state(connection, service_id)
            rows = self._context_events(
                connection, service_id, cutoff or "", utc_timestamp(end),
                environment=environment, consumer=consumer, method=method, path=path,
            )
            with closing(rows):
                yield rows

    def _context_events(
        self, connection, service_id: str, cutoff: str, end: str, *, environment: str | None,
        consumer: str | None = None, method: str | None = None, path: str | None = None,
    ) -> Iterator[tuple[str, str, str, int, dict]]:
        sql = """SELECT c.environment, c.method, c.path_template, e.status_code, e.event_json
            FROM evidence_context c JOIN evidence e ON e.service_id = c.service_id AND e.event_id = c.event_id
            WHERE c.service_id = ? AND c.observed_at BETWEEN ? AND ?"""
        parameters = [service_id, cutoff, end]
        for column, value in (("environment", environment), ("consumer_id", consumer), ("method", method), ("path_template", path)):
            if value is not None:
                sql += f" AND c.{column} = ?"
                parameters.append(value)
        for env, verb, route, status, payload in self._stream(connection, sql, tuple(parameters)):
            yield env, verb, route, status, json.loads(payload)

    def _stream(self, connection, sql: str, parameters: tuple) -> Iterator[tuple]:
        if self.database_url:
            with connection.cursor(name="impact_evidence") as cursor:
                cursor.execute(sql.replace("?", "%s"), parameters)
                yield from cursor
        else:
            yield from self._execute(connection, sql, parameters)

    def expire_evidence(self, service_id: str, cutoff: datetime) -> tuple[int, str]:
        with self._connection() as connection:
            self._lock_service_write(connection, service_id)
            _, prior = self._evidence_state(connection, service_id)
            effective = max(utc_timestamp(cutoff), prior or "")
            self._execute(
                connection,
                """INSERT INTO service_evidence_state (service_id, has_evidence, retained_since)
                    VALUES (?, CASE WHEN EXISTS (SELECT 1 FROM evidence WHERE service_id = ?) THEN 1 ELSE 0 END, ?)
                    ON CONFLICT (service_id) DO UPDATE SET retained_since = excluded.retained_since,
                    has_evidence = CASE WHEN excluded.has_evidence = 1 THEN 1 ELSE service_evidence_state.has_evidence END""",
                (service_id, service_id, effective),
            )
            result = self._execute(
                connection,
                """DELETE FROM evidence WHERE service_id = ? AND event_id IN (
                    SELECT event_id FROM evidence WHERE service_id = ? AND observed_at < ?
                    ORDER BY observed_at, event_id LIMIT 1000
                )""",
                (service_id, service_id, effective),
            )
            return result.rowcount, effective

    def save_report(
        self, report: HistoricalImpactReport, consumers: dict[str, list[ConsumerEvidenceSnapshot]],
    ) -> None:
        service_id, report_id = report.service_id, str(report.report_id)
        with self._connection() as connection:
            self._execute(
                connection,
                """INSERT INTO impact_reports (
                        service_id, report_id, analyzed_at, schema_version, metadata_json, report_json
                   ) VALUES (?, ?, ?, ?, ?, ?)""",
                (service_id, report_id, utc_timestamp(report.analyzed_at), report.schema_version,
                 report.model_dump_json(exclude={"findings", "compatibility_rules", "operations"}), report.model_dump_json()),
            )
            rows = (
                (service_id, report_id, change_id, consumer.consumer_id, consumer.classification,
                 consumer.model_dump_json())
                for change_id, cohort in consumers.items() for consumer in cohort
            )
            sql = """INSERT INTO impact_report_consumers
                (service_id, report_id, change_id, consumer_id, classification, snapshot_json) VALUES (?, ?, ?, ?, ?, ?)"""
            with closing(connection.cursor()) as cursor:
                cursor.executemany(sql.replace("?", "%s") if self.database_url else sql, rows)

    def get_report(self, service_id: str, report_id: UUID) -> HistoricalImpactReport:
        with self._connection() as connection:
            row = self._execute(
                connection, "SELECT report_json FROM impact_reports WHERE service_id = ? AND report_id = ?",
                (service_id, str(report_id)),
            ).fetchone()
            if row is None:
                raise ReportNotFound
            return HistoricalImpactReport.model_validate_json(row[0])

    def list_reports(self, service_id: str, limit: int, before: UUID | None) -> ReportPage:
        with self._connection() as connection:
            sql = "SELECT metadata_json FROM impact_reports WHERE service_id = ?"
            parameters = (service_id,)
            if before:
                row = self._execute(
                    connection, "SELECT analyzed_at FROM impact_reports WHERE service_id = ? AND report_id = ?",
                    (service_id, str(before)),
                ).fetchone()
                if row is None:
                    raise ReportNotFound
                sql += " AND (analyzed_at, report_id) < (?, ?)"
                parameters += (row[0], str(before))
            rows = self._execute(
                connection, sql + " ORDER BY analyzed_at DESC, report_id DESC LIMIT ?", (*parameters, limit + 1),
            ).fetchall()
        reports = [ReportMetadata.model_validate_json(payload) for (payload,) in rows[:limit]]
        return ReportPage(reports=reports, next_report_id=reports[-1].report_id if len(rows) > limit else None)

    def list_report_consumers(
        self, service_id: str, report_id: UUID, change_id: str, limit: int, after: str | None,
    ) -> ConsumerEvidencePage:
        report = self.get_report(service_id, report_id)
        if all(finding.change.change_id != change_id for finding in report.findings):
            raise ReportNotFound
        with self._connection() as connection:
            rows = self._execute(
                connection,
                """SELECT snapshot_json FROM impact_report_consumers
                   WHERE service_id = ? AND report_id = ? AND change_id = ? AND consumer_id > ?
                   ORDER BY consumer_id LIMIT ?""",
                (service_id, str(report_id), change_id, after or "", limit + 1),
            ).fetchall()
        consumers = [ConsumerEvidenceSnapshot.model_validate_json(payload) for (payload,) in rows[:limit]]
        return ConsumerEvidencePage(
            consumers=consumers, next_consumer_id=consumers[-1].consumer_id if len(rows) > limit else None,
        )

    def affected_consumers(self, service_id: str, report_id: UUID) -> dict[str, dict[str, AffectedClassification]]:
        affected: dict[str, dict[str, AffectedClassification]] = {}
        with self._connection() as connection:
            rows = self._execute(
                connection,
                """SELECT change_id, consumer_id, classification FROM impact_report_consumers
                   WHERE service_id = ? AND report_id = ? AND classification IN
                   ('observed_in_response', 'observed_in_request', 'confirmed_dependency')""", (service_id, str(report_id)),
            )
            for change_id, consumer_id, classification in rows:
                affected.setdefault(change_id, {})[consumer_id] = classification
        return affected
