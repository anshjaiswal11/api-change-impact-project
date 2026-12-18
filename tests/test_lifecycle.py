from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from impact.lifecycle_notify import retry_delivery
from impact.lifecycle_store import LifecycleStore
from impact.store import EvidenceStore
from test_api import specs
from test_business_impact import (
    ADMIN, OTHER, OTHER_ADMIN, OTHER_READER, READER, TENANT, account, insert, map_consumer, provision, save_report,
)
from test_phase1_analysis import contract, operation
from test_phase1_history import analyze, auth, backend, database, register
from test_phase2 import interaction


LIFECYCLE = f"{TENANT}/lifecycle"
DEPS = f"{LIFECYCLE}/deprecations"
READINESS = f"{LIFECYCLE}/sunset-readiness"
MIGRATIONS = f"{TENANT}/migrations"
NOTIFICATIONS = f"{TENANT}/notifications"


def utc():
    return datetime.now(timezone.utc)


def component(route, version="v1"):
    return {"kind": "endpoint", "api_version": version, "path_template": route, "method": "GET"}


def live_event(consumer, route="/old", when=None):
    return interaction(consumer, [], [], method="GET", path_template=route, observed_at=(when or utc()).isoformat())


def post_evidence(backend, *events):
    result = backend.post("/v2/services/orders/evidence", json={"events": events})
    assert result.status_code == 200, result.text


def manual(backend, **overrides):
    payload = {
        "service_id": "orders", "component": component("/old"), "environment": "production",
        "status": "deprecated", "announced_on": (utc().date() - timedelta(days=3)).isoformat(),
        **overrides,
    }
    result = backend.post(DEPS, headers=auth(ADMIN), json=payload)
    assert result.status_code == 201, result.text
    return result.json()


def test_contract_detection_declarations_idempotency_and_sunset_history(backend):
    provision(backend)
    register(backend, "j" * 43, "k" * 43)
    old = operation({"$ref": "#/components/schemas/Order"})
    old["parameters"] = [{"name": "sort", "in": "query", "schema": {"type": "string"}}]
    old["responses"]["200"]["headers"] = {"X-Result": {"schema": {"type": "string"}}}
    baseline = contract({"/orders": {"get": old}, "/previous": {"get": dict(deepcopy(old), deprecated=True)}}, version="3.1.0")
    baseline["components"] = {"schemas": {"Order": {
        "type": "object", "properties": {"total": {"type": "integer"}},
    }}}
    candidate = deepcopy(baseline)
    sunset = (utc().date() + timedelta(days=10)).isoformat()
    new = candidate["paths"]["/orders"]["get"]
    new.update(deprecated=True, **{"x-sunset": sunset, "x-replacement": component("/orders-next")})
    new["parameters"][0]["deprecated"] = True
    new["responses"]["200"]["headers"]["X-Result"]["deprecated"] = True
    candidate["components"]["schemas"]["Order"]["properties"]["total"]["deprecated"] = True
    candidate["paths"]["/orders-next"] = {"get": operation({"type": "object"})}
    candidate["info"]["x-deprecated"] = True
    query = dict(baseline=baseline, candidate=candidate, api_version="v1")
    scan = f"{DEPS}/detect"
    preview = backend.post(scan, params={"service_id": "orders"}, headers=auth(ADMIN), json=query)
    assert preview.status_code == 200, preview.text
    events = preview.json()["changes"]
    found = {(row["event"], row["component"]["kind"], row["component"]["pointer"]) for row in events}
    assert ("deprecated", "endpoint", None) in found
    assert ("deprecated", "request_parameter", "/sort") in found
    assert ("deprecated", "header", "/x-result") in found
    assert ("deprecated", "response_field", "/total") in found
    assert ("deprecated", "schema_component", "/Order/total") in found
    assert ("sunset_announced", "endpoint", None) in found
    assert ("replacement_introduced", "endpoint", None) in found
    assert ("deprecated", "api_version", None) in found
    assert all(row["component"]["path_template"] != "/previous" or row["component"]["kind"] == "response_field" for row in events)
    assert backend.get(DEPS, headers=auth(READER)).json()["items"] == []

    params = {"service_id": "orders", "applied_contract": True}
    persisted = backend.post(scan, params=params, headers=auth(ADMIN), json=query)
    assert persisted.status_code == 200, persisted.text
    assert persisted.json()["applied"] == len(events)
    assert backend.post(scan, params=params, headers=auth(ADMIN), json=query).json()["applied"] == 0
    saved = backend.get(DEPS, headers=auth(READER)).json()["items"]
    dep = next(row for row in saved if row["component"]["kind"] == "endpoint")
    assert dep["status"] == "sunset_scheduled" and dep["sunset_on"] == sunset
    history_url = f"{DEPS}/{dep['deprecation_id']}/history"
    history = backend.get(history_url, headers=auth(READER)).json()["items"]
    assert {row["event_type"] for row in history} == {"deprecated", "sunset_announced", "replacement_introduced"}
    public_url = "/v2/services/orders/lifecycle-preview"
    public = backend.post(public_url, headers=auth("k" * 43), json=query)
    assert public.status_code == 200, public.text
    assert any(row["deprecation_id"] == dep["deprecation_id"] for row in public.json()["findings"])
    assert all(key not in public.text for key in ("tenant_id", "customer_id", "revenue"))
    assert backend.post(public_url, headers=auth("j" * 43), json=query).status_code == 401

    changed = deepcopy(candidate)
    changed["paths"]["/orders"]["get"]["x-sunset"] = (utc().date() - timedelta(days=1)).isoformat()
    assert backend.post(scan, params=params, headers=auth(ADMIN), json=dict(query, baseline=candidate, candidate=changed)).json()["applied"] == 1
    latest = backend.get(f"{DEPS}/{dep['deprecation_id']}", headers=auth(READER)).json()
    assert latest["status"] == "sunset_reached" and latest["removed_on"] is None
    cancelled = deepcopy(changed)
    cancelled["paths"]["/orders"]["get"].pop("x-sunset")
    clear = backend.post(scan, params=params, headers=auth(ADMIN), json=dict(query, baseline=changed, candidate=cancelled))
    assert clear.json()["changes"][0]["event"] == "sunset_cancelled" and clear.json()["applied"] == 1
    latest = backend.get(f"{DEPS}/{dep['deprecation_id']}", headers=auth(READER)).json()
    assert latest["status"] == "deprecated" and latest["sunset_on"] is None
    removed = deepcopy(cancelled)
    removed["paths"].pop("/orders")
    response = backend.post(scan, params=params, headers=auth(ADMIN), json=dict(query, baseline=cancelled, candidate=removed))
    assert response.status_code == 200, response.text
    latest = backend.get(f"{DEPS}/{dep['deprecation_id']}", headers=auth(READER)).json()
    assert latest["status"] == "removed" and latest["removed_on"] == utc().date().isoformat()

    external = deepcopy(candidate)
    external["components"]["schemas"]["Order"] = {"$ref": "https://invalid.test/schema"}
    assert backend.post(scan, params=params, headers=auth(ADMIN), json=dict(query, candidate=external)).status_code == 422
    unchanged = backend.post(scan, params={"service_id": "orders"}, headers=auth(ADMIN),
                             json=dict(query, baseline=candidate)).json()
    assert unchanged["changes"] == []


def test_readiness_migration_verification_history_revenue_and_regression(backend, specs):
    provision(backend)
    insert(backend, account("paying", "1500"))
    map_consumer(backend, "paying", "moving", environment="production")
    baseline_technical = analyze(backend, specs, field_level=True, environment="production")
    billing = save_report(backend, baseline_technical["report_id"])
    dep = manual(backend, status="sunset_scheduled", sunset_on=(utc().date() + timedelta(days=30)).isoformat(), plan={
        "replacement": component("/replacement", "v2"), "instructions": "Switch to the replacement.",
        "verification": {"min_replacement_observations": 2, "min_days_after_report": 0},
    })
    dep_id = dep["deprecation_id"]
    post_evidence(backend, live_event("moving", when=utc() - timedelta(days=1)))
    readiness_url = f"{READINESS}/{dep_id}"
    exposure = backend.post(readiness_url, headers=auth(ADMIN), json={"business_report_id": billing["report_id"]}).json()
    assert exposure["status"] == "insufficient_evidence"
    usd = exposure["revenue"]["currencies"][0]
    assert Decimal(usd["potential"]["mrr"]) == 1500
    assert exposure["revenue_basis"][0]["billing_currency"] == "USD"
    assert exposure["consumers"][0]["evidence"]["classification"] == "observed_in_response"
    assert exposure["observations_after_deprecation"] == 1
    created = backend.post(MIGRATIONS, headers=auth(ADMIN), json={"deprecation_id": dep_id, "consumer_id": "moving"})
    assert created.status_code == 201, created.text
    migration = created.json()
    assert migration["customer_id"] == "paying"
    url = f"{MIGRATIONS}/{migration['migration_id']}"
    assert backend.patch(url, headers=auth(READER), json={"status": "migration_in_progress"}).status_code == 403
    assert backend.patch(url, headers=auth(ADMIN), json={"status": "migration_verified"}).status_code == 409
    assert backend.patch(url, headers=auth(ADMIN), json={"status": "migration_blocked"}).status_code == 422
    assert backend.patch(url, headers=auth(ADMIN), json={
        "status": "migration_blocked", "blocker": "Integration test still failing.",
    }).status_code == 200
    blocked = backend.post(readiness_url, headers=auth(ADMIN), json={}).json()
    assert blocked["status"] == "blocked"
    assert backend.patch(url, headers=auth(ADMIN), json={"status": "migration_reported_complete"}).status_code == 200
    assert backend.post(f"{url}/verify", headers=auth(READER), json={"attestation": "TEST-123"}).status_code == 403
    evidence_missing = backend.post(f"{url}/verify", headers=auth(ADMIN), json={"attestation": "TEST-123"}).json()
    assert not evidence_missing["verified"]
    assert evidence_missing["migration"]["status"] == "migration_reported_complete"

    post_evidence(backend, live_event("moving", "/replacement"), live_event("moving", "/replacement"))
    result = backend.post(f"{url}/verify", headers=auth(ADMIN), json={"attestation": "TEST-123"})
    assert result.status_code == 200, result.text
    verified = result.json()
    assert verified["verified"] and verified["replacement_observations"] == 2 and verified["old_observations"] == 0
    assert verified["migration"]["verified_at"] and verified["last_replacement_observed_at"]
    ready = backend.post(readiness_url, headers=auth(ADMIN), json={"business_report_id": billing["report_id"]}).json()
    assert ready["status"] == "ready" and ready["verified_percentage"] == 100
    assert Decimal(ready["revenue"]["currencies"][0]["estimated_exposure"]["mrr"]) == 0
    assert backend.patch(f"{TENANT}/customers/paying", headers=auth(ADMIN), json={"mrr": "999"}).status_code == 200
    historical = backend.get(f"{LIFECYCLE}/readiness-reports/{exposure['report_id']}", headers=auth(READER)).json()
    assert historical == exposure
    history = backend.get(f"{url}/history", headers=auth(READER)).json()["items"]
    assert {row["event_type"] for row in history} >= {"created", "updated", "verification_failed", "verification_passed"}
    customer = backend.get(f"{TENANT}/customers/paying/migrations", headers=auth(READER)).json()
    assert customer["items"][0]["status"] == "migration_verified"

    post_evidence(backend, live_event("moving"))
    latest = backend.post(readiness_url, headers=auth(ADMIN), json={}).json()
    assert latest["status"] == "blocked" and latest["consumers"][0]["resumed_after_verification"]
    assert latest["verified_percentage"] == 0
    assert backend.get(readiness_url, headers=auth(READER)).json() == latest
    overview = backend.get(READINESS, headers=auth(READER)).json()
    assert overview["readiness"]["blocked"] == 1
    assert overview["tracked_customers"] == 1
    assert overview["latest_assessments"][0]["report_id"] == latest["report_id"]
    summaries = backend.get(f"{readiness_url}/history", headers=auth(READER)).json()["items"]
    assert summaries[0]["status"] == "blocked" and "consumers" not in summaries[0]


def test_notification_dedup_retries_stale_evidence_and_tenant_isolation(backend):
    provision(backend)
    provision(backend, OTHER, "other", OTHER_ADMIN, OTHER_READER)
    assert backend.put(f"{NOTIFICATIONS}/settings", headers=auth(ADMIN), json={
        "channels": ["in_app", "webhook"], "template": "{component.__class__}",
    }).status_code == 422
    assert backend.put(f"{NOTIFICATIONS}/settings", headers=auth(ADMIN), json={
        "channels": ["in_app", "webhook"],
    }).status_code == 200
    invalid_url = backend.post(DEPS, headers=auth(ADMIN), json={
        "service_id": "orders", "component": component("/unsafe"), "documentation_url": "http://127.0.0.1/private",
    })
    assert invalid_url.status_code == 422
    dep = manual(backend, status="sunset_reached", sunset_on=(utc().date() - timedelta(days=1)).isoformat(),
                 announced_on=(utc().date() - timedelta(days=25)).isoformat())
    dep_id = dep["deprecation_id"]
    assert backend.get(f"{OTHER}/lifecycle/deprecations/{dep_id}", headers=auth(OTHER_READER)).status_code == 404
    assert backend.post(f"{OTHER}/migrations", headers=auth(OTHER_ADMIN), json={
        "deprecation_id": dep_id, "consumer_id": "old",
    }).status_code == 404
    assert backend.patch(f"{DEPS}/{dep_id}", headers=auth(READER), json={"reason": "unauthorized"}).status_code == 403
    post_evidence(backend, live_event("fresh"), live_event("old", when=utc() - timedelta(days=20)))
    for _ in range(2):
        result = backend.post(f"{READINESS}/{dep_id}", headers=auth(ADMIN), json={}).json()
        assert result["status"] == "at_risk" and result["observations_after_sunset"] == 1
        stale = next(row for row in result["consumers"] if row["consumer_id"] == "old")
        assert stale["evidence"]["classification"] == "not_observed"
    notes = backend.get(NOTIFICATIONS, headers=auth(READER), params={"limit": 100}).json()["items"]
    usage = [item for item in notes if item["event"] == "usage_after_deadline"]
    assert len(usage) == 2 and {row["channel"] for row in usage} == {"in_app", "webhook"}
    webhook = next(row for row in usage if row["channel"] == "webhook")
    retry = f"{NOTIFICATIONS}/{webhook['notification_id']}/retry"
    for i in range(1, 4):
        attempt = backend.post(retry, headers=auth(ADMIN)).json()
        assert attempt["attempts"] == i and attempt["status"] == "failed"
        assert "No delivery adapter is configured" in attempt["last_error"]
    assert backend.post(retry, headers=auth(ADMIN)).status_code == 409
    assert backend.get(f"{OTHER}/notifications/{webhook['notification_id']}", headers=auth(OTHER_READER)).status_code == 404


def test_adapter_delivery_uses_a_stable_idempotency_key_and_retention_preserves_lifecycle(backend, database):
    provision(backend)
    assert backend.put(f"{NOTIFICATIONS}/settings", headers=auth(ADMIN), json={"channels": ["email"]}).status_code == 200
    record = manual(backend, documentation_url="https://docs.example.test/api#migration")
    notes = backend.get(NOTIFICATIONS, headers=auth(READER)).json()["items"]
    assert len(notes) == 1 and notes[0]["status"] == "pending"
    store = LifecycleStore(EvidenceStore(*database))
    from uuid import UUID
    identifier = UUID(notes[0]["notification_id"])
    attempted = []

    class Adapter:
        def deliver(self, notification, *, idempotency_key):
            attempted.append((notification.attempts, idempotency_key))
            if notification.attempts == 1:
                raise RuntimeError("provider secret must stay inside the adapter")

    adapter = Adapter()
    bad = retry_delivery(store, "workspace_a", identifier, {"email": adapter})
    assert bad.status == "failed" and "provider secret" not in bad.last_error
    successful = retry_delivery(store, "workspace_a", identifier, {"email": adapter})
    assert successful.status == "delivered" and attempted == [(1, str(identifier)), (2, str(identifier))]
    abandoned = successful.model_copy(update={"status": "delivering", "attempts": 3, "updated_at": utc() - timedelta(minutes=6)})
    with store._write("workspace_a") as connection:
        store._save_delivery(connection, abandoned)
    expired = retry_delivery(store, "workspace_a", identifier, {"email": adapter})
    assert expired.status == "failed" and "expired" in expired.last_error and len(attempted) == 2
    snapshot = backend.post(f"{READINESS}/{record['deprecation_id']}", headers=auth(ADMIN), json={}).json()
    assert snapshot["status"] == "insufficient_evidence"
    removed = backend.delete(f"{LIFECYCLE}/snapshots", headers=auth(ADMIN), params={"before": utc().isoformat()})
    assert removed.json() == {"lifecycle_readiness": 1, "lifecycle_notifications": 1}
    assert backend.get(f"{DEPS}/{record['deprecation_id']}", headers=auth(READER)).status_code == 200
    assert backend.get(f"{DEPS}/{record['deprecation_id']}/history", headers=auth(READER)).json()["items"]


def test_readiness_rejects_concurrent_progress_changes(backend, monkeypatch):
    provision(backend)
    identifier = manual(backend)["deprecation_id"]
    save = LifecycleStore.save_readiness

    def concurrent_change(store, report, mappings):
        backend.post(MIGRATIONS, headers=auth(ADMIN), json={
            "deprecation_id": identifier, "consumer_id": "new-consumer",
        }).raise_for_status()
        save(store, report, mappings)

    monkeypatch.setattr(LifecycleStore, "save_readiness", concurrent_change)
    result = backend.post(f"{READINESS}/{identifier}", headers=auth(ADMIN), json={})
    assert result.status_code == 409
    assert backend.get(f"{READINESS}/{identifier}", headers=auth(READER)).status_code == 404


def test_incomplete_old_field_capture_cannot_verify_migration(backend):
    provision(backend)
    old_field = dict(component("/old"), kind="response_field", pointer="/name")
    record = manual(backend, component=old_field, plan={
        "replacement": component("/next"), "instructions": "Read the new resource.",
        "verification": {"min_days_after_report": 0, "min_replacement_observations": 1},
    })
    migration = backend.post(MIGRATIONS, headers=auth(ADMIN), json={
        "deprecation_id": record["deprecation_id"], "consumer_id": "partial",
    }).json()
    url = f"{MIGRATIONS}/{migration['migration_id']}"
    backend.patch(url, headers=auth(ADMIN), json={"status": "migration_reported_complete"}).raise_for_status()
    post_evidence(backend, dict(live_event("partial"), response_fields=None), live_event("partial", "/next"))
    check = backend.post(f"{url}/verify", headers=auth(ADMIN), json={"attestation": "TEST-coverage"}).json()
    assert not check["verified"]
    assert check["incomplete_old_captures"] == 1
    assert check["migration"]["status"] == "migration_reported_complete"


def test_replacement_and_policy_changes_require_new_verification(backend):
    provision(backend)
    plan = {
        "replacement": component("/next"), "instructions": "Switch to the new route.",
        "verification": {"min_days_after_report": 0, "min_replacement_observations": 1},
    }
    record = manual(backend, plan=plan)
    identifier = record["deprecation_id"]
    migration = backend.post(MIGRATIONS, headers=auth(ADMIN), json={
        "deprecation_id": identifier, "consumer_id": "verified",
        "target_on": (utc().date() + timedelta(days=5)).isoformat(),
    }).json()
    url = f"{MIGRATIONS}/{migration['migration_id']}"
    for _ in range(2):
        backend.post(f"{READINESS}/{identifier}", headers=auth(ADMIN), json={}).raise_for_status()
    notes = backend.get(NOTIFICATIONS, headers=auth(READER)).json()["items"]
    reminders = [n for n in notes if n["event"] == "deadline_approaching" and n["consumer_id"] == "verified"]
    assert len(reminders) == 1 and migration["target_on"] in reminders[0]["message"]
    backend.patch(url, headers=auth(ADMIN), json={"status": "migration_reported_complete"}).raise_for_status()
    post_evidence(backend, live_event("verified", "/next"))
    check = backend.post(f"{url}/verify", headers=auth(ADMIN), json={"attestation": "TEST-change"}).json()
    assert check["verified"]
    verified = backend.post(f"{READINESS}/{identifier}", headers=auth(ADMIN), json={}).json()
    assert verified["verified_percentage"] == 100
    plan["instructions"] = "Review the new route documentation."
    backend.patch(f"{DEPS}/{identifier}", headers=auth(ADMIN), json={"plan": plan}).raise_for_status()
    assert backend.get(url, headers=auth(READER)).json()["status"] == "migration_verified"
    plan["replacement"] = component("/different")
    backend.patch(f"{DEPS}/{identifier}", headers=auth(ADMIN), json={"plan": plan}).raise_for_status()
    reopened = backend.get(url, headers=auth(READER)).json()
    assert reopened["status"] == "migration_in_progress" and reopened["verified_at"] is None
    assert reopened["reported_at"] is None
    assert backend.post(f"{READINESS}/{identifier}", headers=auth(ADMIN), json={}).json()["verified_percentage"] == 0
    history = backend.get(f"{url}/history", headers=auth(READER)).json()["items"]
    assert history[0]["event_type"] == "verification_invalidated"
    archived = backend.get(f"{LIFECYCLE}/readiness-reports/{verified['report_id']}", headers=auth(READER))
    assert archived.json() == verified
