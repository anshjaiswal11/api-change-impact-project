import base64
import hmac
import json
from urllib.parse import parse_qs, urlsplit

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives import serialization
from fastapi.testclient import TestClient

from impact.api import create_app
from impact import github_client
from test_api import TOKEN, specs
from test_workspaces import enabled, auth, database, CREATE, HEADERS, FORM

HOOK = "/v3/github/webhook"
ROOT = "https://testserver"
REPO = "demo/orders"
CONFIG = {"repository": REPO, "pull": 2, "spec_path": "openapi.json", "test": True}
EVENT = {"action": "opened", "number": 2, "installation": {"id": 20},
         "repository": {"id": 42, "full_name": REPO}, "pull_request": {"head": {"repo": {"id": 42}}}}


@pytest.fixture
def console(enabled, monkeypatch, database, specs):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    config = dict(slug="unit-test", origin=ROOT, id=1234, client_id="Iv1.test", client_secret="test",
                  webhook_secret="unit-secret", pem=pem)
    monkeypatch.setenv("IMPACT_GITHUB_APP", base64.b64encode(json.dumps(config).encode()).decode())
    log = []
    state = {"sha": "a"*40}

    def github(path, token="", *, method="GET", data=None):
        if path == "/login/oauth/access_token":
            assert len(data["code_verifier"]) == 43
            return {"access_token": "user-token"}
        if path.startswith("/user"):
            assert token == "user-token"
            if path == "/user":
                return {"id": 88}
            if path.startswith("/user/installations?"):
                return {"installations": [{"id": 20, "app_id": 1234}]}
            assert path.startswith("/user/installations/20/repositories?")
            return {"repositories": [{"full_name": REPO, "id": 42, "owner": {"id": 88}},
                                     {"full_name": "other/private", "id": 43, "owner": {"id": 99}}]}
        if path.startswith("/app/"):
            assert path == "/app/installations/20/access_tokens" and data["repository_ids"] == [42]
            assert len(token.split(".")) == 3
            return {"token": "installation-token"}
        assert path.startswith("/repos/demo/orders/") and token == "installation-token"
        if path.endswith("/pulls/2"):
            return {"state": "closed" if state.get("merged") else "open", "merged": bool(state.get("merged")),
                    "merge_commit_sha": "c"*40, "head": {"repo": {"id": 42}, "sha": state["sha"]},
                    "base": {"repo": {"id": 42}, "sha": "b"*40}}
        if "/contents/" in path:
            spec = specs["baseline" if path.endswith("b"*40) else "candidate"]
            if state.get("move"):
                state["sha"] = "c"*40
            return {"type": "file", "size": 500, "encoding": "base64",
                    "content": base64.b64encode(json.dumps(spec).encode()).decode()}
        if "/comments?" in path:
            return [{"id":888, "body":log[-1][2], "performed_via_github_app":{"id":1234}}] if log else []
        log.append((method, path, data["body"]))
        if state.pop("lost_response",False):
            raise TimeoutError
        return {"id": 888}

    monkeypatch.setattr(github_client, "_request", github)
    with TestClient(create_app(db_path=database[0], database_url=database[1], api_token=TOKEN),
                    base_url=ROOT, follow_redirects=False) as client:
        keys = client.post(CREATE, headers=HEADERS, json=FORM | {"demo": False}).json()
        client.headers.update(auth(keys["admin"]))
        yield client, "/v3/tenants/" + keys["tenant_id"] + "/github", log, state, keys


def authorize(client, url):
    start = client.post(url + "/start").json()
    state = parse_qs(urlsplit(start["url"]).query)["state"][0]
    setup = "/v3/github/installed?installation_id=20&state=" + state
    assert client.get(setup + "wrong").status_code == 400
    redirect = client.get(setup)
    assert redirect.status_code == 307
    assert client.get(setup).status_code == 400
    query = parse_qs(urlsplit(redirect.headers["location"]).query)
    assert query["code_challenge_method"] == ["S256"]
    callback = "/v3/github/callback?code=abc&state=" + query["state"][0]
    assert client.get(callback).status_code == 200
    assert client.get(callback).status_code == 400
    assert client.get(url).json()["repositories"] == [REPO]


def send(client, payload, event="pull_request"):
    raw = json.dumps(payload).encode()
    signature = "sha256=" + hmac.digest(b"unit-secret", raw, "sha256").hex()
    return client.post(HOOK, content=raw, headers={"X-Hub-Signature-256": signature, "X-GitHub-Event": event})


def test_github_authorization_and_event_lifecycle(console):
    client, url, log, state, keys = console
    assert client.post(url + "/connect", json=CONFIG).status_code == 403
    assert client.post(url + "/start", headers=auth(keys["report"])).status_code == 401
    assert client.post(HOOK, json=EVENT).status_code == 401
    authorize(client, url)
    assert client.post(url + "/connect", json=CONFIG | {"repository": "other/private"}).status_code == 403
    response = client.post(url + "/connect", json=CONFIG)
    assert response.status_code == 200, response.text
    assert response.json()["report"]["candidate_git_sha"] == "a"*40
    assert "installation-token" not in response.text
    assert not log
    for bad in ({"installation": {"id": 5}}, {"pull_request": {"head": {"repo": {"id": 3}}}}, {"action": "closed"}):
        assert send(client, EVENT | bad).json()["ignored"]
    assert send(client, EVENT).json()["queued"]
    assert send(client, EVENT).json()["duplicate"]
    assert len(log) == 1 and log[0][:2] == ("POST", "/repos/demo/orders/issues/2/comments")
    assert "controlled test traffic" in log[0][2] and "unit-secret" not in log[0][2]
    private_id = log[0][2].split("/#review=")[1].split(")")[0]
    link = url.removesuffix("/github") + "/release-reviews/" + private_id
    assert client.get(link, headers=auth(keys["report"])).status_code == 401
    saved_review = client.get(link).json()
    assert saved_review["source"] == "github" and saved_review["pull"] == 2
    assert saved_review["business"]["technical_report"]["candidate_git_sha"] == "a"*40
    assert keys["admin"] not in log[0][2] and keys["tenant_id"] not in log[0][2]
    state["sha"] = "d"*40
    assert send(client, EVENT | {"action": "synchronize"}).json()["queued"]
    assert log[-1][:2] == ("PATCH", "/repos/demo/orders/issues/comments/888")
    job = client.get(url).json()["jobs"][0]
    assert job["state"] == "published" and job["comment_id"] == 888
    state["merged"] = True
    closed = EVENT | {"action":"closed", "pull_request": EVENT["pull_request"] | {"merged":True}}
    assert send(client, closed).json()["queued"]
    assert send(client, closed).json()["duplicate"]
    merged = client.get(url).json()["jobs"][0]
    assert merged["merge_state"] == "saved" and len(log)==2
    result = client.get(url.removesuffix("/github")+"/release-reviews/"+merged["merge_review_id"]).json()
    assert result["business"]["technical_report"]["candidate_git_sha"] == "c"*40
    assert client.delete(url.removesuffix("/github") + "/connection").status_code == 200
    assert send(client, EVENT).json()["ignored"]
    saved = client.get("/v2/services/" + keys["service_id"] + "/impact-reports/" + job["report_id"],
                       headers=auth(keys["report"]))
    assert saved.json()["candidate_git_sha"] == "d"*40


def test_browser_binding_moved_head_and_removal(console):
    client, url, log, state, keys = console
    start = client.post(url + "/start?existing=true").json()
    state_value = parse_qs(urlsplit(start["url"]).query)["state"][0]
    client.cookies.clear()
    assert client.get("/v3/github/callback?code=x&state=" + state_value).status_code == 400
    authorize(client, url)
    assert client.post(url + "/connect", json=CONFIG).status_code == 200
    state["move"] = True
    assert send(client, EVENT).json()["queued"]
    assert not log and client.get(url).json()["jobs"][0]["state"] == "failed"
    assert send(client, EVENT | {"action": "removed", "repositories_removed": [{"id": 42}]},
                "installation_repositories").json()["revoked"]
    assert send(client, EVENT).json()["ignored"]

def test_worker_resumes_and_reconciles_lost_publish(console,monkeypatch):
    from impact import github_app
    client, url, log, state, keys = console
    authorize(client,url)
    assert client.post(url+"/connect",json=CONFIG).is_success
    monkeypatch.setenv("SPECFERRY_EXTERNAL_WORKER","1")
    assert send(client,EVENT).json()["queued"]
    assert not log
    state["lost_response"]=True
    assert client.app.state.drain_github()==1
    assert len(log)==1
    stamp=github_app.time()
    monkeypatch.setattr(github_app,"time",lambda:stamp+60)
    assert client.app.state.drain_github()==1
    assert [item[0] for item in log]==["POST","PATCH"]
    assert client.get(url).json()["jobs"][0]["state"]=="published"
    assert send(client,EVENT).json()["duplicate"]
