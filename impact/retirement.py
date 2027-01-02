"""Offline, explicit retirement of a single console workspace. Default to counts only."""
import argparse
import json
import os
from pathlib import Path

from .store import EvidenceStore


def retire(store: EvidenceStore, tenant: str, service: str, handle: str, *, apply: bool = False) -> dict:
    if not store.schema_ready() or not tenant.startswith("trial_") or not service.startswith("svc_"):
        raise ValueError("Expected a migrated single-service console workspace.")
    with store._connection() as conn:
        if apply:
            store._lock_service_write(conn, "business:"+tenant)
        else:
            store._begin_read_snapshot(conn)
        binding = store._execute(conn, """SELECT w.handle, b.service_id FROM console_workspaces w
            JOIN business_services b ON w.tenant_id=b.tenant_id WHERE w.tenant_id=?""",(tenant,)).fetchall()
        if binding != [(handle,service)]:
            raise ValueError("Workspace scope mismatch or multiple bound services.")
        counts = {}

        def remove(table, condition, params):
            # All identifiers and conditions are constants from the inventory below.
            statement = f"FROM {table} WHERE {condition}"
            counts[table] = store._execute(conn, "SELECT COUNT(*) "+statement, params).fetchone()[0]
            if apply:
                store._execute(conn,"DELETE "+statement,params)

        for table in ("console_sessions","console_members","console_factors"):
            remove(table,"handle=?",(handle,))
        remove("github_jobs","link_id IN (SELECT link_id FROM github_links WHERE tenant_id=?)",(tenant,))
        buckets = ("capture","capture_burst","github","github_burst","writes","burst")
        remove("console_limits","bucket IN (?,?,?,?,?,?)",tuple(f"{prefix}:{tenant}" for prefix in buckets))
        for table in ("github_outbox","github_links","github_sessions","console_connections",
                      "capture_interruptions","partner_tests","partner_keys","partner_tasks","release_decisions",
                      "release_reviews","lifecycle_notifications","lifecycle_notification_settings",
                      "lifecycle_readiness","lifecycle_history","lifecycle_migrations","lifecycle_records",
                      "business_report_accounts","business_reports","business_consumer_mappings",
                      "business_accounts","runtime_records","runtime_policies"):
            remove(table,"tenant_id=?",(tenant,))
        for table in ("outcome_events","review_workflows","review_counts","review_rules",
                      "runtime_rollups","runtime_watermarks","runtime_events","runtime_ingestion_limits",
                      "impact_report_consumers","impact_reports","evidence_context","evidence",
                      "service_evidence_state","service_credentials"):
            remove(table,"service_id=?",(service,))
        for table in ("console_workspaces","business_audit","business_services","business_credentials","business_tenants"):
            remove(table,"tenant_id=?",(tenant,))
    return {"applied":apply,"rows":counts}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("tenant","service","handle"):
        parser.add_argument("--"+name,required=True)
    parser.add_argument("--apply",action="store_true",help="Permanently delete this scope with writers stopped.")
    args = parser.parse_args()
    url = os.getenv("API_IMPACT_DATABASE_URL") or os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URL")
    store = EvidenceStore(Path(os.environ.get("API_IMPACT_DB","data/evidence.sqlite3")),url)
    print(json.dumps(retire(store,**vars(args))))


if __name__ == "__main__":
    main()
