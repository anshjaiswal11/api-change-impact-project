import json
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from impact.api import create_app


TOKEN = "api-impact-test-token"
COLLECTOR_TOKEN = "orders-collector-test-token"
REPORT_TOKEN = "orders-report-test-token"
SERVICE = "/v1/services/orders"
START = "2026-12-02T12:00:00Z"
END = "2026-12-16T12:00:00Z"
SEEN = "2026-12-15T12:00:00Z"
FIELD = "/delivery/estimated_date"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("API_IMPACT_INGEST_TOKENS", json.dumps({"orders": COLLECTOR_TOKEN}))
    monkeypatch.setenv("API_IMPACT_REPORT_TOKENS", json.dumps({"orders": REPORT_TOKEN}))
    with TestClient(create_app(db_path=tmp_path / "evidence.sqlite3", api_token=TOKEN)) as api:
        api.headers["Authorization"] = f"Bearer {TOKEN}"
        yield api


@pytest.fixture
def specs():
    root = Path(__file__).resolve().parents[1] / "examples"
    return {
        name: json.loads((root / f"{name}.json").read_text(encoding="utf-8"))
        for name in ("baseline", "candidate")
    }


def observed(consumer: str, fields: list[str], **changes):
    return {
        "event_id": str(uuid4()),
        "kind": "response_seen",
        "consumer_id": consumer,
        "observed_at": SEEN,
        "method": "GET",
        "path_template": "/orders/{id}",
        "status_code": 200,
        "fields": fields,
        **changes,
    }


def confirmed(consumer: str, field: str, source: str = "client_test"):
    event = observed(consumer, [])
    del event["fields"]
    return {**event, "kind": "dependency_confirmed", "field": field, "source": source}


def ingest(client, *events, service=SERVICE):
    return client.post(f"{service}/evidence", json={"events": events})


def compare(client, specs):
    return client.post(f"{SERVICE}/impact-reports", json={**specs, "as_of": END})


def test_customer_impact_uses_field_evidence_and_explicit_confirmations(client, specs):
    evidence = [
        observed("acme", [FIELD, "/item_count"], observed_at=START),
        confirmed("acme", FIELD, "customer_confirmation"),
        confirmed("acme", FIELD),
        observed("bay", [FIELD]),
        observed("bay", [FIELD], observed_at=END),
        observed("cove", ["/item_count"]),
        confirmed("direct", FIELD),
        observed("old", [FIELD], observed_at="2026-12-02T11:59:59Z"),
        observed("future", [FIELD], observed_at="2026-12-16T12:00:01Z"),
        observed("other-status", [FIELD], status_code=201),
        observed("other-route", [FIELD], path_template="/returns/{id}"),
    ]
    assert ingest(client, *evidence).json() == {"inserted": len(evidence), "duplicates": 0}
    assert ingest(client, observed("other-service", [FIELD]), service="/v1/services/external").is_success

    response = compare(client, specs)
    assert response.is_success, response.text
    report = response.json()
    assert report["evidence_scope"] == "observed_traffic_only"
    removed, type_changed = report["changes"]
    assert removed["field"] == FIELD
    assert removed["change"] == "field_removed"
    assert removed["coverage"] == {
        "response_consumers": 3, "consumers_sent_field": 2, "confirmed_consumers": 2,
        "unknown_consumers": 1,
    }
    accounts = {account["consumer_id"]: account for account in removed["consumers"]}
    assert {name: account["classification"] for name, account in accounts.items()} == {
        "acme": "confirmed_dependency",
        "bay": "observed_in_response",
        "cove": "unknown",
        "direct": "confirmed_dependency",
    }
    assert accounts["acme"]["confirmation_sources"] == ["client_test", "customer_confirmation"]
    assert accounts["bay"]["last_response_with_field_at"] == "2026-12-16T12:00:00.000000+00:00"
    assert accounts["direct"]["last_response_with_field_at"] is None
    assert type_changed["field"] == "/item_count"
    assert type_changed["change"] == "field_type_changed"
    assert type_changed["types_removed"] == ["integer"]
    assert type_changed["types_added"] == ["string"]
    assert {account["consumer_id"] for account in type_changed["consumers"]} == {"acme", "bay", "cove"}


def test_ingest_is_idempotent_and_conflict_rolls_back_batch(client):
    original = observed("acme", [FIELD, "/unrelated"])
    assert ingest(client, original).json() == {"inserted": 1, "duplicates": 0}
    retry = {
        **original, "fields": ["/unrelated", FIELD, FIELD],
        "observed_at": "2026-12-15T17:30:00+05:30",
    }
    assert ingest(client, retry).json() == {"inserted": 0, "duplicates": 1}
    new_event = observed("bay", [FIELD])
    conflict = {**original, "consumer_id": "different"}
    assert ingest(client, new_event, conflict).status_code == 409
    assert ingest(client, new_event).json() == {"inserted": 1, "duplicates": 0}
    assert ingest(client, conflict, service="/v1/services/other").status_code == 200


def test_escaped_diff_paths_match_structural_observations(client, specs):
    properties = specs["baseline"]["components"]["schemas"]["Order"]["properties"]
    properties["a/b~c.d"] = {"type": "string"}
    pointer = "/a~1b~0c.d"
    assert ingest(client, observed("acme", [pointer])).is_success

    response = compare(client, specs)
    assert response.is_success, response.text
    change = next(c for c in response.json()["changes"] if c["field"] == pointer)
    assert change["consumers"][0]["classification"] == "observed_in_response"


def test_empty_evidence_does_not_remove_contract_changes(client, specs):
    report = compare(client, specs).json()
    assert len(report["changes"]) == 2
    for change in report["changes"]:
        assert change["consumers"] == []
        assert all(count == 0 for count in change["coverage"].values())


def test_equal_specs_return_no_findings(client, specs):
    response = compare(client, {"baseline": specs["baseline"], "candidate": specs["baseline"]})
    assert response.is_success, response.text
    assert response.json()["changes"] == []


def test_external_references_are_rejected(client, specs):
    response_schema = specs["baseline"]["paths"]["/orders/{id}"]["get"]["responses"]["200"]
    response_schema["content"]["application/json"]["schema"]["$ref"] = "other.json#/Order"
    response = compare(client, specs)
    assert response.status_code == 422
    assert "other.json" not in response.text


def test_missing_bearer_and_raw_payload_fields_are_rejected(client, specs):
    client.headers.pop("Authorization")
    assert client.get("/healthz").json() == {"status": "ok"}
    assert compare(client, specs).status_code == 401
    assert ingest(client, observed("acme", [FIELD])).status_code == 401

    client.headers["Authorization"] = f"Bearer {TOKEN}"
    event = observed("acme", [FIELD], body={"email": "example@example.test"})
    response = ingest(client, event)
    assert response.status_code == 422
    assert "example@example.test" not in response.text


def test_collector_token_can_only_send_observations_to_its_service(client, specs):
    client.headers["Authorization"] = f"Bearer {COLLECTOR_TOKEN}"
    event = observed("acme", [FIELD])
    assert ingest(client, event, service="/v1/services/returns").status_code == 401
    assert compare(client, specs).status_code == 401
    assert ingest(client, event, confirmed("acme", FIELD)).status_code == 403
    assert ingest(client, event).json() == {"inserted": 1, "duplicates": 0}
    assert ingest(client, event).json() == {"inserted": 0, "duplicates": 1}

    client.headers["Authorization"] = f"Bearer {TOKEN}"
    assert ingest(client, confirmed("acme", FIELD)).status_code == 200
    removal = compare(client, specs).json()["changes"][0]
    assert removal["consumers"][0]["classification"] == "confirmed_dependency"


def test_ci_report_token_is_read_only_and_service_scoped(client, specs):
    client.headers["Authorization"] = f"Bearer {REPORT_TOKEN}"
    assert compare(client, specs).status_code == 200
    assert client.post("/v1/services/returns/impact-reports", json=specs).status_code == 401
    assert ingest(client, observed("acme", [FIELD])).status_code == 401


def test_customer_registration_is_idempotent_scoped_and_revocable(client, specs):
    service = "/v1/services/new-customer"
    path = f"{service}/credentials"
    ingest_token = "I" * 43
    report_token = "R" * 43
    payload = {
        "ingest_sha256": sha256(ingest_token.encode()).hexdigest(),
        "report_sha256": sha256(report_token.encode()).hexdigest(),
    }

    assert client.put(path, json=payload, headers={"Authorization": f"Bearer {REPORT_TOKEN}"}).status_code == 401
    assert client.put(f"{SERVICE}/credentials", json=payload).status_code == 409
    assert client.put(path, json=payload).json() == {"created": True}
    assert client.put(path, json=payload).json() == {"created": False}
    assert client.put("/v1/services/another-customer/credentials", json=payload).status_code == 409

    client.headers["Authorization"] = f"Bearer {ingest_token}"
    assert ingest(client, observed("alpha", [FIELD]), service=service).json()["inserted"] == 1
    assert ingest(client, confirmed("alpha", FIELD), service=service).status_code == 403
    assert client.post(f"{service}/impact-reports", json=specs).status_code == 401

    client.headers["Authorization"] = f"Bearer {report_token}"
    response = client.post(f"{service}/impact-reports", json={**specs, "as_of": END})
    assert response.json()["changes"][0]["consumers"][0]["consumer_id"] == "alpha"
    assert ingest(client, observed("alpha", [FIELD]), service=service).status_code == 401
    assert client.post("/v1/services/another-customer/impact-reports", json=specs).status_code == 401
    assert client.delete(path).status_code == 401

    client.headers["Authorization"] = f"Bearer {TOKEN}"
    assert client.put(path, json=payload).json() == {"created": False}
    assert client.delete(path).json() == {"revoked": True}
    assert client.delete(path).json() == {"revoked": False}
    assert client.put(path, json=payload).status_code == 409
    assert client.post(f"{service}/impact-reports", json={**specs, "as_of": END}).json()["changes"][0]["consumers"]
    client.headers["Authorization"] = f"Bearer {report_token}"
    assert client.post(f"{service}/impact-reports", json=specs).status_code == 401
