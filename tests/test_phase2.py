import json
from copy import deepcopy
from uuid import uuid4

from impact.confidence import ConsumerEvidence
from impact.intelligence import Signal, evidence_window
from impact.migrate import BASE_SCHEMA, MIGRATIONS, REPORT_HISTORY
from impact.store import EvidenceStore
from test_api import END, SEEN, observed
from test_phase1_analysis import contract, operation
from test_phase1_history import auth, backend, consumer_url, database, register


SERVICE = "/v2/services/orders"
PATH = "/orders"
AS_OF = {"as_of": END, "environment": "production"}


def path(value, *array_positions):
    return {"path": value, "array_positions": list(array_positions)}


def interaction(consumer, request=None, response=None, **overrides):
    return {
        "event_id": str(uuid4()), "kind": "interaction_seen", "environment": "production",
        "source": "fastapi", "identity_kind": "pseudonymous", "observed_at": SEEN,
        "consumer_id": consumer, "method": "POST", "path_template": PATH, "status_code": 200,
        "request_fields": request, "response_fields": response, **overrides,
    }


def confirmation(consumer, direction, field):
    event = interaction(consumer)
    del event["request_fields"], event["response_fields"]
    return dict(event, kind="field_dependency_confirmed", direction=direction, field=field, source="client_test")


def test_inventory_relationships_retention_and_scope(backend):
    register(backend, "i" * 43, "r" * 43)
    first = interaction("consumer_a", [path("/items/0/role", 1), path("/items/1/role", 1)], [path("/profile/email")])
    second = interaction("consumer_b", [], [path("/id")])
    repeat = interaction("consumer_a", [path("/items/*/role", 1)], None)
    old = interaction("old", [], [path("/profile/email")], observed_at="2026-10-01T00:00:00Z")
    other = interaction("only_staging", [path("/items/0/role", 1)], [], environment="staging")
    response = backend.post(f"{SERVICE}/evidence", json={"events": [first, second, repeat, old, other]})
    assert response.json() == {"inserted": 5, "duplicates": 0}
    assert backend.post(f"{SERVICE}/evidence", json={"events": [first]}).json() == {"inserted": 0, "duplicates": 1}
    reordered = dict(first, request_fields=list(reversed(first["request_fields"])))
    assert backend.post(f"{SERVICE}/evidence", json={"events": [reordered]}).json()["duplicates"] == 1
    assert backend.post(f"{SERVICE}/evidence", json={"events": [dict(first, consumer_id="other")]}).status_code == 409

    scope = dict(AS_OF, method="POST", path_template=PATH)
    inventory = backend.get(f"{SERVICE}/consumers", params=dict(scope, limit=2))
    assert inventory.status_code == 200, inventory.text
    first_page = inventory.json()
    second_page = backend.get(f"{SERVICE}/consumers", params=dict(scope, after=first_page["next_after"])).json()
    rows = first_page["items"] + second_page["items"]
    assert {row["consumer_id"]: row["status"] for row in rows} == {
        "consumer_a": "active", "consumer_b": "active", "old": "stale",
    }
    assert second_page["next_after"] is None
    assert backend.get(f"{SERVICE}/consumers/only_staging", params=scope).status_code == 404
    assert backend.get(f"{SERVICE}/consumers/consumer_a", params=scope).json()["items"][0]["request_captures"] == 2
    assert backend.get(f"{SERVICE}/coverage", params=scope).json()["consumers"] == 3
    assert backend.get(f"{SERVICE}/fields/consumers", params=AS_OF).status_code == 422

    result = backend.get(f"{SERVICE}/fields/consumers", params=dict(scope, field="/items/*/role", direction="request")).json()
    consumers = {row["evidence"]["consumer_id"]: row["evidence"] for row in result["items"]}
    match = consumers["consumer_a"]
    assert match["classification"] == "observed_in_request"
    assert match["field_observations_in_window"] == 2  # Two events and one canonical field per event.
    assert match["field_evidence"]["evidence"]["factors"]["frequency"] == 14
    assert consumers["consumer_b"]["classification"] == "unknown"
    assert consumers["old"]["classification"] == "not_observed"

    assert backend.post(f"{SERVICE}/evidence", json={"events": [
        confirmation("consumer_a", "response", path("/profile/email")),
    ]}).status_code == 200
    response_rows = backend.get(
        f"{SERVICE}/fields/consumers", params=dict(scope, field="/profile/email"),
    ).json()["items"]
    assert {row["evidence"]["consumer_id"]: row["evidence"]["classification"] for row in response_rows} == {
        "consumer_a": "confirmed_dependency", "consumer_b": "unknown", "old": "not_observed",
    }
    dependencies = backend.get(f"{SERVICE}/consumers/consumer_a/dependencies", params=scope).json()["items"]
    assert {row["field"] for row in dependencies} == {"/profile/email"}

    assert backend.get(f"{SERVICE}/consumers", params=scope, headers=auth("r" * 43)).status_code == 200
    assert backend.get(f"{SERVICE.replace('orders', 'other')}/consumers", headers=auth("r" * 43)).status_code == 401
    assert backend.post(f"{SERVICE}/evidence", headers=auth("i" * 43), json={"events": [
        confirmation("consumer_b", "request", path("/x")),
    ]}).status_code == 403

    expired = backend.delete(f"{SERVICE}/evidence", params={"before": "2026-12-01T00:00:00Z"}).json()
    assert expired["deleted"] == 1
    assert backend.get(f"{SERVICE}/consumers/old", params=scope).status_code == 404


def test_saved_impact_uses_request_and_array_evidence(backend):
    previous = operation({"type": "object", "properties": {
        "items": {"type": "array", "items": {"type": "object", "properties": {"id": {"type": "integer"}}}},
    }}, request=True)
    previous["requestBody"]["content"]["application/json"]["schema"] = {
        "type": "object", "properties": {"role": {"type": "string"}},
    }
    updated = deepcopy(previous)
    response_fields = updated["responses"]["200"]["content"]["application/json"]["schema"]["properties"]
    response_fields["items"]["items"]["properties"]["id"]["type"] = "string"
    response_fields["extra"] = {"type": "string"}
    del updated["requestBody"]["content"]["application/json"]["schema"]["properties"]["role"]
    assert backend.post(f"{SERVICE}/evidence", json={"events": [
        interaction("sender", [path("/role")], [path("/items/0/id", 1)]),
        interaction("unknown", [], [path("/other")]),
        interaction("outside", [], [], observed_at="2026-10-01T00:00:00Z"),
        confirmation("verified", "request", path("/role")),
    ]}).status_code == 200
    request = {
        "baseline": contract({PATH: {"post": previous}}), "candidate": contract({PATH: {"post": updated}}),
        "field_level": True, **AS_OF,
    }
    response = backend.post(f"{SERVICE}/impact-reports", json=request)
    assert response.status_code == 201, response.text
    report = response.json()
    findings = {(row["change"]["schema_location"], row["change"]["field_path"]): row for row in report["findings"]}
    request_finding = findings[("request", "/role")]
    assert request_finding["change"]["breaking"]
    assert request_finding["field_evidence"]["observed_in_request"] == 1
    assert request_finding["coverage"]["consumers_with_field_exposure"] == 0
    assert request_finding["coverage"]["consumers_with_confirmed_dependencies"] == 1
    snapshots = backend.get(consumer_url(report, request_finding)).json()["consumers"]
    assert {row["consumer_id"]: row["classification"] for row in snapshots} == {
        "outside": "not_observed", "sender": "observed_in_request", "unknown": "unknown", "verified": "confirmed_dependency",
    }
    assert findings[("response", "/items/*/id")]["coverage"]["consumers_with_field_exposure"] == 1
    assert not findings[("response", "/extra")]["change"]["breaking"]
    impact = backend.get(f"{SERVICE}/fields/impact", params={
        "report_id": report["report_id"], "direction": "request", "field": "/role", "method": "POST", "path_template": PATH,
    }).json()
    assert impact["items"] == [request_finding]
    assert backend.get(f"{SERVICE}/impact-reports/{report['report_id']}").json() == report
    legacy = dict(request, environment=None, field_level=False)
    assert backend.post(f"{SERVICE}/impact-reports", json=legacy).json()["total_known_consumers"] == 0


def test_legacy_inventory_and_sensitive_fields(backend):
    legacy = observed("legacy_account", ["/ordinary"])
    assert backend.post("/v1/services/orders/evidence", json={"events": [legacy]}).status_code == 200
    items = backend.get(f"{SERVICE}/consumers", params={"as_of": END, "environment": "legacy"}).json()["items"]
    assert items[0]["consumer_id"] == "legacy_account"
    for field in (path("/password"), path("/nested/access_token"), path("/items/*/id"), path("/items/id", 1)):
        result = backend.post(f"{SERVICE}/evidence", json={"events": [interaction("account", [], [field])]})
        assert result.status_code == 422


def test_schema_matching_keeps_indexed_arrays_distinct_from_numeric_object_keys():
    from datetime import datetime

    signal = Signal.from_event(interaction("consumer", [path("/items/0/quantity", 1)], []))
    window = evidence_window(datetime.fromisoformat(END), 14, 14)
    exact, schema, numeric_property = ConsumerEvidence(), ConsumerEvidence(), ConsumerEvidence()
    signal.add(exact, window, "request", "/items/0/quantity")
    signal.add(schema, window, "request", "/items/*/quantity", schema_match=True)
    signal.add(numeric_property, window, "request", "/items/0/quantity", schema_match=True)
    assert exact.field_observations_in_window == schema.field_observations_in_window == 1
    assert numeric_property.field_observations_in_window == 0


def test_upgrade_preserves_phase1_data_and_indexes_inflight_legacy_writes(database):
    from datetime import datetime

    store = EvidenceStore(*database)

    def insert_legacy(connection, event_id, consumer):
        store._execute(
            connection, "INSERT INTO evidence VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("orders", event_id, "GET", PATH, 200, "2026-12-15T12:00:00.000000+00:00", json.dumps({
                "kind": "response_seen", "consumer_id": consumer,
                "fields": ["/id"], "observed_at": "2026-12-15T12:00:00.000000+00:00",
            })),
        )

    with store._connection() as connection:
        for statement in (*BASE_SCHEMA, *REPORT_HISTORY):
            connection.execute(statement)
        connection.execute("CREATE TABLE schema_migrations (revision INTEGER PRIMARY KEY)")
        connection.execute("INSERT INTO schema_migrations VALUES (1), (2)")
        insert_legacy(connection, "before_upgrade", "historic")
        connection.execute("INSERT INTO impact_reports VALUES ('orders', 'saved', '2026-12-15', 2, '{}', '{}')")
        connection.execute("""INSERT INTO impact_report_consumers
                            VALUES ('orders', 'saved', 'change', 'historic', 'observed_in_response', '{}')""")
    assert store.initialize() == len(MIGRATIONS)
    with store._connection() as connection:
        insert_legacy(connection, "during_upgrade", "inflight")
        assert connection.execute("SELECT classification FROM impact_report_consumers").fetchone() == ("observed_in_response",)
    with store.intelligence_events("orders", datetime.fromisoformat(END), environment="legacy") as events:
        assert {event[4]["consumer_id"] for event in events} == {"historic", "inflight"}
