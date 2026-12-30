from concurrent.futures import ThreadPoolExecutor

import pytest

from impact import workspaces
from impact.store import EvidenceStore
from test_phase1_history import auth, backend, database


CREATE = "/v3/console/workspaces"
LOGIN = "/v3/console/login"
HEADERS = {"X-Impact-Console": "1"}
FORM = {"handle": "Test-Team", "password": "a long test passphrase"}


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("API_IMPACT_SELF_SERVICE", "1")


def test_private_by_default(backend):
    assert not backend.get("/v3/console/config").json()["self_service"]
    assert backend.post(CREATE, headers=HEADERS, json=FORM).status_code == 403


def test_create_login_and_isolation(enabled, backend):
    backend.headers.pop("Authorization")
    assert backend.post(CREATE, json=FORM).status_code == 403
    assert backend.post(CREATE, headers=HEADERS | {"Sec-Fetch-Site": "cross-site"}, json=FORM).status_code == 403
    for extra in ({"service_id": "orders"}, {"tenant_id": "sandbox"}, {"handle": "bad/path"}, {"password": "short"}):
        result = backend.post(CREATE, headers=HEADERS, json=FORM | extra)
        assert result.status_code == 422 and FORM["password"] not in result.text
    assert backend.post(LOGIN, headers=HEADERS, json=FORM | {"password": "x" * 2048}).status_code == 413
    result = backend.post(CREATE, headers=HEADERS, json=FORM)
    assert result.status_code == 201 and result.headers["cache-control"] == "no-store"
    assert FORM["password"] not in result.text
    first = result.json()
    assert first["workspace"] == "test-team" and len({first[k] for k in ("admin", "ingest", "report")}) == 3
    assert backend.post(CREATE, headers=HEADERS, json=FORM | {"handle": "test-team"}).status_code == 409
    assert backend.post(LOGIN, headers=HEADERS, json=FORM).json() == first
    for change in ({"handle": "other"}, {"password": "incorrect test passphrase"}):
        bad = backend.post(LOGIN, headers=HEADERS, json=FORM | change)
        assert bad.status_code == 401 and "password" in bad.json()["detail"]
    second = backend.post(CREATE, headers=HEADERS, json=FORM | {"handle": "second", "demo": False}).json()
    for name in ("admin", "ingest", "report", "tenant_id", "service_id"):
        assert second[name] != first[name]
    tenant = "/v3/tenants/" + first["tenant_id"]
    service = "/v2/services/" + first["service_id"]
    assert len(backend.get(tenant + "/customers", headers=auth(first["admin"])).json()["customers"]) == 3
    assert backend.get(tenant + "/customers", headers=auth(second["admin"])).status_code == 401
    assert backend.get(tenant + "/customers", headers=auth(first["ingest"])).status_code == 401
    assert backend.get(service + "/impact-reports", headers=auth(second["report"])).status_code == 401
    assert backend.get(service + "/impact-reports", headers=auth(first["report"])).status_code == 200
    assert backend.get("/v3/tenants/sandbox/customers", headers=auth(first["admin"])).status_code == 401
    other = "/v3/tenants/" + second["tenant_id"]
    assert backend.get(other + "/customers", headers=auth(second["admin"])).json()["customers"] == []
    incident = tenant + "/runtime/incidents?environment=sandbox&service_id=" + first["service_id"]
    assert backend.post(incident, headers=auth(first["admin"]), json={"summary":"Test", "severity":"low"}).status_code == 201


def test_atomic_creation_and_limits(enabled, backend, database, monkeypatch):
    def fail(*_args):
        raise RuntimeError("roller")

    with monkeypatch.context() as temp:
        temp.setattr(workspaces, "_seed", fail)
        with pytest.raises(RuntimeError, match="roller"):
            backend.post(CREATE, headers=HEADERS, json=FORM)
    store = EvidenceStore(*database)
    with store._connection() as conn:
        for table in ("console_workspaces", "service_credentials", "business_services", "business_tenants"):
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0

    with ThreadPoolExecutor(max_workers=2) as pool:
        codes = list(pool.map(lambda _: backend.post(CREATE, headers=HEADERS, json=FORM).status_code, range(2)))
    assert sorted(codes) == [201, 409]
    with store._connection() as conn:
        conn.execute("UPDATE console_limits SET hits = 6 WHERE bucket LIKE 'new:%'")
    assert backend.post(CREATE, headers=HEADERS, json=FORM).status_code == 429
    assert backend.post(LOGIN, headers=HEADERS, json=FORM).status_code == 200


def test_browser_session_refresh_logout_and_expiry(enabled, backend, monkeypatch):
    backend.base_url = "https://testserver"
    backend.headers.pop("Authorization")
    session = "/v3/console/session"
    config = "/v3/console/config"
    logout = "/v3/console/logout"
    headers = HEADERS | {"X-Impact-Session": "remember"}
    assert not backend.get(config).json()["signed_in"]
    created = backend.post(CREATE, headers=headers, json=FORM | {"demo": False})
    cookie = created.headers["set-cookie"]
    for part in ("HttpOnly", "Secure", "Max-Age=604800", "Path=/v3/console/", "SameSite=strict"):
        assert part in cookie
    assert all(created.json()[k] not in cookie for k in ("admin", "report", "ingest"))
    assert FORM["password"] not in cookie
    assert backend.get(config).json()["signed_in"]
    assert backend.post(session).status_code == 403
    for site in ("same-site", "cross-site"):
        assert backend.post(session, headers=HEADERS | {"Sec-Fetch-Site": site}).status_code == 403
    restored = backend.post(session, headers=headers)
    assert restored.json() == created.json()
    assert restored.headers["cache-control"] == "no-store"
    assert "set-cookie" not in restored.headers
    assert backend.post(logout).status_code == 403
    assert backend.post(logout, headers=HEADERS).status_code == 204
    assert backend.post(session, headers=HEADERS).status_code == 401
    signed = backend.post(LOGIN, headers=HEADERS | {"X-Impact-Session": "browser"}, json=FORM)
    assert "Max-Age" not in signed.headers["set-cookie"]
    assert backend.post(session, headers=HEADERS).json() == created.json()
    now = workspaces.time()
    monkeypatch.setattr(workspaces, "time", lambda: now + 43201)
    assert backend.post(session, headers=HEADERS).status_code == 401
    assert not backend.get(config).json()["signed_in"]


def test_session_checks_backup_and_revoked_access(enabled, backend, monkeypatch):
    backend.base_url = "https://testserver"
    headers = HEADERS | {"X-Impact-Session": "browser"}
    session = "/v3/console/session"
    created = backend.post(CREATE, headers=HEADERS, json=FORM)
    assert "set-cookie" not in created.headers
    backup = {key: created.json()[key] for key in ("workspace", "admin", "report", "ingest")}
    assert backend.post(session, headers=headers, json=backup | {"admin": "invalid"}).status_code == 401
    assert backend.post(session, headers=headers, json=backup).json() == created.json()
    assert backend.post(session, headers=HEADERS).json() == created.json()
    monkeypatch.setattr(EvidenceStore, "matches_service_credential", lambda *_: False)
    assert backend.post(session, headers=HEADERS).status_code == 409
    backend.cookies.clear()
    backend.cookies.set("specferry_session", "invalid")
    assert backend.post(session, headers=HEADERS).status_code == 401
