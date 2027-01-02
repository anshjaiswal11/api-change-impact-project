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

BUSINESS_INTELLIGENCE = (
    """CREATE TABLE business_tenants (tenant_id TEXT PRIMARY KEY, created_at TEXT NOT NULL)""",
    """CREATE TABLE business_credentials (
        tenant_id TEXT NOT NULL REFERENCES business_tenants(tenant_id),
        role TEXT NOT NULL CHECK (role IN ('admin', 'reader')), digest TEXT NOT NULL UNIQUE,
        PRIMARY KEY (tenant_id, role)
    )""",
    """CREATE TABLE business_services (
        service_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES business_tenants(tenant_id),
        UNIQUE (tenant_id, service_id)
    )""",
    """CREATE TABLE business_accounts (
        tenant_id TEXT NOT NULL REFERENCES business_tenants(tenant_id),
        customer_id TEXT NOT NULL, external_crm_id TEXT, status TEXT NOT NULL, segment TEXT NOT NULL,
        currency TEXT, account_json TEXT NOT NULL, PRIMARY KEY (tenant_id, customer_id),
        UNIQUE (tenant_id, external_crm_id)
    )""",
    """CREATE TABLE business_consumer_mappings (
        tenant_id TEXT NOT NULL, service_id TEXT NOT NULL, environment TEXT NOT NULL,
        consumer_id TEXT NOT NULL, customer_id TEXT NOT NULL, mapping_json TEXT NOT NULL,
        PRIMARY KEY (tenant_id, service_id, environment, consumer_id),
        FOREIGN KEY (tenant_id, service_id) REFERENCES business_services(tenant_id, service_id),
        FOREIGN KEY (tenant_id, customer_id) REFERENCES business_accounts(tenant_id, customer_id)
    )""",
    """CREATE INDEX business_mappings_customer
        ON business_consumer_mappings (tenant_id, customer_id, service_id, environment, consumer_id)""",
    """CREATE TABLE business_reports (
        tenant_id TEXT NOT NULL, report_id TEXT NOT NULL, service_id TEXT NOT NULL, environment TEXT NOT NULL,
        created_at TEXT NOT NULL,
        header_json TEXT NOT NULL, report_json TEXT NOT NULL, PRIMARY KEY (tenant_id, report_id),
        FOREIGN KEY (tenant_id, service_id) REFERENCES business_services(tenant_id, service_id)
    )""",
    """CREATE INDEX business_reports_recent ON business_reports (tenant_id, created_at DESC, report_id DESC)""",
    """CREATE INDEX business_reports_service ON business_reports (tenant_id, service_id, created_at DESC, report_id DESC)""",
    """CREATE INDEX business_reports_scope ON business_reports
        (tenant_id, service_id, environment, created_at DESC, report_id DESC)""",
    """CREATE TABLE business_report_accounts (
        tenant_id TEXT NOT NULL, customer_id TEXT NOT NULL, report_id TEXT NOT NULL,
        service_id TEXT NOT NULL, created_at TEXT NOT NULL, position INTEGER NOT NULL,
        exposure TEXT NOT NULL, priority TEXT NOT NULL, impact_json TEXT NOT NULL,
        PRIMARY KEY (tenant_id, customer_id, report_id),
        FOREIGN KEY (tenant_id, report_id) REFERENCES business_reports(tenant_id, report_id) ON DELETE CASCADE
    )""",
    """CREATE INDEX business_report_accounts_recent
        ON business_report_accounts (tenant_id, customer_id, created_at DESC, report_id DESC)""",
    """CREATE UNIQUE INDEX business_report_accounts_report ON business_report_accounts (tenant_id, report_id, position)""",
    """CREATE TABLE business_audit (
        tenant_id TEXT NOT NULL REFERENCES business_tenants(tenant_id), event_id TEXT NOT NULL,
        occurred_at TEXT NOT NULL, event_json TEXT NOT NULL, PRIMARY KEY (tenant_id, event_id)
    )""",
    """CREATE INDEX business_audit_recent ON business_audit (tenant_id, occurred_at DESC, event_id DESC)""",
)

LIFECYCLE_INTELLIGENCE = (
    """CREATE TABLE lifecycle_records (
        tenant_id TEXT NOT NULL, deprecation_id TEXT NOT NULL, service_id TEXT NOT NULL, environment TEXT NOT NULL,
        component_key TEXT NOT NULL, status TEXT NOT NULL, sunset_on TEXT, plan_deadline TEXT,
        record_json TEXT NOT NULL, PRIMARY KEY (tenant_id, deprecation_id),
        UNIQUE (tenant_id, service_id, environment, component_key),
        FOREIGN KEY (tenant_id, service_id) REFERENCES business_services(tenant_id, service_id)
    )""",
    """CREATE INDEX lifecycle_service ON lifecycle_records (tenant_id, service_id, status, deprecation_id)""",
    """CREATE TABLE lifecycle_migrations (
        tenant_id TEXT NOT NULL, migration_id TEXT NOT NULL, deprecation_id TEXT NOT NULL,
        consumer_id TEXT NOT NULL, customer_id TEXT, status TEXT NOT NULL, target_on TEXT,
        record_json TEXT NOT NULL, PRIMARY KEY (tenant_id, migration_id),
        UNIQUE (tenant_id, deprecation_id, consumer_id),
        FOREIGN KEY (tenant_id, deprecation_id) REFERENCES lifecycle_records(tenant_id, deprecation_id),
        FOREIGN KEY (tenant_id, customer_id) REFERENCES business_accounts(tenant_id, customer_id)
    )""",
    """CREATE INDEX lifecycle_migration_customer ON lifecycle_migrations (tenant_id, customer_id, status, migration_id)""",
    """CREATE TABLE lifecycle_history (
        tenant_id TEXT NOT NULL REFERENCES business_tenants(tenant_id), object_id TEXT NOT NULL,
        event_id TEXT NOT NULL, event_key TEXT NOT NULL, occurred_at TEXT NOT NULL, event_json TEXT NOT NULL,
        PRIMARY KEY (tenant_id, event_id), UNIQUE (tenant_id, object_id, event_key)
    )""",
    """CREATE INDEX lifecycle_history_object ON lifecycle_history (tenant_id, object_id, occurred_at DESC, event_id DESC)""",
    """CREATE TABLE lifecycle_readiness (
        tenant_id TEXT NOT NULL, report_id TEXT NOT NULL, deprecation_id TEXT NOT NULL,
        created_at TEXT NOT NULL, status TEXT NOT NULL, summary_json TEXT NOT NULL, report_json TEXT NOT NULL,
        PRIMARY KEY (tenant_id, report_id),
        FOREIGN KEY (tenant_id, deprecation_id) REFERENCES lifecycle_records(tenant_id, deprecation_id)
    )""",
    """CREATE INDEX lifecycle_readiness_recent ON lifecycle_readiness (tenant_id, deprecation_id, created_at DESC, report_id DESC)""",
    """CREATE TABLE lifecycle_notification_settings (
        tenant_id TEXT PRIMARY KEY REFERENCES business_tenants(tenant_id), settings_json TEXT NOT NULL
    )""",
    """CREATE TABLE lifecycle_notifications (
        tenant_id TEXT NOT NULL, notification_id TEXT NOT NULL, deprecation_id TEXT NOT NULL, dedupe_key TEXT NOT NULL,
        status TEXT NOT NULL, attempts INTEGER NOT NULL, created_at TEXT NOT NULL, record_json TEXT NOT NULL,
        PRIMARY KEY (tenant_id, notification_id), UNIQUE (tenant_id, dedupe_key),
        FOREIGN KEY (tenant_id, deprecation_id) REFERENCES lifecycle_records(tenant_id, deprecation_id)
    )""",
    """CREATE INDEX lifecycle_notification_status ON lifecycle_notifications (tenant_id, status, notification_id)""",
)

RUNTIME_HEALTH = (
    """CREATE TABLE runtime_ingestion_limits (
        service_id TEXT PRIMARY KEY, minute INTEGER NOT NULL, requests INTEGER NOT NULL
    )""",
    """CREATE TABLE runtime_events (
        service_id TEXT NOT NULL, event_id TEXT NOT NULL, environment TEXT NOT NULL, observed_at TEXT NOT NULL,
        method TEXT NOT NULL, path_template TEXT NOT NULL, api_version TEXT, consumer_id TEXT,
        status_code INTEGER, duration_ms DOUBLE PRECISION NOT NULL, error TEXT, sample_rate DOUBLE PRECISION NOT NULL,
        PRIMARY KEY (service_id, event_id)
    )""",
    "CREATE INDEX runtime_time ON runtime_events(service_id, environment, observed_at)",
    "CREATE INDEX runtime_route ON runtime_events(service_id, environment, path_template, method, observed_at)",
    "CREATE INDEX runtime_consumer ON runtime_events(service_id, environment, consumer_id, observed_at)",
    """CREATE TABLE runtime_policies (
        tenant_id TEXT NOT NULL, service_id TEXT NOT NULL, environment TEXT NOT NULL,
        policy_json TEXT NOT NULL, retained_since TEXT, PRIMARY KEY (tenant_id, service_id, environment),
        FOREIGN KEY (tenant_id, service_id) REFERENCES business_services(tenant_id, service_id)
    )""",
    """CREATE TABLE runtime_records (
        tenant_id TEXT NOT NULL, service_id TEXT NOT NULL, environment TEXT NOT NULL,
        kind TEXT NOT NULL, record_id TEXT NOT NULL, group_key TEXT, status TEXT NOT NULL,
        updated_at TEXT NOT NULL, record_json TEXT NOT NULL,
        PRIMARY KEY (tenant_id, service_id, environment, kind, record_id),
        FOREIGN KEY (tenant_id, service_id) REFERENCES business_services(tenant_id, service_id)
    )""",
    """CREATE INDEX runtime_recent ON runtime_records
        (tenant_id, service_id, environment, kind, updated_at DESC, record_id)""",
    """CREATE INDEX runtime_group ON runtime_records
        (tenant_id, service_id, environment, kind, group_key, updated_at DESC)""",
    """CREATE UNIQUE INDEX runtime_open ON runtime_records
        (tenant_id, service_id, environment, kind, group_key)
        WHERE kind IN ('anomaly', 'alert') AND status <> 'resolved'""",
)

CONSOLE_WORKSPACES = (
    """CREATE TABLE console_workspaces (
        handle TEXT PRIMARY KEY, tenant_id TEXT UNIQUE NOT NULL, service_id TEXT UNIQUE NOT NULL,
        salt TEXT NOT NULL, demo INTEGER NOT NULL, created_at TEXT NOT NULL,
        FOREIGN KEY (tenant_id, service_id) REFERENCES business_services(tenant_id, service_id)
    )""",
    """CREATE TABLE console_limits (
        bucket TEXT PRIMARY KEY, expires INTEGER NOT NULL, hits INTEGER NOT NULL
    )""",
    "CREATE INDEX console_limits_expiry ON console_limits (expires)",
)

RELEASE_REVIEWS = (
    "ALTER TABLE github_jobs ADD COLUMN review_id TEXT",
    "ALTER TABLE github_jobs ADD COLUMN merge_review_id TEXT",
    "ALTER TABLE github_jobs ADD COLUMN merge_state TEXT",
    "ALTER TABLE github_jobs ADD COLUMN merge_delivery TEXT",
    """CREATE TABLE review_rules (
        bundle_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, service_id TEXT NOT NULL, environment TEXT NOT NULL,
        revision TEXT NOT NULL, baseline_digest TEXT NOT NULL, candidate_digest TEXT NOT NULL,
        report_id TEXT NOT NULL, issued_at TEXT NOT NULL, rules_json TEXT NOT NULL,
        FOREIGN KEY (tenant_id, service_id) REFERENCES business_services(tenant_id, service_id),
        FOREIGN KEY (service_id, report_id) REFERENCES impact_reports(service_id, report_id)
    )""",
    """CREATE INDEX review_revision ON review_rules
       (tenant_id, service_id, environment, revision, baseline_digest, candidate_digest, issued_at)""",
    """CREATE TABLE review_counts (
        service_id TEXT NOT NULL, event_id TEXT NOT NULL, bundle_id TEXT NOT NULL REFERENCES review_rules(bundle_id),
        minute TEXT NOT NULL, counts_json TEXT NOT NULL, PRIMARY KEY (service_id, event_id)
    )""",
    "CREATE INDEX review_buckets ON review_counts(bundle_id, minute)",
    """CREATE TABLE release_reviews (
        tenant_id TEXT NOT NULL, review_id TEXT NOT NULL, technical_id TEXT NOT NULL,
        snapshot TEXT NOT NULL, PRIMARY KEY (tenant_id, review_id),
        FOREIGN KEY (tenant_id, review_id) REFERENCES business_reports(tenant_id, report_id) ON DELETE CASCADE
    )""",
    "CREATE INDEX release_source ON release_reviews(tenant_id, technical_id)",
    """CREATE TABLE partner_tasks (
        tenant_id TEXT NOT NULL, task_id TEXT NOT NULL, review_id TEXT NOT NULL, consumer_id TEXT NOT NULL,
        change_id TEXT NOT NULL, task_json TEXT NOT NULL, PRIMARY KEY(tenant_id, task_id),
        UNIQUE (tenant_id, review_id, consumer_id, change_id),
        FOREIGN KEY (tenant_id, review_id) REFERENCES release_reviews(tenant_id, review_id) ON DELETE CASCADE
    )""",
    """CREATE TABLE partner_keys (
        tenant_id TEXT NOT NULL, task_id TEXT NOT NULL, key_id TEXT NOT NULL, digest TEXT NOT NULL UNIQUE,
        purpose TEXT NOT NULL, expires_at TEXT NOT NULL, PRIMARY KEY (tenant_id, key_id),
        FOREIGN KEY (tenant_id, task_id) REFERENCES partner_tasks(tenant_id, task_id) ON DELETE CASCADE
    )""",
    """CREATE TABLE partner_tests (
        tenant_id TEXT NOT NULL, task_id TEXT NOT NULL, test_id TEXT NOT NULL, key_id TEXT NOT NULL,
        observed_at TEXT NOT NULL, result_json TEXT NOT NULL, PRIMARY KEY(tenant_id, test_id),
        FOREIGN KEY (tenant_id, task_id) REFERENCES partner_tasks(tenant_id, task_id) ON DELETE CASCADE
    )""",
    "CREATE INDEX tests_by_task ON partner_tests(tenant_id, task_id, observed_at)",
    """CREATE TABLE release_decisions (
        tenant_id TEXT NOT NULL, review_id TEXT NOT NULL, event_id TEXT NOT NULL, recorded_at TEXT NOT NULL,
        decision_json TEXT NOT NULL, PRIMARY KEY(tenant_id, review_id, event_id),
        FOREIGN KEY (tenant_id, review_id) REFERENCES release_reviews(tenant_id, review_id) ON DELETE CASCADE
    )""",
    """CREATE TABLE review_workflows (
        service_id TEXT NOT NULL REFERENCES business_services(service_id), environment TEXT NOT NULL,
        name TEXT NOT NULL, settings TEXT NOT NULL, PRIMARY KEY (service_id, environment, name)
    )""",
    """CREATE TABLE outcome_events (
        service_id TEXT NOT NULL, environment TEXT NOT NULL, correlation_id TEXT NOT NULL,
        phase TEXT NOT NULL, at_time TEXT NOT NULL, payload TEXT NOT NULL,
        PRIMARY KEY (service_id, environment, correlation_id, phase)
    )""",
    "CREATE INDEX outcome_window ON outcome_events(service_id, environment, phase, at_time)",
)

MIGRATIONS = (
    BASE_SCHEMA, REPORT_HISTORY, FIELD_INTELLIGENCE, BUSINESS_INTELLIGENCE, LIFECYCLE_INTELLIGENCE, RUNTIME_HEALTH,
    CONSOLE_WORKSPACES,
    ("""CREATE TABLE console_connections (
        tenant_id TEXT PRIMARY KEY REFERENCES console_workspaces(tenant_id), settings TEXT NOT NULL
    )""",),
    (
        """CREATE TABLE github_sessions (
            tenant_id TEXT PRIMARY KEY REFERENCES console_workspaces(tenant_id),
            state_hash TEXT UNIQUE, browser_hash TEXT NOT NULL, expires BIGINT NOT NULL,
            installation_id BIGINT, choices TEXT
        )""",
        """CREATE TABLE github_links (
            tenant_id TEXT PRIMARY KEY REFERENCES console_workspaces(tenant_id),
            installation_id BIGINT NOT NULL, repository_id BIGINT UNIQUE NOT NULL,
            repository TEXT NOT NULL, link_id TEXT NOT NULL UNIQUE, settings TEXT NOT NULL
        )""",
        "CREATE INDEX github_installations ON github_links(installation_id)",
        """CREATE TABLE github_jobs (
            link_id TEXT NOT NULL REFERENCES github_links(link_id) ON DELETE CASCADE,
            pull_number BIGINT NOT NULL, delivery TEXT NOT NULL, job_id TEXT NOT NULL,
            state TEXT NOT NULL, updated BIGINT NOT NULL, report_id TEXT, comment_id BIGINT,
            PRIMARY KEY(link_id, pull_number)
        )""",
    ),
    RELEASE_REVIEWS,
    ("ALTER TABLE runtime_events ADD COLUMN diagnostics_json TEXT",),
    (
        """CREATE TABLE runtime_rollups (
            service_id TEXT NOT NULL, environment TEXT NOT NULL, grain INTEGER NOT NULL,
            bucket TEXT NOT NULL, method TEXT NOT NULL, path_template TEXT NOT NULL, api_version TEXT,
            consumer_id TEXT, status_code INTEGER, error TEXT, sample_rate DOUBLE PRECISION,
            latency_band INTEGER, n BIGINT, fastest DOUBLE PRECISION, slowest DOUBLE PRECISION,
            total_ms DOUBLE PRECISION, first_at TEXT, last_at TEXT
        )""",
        "CREATE INDEX rollup_scope ON runtime_rollups(service_id,environment,grain,bucket)",
        """CREATE TABLE runtime_watermarks (
            service_id TEXT NOT NULL, environment TEXT NOT NULL, through_at TEXT NOT NULL,
            PRIMARY KEY(service_id,environment)
        )""",
        """CREATE TABLE github_outbox (
            delivery TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, link_id TEXT NOT NULL,
            pull_number BIGINT NOT NULL, job_id TEXT NOT NULL, merged INTEGER NOT NULL,
            state TEXT NOT NULL, attempts INTEGER NOT NULL, available BIGINT NOT NULL,
            lease TEXT, created BIGINT NOT NULL,
            FOREIGN KEY(link_id) REFERENCES github_links(link_id) ON DELETE CASCADE
        )""",
        """CREATE TABLE console_members (
            handle TEXT NOT NULL REFERENCES console_workspaces(handle), member TEXT NOT NULL,
            role TEXT NOT NULL, verifier TEXT, salt TEXT, invitation TEXT, expires BIGINT,
            PRIMARY KEY(handle,member)
        )""",
        """CREATE TABLE console_factors (
            handle TEXT NOT NULL REFERENCES console_workspaces(handle), member TEXT NOT NULL,
            seed TEXT NOT NULL, last_step BIGINT NOT NULL, recovery TEXT NOT NULL,
            PRIMARY KEY(handle,member)
        )""",
        """CREATE TABLE console_sessions (
            digest TEXT PRIMARY KEY, handle TEXT NOT NULL REFERENCES console_workspaces(handle),
            member TEXT NOT NULL, host TEXT NOT NULL, expires BIGINT NOT NULL,
            admin_digest TEXT NOT NULL, report_digest TEXT NOT NULL, ingest_digest TEXT NOT NULL
        )""",
        "CREATE INDEX console_session_expiry ON console_sessions(expires)",
        "CREATE INDEX console_session_member ON console_sessions(handle,member)",
        """CREATE TABLE capture_interruptions (
            tenant_id TEXT PRIMARY KEY REFERENCES console_workspaces(tenant_id),
            rejected_at BIGINT NOT NULL, rejected_batches BIGINT NOT NULL
        )""",
        "CREATE INDEX github_pending ON github_outbox(state,available)",
    ),
)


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
