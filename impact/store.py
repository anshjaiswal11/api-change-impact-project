import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Iterable, Iterator

from .contract_diff import ResponseKey
from .models import Evidence, ResponseObservation, utc_timestamp


class EventIdConflict(ValueError):
    pass


class CredentialConflict(ValueError):
    pass


class EvidenceStore:
    def __init__(self, path: Path, database_url: str | None = None):
        self.path = path
        self.database_url = database_url

    @contextmanager
    def _connection(self):
        if self.database_url:
            import psycopg

            with psycopg.connect(self.database_url, connect_timeout=8) as connection:
                yield connection
        else:
            with closing(sqlite3.connect(self.path)) as connection, connection:
                yield connection

    def _execute(self, connection, sql: str, parameters: tuple):
        if self.database_url:
            sql = sql.replace("?", "%s")
        return connection.execute(sql, parameters)

    def initialize(self) -> None:
        if not self.database_url:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as connection:
            if self.database_url:
                connection.execute("SELECT pg_advisory_xact_lock(3119442810)")
            else:
                connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS evidence (
                    service_id TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    method TEXT NOT NULL,
                    path_template TEXT NOT NULL,
                    status_code INTEGER NOT NULL,
                    observed_at TEXT NOT NULL,
                    event_json TEXT NOT NULL,
                    PRIMARY KEY (service_id, event_id)
                )
            """)
            connection.execute("""
                CREATE INDEX IF NOT EXISTS evidence_response_window
                    ON evidence (service_id, method, path_template, status_code, observed_at)
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS service_credentials (
                    service_id TEXT NOT NULL,
                    purpose TEXT NOT NULL CHECK (purpose IN ('ingest', 'report')),
                    digest TEXT NOT NULL UNIQUE,
                    PRIMARY KEY (service_id, purpose)
                )
            """)

    def register_credentials(self, service_id: str, ingest_digest: str, report_digest: str) -> bool:
        desired = {"ingest": ingest_digest, "report": report_digest}
        with self._connection() as connection:
            existing = self._execute(
                connection,
                "SELECT 1 FROM evidence WHERE service_id = ? LIMIT 1",
                (service_id,),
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
                "SELECT 1 FROM service_credentials WHERE service_id = ? AND purpose = ? AND digest = ?",
                (service_id, purpose, digest),
            ).fetchone()
            return row is not None

    def revoke_credentials(self, service_id: str) -> bool:
        with self._connection() as connection:
            result = self._execute(
                connection, "DELETE FROM service_credentials WHERE service_id = ?", (service_id,),
            )
            return result.rowcount > 0

    def save(self, service_id: str, events: list[Evidence]) -> int:
        inserted = 0
        with self._connection() as connection:
            for event in events:
                observed_at = utc_timestamp(event.observed_at)
                data = event.model_dump(
                    mode="json", exclude={"event_id", "method", "path_template", "status_code"}
                )
                data["observed_at"] = observed_at
                if isinstance(event, ResponseObservation):
                    data["fields"] = sorted(set(event.fields))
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
        return inserted

    def read_window(
        self, service_id: str, responses: Iterable[ResponseKey], start: str, end: str
    ) -> Iterator[tuple[ResponseKey, dict]]:
        with self._connection() as connection:
            if self.database_url:
                connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            else:
                connection.execute("BEGIN")
            for response in responses:
                rows = self._execute(
                    connection,
                    """
                    SELECT event_json FROM evidence
                    WHERE service_id = ? AND method = ? AND path_template = ? AND status_code = ?
                        AND observed_at BETWEEN ? AND ?
                    """,
                    (service_id, *response, start, end),
                )
                for (payload,) in rows:
                    yield response, json.loads(payload)
