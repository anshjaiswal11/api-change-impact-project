import runpy
from pathlib import Path
from types import SimpleNamespace

import pytest


PUBLIC_REPORTER = Path(__file__).resolve().parents[1] / "integrations/github/public-repo/integrations/github/pr_impact.py"
BASE, HEAD, MERGE = "a" * 40, "b" * 40, "c" * 40
REPORT_ID = "b3524a3b-3806-4270-b8a0-daef79365162"


@pytest.fixture
def reporter():
    return runpy.run_path(str(PUBLIC_REPORTER))["run"]


class Pull:
    def __init__(self):
        self.head = HEAD
        self.markers = []
        self.comments = []

    def get(self):
        return {"state": "open", "base": {"sha": BASE}, "head": {"sha": self.head}}

    def find_comment(self, marker):
        self.markers.append(marker)
        return 42

    def publish(self, comment, body):
        self.comments.append((comment, body))


class Backend:
    def __init__(self, overrides=None):
        self.overrides = overrides or {}
        self.requests = []

    def request(self, method, path, payload):
        self.requests.append((method, path, payload))
        if path.startswith("/v1"):
            return {"changes": []}
        return {
            "report_id": REPORT_ID, "schema_version": 2, "service_id": "orders",
            "baseline_git_sha": BASE, "candidate_git_sha": MERGE,
            "window_start": "2026-12-01", "window_end": "2026-12-15",
            "findings": [{
                "change": {
                    "method": "GET", "path_template": "/orders", "status_code": "200",
                    "field_path": "/price", "description": "Schema property removed.",
                    "severity": "potentially_breaking",
                },
                "coverage": {
                    "consumers_observed_in_window": 1, "consumers_with_field_exposure": 0,
                    "consumers_with_confirmed_dependencies": 0, "consumers_with_unknown_dependencies": 1,
                    "consumers_classified_not_observed": 0,
                },
                "confidence": {"assessment": "insufficient_telemetry", "telemetry_scope": "response_field"},
                "consumers": [{"consumer_id": "hidden-real-account"}],
            }],
            **self.overrides,
        }


def source():
    return SimpleNamespace(read_specs=lambda *_: ({"baseline": True}, {"candidate": True}, MERGE))


def test_v2_saves_verified_merge_and_publishes_aggregate_staging_comment(reporter):
    pr, backend = Pull(), Backend()
    assert reporter(pr, backend, source(), "orders", "openapi.json", 14, staging_v2=True) == 0
    method, path, payload = backend.requests[0]
    assert (method, path) == ("POST", "/v2/services/orders/impact-reports")
    assert (payload["baseline_git_sha"], payload["candidate_git_sha"]) == (BASE, MERGE)
    assert pr.markers == ["<!-- api-change-impact-staging-v2:6f7264657273 -->"]
    comment, body = pr.comments[0]
    assert comment == 42
    assert REPORT_ID in body
    assert "Accounts with unknown dependencies: 1" in body
    assert "Release safety is undetermined." in body
    assert "hidden-real-account" not in body


def test_staging_rejects_a_report_for_the_wrong_revision(reporter):
    pr, backend = Pull(), Backend({"candidate_git_sha": HEAD})
    assert reporter(pr, backend, source(), "orders", "openapi.json", 14, staging_v2=True) == 1
    assert "Analysis unavailable." in pr.comments[0][1]
    assert REPORT_ID not in pr.comments[0][1]


def test_public_reporter_still_uses_v1_by_default(reporter):
    pr, backend = Pull(), Backend()
    assert reporter(pr, backend, source(), "orders", "openapi.json", 14) == 0
    assert backend.requests[0][1] == "/v1/services/orders/impact-reports"
    assert "baseline_git_sha" not in backend.requests[0][2]
    assert pr.markers == ["<!-- api-change-impact:6f7264657273 -->"]


def test_field_level_comment_reports_capture_freshness_and_recommended_action(reporter):
    pr, backend = Pull(), Backend()
    example = backend.request("POST", "/v2", {})
    finding = example["findings"][0]
    finding["field_evidence"] = {
        "observed_in_request": 1, "captured_interactions": 2, "endpoint_interactions": 3,
        "strongest_score": 40, "next_action": "Verify consumer compatibility with integration tests.",
    }
    finding["coverage"]["stale_evidence_count"] = 1
    finding["confidence"]["consumers_with_fresh_field_evidence"] = 1
    backend.overrides = {"environment": "production", "findings": [finding]}
    assert reporter(
        pr, backend, source(), "orders", "openapi.json", 14, staging_v2=True, field_environment="production",
    ) == 0
    payload = backend.requests[-1][2]
    assert payload["field_level"] is True and payload["environment"] == "production"
    message = pr.comments[0][1]
    assert "Fresh field evidence: 1 accounts" in message
    assert "Field capture coverage: 2/3 observed interactions" in message
    assert "40/100 (heuristic)" in message
    assert "Verify consumer compatibility" in message
    assert "hidden-real-account" not in message


def test_public_lifecycle_preview_is_advisory_and_never_uses_tenant_credential(reporter):
    class LifecycleBackend(Backend):
        def request(self, method, path, payload):
            if not path.endswith("/lifecycle-preview"):
                return super().request(method, path, payload)
            self.requests.append((method, path, payload))
            return {"baseline_git_sha": BASE, "candidate_git_sha": MERGE, "findings": [{
                "change": {
                    "event": "deprecated", "component": {"api_version": "v1", "method": "GET", "path_template": "/orders"},
                    "replacement": {"api_version": "v2", "method": "GET", "path_template": "/next"},
                },
                "migrations": {"migration_verified": 1, "migration_blocked": 2},
                "confirmed": 2, "observed": 1, "unknown": 1, "no_recent_evidence": 0, "outstanding_migrations": 2,
                "readiness": "at_risk", "action": "Verify consumer migrations.", "deprecation_id": REPORT_ID,
                "revenue": {"hidden": "do-not-publish"},
            }]}

    def forbidden(*args):
        pytest.fail("Public reporting must not request private financial data.")

    pr, backend = Pull(), LifecycleBackend()
    assert reporter(
        pr, backend, source(), "orders", "openapi.json", 14, staging_v2=True,
        lifecycle_environment="production", lifecycle_tenant="tenant", lifecycle_reader=SimpleNamespace(request=forbidden),
        share_revenue=True,
    ) == 0
    assert backend.requests[-1][1].endswith("/lifecycle-preview")
    assert backend.requests[-1][2]["candidate_git_sha"] == MERGE
    body = pr.comments[0][1]
    assert "Deprecation and migration preview" in body and "at_risk" in body
    assert "Confirmed consumers 2" in body and "do-not-publish" not in body
    assert "GET /next" in body and "Verified 1" in body and "Blocked 2" in body


def test_private_same_repository_preview_shares_only_opted_in_currency_totals(reporter):
    class PrivatePull(Pull):
        repo_path = "/repos/customer/app"
        api = SimpleNamespace(request=lambda *args: {"visibility": "private"})

        def get(self):
            return {"state": "open", "base": {"sha": BASE, "repo": {"id": 1}},
                    "head": {"sha": HEAD, "repo": {"id": 1}}}

    class LifecycleBackend(Backend):
        def request(self, method, path, payload):
            if path.endswith("/lifecycle-preview"):
                return {"baseline_git_sha": BASE, "candidate_git_sha": MERGE, "findings": [{
                    "change": {"event": "removed", "component": {"api_version": "v1", "kind": "endpoint"}},
                    "confirmed": 1, "observed": 0, "unknown": 0, "no_recent_evidence": 0,
                    "outstanding_migrations": 1, "readiness": "blocked", "action": "Resolve outstanding blockers.",
                    "deprecation_id": REPORT_ID,
                }]}
            return super().request(method, path, payload)

    reader = SimpleNamespace(request=lambda method, endpoint: {
        "deprecation": {"tenant_id": "tenant", "service_id": "orders", "environment": "production", "deprecation_id": REPORT_ID},
        "affected_customers": 1, "customers_outstanding": 1,
        "revenue": {"currencies": [{"currency": "USD", "confirmed": {"mrr": "2000"},
                                   "potential": {"mrr": "0"}, "unknown": {"mrr": "0"}}]},
        "consumers": [{"consumer_id": "restricted-account-id"}],
    })
    pr = PrivatePull()
    assert reporter(pr, LifecycleBackend(), source(), "orders", "openapi.json", 14, staging_v2=True,
                    lifecycle_environment="production", lifecycle_tenant="tenant", lifecycle_reader=reader,
                    share_revenue=True) == 0
    body = pr.comments[0][1]
    assert "Saved assessment covers 1 accounts" in body and "<code>2000</code>" in body
    assert "restricted-account-id" not in body
