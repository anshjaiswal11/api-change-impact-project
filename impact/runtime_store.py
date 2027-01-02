from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from typing import NamedTuple

from .business_store import BusinessConflict, BusinessLimit, BusinessNotFound, BusinessStore
from .models import RuntimeDiagnostics, RuntimeEvent, utc_timestamp
from .runtime_models import Alert, Anomaly, Delivery, Deployment, Incident, MetricsQuery, Policy, Scope


class RuntimeRateLimit(Exception):
    pass


class Sample(NamedTuple):
    at: datetime
    method: str
    route: str
    version: str | None
    consumer: str | None
    customer: str | None
    status: int | None
    duration: float
    error: str | None
    sampling: float
    diagnostics: RuntimeDiagnostics | None = None
    weight: int = 1
    first: datetime | None = None
    fastest: float | None = None
    total_ms: float | None = None

    @property
    def failed(self) -> bool:
        return self.error is not None or self.status is None or self.status >= 400

    @property
    def diagnostics_route_known(self) -> bool:
        return self.diagnostics is None or self.diagnostics.route_source == "template"

    @property
    def endpoint(self) -> str:
        return f"{self.method} {self.route}"


_RECORDS = {
    "anomaly": (Anomaly, "anomaly_id"), "incident": (Incident, "incident_id"),
    "deployment": (Deployment, "deployment_id"), "alert": (Alert, "alert_id"),
    "delivery": (Delivery, "notification_id"),
}


class RuntimeStore(BusinessStore):
    def ingest(self, service: str, events: list[RuntimeEvent]) -> int:
        now = datetime.now(timezone.utc)
        rows = {}
        for event in events:
            if event.service_id not in (None, service) or event.observed_at > now + timedelta(minutes=2):
                raise BusinessLimit("Invalid telemetry service or future timestamp.")
            key = str(event.event_id)
            values = (event.environment, utc_timestamp(event.observed_at), event.method, event.path_template,
                      event.api_version, event.consumer_id, event.status_code, event.duration_ms, event.error, event.sample_rate,
                      event.diagnostics.model_dump_json() if event.diagnostics else None)
            if rows.setdefault(key, values) != values:
                raise BusinessConflict("Telemetry ID was reused with different metadata.")
        with self.evidence._connection() as conn:
            self.evidence._lock_service_write(conn, service)
            minute = int(now.timestamp()) // 60
            allowance = self._execute(conn, """INSERT INTO runtime_ingestion_limits VALUES (?, ?, 1)
                ON CONFLICT (service_id) DO UPDATE SET minute = excluded.minute, requests =
                CASE WHEN runtime_ingestion_limits.minute = excluded.minute
                     THEN runtime_ingestion_limits.requests + 1 ELSE 1 END
                WHERE runtime_ingestion_limits.minute <> excluded.minute OR runtime_ingestion_limits.requests < 600""",
                (service, minute))
            if not allowance.rowcount:
                raise RuntimeRateLimit
            policies = {env: (Policy.model_validate_json(raw), cutoff) for env, raw, cutoff in self._execute(conn,
                "SELECT environment, policy_json, retained_since FROM runtime_policies WHERE service_id = ?", (service,))}
            default = Policy()
            for env, at, *_ in rows.values():
                policy, cutoff = policies.get(env, (default, None))
                if at < max(cutoff or "", utc_timestamp(now - timedelta(days=policy.retention_days))):
                    raise BusinessConflict("Telemetry predates retention.")
            placeholders = ",".join("?" for _ in rows)
            existing = self._execute(conn, f"""SELECT event_id, environment, observed_at, method, path_template,
                api_version, consumer_id, status_code, duration_ms, error, sample_rate, diagnostics_json FROM runtime_events
                WHERE service_id = ? AND event_id IN ({placeholders})""", (service, *rows))
            for key, *prior in existing:
                if rows.pop(key) != tuple(prior):
                    raise BusinessConflict("Telemetry ID was reused with different metadata.")
            sql = """INSERT INTO runtime_events (service_id, event_id, environment, observed_at, method, path_template,
                api_version, consumer_id, status_code, duration_ms, error, sample_rate, diagnostics_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"""
            with closing(conn.cursor()) as cur:
                cur.executemany(sql.replace("?", "%s") if self.evidence.database_url else sql,
                                [(service, key, *row) for key, row in rows.items()])
            # Reopen only closed hours affected by newly accepted late events.
            for env in {row[0] for row in rows.values()}:
                first = min(row[1] for row in rows.values() if row[0] == env)
                hour = first[:13] + ":00:00.000000+00:00"
                self._execute(conn, """UPDATE runtime_watermarks SET through_at=?
                    WHERE service_id=? AND environment=? AND through_at>?""", (hour, service, env, hour))
        return len(rows)

    @contextmanager
    def session(self, tenant: str, scope: Scope, *, write: bool = False):
        with self.evidence._connection() as conn:
            if write:
                self.evidence._lock_service_write(conn, f"business:{tenant}")
            else:
                self.evidence._begin_read_snapshot(conn)
            if not self._execute(conn, "SELECT 1 FROM business_services WHERE tenant_id = ? AND service_id = ?",
                                 (tenant, scope.service_id)).fetchone():
                raise BusinessNotFound
            yield RuntimeSession(self, conn, tenant, scope)


class RuntimeSession:
    """One transaction constrained to a bound service and environment."""

    def __init__(self, store: RuntimeStore, conn, tenant: str, scope: Scope):
        self.store = store
        self.conn = conn
        self.scope = (tenant, scope.service_id, scope.environment)
        row = self.execute("SELECT policy_json, retained_since FROM runtime_policies WHERE " + self.where).fetchone()
        self.policy = Policy.model_validate_json(row[0]) if row else Policy()
        self.cutoff = row[1] if row else None

    where = "tenant_id = ? AND service_id = ? AND environment = ?"

    def execute(self, sql, *extra):
        return self.store._execute(self.conn, sql, (*self.scope, *extra))

    def audit(self, action: str, target: str):
        self.store._audit(self.conn, self.scope[0], "admin", action, f"{self.scope[1]}/{self.scope[2]}/{target}")

    def configure(self, policy: Policy):
        if self.store.evidence.database_url:
            self.store.evidence._lock_service_write(self.conn, self.scope[1])
        self.execute("""INSERT INTO runtime_policies VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (tenant_id, service_id, environment) DO UPDATE SET
            policy_json = excluded.policy_json, retained_since = excluded.retained_since""",
            policy.model_dump_json(), self.cutoff)
        self.policy = policy
        self.audit("runtime_policy_updated", "policy")

    def prune(self, now: datetime) -> int:
        self.cutoff = max(self.cutoff or "", utc_timestamp(now - timedelta(days=self.policy.retention_days)))
        self.configure(self.policy)
        result = self.store._execute(self.conn, """DELETE FROM runtime_events WHERE service_id = ? AND environment = ?
            AND event_id IN (SELECT event_id FROM runtime_events WHERE service_id = ? AND environment = ?
            AND observed_at < ? ORDER BY observed_at LIMIT 10000)""", (*self.scope[1:], *self.scope[1:], self.cutoff))
        self.store._execute(self.conn, """DELETE FROM runtime_rollups
            WHERE service_id=? AND environment=? AND bucket<?""", (*self.scope[1:], self.cutoff))
        self.audit("runtime_events_pruned", self.cutoff)
        return result.rowcount

    def since(self, start: datetime) -> str:
        cutoff = utc_timestamp(datetime.now(timezone.utc) - timedelta(days=self.policy.retention_days))
        return max(utc_timestamp(start), self.cutoff or "", cutoff)

    def objective_counts(self, start: datetime, end: datetime):
        # Compute the exact nearest rank in the database even for long SLO windows.
        return self.store._execute(self.conn, """
            WITH ordered AS (
                SELECT duration_ms, status_code, error, sample_rate, observed_at,
                       ROW_NUMBER() OVER (ORDER BY duration_ms) AS position, COUNT(*) OVER () AS n
                FROM runtime_events
                WHERE service_id = ? AND environment = ? AND observed_at >= ? AND observed_at < ?
            )
            SELECT COUNT(*),
                   COUNT(CASE WHEN status_code >= 400 OR error IS NOT NULL OR status_code IS NULL THEN 1 END),
                   COUNT(CASE WHEN status_code >= 500 THEN 1 END),
                   MIN(CASE WHEN position * 100 >= n * 95 THEN duration_ms END),
                   MIN(sample_rate), MAX(sample_rate), MIN(observed_at), MAX(observed_at)
            FROM ordered""", (*self.scope[1:], self.since(start), utc_timestamp(end))).fetchone()

    def samples(self, start: datetime, end: datetime, query: MetricsQuery | None = None,
                *, diagnostics: bool = False) -> list[Sample]:
        params = [*self.scope, self.since(start), utc_timestamp(end)]
        detail = "e.diagnostics_json" if diagnostics else "NULL"
        sql = f"""SELECT e.observed_at, e.method, e.path_template, e.api_version, e.consumer_id, m.customer_id,
                    e.status_code, e.duration_ms, e.error, e.sample_rate, {detail}
                 FROM runtime_events e LEFT JOIN business_consumer_mappings m
                 ON m.tenant_id = ? AND m.service_id = e.service_id AND m.environment = e.environment
                    AND m.consumer_id = e.consumer_id
                 WHERE e.service_id = ? AND e.environment = ? AND e.observed_at >= ? AND e.observed_at < ?"""
        if query:
            for column in ("method", "path_template", "api_version", "consumer_id", "customer_id"):
                value = getattr(query, column)
                if value is not None:
                    prefix = "m" if column == "customer_id" else "e"
                    sql += f" AND {prefix}.{column} = ?"
                    params.append(value)
        samples = []
        details_bytes = 0
        for at, *values in self.store.evidence._stream(self.conn, sql + " LIMIT 100001", tuple(params)):
            if len(samples) == 100000:
                raise BusinessLimit("Narrow the runtime query to 100,000 observations or fewer.")
            if values[-1]:
                details_bytes += len(values[-1])
                if details_bytes > 32 * 1024 * 1024:
                    raise BusinessLimit("Narrow diagnostics to 32 MiB or less.")
                values[-1] = RuntimeDiagnostics.model_validate_json(values[-1])
            samples.append(Sample(datetime.fromisoformat(at), *values))
        return samples

    def get(self, kind: str, identifier):
        result = self.execute(f"SELECT record_json FROM runtime_records WHERE {self.where} AND kind = ? AND record_id = ?",
                              kind, str(identifier)).fetchone()
        if result is None:
            raise BusinessNotFound
        return _RECORDS[kind][0].model_validate_json(result[0])

    def records(self, kind: str, *, limit=100, offset=0, status=None, key=None, active=False, since=None, until=None):
        sql = f"SELECT record_json FROM runtime_records WHERE {self.where} AND kind = ?"
        params = [kind]
        for column, value in (("status = ?", status), ("group_key = ?", key),
                              ("updated_at >= ?", since), ("updated_at < ?", until)):
            if value is not None:
                sql += f" AND {column}"
                params.append(value)
        if active:
            sql += " AND status NOT IN ('resolved', 'closed')"
        rows = self.execute(sql + " ORDER BY updated_at DESC, record_id LIMIT ? OFFSET ?", *params, limit, offset)
        return [_RECORDS[kind][0].model_validate_json(row[0]) for row in rows]

    def save(self, kind: str, record, timestamp: datetime, key: str | None = None):
        identifier = str(getattr(record, _RECORDS[kind][1]))
        payload = record.model_dump_json()
        if len(payload.encode()) > 512000:
            raise BusinessLimit("Narrow the runtime record to 512 KB.")
        self.execute("""INSERT INTO runtime_records VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (tenant_id, service_id, environment, kind, record_id) DO UPDATE SET
            status = excluded.status, updated_at = excluded.updated_at, record_json = excluded.record_json""",
            kind, identifier, key, record.status, utc_timestamp(timestamp), payload)
        return record

    @staticmethod
    def group_key(metric: str, group: str, subject: str) -> str:
        return sha256(f"{metric}:{group}:{subject}".encode()).hexdigest()
