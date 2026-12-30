from datetime import datetime, timedelta, timezone
from io import BytesIO
from zipfile import ZipFile

import pytest
from fastapi import HTTPException

from impact import connections
from test_api import specs
from test_workspaces import enabled, backend, database, auth, CREATE, HEADERS, FORM


def test_integration_status_requires_own_recent_production_traffic(enabled, backend):
    from test_phase2 import confirmation, interaction, path
    from test_runtime import event

    def signup(name):
        return backend.post(CREATE, headers=HEADERS, json=FORM | {"handle": name, "demo": False}).json()

    first, other = signup("first"), signup("other")
    status = "/v3/tenants/" + first["tenant_id"] + "/connection/status"
    for key in (other["admin"], first["ingest"], first["report"]):
        assert backend.get(status, headers=auth(key)).status_code == 401

    def traffic():
        return backend.get(status, headers=auth(first["admin"])).json()["traffic"]

    def send(workspace, environment, age=5):
        service = workspace["service_id"]
        data = event(age, service_id=service, environment=environment)
        assert backend.post(f"/v1/services/{service}/telemetry", headers=auth(workspace["ingest"]),
                            json={"events": [data]}).is_success

    send(other, "production")
    send(first, "sandbox")
    send(first, "production", 90000)
    assert not traffic()
    evidence = "/v2/services/" + first["service_id"] + "/evidence"
    observed = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    confirmed = confirmation("account", "response", path("/id")) | {"observed_at": observed}
    assert backend.post(evidence, json={"events": [confirmed]}).is_success
    assert not traffic()
    seen = interaction("account", response=[path("/id")], observed_at=observed)
    assert backend.post(evidence, json={"events": [seen]}, headers=auth(first["ingest"])).is_success
    assert traffic()
    send(first, "production")
    assert traffic()
    assert backend.get(status.replace(first["tenant_id"], other["tenant_id"]),
                       headers=auth(other["admin"])).json()["traffic"]


def test_console_kit(backend):
    kit = backend.get("/console/collectors.zip")
    with ZipFile(BytesIO(kit.content)) as archive:
        assert set(archive.namelist()) == {
            "express/apiImpact.js", "collector/pyproject.toml", "collector/api_impact_collector/__init__.py",
            "collector/api_impact_collector/shadow.py",
            "collector/api_impact_collector/models.py", "collector/api_impact_collector/collector.py",
        }


def test_connection_requires_owned_live_report(enabled, backend, monkeypatch, specs):
    def signup(handle):
        return backend.post(CREATE, headers=HEADERS, json=FORM | {"handle": handle, "demo": False}).json()

    one, two = signup("first"), signup("second")
    url = "/v3/tenants/" + one["tenant_id"] + "/connection"
    headers = auth(one["admin"])
    assert backend.get(url, headers=headers).json() is None
    for key in (one["report"], one["ingest"], two["admin"]):
        assert backend.get(url, headers=auth(key)).status_code == 401
    for target in ("http://localhost", "https://user@example.org", "https://example.org/a?token=x",
                   "https://example.org/../openapi.json", "https://example.org:443"):
        assert backend.post(url + "/import", headers=headers, json={"url": target}).status_code == 422
    monkeypatch.setattr(connections, "fetch_contract", lambda doc: {"import": doc.url})
    assert backend.post(url + "/import", headers=headers, json={"url": "https://Example.org"}).json() == {
        "import": "https://example.org/openapi.json"}

    def analyze(user, environment):
        result = backend.post("/v2/services/" + user["service_id"] + "/impact-reports",
                              headers=auth(user["report"]), json=specs | {
                                  "candidate_git_sha": "a" * 40, "field_level": True, "environment": environment})
        assert result.status_code == 201, result.text
        return result.json()["report_id"]

    data = dict(repository="org/project", pull=3, api=None, spec_path="spec/api.json",
                report_id=analyze(one, "production"))
    for fields in ({"github_token": "secret"}, {"spec_path": "../a.json"}, {"repository": "x/.."}):
        assert backend.put(url, headers=headers, json=data | fields).status_code == 422
    for user, env, code in ((one, "sandbox", 409), (two, "production", 404)):
        assert backend.put(url, headers=headers, json=data | {"report_id": analyze(user, env)}).status_code == code
    assert backend.put(url, headers=headers, json=data).json() == data
    assert backend.get(url, headers=headers).json() == data
    assert backend.delete(url, headers=headers).json()["removed"]
    assert backend.get(url, headers=headers).json() is None
    assert backend.get("/v2/services/" + one["service_id"] + "/impact-reports/" + data["report_id"],
                       headers=auth(one["report"])).status_code == 200


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.1", "169.254.169.254", "224.0.0.1", "192.0.2.1"])
def test_no_private_or_mixed_dns(monkeypatch, ip):
    monkeypatch.setattr(connections.socket, "getaddrinfo", lambda *args: [
        (None, None, None, None, (addr, 443)) for addr in ("1.1.1.1", ip)])
    with pytest.raises(HTTPException) as error:
        connections.fetch_contract(connections.LiveDocument(url="https://example.org"))
    assert error.value.status_code == 422
