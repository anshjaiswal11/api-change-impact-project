import json
import re
import subprocess
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from impact.api import create_app
from integrations.github.pr_impact import MergeSource, PullRequest, PullRevision, RequestFailure, WorkflowError, run


REPOSITORY = "/repos/example/orders"
PULL = f"{REPOSITORY}/pulls/12"
COMMENTS = f"{REPOSITORY}/issues/12/comments"
MARKER = f"<!-- api-change-impact:{'orders'.encode().hex()} -->"
BASE = "a" * 40
HEAD = "b" * 40
MERGE = "c" * 40
OPERATOR = "operator-test-token"
REPORT = "github-report-test-token"
ROOT = Path(__file__).resolve().parents[1]
FIELD = "/delivery/estimated_date"


def pull_data(*, head=HEAD, fork=False, mergeable=True):
    return {
        "state": "open",
        "mergeable": mergeable,
        "merge_commit_sha": MERGE,
        "base": {"sha": BASE, "repo": {"id": 7}},
        "head": {"sha": head, "repo": {"id": 8 if fork else 7}},
    }


def spec_data(name: str):
    return json.loads((ROOT / f"examples/{name}.json").read_bytes())


class GitHub:
    def __init__(self):
        self.pulls = deque([pull_data()])
        self.visibility = "private"
        self.specs = {BASE: spec_data("baseline"), MERGE: spec_data("candidate")}
        self.preview_error = None
        self.comments = {}
        self.requests = []

    def request(self, method, path, body=None):
        self.requests.append((method, path, body))
        if (method, path) == ("GET", PULL):
            return self.pulls.popleft() if len(self.pulls) > 1 else self.pulls[0]
        if (method, path) == ("GET", REPOSITORY):
            return {"visibility": self.visibility}
        if method == "GET" and path.startswith(f"{COMMENTS}?per_page=100&page="):
            return self.comments.get(int(path.rsplit("=", 1)[1]), [])
        if method in {"PATCH", "POST"}:
            return {"id": 42}
        raise AssertionError((method, path))

    def call(self, backend):
        return run(PullRequest(self, "example/orders", 12), backend, self, "orders", "spec folder/api.json", 14)

    def read_specs(self, pull_request, pull, revision, spec_path):
        assert spec_path == "spec folder/api.json"
        assert revision.base_sha == BASE
        if self.preview_error:
            raise WorkflowError(self.preview_error)
        return self.specs[BASE], self.specs[MERGE]

    @property
    def writes(self):
        return [request for request in self.requests if request[0] in {"PATCH", "POST"}]


class Impact:
    def __init__(self, client):
        self.client = client
        self.calls = 0

    def request(self, method, path, body):
        self.calls += 1
        assert body["baseline"]["info"]["version"] == "1.0.0"
        assert body["candidate"]["info"]["version"] == "1.1.0"
        response = self.client.request(method, path, json=body, headers={"Authorization": f"Bearer {REPORT}"})
        if not response.is_success:
            raise RequestFailure("the impact backend", response.status_code)
        return response.json()


@pytest.fixture
def impact(tmp_path, monkeypatch):
    monkeypatch.setenv("API_IMPACT_REPORT_TOKENS", json.dumps({"orders": REPORT}))
    monkeypatch.setenv("API_IMPACT_INGEST_TOKENS", "{}")
    app = create_app(db_path=tmp_path / "evidence.sqlite3", api_token=OPERATOR)
    with TestClient(app) as client:
        common = {
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "method": "GET",
            "path_template": "/orders/{id}",
            "status_code": 200,
        }
        evidence = [{
            **common,
            "event_id": str(uuid4()),
            "consumer_id": consumer,
            "kind": "response_seen",
            "fields": fields,
        } for consumer, fields in [("acme", [FIELD]), ("bay", [FIELD]), ("cove", ["/item_count"])]]
        evidence.append({
            **common,
            "event_id": str(uuid4()),
            "consumer_id": "acme",
            "kind": "dependency_confirmed",
            "field": FIELD,
            "source": "client_test",
        })
        response = client.post("/v1/services/orders/evidence", json={"events": evidence}, headers={
            "Authorization": f"Bearer {OPERATOR}",
        })
        assert response.is_success, response.text
        yield Impact(client)


def test_private_pr_uses_verified_merge_snapshot_and_posts_customer_evidence(impact):
    github = GitHub()
    assert github.call(impact) == 0
    assert impact.calls == 1
    method, target, payload = github.writes[0]
    assert (method, target) == ("POST", COMMENTS)
    assert payload["body"].startswith(MARKER + "\n")
    for expected in [
        "Field removed", FIELD, "Field type changed", f"Head <code>{HEAD[:12]}</code>",
        "Endpoint accounts observed: 3", "Accounts with field exposure: 2",
        "Confirmed dependency: 1** — <code>acme</code>",
        "Field observed in response: 1** — <code>bay</code>",
        "Unknown dependency: 1** — <code>cove</code>",
    ]:
        assert expected in payload["body"]


@pytest.mark.parametrize(("visibility", "fork"), [("public", False), ("internal", False), ("private", True)])
def test_less_restricted_pr_receives_counts_only(impact, visibility, fork):
    github = GitHub()
    github.visibility = visibility
    github.pulls = deque([pull_data(fork=fork)])
    assert github.call(impact) == 0
    comment = github.writes[0][2]["body"]
    assert "Confirmed dependency: 1" in comment
    assert not re.search(r"\b(acme|bay|cove)\b", comment)


def test_refresh_edits_only_the_bot_comment_even_when_spec_change_is_reverted(impact):
    github = GitHub()
    github.specs[MERGE] = github.specs[BASE]
    github.comments[1] = [
        {"id": index, "user": {"login": "reviewer"}, "body": MARKER + "\nUser text."}
        for index in range(100)
    ]
    github.comments[2] = [{"id": 123, "user": {"login": "github-actions[bot]"}, "body": MARKER + "\nOld report."}]
    assert github.call(impact) == 0
    assert impact.calls == 0
    assert len(github.writes) == 1
    method, target, payload = github.writes[0]
    assert (method, target) == ("PATCH", f"{REPOSITORY}/issues/comments/123")
    assert "unchanged" in payload["body"]


def test_unchanged_spec_does_not_start_an_unrelated_pr_thread(impact):
    github = GitHub()
    github.specs[MERGE] = github.specs[BASE]
    assert github.call(impact) == 0
    assert github.writes == []
    assert impact.calls == 0


def test_unavailable_merge_preview_replaces_stale_evidence(impact):
    github = GitHub()
    github.preview_error = "GitHub's merge preview is unavailable or has stale commit parents."
    github.comments[1] = [{"id": 42, "user": {"login": "github-actions[bot]"}, "body": MARKER + "\nOld result."}]

    assert github.call(impact) == 1
    assert impact.calls == 0
    assert github.writes[0][:2] == ("PATCH", f"{REPOSITORY}/issues/comments/42")
    assert "Analysis unavailable" in github.writes[0][2]["body"]


def test_report_is_not_posted_after_a_new_commit_arrives(impact):
    github = GitHub()
    github.pulls.append(pull_data(head="d" * 40))
    assert github.call(impact) == 0
    assert impact.calls == 1
    assert github.writes == []


def test_git_source_compares_verified_merge_and_rejects_a_stale_ref(tmp_path, monkeypatch, impact):
    repository_path = tmp_path / "source"
    repository_path.mkdir()

    def git(*args):
        result = subprocess.run(
            ["git", "-c", "user.email=ci@example.test", "-c", "user.name=CI", "-c", "commit.gpgsign=false", *args],
            cwd=repository_path, check=True, capture_output=True, text=True,
        )
        return result.stdout.strip()

    git("init", "--quiet", "-b", "main")
    path = repository_path / "spec folder/api.json"
    path.parent.mkdir()
    path.write_text(json.dumps(spec_data("baseline")), encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "Baseline")
    git("switch", "-c", "feature")
    path.write_text(json.dumps(spec_data("candidate")), encoding="utf-8")
    git("commit", "-am", "Remove a response field")
    head = git("rev-parse", "HEAD")
    git("switch", "main")
    (repository_path / "base-only.txt").write_text("A separate base branch change", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "Update base branch")
    base = git("rev-parse", "HEAD")
    git("merge", "--no-ff", "--no-edit", "feature")
    git("update-ref", "refs/pull/12/merge", "HEAD")

    github = GitHub()
    data = pull_data(head=head)
    data["base"]["sha"] = base
    github.pulls = deque([data])
    pull_request = PullRequest(github, "example/orders", 12)
    revision = PullRevision.from_response(data)
    source = MergeSource(repository_path.as_uri())
    assert source.read_specs(pull_request, data, revision, "spec folder/api.json") == (
        spec_data("baseline"), spec_data("candidate"),
    )
    assert run(pull_request, impact, source, "orders", "spec folder/api.json", 14) == 0
    assert "<code>acme</code>" in github.writes[0][2]["body"]

    git("update-ref", "refs/pull/12/merge", head)
    monkeypatch.setattr("integrations.github.pr_impact.time.sleep", lambda _: None)
    with pytest.raises(WorkflowError, match="stale commit parents"):
        source.read_specs(pull_request, data, revision, "spec folder/api.json")
