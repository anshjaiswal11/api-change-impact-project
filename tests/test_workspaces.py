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
