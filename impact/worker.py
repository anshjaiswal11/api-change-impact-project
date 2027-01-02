"""Scheduled worker. Run one instance per database alongside the web processes."""
import argparse
import asyncio
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import os
from time import time
from uuid import UUID

from .models import utc_timestamp
from .rollups import rebuild
from .runtime_models import Scope
from .lifecycle_notify import MAX_ATTEMPTS


def targets(store):
    last = ("", "")
    while True:
        with store._connection() as conn:
            rows = store._execute(conn, """SELECT b.tenant_id,s.service_id,s.environment
                FROM (SELECT service_id,environment FROM runtime_policies
                      UNION SELECT service_id,environment FROM runtime_records
                      UNION SELECT service_id,environment FROM runtime_events
                      UNION SELECT service_id,environment FROM outcome_events) s
                JOIN business_services b ON b.service_id=s.service_id
                WHERE (s.service_id,s.environment)>(?,?) ORDER BY s.service_id,s.environment LIMIT 100""",
                last).fetchall()
        if not rows:
            break
        for tenant, service, environment in rows:
            last = (service, environment)
            yield tenant, Scope(service_id=service, environment=environment)


def scheduled_sweep(app) -> dict | None:
    """Run a non-destructive sweep. Fence overlapping hosted requests across instances."""
    store = app.state.evidence
    if not store.database_url:
        return sweep(app)
    with store._connection() as conn:
        # Transaction-scoped lock works with transaction-pooling proxies. No
        # customer rows are locked here and a lost connection releases the lock.
        if not conn.execute("SELECT pg_try_advisory_xact_lock(3119442811)").fetchone()[0]:
            return None
        return sweep(app)


def sweep(app, *, prune=False):
    store = app.state.evidence
    evaluate, cleanup, deliver = app.state.runtime_tasks
    stats = Counter()
    now = datetime.now(timezone.utc)

    def run(name, operation, *args):
        try:
            result = operation(*args)
            stats[name] += 1
            if name == "delivery" and result.status == "failed":
                stats["delivery_failed"] += 1
        except Exception as error:
            # Keep a single tenant or transport failure from starving later scopes.
            stats[f"{name}_error_{type(error).__name__}"] += 1

    if hasattr(app.state, "drain_github"):
        run("github_poll", app.state.drain_github)
    for tenant, scope in targets(store):
        service, env = scope.service_id, scope.environment
        run("rollup", rebuild, store, service, env, now)
        run("evaluation", evaluate, tenant, scope)
        if prune:
            run("cleanup", cleanup, tenant, scope)
        with store._connection() as conn:
            keys = (tenant, service, env)
            if prune:
                store._execute(conn, """DELETE FROM outcome_events WHERE service_id=? AND environment=?
                    AND at_time<?""", (service,env,utc_timestamp(now-timedelta(days=30))))
            pending = store._execute(conn, """SELECT record_id,record_json FROM runtime_records
                WHERE tenant_id=? AND service_id=? AND environment=? AND kind='delivery'
                AND (status='pending' OR (status IN ('failed','delivering') AND updated_at<?))
                ORDER BY updated_at LIMIT 100""", (*keys,utc_timestamp(now-timedelta(minutes=5)))).fetchall()
        for identifier, record in pending:
            if json.loads(record)["attempts"] < MAX_ATTEMPTS:
                run("delivery", deliver, tenant, scope, UUID(identifier))
    with store._connection() as conn:
        for state, count, oldest in conn.execute(
            "SELECT state,COUNT(*),MIN(created) FROM github_outbox GROUP BY state"
        ):
            stats["github_" + state] = count
            if state in ("queued","running"):
                stats["oldest_" + state + "_seconds"] = max(0,int(time())-oldest)
    return dict(stats)


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--prune", action="store_true", help="Enforce configured runtime and workflow retention")
    args = parser.parse_args()
    os.environ.setdefault("SPECFERRY_MIGRATIONS","verify")
    from app import app

    async with app.router.lifespan_context(app):
        while True:
            status = await asyncio.to_thread(sweep, app, prune=args.prune)
            print(json.dumps(status), flush=True)
            if args.once:
                return int(any("_error_" in k or k in {"github_failed","delivery_failed"} for k in status))
            await asyncio.sleep(60)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
