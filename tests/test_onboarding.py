import json
from argparse import Namespace
from pathlib import Path

import pytest

import onboard_customer as onboarding


class GitHubStub:
    def __init__(self, custom=False):
        self.custom = custom
        self.configured = None
        self.requests = []
        self.files = {path: (onboarding.KIT_ROOT / path).read_bytes() for path in onboarding.WORKFLOW_FILES}

    def repository_info(self):
        return {"default_branch": "main", "owner": {"login": "customer"}}

    def contents(self, path, revision):
        if path == "schema/api.json":
            return b'{"openapi":"3.1.0","paths":{}}'
        if self.custom and path == onboarding.WORKFLOW_FILES[0]:
            return b"custom workflow"
        return None if revision == "base" else self.files[path]

    def variables(self):
        return {}

    def has_report_secret(self):
        return False

    def configure(self, variables, token):
        self.configured = (variables, token)

    def api(self, path, method="GET", payload=None, missing=False):
        self.requests.append((path, method, payload))
        if path == "git/ref/heads/main":
            return {"object": {"sha": "base"}}
        if path.startswith("git/ref/heads/api-impact"):
            return None
        if path == "git/commits/base":
            return {"tree": {"sha": "base-tree"}}
        if path == "git/trees":
            return {"sha": "tree"}
        if path == "git/commits":
            return {"sha": "commit"}
        if path == "git/refs":
            return {}
        if path.startswith("pulls?"):
            return []
        if path == "pulls":
            return {"html_url": "https://github.com/customer/api/pull/1"}
        raise AssertionError(path)


def args_with_credentials(tmp_path: Path):
    path = tmp_path / "customer.json"
    path.write_text(json.dumps({
        "impact_url": "https://impact.example.test",
        "service_id": "new-orders",
        "ingest_token": "I" * 43,
        "report_token": "R" * 43,
    }))
    return Namespace(repo="customer/api", spec="schema/api.json", credentials=path)


def test_setup_installs_only_report_secret_and_opens_review_pr(tmp_path, monkeypatch, capsys):
    github = GitHubStub()
    monkeypatch.setattr(onboarding, "GitHub", lambda repo: github)
    reports = []
    monkeypatch.setattr(onboarding, "_impact", lambda *request: reports.append(request))
    onboarding.github_setup(args_with_credentials(tmp_path))

    assert reports[0][1:5] == ("new-orders", "impact-reports", "R" * 43, "POST")
    assert github.configured == ({
        "API_IMPACT_URL": "https://impact.example.test",
        "API_IMPACT_SERVICE_ID": "new-orders",
        "API_IMPACT_SPEC_PATH": "schema/api.json",
    }, "R" * 43)
    tree = next(payload for path, method, payload in github.requests if path == "git/trees")
    assert {entry["path"] for entry in tree["tree"]} == set(onboarding.WORKFLOW_FILES)
    assert "R" * 43 not in json.dumps(github.requests)
    pull = next(payload for path, method, payload in github.requests if path == "pulls")
    assert pull["draft"] is True
    assert pull["base"] == "main"
    assert "https://github.com/customer/api/pull/1" in capsys.readouterr().out


def test_setup_preserves_custom_workflow(tmp_path, monkeypatch):
    github = GitHubStub(custom=True)
    monkeypatch.setattr(onboarding, "GitHub", lambda repo: github)
    with pytest.raises(onboarding.SetupError, match="custom code"):
        onboarding.github_setup(args_with_credentials(tmp_path))
    assert github.configured is None
    assert all(method == "GET" for _, method, _ in github.requests)
