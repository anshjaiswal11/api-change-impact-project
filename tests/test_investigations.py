import json
import tarfile
from io import BytesIO

import pytest

from test_runtime import (
    INGEST, OTHER, OTHER_ADMIN, OTHER_READER, READER, account, api, backend, call, database,
    event, insert, map_consumer, provision, send,
)


def diagnostic(status=503, **changes):
    return dict(framework="express", route_source="template", tracking=True,
                dependencies=[dict(alias="courier", duration_ms=15, status_code=status)]) | changes


def test_failure_cohorts_and_recovery(api):
    insert(api, account("paying", "120"))
    map_consumer(api, "paying", "consumer_a", environment="production")
    context = diagnostic(exception="TypeError", fingerprint="a"*64)
    batch = [
        event(160, status_code=502, diagnostics=context),
        event(100, status_code=502, diagnostics=context),
        event(90, status_code=502, consumer_id="b", diagnostics=context),
        event(70, status_code=502, consumer_id=None, diagnostics=context),
        event(19, diagnostics=diagnostic(200)),
        event(20, consumer_id="b", api_version="v3"),
        event(21, consumer_id="b", path_template="/other"),
        event(22, consumer_id="b", status_code=302),
        event(23, consumer_id="c", status_code=401),
        event(81, consumer_id="d", status_code=422),
        event(10, environment="staging", consumer_id="b"),
    ]
    assert send(api, batch).json()["inserted"] == len(batch)
    assert send(api, batch).json()["duplicates"] == len(batch)
    assert send(api, [batch[0] | {"diagnostics": diagnostic(429)}]).status_code == 409
    result = call(api, "/investigations", token=READER)
    assert result["coverage"]["requests"] == 10
    issue = result["problems"][0]
    assert issue["exception"] == "TypeError" and issue["failures"] == 4
    assert issue["accounts"] == ["paying"]
    assert issue["consumers_without_later_success"] == issue["consumers_with_later_success"] == 1
    assert issue["unattributed_failures"] == 1 and issue["absent_from_previous_window"] is None
    dep, = result["dependencies"]
    assert dep["calls"] == 5 and dep["co_failures"] == 4 and dep["without_errors"] == 1
    assert dep["failure_rate_with_errors"] == 1 and dep["failure_rate_without_errors"] == 0
    assert not dep["sufficient_samples"]
    assert result["activation"]["without_success"] == 2
    assert result["activation"]["auth_failures"] == result["activation"]["validation_responses"] == 1
    assert call(api, "/investigations", customer_id="paying")["coverage"]["requests"] == 3
    assert call(api, "/investigations", api_version="v3")["problems"] == []
    assert call(api, "/investigations", limit=1)["next_offset"] == 1
    assert call(api, "/investigations", limit=1, offset=1)["problems"][0]["failures"] == 1


def test_issue_inbox_filters_pagination_and_distribution(api):
    context = diagnostic(exception="TypeError", fingerprint="f"*64)
    insert(api, account("linked", "120"))
    map_consumer(api, "linked", "consumer_a", environment="production")
    batch = [event(350+i) for i in range(22)] + [
        event(120, status_code=503, duration_ms=50, diagnostics=context),
        event(80, status_code=503, duration_ms=51, diagnostics=context),
        event(60, status_code=401, consumer_id="anonymous_b", duration_ms=2600, path_template="/auth"),
        event(15, duration_ms=250, diagnostics=diagnostic(200)),
        event(30, environment="sandbox", status_code=503)]
    assert send(api, batch).is_success
    first = call(api, "/issues", token=READER, limit=1)
    assert first["total"] == 2 and first["next_offset"] == 1
    issue, = first["items"]
    assert issue["accounts"] == ["linked"] and issue["absent_from_previous_window"]
    assert sum(issue["occurrences"]) == 2 and len(issue["occurrences"]) == 10
    assert issue["upstream_failures"] == [{"alias": "courier", "requests": 2}]
    assert issue["consumers_with_later_success"] == 1
    assert call(api, "/issues", limit=1, offset=1)["items"][0]["status_code"] == 401
    assert call(api, "/issues", category="new", search="typeerror")["total"] == 1
    assert call(api, "/issues", category="client", search="orders")["total"] == 0
    assert call(api, "/issues", category="unrecovered")["items"][0]["status_code"] == 401
    assert call(api, "/issues", sort="last_seen")["items"][0]["status_code"] == 401
    assert call(api, "/issues", sort="customers")["items"][0]["affected_accounts"] == 1
    assert call(api, "/issues", category="server")["total"] == 1
    assert call(api, "/issues", environment="staging")["total"] == 0
    call(api, "/issues", sort="invalid", code=422)
    slow = call(api, "/metrics/endpoints", sort="latency", limit=1)
    assert slow["items"][0]["subject"] == "GET /auth"
    busiest = call(api, "/metrics/endpoints", sort="requests", limit=1)
    assert busiest["items"][0]["subject"] == "GET /orders/{id}"
    dist = call(api, "/dashboard")["service"]["items"][0]["observed"]["latency_distribution"]
    assert [b["requests"] for b in dist] == [1, 1, 1, 0, 0, 0, 1]


def test_contract_discovery_and_isolation(api):
    provision(api, OTHER, "other", OTHER_ADMIN, OTHER_READER)
    for path in ("/investigations", "/observed-openapi", "/issues"):
        call(api, path, token=INGEST, code=401)
        call(api, path, service_id="other", code=404)
    assert call(api, "/investigations")["activation"]["median_seconds_to_success"] is None
    assert send(api, [
        event(60, diagnostics=diagnostic()),
        event(120, status_code=422),
        event(20, path_template="/__unmatched__", diagnostics=diagnostic(route_source="unmatched")),
        event(40, path_template="/hidden", environment="other"),
        event(450, path_template="/old"),
    ]).is_success
    draft = call(api, "/observed-openapi", token=READER)
    assert set(draft["paths"]) == {"/orders/{id}"}
    path = draft["paths"]["/orders/{id}"]
    assert path["parameters"][0]["name"] == "id"
    assert set(path["get"]["responses"]) == {"200", "422"}
    assert draft["x-specferry-skipped-observations"] == 1
    assert "consumer_a" not in str(draft)
    ops = {item["operation"]: item for item in call(api, "/investigations")["operations"]}
    assert ops["GET /old"]["state"] == "not_seen"
    assert ops["GET /orders/{id}"]["error_rate_change"] is None


def test_diagnostic_limits_and_attempts(api):
    for bad in [diagnostic(url="private"), diagnostic(exception="Error"), diagnostic(fingerprint="x"),
                diagnostic(dependencies=diagnostic()["dependencies"]*9),
                diagnostic(dependencies=[dict(alias="http://private", duration_ms=2, status_code=200)]),
                diagnostic(tracking=False), diagnostic(omitted_calls=-1)]:
        assert send(api, [event(), event(diagnostics=bad)]).status_code == 422
    assert not call(api, "/investigations")["coverage"]["requests"]
    ctx = diagnostic()
    ctx["dependencies"] *= 3
    assert send(api, [event(status_code=502, diagnostics=ctx),
                      event(status_code=503, diagnostics=diagnostic(omitted_calls=2))]).is_success
    result = call(api, "/investigations")
    assert result["coverage"]["omitted_calls"] == 2
    dep, = result["dependencies"]
    assert dep["incomplete_requests"] == 1 and dep["calls"] == 4
    assert dep["with_errors"] == dep["co_failures"] == 1


@pytest.mark.parametrize("revision", [9, 10])
def test_telemetry_survives_upgrade(database, monkeypatch, revision):
    from impact import migrate
    from impact.store import EvidenceStore

    store = EvidenceStore(*database)
    with monkeypatch.context() as prior:
        prior.setattr(migrate, "MIGRATIONS", migrate.MIGRATIONS[:revision])
        assert store.initialize() == revision
        with store._connection() as conn:
            conn.execute("""INSERT INTO runtime_events VALUES
                ('orders','test','production','2026-12-01T00:00:00+00:00','GET','/orders',
                 'v1',NULL,200,20,NULL,1)""")
    assert store.initialize() == store.initialize() == len(migrate.MIGRATIONS)
    with store._connection() as conn:
        assert conn.execute("SELECT api_version, status_code, diagnostics_json FROM runtime_events").fetchone() == (
            "v1", 200, None)


def test_node_download(api):
    package = api.get("/console/specferry-node.tgz")
    assert package.is_success and package.content == api.get("/console/specferry-node.tgz").content
    with tarfile.open(fileobj=BytesIO(package.content), mode="r:gz") as contents:
        assert set(contents.getnames()) == {"package/"+p for p in (
            "index.js", "review.js", "index.d.ts", "apiImpact.js", "README.md", "package.json")}
        manifest = json.load(contents.extractfile("package/package.json"))
        assert manifest["name"] == "@specferry/node" and "scripts" not in manifest
        assert "devDependencies" not in manifest
