import argparse
import os
from pathlib import Path


BASE_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS evidence (
        service_id TEXT NOT NULL,
        event_id TEXT NOT NULL,
        method TEXT NOT NULL,
        path_template TEXT NOT NULL,
        status_code INTEGER NOT NULL,
        observed_at TEXT NOT NULL,
        event_json TEXT NOT NULL,
        PRIMARY KEY (service_id, event_id)
    )""",
    """CREATE INDEX IF NOT EXISTS evidence_response_window
        ON evidence (service_id, method, path_template, status_code, observed_at)""",
    """CREATE TABLE IF NOT EXISTS service_credentials (
        service_id TEXT NOT NULL,
        purpose TEXT NOT NULL CHECK (purpose IN ('ingest', 'report')),
        digest TEXT NOT NULL UNIQUE,
        PRIMARY KEY (service_id, purpose)
    )""",
)

REPORT_HISTORY = (
    """CREATE TABLE impact_reports (
        service_id TEXT NOT NULL,
        report_id TEXT NOT NULL,
        analyzed_at TEXT NOT NULL,
        schema_version INTEGER NOT NULL,
        metadata_json TEXT NOT NULL,
        report_json TEXT NOT NULL,
        PRIMARY KEY (service_id, report_id)
    )""",
    """CREATE INDEX impact_reports_service_time
        ON impact_reports (service_id, analyzed_at DESC, report_id DESC)""",
    """CREATE TABLE impact_report_consumers (
        service_id TEXT NOT NULL,
        report_id TEXT NOT NULL,
        change_id TEXT NOT NULL,
        consumer_id TEXT NOT NULL,
        classification TEXT NOT NULL CHECK (classification IN (
            'confirmed_dependency', 'observed_in_response', 'unknown', 'not_observed'
        )),
        snapshot_json TEXT NOT NULL,
        PRIMARY KEY (service_id, report_id, change_id, consumer_id),
        FOREIGN KEY (service_id, report_id) REFERENCES impact_reports (service_id, report_id)
    )""",
    """CREATE TABLE service_evidence_state (
        service_id TEXT PRIMARY KEY,
        has_evidence INTEGER NOT NULL CHECK (has_evidence IN (0, 1)),
        last_ingested_at TEXT,
        retained_since TEXT
    )""",
    """INSERT INTO service_evidence_state (service_id, has_evidence)
        SELECT DISTINCT service_id, 1 FROM evidence""",
    """CREATE INDEX evidence_service_time ON evidence (service_id, observed_at)""",
    """CREATE INDEX evidence_operation_time ON evidence (service_id, method, path_template, observed_at)""",
)

FIELD_INTELLIGENCE = (
    """CREATE TABLE evidence_context (
        service_id TEXT NOT NULL, event_id TEXT NOT NULL, environment TEXT NOT NULL,
        consumer_id TEXT NOT NULL, method TEXT NOT NULL, path_template TEXT NOT NULL,
        observed_at TEXT NOT NULL,
        PRIMARY KEY (service_id, event_id),
        FOREIGN KEY (service_id, event_id) REFERENCES evidence (service_id, event_id) ON DELETE CASCADE
    )""",
    """CREATE INDEX evidence_context_operation
        ON evidence_context (service_id, method, path_template, environment, observed_at)""",
    """CREATE INDEX evidence_context_consumer
        ON evidence_context (service_id, consumer_id, environment, observed_at)""",
    """CREATE INDEX evidence_context_window
        ON evidence_context (service_id, environment, observed_at)""",
    """CREATE TABLE impact_report_consumers_v3 (
        service_id TEXT NOT NULL, report_id TEXT NOT NULL, change_id TEXT NOT NULL,
        consumer_id TEXT NOT NULL, classification TEXT NOT NULL CHECK (classification IN (
            'confirmed_dependency', 'observed_in_response', 'observed_in_request', 'unknown', 'not_observed'
        )),
        snapshot_json TEXT NOT NULL,
        PRIMARY KEY (service_id, report_id, change_id, consumer_id),
        FOREIGN KEY (service_id, report_id) REFERENCES impact_reports (service_id, report_id)
    )""",
    """INSERT INTO impact_report_consumers_v3 SELECT * FROM impact_report_consumers""",
    """DROP TABLE impact_report_consumers""",
    """ALTER TABLE impact_report_consumers_v3 RENAME TO impact_report_consumers""",
)

MIGRATIONS = (BASE_SCHEMA, REPORT_HISTORY, FIELD_INTELLIGENCE)


def _index_evidence(connection, postgres: bool) -> None:
    if postgres:
        connection.execute("""
            CREATE FUNCTION impact_index_evidence_context() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                INSERT INTO evidence_context
                    (service_id, event_id, environment, consumer_id, method, path_template, observed_at)
                VALUES (NEW.service_id, NEW.event_id, COALESCE(NEW.event_json::jsonb ->> 'environment', 'legacy'),
                        NEW.event_json::jsonb ->> 'consumer_id', NEW.method, NEW.path_template, NEW.observed_at);
                RETURN NEW;
            END;
            $$
        """)
        connection.execute("""CREATE TRIGGER impact_project_evidence AFTER INSERT ON evidence
                              FOR EACH ROW EXECUTE FUNCTION impact_index_evidence_context()""")
        consumer = "event_json::jsonb ->> 'consumer_id'"
    else:
        connection.execute("""
            CREATE TRIGGER impact_project_evidence AFTER INSERT ON evidence FOR EACH ROW
            BEGIN
                INSERT INTO evidence_context
                    (service_id, event_id, environment, consumer_id, method, path_template, observed_at)
                VALUES (NEW.service_id, NEW.event_id, COALESCE(json_extract(NEW.event_json, '$.environment'), 'legacy'),
                        json_extract(NEW.event_json, '$.consumer_id'), NEW.method, NEW.path_template, NEW.observed_at);
            END
        """)
        consumer = "json_extract(event_json, '$.consumer_id')"
    connection.execute(
        f"""INSERT INTO evidence_context
            SELECT service_id, event_id, 'legacy', {consumer}, method, path_template, observed_at
            FROM evidence"""
    )


def apply_migrations(connection, *, postgres: bool = False) -> int:
    """Apply numbered forward migrations inside the caller's locked transaction."""
    connection.execute("CREATE TABLE IF NOT EXISTS schema_migrations (revision INTEGER PRIMARY KEY)")
    applied = {row[0] for row in connection.execute("SELECT revision FROM schema_migrations")}
    if applied != set(range(1, max(applied, default=0) + 1)) or any(
        revision > len(MIGRATIONS) for revision in applied
    ):
        raise RuntimeError("The database migration history is incompatible with this application.")
    for revision, statements in enumerate(MIGRATIONS, 1):
        if revision not in applied:
            for statement in statements:
                connection.execute(statement)
            if revision == 3:
                _index_evidence(connection, postgres)
            connection.execute(f"INSERT INTO schema_migrations (revision) VALUES ({revision})")
    return len(MIGRATIONS)


def main() -> None:
    from .store import EvidenceStore

    parser = argparse.ArgumentParser(description="Apply forward API Impact database migrations.")
    parser.add_argument("--sqlite-path", type=Path, default=None, help="Use an explicit SQLite file.")
    options = parser.parse_args()
    url = None if options.sqlite_path else (
        os.environ.get("API_IMPACT_DATABASE_URL") or os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL")
    )
    path = options.sqlite_path or Path(os.environ.get("API_IMPACT_DB", "data/evidence.sqlite3"))
    if os.environ.get("VERCEL") == "1" and not url and not options.sqlite_path:
        parser.error("Set a persistent PostgreSQL URL for a Vercel deployment.")
    revision = EvidenceStore(path, url).initialize()
    print(f"Database is at revision {revision}.")


if __name__ == "__main__":
    main()
