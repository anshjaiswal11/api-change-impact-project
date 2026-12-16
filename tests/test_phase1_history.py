import json
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from hashlib import sha256
from time import perf_counter
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import make_conninfo

from impact.api import create_app
from impact.migrate import BASE_SCHEMA, MIGRATIONS
from impact.models import EvidenceBatch
from impact.store import EvidenceStore
from integrations.github.pr_impact import PullRevision, render_comment
from test_api import END, FIELD, SEEN, SERVICE, TOKEN, confirmed, observed, specs


REPORTS = "/v2/services/orders/impact-reports"
EXPOSURE_FINDING = "/delivery/estimated_date"


@pytest.fixture(params=["sqlite", "postgresql"])
def database(request, tmp_path):
    path = tmp_path / "phase1.sqlite3"
    if request.param == "sqlite":
        yield path, None
        return

    url = os.environ.get("API_IMPACT_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set API_IMPACT_TEST_DATABASE_URL to a disposable PostgreSQL database.")
    schema_name = f"impact_test_{uuid4().hex}"
    schema = sql.Identifier(schema_name)
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
        try:
            yield path, make_conninfo(url, options=f"-c search_path={schema_name}")
        finally:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))


@pytest.fixture
def backend(database, monkeypatch):
    for name in ("API_IMPACT_INGEST_TOKENS", "API_IMPACT_REPORT_TOKENS"):
        monkeypatch.delenv(name, raising=False)
    path, url = database
    with TestClient(create_app(db_path=path, database_url=url, api_token=TOKEN)) as client:
        client.headers["Authorization"] = f"Bearer {TOKEN}"
        yield client


def field_finding(report, field=EXPOSURE_FINDING):
    return next(finding for finding in report["findings"] if finding["change"]["field_path"] == field)


def analyze(client, specs, **options):
    response = client.post(REPORTS, json={**specs, "as_of": END, **options})
    assert response.status_code == 201, response.text
    return response.json()


def consumer_url(report, finding):
    return f"{REPORTS}/{report['report_id']}/findings/{finding['change']['change_id']}/consumers"


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def register(client, ingestion, report):
    response = client.put(f"{SERVICE}/credentials", json=credentials(ingestion, report))
    assert response.json() == {"created": True}, response.text


def credentials(ingestion, report):
    return {"ingest_sha256": sha256(ingestion.encode()).hexdigest(), "report_sha256": sha256(report.encode()).hexdigest()}


def test_evidence_freshness_coverage_comparison_and_snapshot(backend, specs):
    payload = [
        observed("alpha", [FIELD]),
        confirmed("alpha", FIELD, "customer_confirmation") | {"observed_at": "2026-12-14T17:30:00+05:30"},
        confirmed("alpha", FIELD, "customer_confirmation") | {"observed_at": "2026-12-13T12:00:00Z"},
        confirmed("alpha", FIELD, "sdk_signal") | {"observed_at": "2026-12-10T12:00:00Z"},
        confirmed("alpha", FIELD, "client_test") | {"observed_at": "2026-12-15T12:00:00Z"},
        observed("exposed", [FIELD]),
        observed("exposed", [FIELD], observed_at=END),
        observed("unknown", []),
        observed("historical", [FIELD], observed_at="2026-12-01T00:00:00Z"),
        observed("stale_exposure", [FIELD], observed_at="2026-12-08T12:00:00Z"),
        confirmed("expired_confirmation", FIELD) | {"observed_at": "2026-12-08T12:00:00Z"},
        observed("future", [FIELD], observed_at="2026-12-17T12:00:00Z"),
        observed("other_route", [FIELD], path_template="/elsewhere"),
    ]
    assert backend.post(f"{SERVICE}/evidence", json={"events": payload}).json()["inserted"] == 13
    baseline_options = {"freshness_days": 3, "baseline_version": "orders-1.0", "baseline_git_sha": "a" * 40}
    first = analyze(backend, specs, **baseline_options)
    assert first["baseline_version"] == "orders-1.0"
    assert first["baseline_git_sha"] == "a" * 40
    assert first["observed_consumers_in_window"] == 6
    finding = field_finding(first)
    coverage = finding["coverage"]
    assert coverage["total_known_consumers"] == 7
    assert coverage["known_consumers_in_change_scope"] == 6
    assert coverage["consumers_observed_in_window"] == 5
    assert coverage["consumers_with_field_exposure"] == 3
    assert coverage["consumers_with_confirmed_dependencies"] == 1
    assert coverage["consumers_with_unknown_dependencies"] == 2
    assert coverage["consumers_with_no_field_observation"] == 3
    assert coverage["consumers_classified_not_observed"] == 1
    assert coverage["stale_evidence_count"] == 3
    assert coverage["last_successful_ingestion_at"] is not None
    confidence = finding["confidence"]
    assert confidence["assessment"] == "confirmed_for_some"
    assert confidence["confirmation_quality"] == {"client_test": 1, "customer_confirmation": 1}
    assert confidence["field_observations_in_window"] == 4
    assert confidence["consumers_with_repeated_field_observations"] == 1
    assert confidence["safety_assessment"] == "undetermined"

    url = consumer_url(first, finding)
    first_page = backend.get(url, params={"limit": 2}).json()
    assert [row["consumer_id"] for row in first_page["consumers"]] == ["alpha", "expired_confirmation"]
    second_page = backend.get(url, params={"after": first_page["next_consumer_id"]}).json()
    consumers = {row["consumer_id"]: row for row in first_page["consumers"] + second_page["consumers"]}
    assert consumers["alpha"]["last_confirmation_at"] == SEEN
    assert consumers["alpha"]["confirmations_by_source"]["customer_confirmation"] == "2026-12-14T12:00:00Z"
    assert consumers["exposed"]["classification"] == "observed_in_response"
    assert consumers["exposed"]["active_confirmation_sources"] == []
    assert consumers["unknown"]["classification"] == "unknown"
    assert consumers["historical"]["classification"] == "not_observed"
    assert consumers["historical"]["last_response_with_field_at"] == "2026-12-01T00:00:00Z"
    assert consumers["stale_exposure"]["field_observation_freshness"] == "stale"
    assert consumers["expired_confirmation"]["classification"] == "unknown"
    assert consumers["expired_confirmation"]["confirmation_freshness"] == "stale"
    assert second_page["next_consumer_id"] is None

    assert backend.post(f"{SERVICE}/evidence", json={"events": [confirmed("exposed", FIELD)]}).status_code == 200
    second = analyze(backend, specs, **baseline_options)
    assert backend.get(f"{REPORTS}/{first['report_id']}").json() == first
    assert backend.get(url, params={"limit": 2}).json() == first_page
    comparison = backend.get(f"{REPORTS}/compare", params={
        "previous": first["report_id"], "current": second["report_id"],
    }).json()
    assert comparison["introduced"] == [] and comparison["resolved"] == []
    assert comparison["changed"] == [{
        "change_id": finding["change"]["change_id"], "contract_changed": False,
        "consumers": [{"consumer_id": "exposed", "previous": "observed_in_response", "current": "confirmed_dependency"}],
    }]

    no_changes = analyze(backend, {**specs, "candidate": specs["baseline"]})
    assert no_changes["findings"] == []
    resolved = backend.get(f"{REPORTS}/compare", params={
        "previous": second["report_id"], "current": no_changes["report_id"],
    }).json()
    assert set(resolved["resolved"]) == {row["change"]["change_id"] for row in second["findings"]}
    introduced = backend.get(f"{REPORTS}/compare", params={
        "previous": no_changes["report_id"], "current": second["report_id"],
    }).json()
    assert introduced["introduced"] == resolved["resolved"]
    page = backend.get(REPORTS, params={"limit": 1}).json()
    assert page["reports"][0]["report_id"] == no_changes["report_id"]
    older = backend.get(REPORTS, params={"limit": 1, "before": page["next_report_id"]}).json()
    assert older["reports"][0]["report_id"] == second["report_id"]


def test_authorization_rotation_and_retention_preserve_snapshot(backend, specs):
    ingest_token, report_token, next_ingest, next_report = [letter * 43 for letter in "abcd"]
    register(backend, ingest_token, report_token)
    other = "/v1/services/other"
    assert backend.put(f"{other}/credentials", json=credentials("e" * 43, "f" * 43)).status_code == 200
    event = observed("account", [FIELD])
    assert backend.post(f"{SERVICE}/evidence", headers=auth(ingest_token), json={"events": [event]}).status_code == 200
    assert backend.post(f"{SERVICE}/evidence", headers=auth(report_token), json={"events": [event]}).status_code == 401
    assert backend.post(
        f"{SERVICE}/evidence", headers=auth(ingest_token), json={"events": [confirmed("account", FIELD)]},
    ).status_code == 403
    assert backend.post(REPORTS, headers=auth(ingest_token), json=specs).status_code == 401
    assert backend.post(REPORTS, headers=auth(report_token), json={**specs, "as_of": END}).status_code == 201
    report = analyze(backend, specs)
    first_url = consumer_url(report, field_finding(report))
    original = backend.get(first_url, headers=auth(report_token)).json()
    assert [row["consumer_id"] for row in original["consumers"]] == ["account"]
    assert backend.get(REPORTS, headers=auth("f" * 43)).status_code == 401
    assert backend.get(REPORTS.replace("orders", "other") + "/" + report["report_id"], headers=auth("f" * 43)).status_code == 404

    rotation = "/v2/services/orders/credentials/rotate"
    assert backend.post(rotation, headers=auth(report_token), json=credentials(next_ingest, next_report)).status_code == 401
    assert backend.post(rotation, json=credentials(next_ingest, "f" * 43)).status_code == 409
    assert backend.get(first_url, headers=auth(report_token)).status_code == 200
    assert backend.post(rotation, json=credentials(next_ingest, next_report)).json() == {"rotated": True}
    assert backend.post(rotation, json=credentials(next_ingest, next_report)).json() == {"rotated": False}
    assert backend.get(first_url, headers=auth(report_token)).status_code == 401
    assert backend.post(f"{SERVICE}/evidence", headers=auth(ingest_token), json={"events": [event]}).status_code == 401
    assert backend.get(first_url, headers=auth(next_report)).json() == original

    expiry = "/v2/services/orders/evidence"
    assert backend.delete(expiry, params={"before": END}, headers=auth(next_report)).status_code == 401
    assert backend.delete(expiry, params={"before": "2099-01-01T00:00:00Z"}).status_code == 422
    cutoff = "2026-12-16T00:00:00Z"
    assert backend.delete(expiry, params={"before": cutoff}).json()["deleted"] == 1
    assert backend.delete(expiry, params={"before": cutoff}).json()["deleted"] == 0
    assert backend.post(f"{SERVICE}/evidence", headers=auth(next_ingest), json={"events": [event]}).status_code == 409
    assert backend.get(first_url, headers=auth(next_report)).json() == original
    after_expiry = analyze(backend, specs)
    assert field_finding(after_expiry)["confidence"]["assessment"] == "insufficient_telemetry"
    assert field_finding(after_expiry)["confidence"]["safety_assessment"] == "undetermined"
    assert backend.delete(f"{SERVICE}/credentials").json() == {"revoked": True}
    assert backend.put(f"{SERVICE}/credentials", json=credentials(next_ingest, next_report)).status_code == 409

    # Even a report-only service ID remains reserved if its credentials are revoked.
    empty = backend.post("/v2/services/other/impact-reports", json={**specs, "as_of": END})
    assert empty.status_code == 201
    assert backend.delete(f"{other}/credentials").status_code == 200
    assert backend.put(f"{other}/credentials", json=credentials("g" * 43, "h" * 43)).status_code == 409


def test_concurrent_migrations_and_idempotent_ingestion(database):
    store = EvidenceStore(*database)
    events = EvidenceBatch.model_validate({"events": [observed("same", [FIELD, FIELD])]}).events
    with ThreadPoolExecutor(max_workers=6) as pool:
        assert set(pool.map(lambda _: store.initialize(), range(6))) == {len(MIGRATIONS)}
        outcomes = list(pool.map(lambda _: store.save("orders", events), range(12)))
    assert sorted(outcomes) == [0] * 11 + [1]


def test_large_dataset_is_scoped_and_consumers_are_paginated(backend, database, specs):
    store = EvidenceStore(*database)
    seed_time = perf_counter()
    for batch in range(20):
        events = EvidenceBatch.model_validate({
            "events": [observed(f"account_{index % 200:03d}", [FIELD]) for index in range(batch * 500, (batch + 1) * 500)],
        }).events
        assert store.save("orders", events) == 500
    assert backend.post(f"{SERVICE.replace('orders', 'other')}/evidence", json={
        "events": [observed("outsider", [FIELD])],
    }).status_code == 200
    read_time = perf_counter()
    report = analyze(backend, specs)
    finding = field_finding(report)
    assert finding["confidence"]["field_observations_in_window"] == 10_000
    assert finding["coverage"]["consumers_with_field_exposure"] == 200
    assert report["total_known_consumers"] == 200
    page = backend.get(consumer_url(report, finding), params={"limit": 10}).json()
    assert len(page["consumers"]) == 10 and page["next_consumer_id"] == "account_009"
    print(f"{'PostgreSQL' if database[1] else 'SQLite'} 10,000 events: "
          f"ingest {read_time - seed_time:.3f}s; analyze, persist and first page {perf_counter() - read_time:.3f}s")


def test_existing_sqlite_database_migrates_in_place(tmp_path):
    db = tmp_path / "previous.sqlite3"
    with sqlite3.connect(db) as conn:
        for statement in BASE_SCHEMA:
            conn.execute(statement)
        conn.execute("INSERT INTO evidence VALUES (?, ?, ?, ?, ?, ?, ?)", (
            "orders", str(uuid4()), "GET", "/orders/{id}", 200, "2026-12-15T12:00:00.000000+00:00", json.dumps({
                "kind": "response_seen", "consumer_id": "legacy", "fields": [FIELD],
                "observed_at": "2026-12-15T12:00:00.000000+00:00",
            }),
        ))
        conn.execute("INSERT INTO service_credentials VALUES (?, ?, ?)", ("orders", "report", "c" * 64))
    store = EvidenceStore(db)
    assert store.initialize() == store.initialize() == len(MIGRATIONS)
    assert store.matches_service_credential("orders", "report", "c" * 64)
    with store.analysis_evidence(
        "orders", [("GET", "/orders/{id}")], datetime.fromisoformat(SEEN), datetime.fromisoformat(END),
    ) as state:
        count, in_window, last_ingest, events = state
        assert count == in_window == 1 and last_ingest is None
        assert next(events)[3]["consumer_id"] == "legacy"


def test_input_limits_and_v1_github_comment_compatibility(backend, specs):
    oversized = b"x" * (4 * 1024 * 1024 + 1)
    assert backend.post(REPORTS, content=oversized).status_code == 413
    assert backend.post(REPORTS, content=iter((oversized[:2_000_000], oversized[2_000_000:]))).status_code == 413
    for invalid in (
        {"freshness_days": "3"}, {"as_of": 1800000000}, {"as_of": "1800000000"}, {"as_of": "2026-12-16T12:00:00"},
    ):
        response = backend.post(REPORTS, json={**specs, **invalid})
        assert response.status_code == 422
        assert all("input" not in item for item in response.json()["detail"])
    assert backend.post(f"{SERVICE}/evidence", json={"events": [observed("github_account", [FIELD])]}).status_code == 200
    raw = backend.post(f"{SERVICE}/impact-reports", json={**specs, "as_of": END})
    assert raw.status_code == 200
    assert set(raw.json()) == {"service_id", "window_start", "window_end", "evidence_scope", "changes"}
    revision = PullRevision(base_sha="a" * 40, head_sha="b" * 40, same_repository=True)
    private = render_comment("<!-- impact -->", revision, raw.json(), None, True)
    public = render_comment("<!-- impact -->", revision, raw.json(), None, False)
    assert "github_account" in private and "github_account" not in public
    assert "Endpoint accounts observed: 1" in public
