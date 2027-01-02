from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from time import perf_counter
from uuid import uuid4

import pytest

from impact.runtime_metrics import detect
from impact.runtime_models import Policy, Scope
from impact.runtime_store import Sample
from test_api import SERVICE, specs
from test_business_impact import (
    ADMIN, OTHER, OTHER_ADMIN, OTHER_READER, READER, TENANT, account, insert, map_consumer, provision, save_report,
)
from test_phase1_history import analyze, auth, backend, database, register


ROOT = f"{TENANT}/runtime"
TELEMETRY = f"{SERVICE}/telemetry"
INGEST = "i" * 43
REPORT = "r" * 43


def now():
    return datetime.now(timezone.utc)


def event(age=60, **changes):
    return dict({
        "event_id": str(uuid4()), "service_id": "orders", "environment": "production",
        "observed_at": (now() - timedelta(seconds=age)).isoformat(), "consumer_id": "consumer_a",
        "method": "GET", "path_template": "/orders/{id}", "status_code": 200, "duration_ms": 10,
        "api_version": "v2",
    }, **changes)


def send(client, events, token=INGEST):
    return client.post(TELEMETRY, headers=auth(token), json={"events": events})


@pytest.fixture
def api(backend):
    provision(backend)
    register(backend, INGEST, REPORT)
    return backend


def call(client, path, method="GET", *, token=ADMIN, code=200, body=None, **params):
    result = client.request(method, ROOT + path, headers=auth(token), params={"service_id": "orders", **params}, json=body)
    assert result.status_code == code, result.text
    assert result.headers["cache-control"] == "no-store"
    return result.json()


def test_ingestion_auth_idempotency_atomicity_and_retention(api):
    original = event()
    assert send(api, [original], REPORT).status_code == 401
    assert send(api, [original], ADMIN).status_code == 401
    assert api.post("/v1/services/other/telemetry", headers=auth(INGEST), json={"events": [original]}).status_code == 401
    for change in ({"duration_ms": "2"}, {"duration_ms": -1}, {"path_template": "/orders?token=secret"},
                   {"service_id": "other"}, {"headers": "secret"}, {"observed_at": "2026-12-17T10:00:00"},
                   {"observed_at": (now() + timedelta(days=1)).isoformat()}, {"status_code": None}):
        invalid = send(api, [original | change])
        assert invalid.status_code == 422 and "secret" not in invalid.text
    assert send(api, [original] * 501).status_code == 422
    assert send(api, [original, original]).json() == {"inserted": 1, "duplicates": 1}
    assert send(api, [event(), original | {"status_code": 500}]).status_code == 409
    assert send(api, [original]).json()["duplicates"] == 1
    call(api, "/metrics", token=INGEST, code=401)
    call(api, "/evaluate", "POST", token=READER, code=403)
    provision(api, OTHER, "other", OTHER_ADMIN, OTHER_READER)
    assert api.get(f"{OTHER}/runtime/metrics?service_id=orders", headers=auth(OTHER_READER)).status_code == 404
    call(api, "/metrics", service_id="other", code=404)
    assert call(api, "/metrics", token=READER)["items"][0]["observed"]["requests"] == 1
    assert call(api, "/metrics", environment="test")["items"][0]["health"]["score"] is None
    older = event(2 * 86400)
    assert send(api, [older]).status_code == 200
    call(api, "/policy", "PUT", body={"retention_days": 1})
    assert call(api, "/telemetry", "DELETE")["deleted"] == 1
    call(api, "/policy", "PUT", body={"retention_days": 30})
    assert send(api, [older]).status_code == 409


def test_readiness_and_private_cache_headers(api, monkeypatch):
    import sqlite3
    from impact.store import EvidenceStore

    assert api.get("/readyz").json() == {"status": "ready"}
    assert send(api, [event()]).headers["cache-control"] == "no-store"
    for path in ("/v2/services/orders/impact-reports", "/readyz"):
        assert api.get(path).headers["cache-control"] == "no-store"

    def unavailable(self):
        raise sqlite3.OperationalError("private database address")

    monkeypatch.setattr(EvidenceStore, "schema_ready", unavailable)
    assert api.get("/healthz").status_code == 200
    failure = api.get("/readyz")
    assert failure.status_code == 503 and "private" not in failure.text


def test_console_assets_and_timeline(api):
    index = api.get("/")
    assert index.status_code == 200 and "workspace" in index.text
    assert "frame-ancestors 'none'" in index.headers["content-security-policy"]
    assert "Which partners" in index.text and 'href="/app#shipping"' in index.text and 'href="/app"' in index.text
    assert '<dialog id="accountDialog"' in index.text and 'id="homeAuth"' in index.text
    assert "Sign up" in index.text and "Sign in" in index.text
    for route in ("node", "fastapi", "github", "openapi"):
        assert f'href="/app#setup={route}"' in index.text
    app = api.get("/app")
    assert app.status_code == 200 and 'id="auth"' in app.text
    assert app.headers["content-security-policy"] == index.headers["content-security-policy"]
    for asset in ("ferry1600.webp", "ferry780.webp", "mark.svg", "dm.woff2", "news.woff2"):
        assert api.get("/console/" + asset).status_code == 200
    for asset in ("app.js", "style.css", "foundation.css", "sandbox.js", "visuals.js", "preview.js",
                  "reviews.js", "insights.js", "landing.js", "landing.css", "session.js", "monitor.js"):
        page = api.get("/console/" + asset)
        assert page.status_code == 200
        assert ADMIN not in page.text and INGEST not in page.text
    assert api.get("/console/api.py").status_code == 404
    call(api, "/dashboard", token=INGEST, code=401)
    call(api, "/dashboard", window="2h", code=422)
    assert send(api, [event(90), event(20, status_code=503, duration_ms=1050),
                      event(10, environment="other")]).is_success
    dashboard = call(api, "/dashboard", token=READER, window="1m")
    assert dashboard["flow"]["omitted_requests"] == 0
    link, = dashboard["flow"]["links"]
    assert link["requests"] == link["failed"] == 1
    assert link["endpoint"] == "GET /orders/{id}"
    assert "consumer_a" not in str(link)
    points = dashboard["timeline"]
    assert len(points) == 20
    assert sum(p["requests"] for p in points[:10]) == 1
    assert sum(p["requests"] for p in points[10:]) == 1
    assert sum(p["failed"] for p in points) == 1
    assert max(p["p95_ms"] or 0 for p in points) == 1050
    assert all(p["p95_ms"] is None for p in points if not p["requests"])


def test_distribution_errors_and_slo(api):
    events = [event(duration_ms=i, status_code=500 if i <= 5 else 404 if i <= 10 else 200)
              for i in range(1, 101)]
    events[0]["error"] = "application"
    events[1].update(error="connection", status_code=None)
    events[2].update(error="timeout", status_code=None)
    assert send(api, events).json()["inserted"] == 100
    for window in ("1m", "5m", "15m", "1h", "24h", "7d"):
        row = call(api, "/metrics/endpoints", window=window)
        if window == "1m":
            assert not row["items"][0]["observed"]["requests"]
    item = row["items"][0]
    data = item["observed"]
    assert [data[f"p{p}_ms"] for p in (50, 90, 95, 99)] == [50, 90, 95, 99]
    assert data["average_ms"] == 50.5 and data["min_ms"] == 1 and data["max_ms"] == 100
    assert data["success_rate"] == .9 and data["error_rate"] == .1
    assert data["rate_5xx"] == .03 and data["rate_4xx"] == .05
    assert data["timeouts"] == data["connection_failures"] == data["application_errors"] == 1
    score = item["health"]
    assert score["score"] == round(sum(v or 0 for v in score["contributions"].values()), 2)
    assert call(api, "/health", api_version="unknown")["items"][0]["health"]["status"] == "insufficient_data"
    call(api, "/slo", "POST", body={"availability": .95, "max_p95_ms": 80, "kind": "customer_sla_reference"})
    budget = call(api, "/slo/error-budget")
    assert budget["allowed_failures"] == 5 and budget["consumed_fraction"] == 2
    assert budget["exhausted"] and budget["sla_compliance"] == "unassessed"
    assert set(budget["breaches"]) == {"availability", "p95_ms", "rate_5xx"}


def test_low_volume_and_traffic_detection():
    end = now()
    scope = Scope(service_id="orders")
    sample = Sample(end, "GET", "/health", "v1", "one", None, 200, 10, None, 1)
    prior = sample._replace(at=end - timedelta(minutes=6))
    assert detect([prior], [sample._replace(status=500)], end, Policy(), scope) == []
    drops = detect([prior] * 20, [], end, Policy(), scope)
    assert drops and all(a.metric == "requests" and a.observed == 0 for a in drops)
    spikes = detect([prior] * 20, [sample] * 40, end, Policy(), scope)
    assert any(a.group == "service" and a.observed == 40 for a in spikes)
    assert not detect([prior] * 20, [sample._replace(sampling=.5)] * 40, end, Policy(), scope)


def test_evaluation_alerts_deployment_and_customer_correlation(api, specs):
    insert(api, account("paying", "120"))
    map_consumer(api, "paying", "consumer_a", environment="production")
    technical = analyze(api, specs, field_level=True, environment="production", candidate_git_sha="a" * 40)
    business = save_report(api, technical["report_id"])
    component = {"kind": "endpoint", "api_version": "v2", "method": "GET", "path_template": "/orders/{id}"}
    dep = api.post(f"{TENANT}/lifecycle/deprecations", headers=auth(ADMIN), json={
        "service_id": "orders", "component": component, "status": "deprecated",
    }).json()
    release = {"deployment_id": "deploy1", "version": "v2", "commit_sha": "a" * 40, "status": "success",
               "deployed_at": (now() - timedelta(seconds=300)).isoformat(), "technical_report_id": technical["report_id"]}
    call(api, "/deployments", "POST", body=release)
    call(api, "/deployments", "POST", body=release)
    call(api, "/deployments", "POST", body=release | {"commit_sha": "b" * 40}, code=409)
    call(api, "/policy", "PUT", body={"channels": ["in_app", "webhook"]})
    earlier = [event(400) for _ in range(30)]
    failed = [event(status_code=503, duration_ms=900) for _ in range(30)]
    peers = [event(consumer_id="consumer_b") for _ in range(30)]
    assert send(api, earlier + failed + peers).json()["inserted"] == 90
    result = call(api, "/evaluate", "POST")
    found = {(a["group"], a["metric"]) for a in result["anomalies"]}
    assert {("endpoint", "rate_5xx"), ("service", "p95_ms"), ("service", "p99_ms"),
            ("consumer", "error_rate"), ("customer", "error_rate"), ("version", "requests")} <= found
    context = result["incident_hypothesis"]
    assert context["affected_customers"] == ["paying"] and context["affected_consumers"] == ["consumer_a"]
    assert context["contract_changes"][0]["report_id"] == technical["report_id"]
    assert context["business_context"]["business_report_id"] == business["report_id"]
    assert context["lifecycle"][0]["deprecation_id"] == dep["deprecation_id"]
    assert "causation" in context["hypothesis"]
    comparison = call(api, "/deployments/deploy1")
    assert set(comparison["potential_regressions"]) == {"p95_ms", "p99_ms", "rate_5xx"}
    assert comparison["related_anomalies"]
    assert comparison["pre_health"]["score"] > comparison["post_health"]["score"]
    alerts = call(api, "/alerts", limit=100)["items"]
    assert any(a["condition"] == "budget_exhausted" for a in alerts)
    call(api, "/alerts", "POST")
    assert len(call(api, "/alerts", limit=100)["items"]) == len(alerts)
    identifier = alerts[0]["alert_id"]
    url = f"/alerts/{identifier}"
    call(api, url, "PATCH", body={"status": "acknowledged"})
    call(api, url, "PATCH", body={"status": "resolved"})
    deliveries = call(api, "/deliveries", alert_id=identifier)["items"]
    assert {item["event"] for item in deliveries} == {"triggered", "resolved"}
    pending = next(note for note in deliveries if note["status"] == "pending")
    retry = f"/deliveries/{pending['notification_id']}/retry"
    for attempt in range(1, 4):
        response = call(api, retry, "POST")
        assert response["attempts"] == attempt and response["status"] == "failed"
    call(api, retry, "POST", code=409)
    call(api, "/evaluate", "POST")
    assert len(call(api, "/alerts", limit=100)["items"]) == len(alerts)
    ids = [a["anomaly_id"] for a in result["anomalies"][:2]]
    incident = call(api, "/incidents", "POST", code=201, body={
        "anomaly_ids": ids, "severity": "medium", "summary": "Investigate increased order failures.",
    })
    path = f"/incidents/{incident['incident_id']}"
    assert call(api, path, token=READER)["tenant_id"] == "workspace_a"
    call(api, path, "PATCH", body={"status": "closed"}, code=409)
    call(api, path, "PATCH", body={"status": "investigating", "severity": "critical"})
    customer = call(api, "/metrics/customers")["items"][0]
    assert customer["observed"]["rate_5xx"] == 1 and customer["open_incident_ids"] == [incident["incident_id"]]
    assert call(api, "/metrics/consumers", limit=1)["next_offset"] == 1
    assert call(api, "/dashboard")["open_incidents"][0]["severity"] == "critical"
    historical_end = now().isoformat()
    call(api, path, "PATCH", body={"status": "resolved"}, code=422)
    assert call(api, path + "/resolve", "POST", body={"resolution_notes": "Verified recovery."})["resolved_at"]
    assert call(api, path, "PATCH", body={"status": "closed"})["status"] == "closed"
    assert call(api, "/incidents", status="closed")["items"]
    assert call(api, "/metrics", end=historical_end)["items"][0]["health"]["active_incidents"] == 1
    assert call(api, "/metrics")["items"][0]["health"]["active_incidents"] == 0
    call(api, f"/anomalies/{ids[0]}", "PATCH", body={"status": "resolved"})
    assert call(api, f"/anomalies/{ids[0]}")["status"] == "resolved"


def test_runtime_concurrent_batches_and_load(api):
    batch = [event() for _ in range(500)]
    start = perf_counter()
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda _: send(api, batch).json(), range(3)))
    assert sum(row["inserted"] for row in results) == 500
    for _ in range(19):
        assert send(api, [event() for _ in range(500)]).json()["inserted"] == 500
    loaded = perf_counter()
    assert call(api, "/metrics")["items"][0]["observed"]["requests"] == 10000
    print(f"Runtime 10k ingest {loaded - start:.3f}s, metrics {perf_counter() - loaded:.3f}s")



def test_ingestion_quota_and_long_objective_window(api, database, monkeypatch):
    from impact import runtime_store
    from impact.store import EvidenceStore

    fixed = now()

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed

    monkeypatch.setattr(runtime_store, "datetime", Clock)
    store = EvidenceStore(*database)
    with store._connection() as conn:
        store._execute(conn, "INSERT INTO runtime_ingestion_limits VALUES (?, ?, 600)",
                       ("orders", int(fixed.timestamp()) // 60))
        # Generate a long analytical window in SQL, independently of collector performance.
        store._execute(conn, """WITH RECURSIVE series(i) AS (
            SELECT 1 UNION ALL SELECT i + 1 FROM series WHERE i < 100001
        ) INSERT INTO runtime_events (service_id, event_id, environment, observed_at, method, path_template,
                                      api_version, consumer_id, status_code, duration_ms, error, sample_rate)
        SELECT 'orders', CAST(i AS TEXT), 'production', ?, 'GET', '/orders', NULL, NULL,
            CASE WHEN i <= 10 THEN 500 ELSE 200 END, i, NULL, 1.0 FROM series""",
            ((fixed - timedelta(hours=2)).isoformat(),))
    result = send(api, [event()])
    assert result.status_code == 429 and result.headers["retry-after"] == "60"
    budget = call(api, "/slo/error-budget")
    from impact.rollups import rebuild
    for built in [False,True]:
        if built:
            assert rebuild(store,"orders","production")
        dashboard = call(api,"/dashboard",window="24h")
        observed = dashboard["service"]["items"][0]["observed"]
        assert observed["requests"] == 100001 and observed["failed"] == 10
        assert sum(p["requests"] for p in dashboard["timeline"]) == 100001
        assert 95001 <= observed["p95_ms"] <= 95101
        assert bool(dashboard["rollup"]["through"]) == built
    issues = call(api,"/issues",window="24h")
    assert issues["requests"] == 100001 and issues["items"][0]["failures"] == 10
    assert sum(issues["items"][0]["occurrences"]) == 10
    assert budget["observed"]["p95_ms"] == 95001
    assert budget["observed"]["requests"] == 100001 and budget["observed"]["failed"] == 10
    assert call(api, "/evaluate", "POST")["health"]["score"] is None


def test_webhook_is_scoped_signed_and_retryable(database):
    import hmac
    import httpx2
    from fastapi.testclient import TestClient
    from impact.api import create_app
    from impact.runtime_notify import SignedWebhook
    from test_api import TOKEN

    requests = []
    key = b"k" * 32

    def receive(request):
        requests.append(request)
        return httpx2.Response(307 if len(requests) == 1 else 204, headers={"location": "https://other.test/"})

    hook = SignedWebhook("https://webhook.test/notify", key, transport=httpx2.MockTransport(receive))
    adapters = {"workspace_a": {"webhook": hook}}
    app = create_app(api_token=TOKEN, db_path=database[0], database_url=database[1], runtime_adapters=adapters)
    with TestClient(app, headers=auth(TOKEN)) as client:
        for tenant, service, admin, reader in (
            (OTHER, "other", OTHER_ADMIN, OTHER_READER), (TENANT, "orders", ADMIN, READER),
        ):
            provision(client, tenant, service, admin, reader)
            root = tenant + "/runtime"

            def invoke(method, path, body=None):
                result = client.request(method, root + path, headers=auth(admin), params={"service_id": service}, json=body)
                assert result.is_success, result.text
                return result.json()

            invoke("PUT", "/policy", {"channels": ["webhook"]})
            invoke("POST", "/incidents", {"summary": "Private internal summary", "severity": "high"})
            identifier = invoke("GET", "/deliveries")["items"][0]["notification_id"]
            retry = f"/deliveries/{identifier}/retry"
            assert invoke("POST", retry)["status"] == "failed"
            if tenant == OTHER:
                assert not requests
                continue
            assert invoke("POST", retry)["status"] == "delivered"
            assert len(requests) == 2
            for request in requests:
                assert request.url.host == "webhook.test"
                signature = "sha256=" + hmac.digest(key, request.content, "sha256").hex()
                assert request.headers["x-impact-signature"] == signature
                assert request.headers["idempotency-key"] == identifier
                assert b"Private" not in request.content and key not in request.content


def test_scheduler_and_deployment_hook(monkeypatch, capsys):
    from integrations.github import runtime

    calls = []
    values = {"API_IMPACT_TENANT": "team", "API_IMPACT_SERVICE_ID": "orders",
              "API_IMPACT_REPORT_ENVIRONMENT": "production", "API_IMPACT_RUNTIME_URL": "https://backend.test",
              "API_IMPACT_RUNTIME_ADMIN": ADMIN, "GITHUB_RUN_ID": "1234", "API_VERSION": "v1", "GITHUB_SHA": "a" * 40}
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    identifier = str(uuid4())

    def request(self, method, path, body=None):
        calls.append((method, path, body))
        assert path.startswith("/v3/tenants/team/runtime/") and "service_id=orders&environment=production" in path
        return {"anomalies": [], "deleted": 2, "status": "delivered",
                "items": [{"notification_id": identifier, "attempts": 0}] if "status=pending" in path else []}

    monkeypatch.setattr(runtime.JsonApi, "request", request)
    for action in ("prune", "evaluate", "deliver", "deployed"):
        runtime.run(action)
    assert calls[0][0] == "DELETE" and "/evaluate?" in calls[1][1]
    assert f"/deliveries/{identifier}/retry" in calls[-2][1]
    assert calls[-1][2]["deployment_id"] == "1234" and calls[-1][2]["commit_sha"] == "a" * 40
    assert ADMIN not in capsys.readouterr().out


@pytest.mark.skipif(__import__("os").getenv("RUN_REVIEW_LOAD") != "1", reason="opt-in 48h fixture")
@pytest.mark.parametrize("rate", [1, 10])
def test_review_capacity(api, database, monkeypatch, rate):
    from impact import runtime_api
    from impact.rollups import rebuild
    from impact.store import EvidenceStore

    store = EvidenceStore(*database)
    end = now().replace(minute=0, second=0, microsecond=0)
    start = end - timedelta(hours=48)
    monkeypatch.setattr(runtime_api, "utcnow", lambda: end)
    size = rate * 172800
    if store.database_url:
        series = f"WITH series AS (SELECT generate_series(0,{size-1}) AS i)"
        stamp = f"""to_char(to_timestamp({int(start.timestamp())}+i/{rate}.0) AT TIME ZONE 'UTC',
                    'YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00'"""
    else:
        series = f"WITH RECURSIVE series(i) AS (SELECT 0 UNION ALL SELECT i+1 FROM series WHERE i<{size-1})"
        stamp = f"""strftime('%Y-%m-%dT%H:%M:%S',{int(start.timestamp())}+i/{rate},'unixepoch')
                    ||printf('.%06d+00:00',(i%{rate})*{1000000//rate})"""
    with store._connection() as conn:
        conn.execute(f"""{series} INSERT INTO runtime_events
            (service_id,event_id,environment,observed_at,method,path_template,api_version,consumer_id,
            status_code,duration_ms,error,sample_rate)
            SELECT 'orders',CAST(i AS TEXT),'production',{stamp},'GET','/orders','v1','partner',
                   CASE WHEN i%50=0 THEN 500 ELSE 200 END,15+i%4,NULL,1.0 FROM series""")
        expected = conn.execute("""SELECT count(*),sum(CASE WHEN status_code=500 THEN 1 ELSE 0 END)
            FROM runtime_events WHERE observed_at>='""" + (end-timedelta(hours=24)).isoformat(timespec="microseconds") + "'").fetchone()
    for _ in range(2):
        rebuild(store, "orders", "production", end)

    def read(_):
        t = perf_counter()
        dashboard = call(api, "/dashboard", window="24h")
        data = dashboard["service"]["items"][0]["observed"]
        assert (data["requests"],data["failed"]) == tuple(expected) == (size//2,size//100)
        assert sum(row["requests"] for row in dashboard["timeline"]) == size
        return perf_counter()-t

    with ThreadPoolExecutor(max_workers=2) as pool:
        timings = sorted(pool.map(read, range(20)))
    print(f"{rate}/s · summary p95 with two readers {timings[18]:.3f}s")
    assert timings[18] < 2


def test_worker_sweeps_active_scopes(api):
    from impact.worker import sweep
    assert send(api, [event(age=8000), event(environment="sandbox")]).is_success
    for _ in range(2):
        stats = sweep(api.app, prune=True)
        assert stats["rollup"] == stats["evaluation"] == stats["cleanup"] == 2
        assert not any("error" in k for k in stats)


def test_rollup_late_delivery_replay_and_restore(api, database, tmp_path):
    import sqlite3
    from impact.rollups import rebuild
    from impact.store import EvidenceStore
    from impact.worker import sweep

    store = EvidenceStore(*database)
    first, late = event(3*86400), event(3*86400-10)
    assert send(api,[first]).is_success
    for _ in range(4):
        rebuild(store,"orders","production")

    def totals():
        with store._connection() as conn:
            return list(conn.execute("SELECT grain,SUM(n) FROM runtime_rollups GROUP BY grain ORDER BY grain"))

    assert totals()==[(60,1),(3600,1)]
    assert send(api,[late]).json()["inserted"]==1
    assert send(api,[late]).json()["duplicates"]==1
    for _ in range(4):
        rebuild(store,"orders","production")
    assert totals()==[(60,2),(3600,2)]
    assert send(api,[event(environment="staging",age=3*86400)]).is_success
    call(api,"/policy","PUT",body={"retention_days":1})
    sweep(api.app,prune=True)
    with store._connection() as conn:
        def verify(source):
            assert list(source.execute("SELECT environment FROM runtime_events"))==[("staging",)]
            assert not source.execute("SELECT 1 FROM runtime_rollups WHERE environment='production'").fetchone()
        verify(conn)
        if not store.database_url:
            backup = tmp_path/"after-cleanup.db"
            target = sqlite3.connect(backup)
            try:
                conn.backup(target)
            finally:
                target.close()
            restored = EvidenceStore(backup)
            assert restored.schema_ready()
            with restored._connection() as copy:
                verify(copy)


def test_hosted_worker_scoped_authorization_and_lock(database, monkeypatch):
    import hashlib
    import secrets
    from fastapi.testclient import TestClient
    from impact.api import create_app
    from test_api import TOKEN

    path, url = database
    endpoint = "/v3/internal/worker/run"
    token = secrets.token_urlsafe(48)
    monkeypatch.setenv("SPECFERRY_WORKER_SHA256", hashlib.sha256(token.encode()).hexdigest())
    app = create_app(db_path=path, database_url=url, api_token=TOKEN)
    with TestClient(app) as client:
        client.headers.update(auth(TOKEN))
        provision(client)
        register(client, INGEST, REPORT)
        client.headers.pop("Authorization")
        assert send(client, [event(age=4000)]).is_success
        for other in (TOKEN, ADMIN, INGEST, REPORT):
            assert client.post(endpoint, headers=auth(other)).status_code == 401
        assert client.post(endpoint).status_code == 401
        assert client.get(ROOT + "/metrics?service_id=orders", headers=auth(token)).status_code == 401
        assert client.post(endpoint + "?prune=true", headers=auth(token)).status_code == 400
        if url:
            with app.state.evidence._connection() as conn:
                conn.execute("SELECT pg_advisory_xact_lock(3119442811)")
                assert client.post(endpoint, headers=auth(token)).status_code == 409
        result = client.post(endpoint, headers=auth(token))
        assert result.status_code == 200
        stats = result.json()
        assert stats["rollup"] == stats["evaluation"] == stats["github_poll"] == 1
        assert "cleanup" not in stats and all(isinstance(n, int) for n in stats.values())
        assert token not in result.text


def test_hosted_worker_disabled_without_digest(api):
    assert api.post("/v3/internal/worker/run", headers=auth(ADMIN)).status_code == 401
