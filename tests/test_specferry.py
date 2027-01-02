"""Repeat the release brief on the real pinned CLI, collector, API and both database drivers."""

from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
import httpx2
import pytest

from impact.collector import FastAPICollector
from impact.github_app import comment
from impact.models import HistoricalImpactReport
from impact.shadow import RuleSet, evaluate
from test_business_impact import (
    ADMIN,
    TENANT,
    OTHER_ADMIN,
    READER,
    account,
    insert,
    map_consumer,
    provision,
    save_report,
)
from test_phase1_analysis import contract, response
from test_phase1_history import auth, backend, database, register  # noqa: F401, F811 - shared pytest fixtures

OP = {"method": "POST", "path_template": "/orders"}
INGEST = "i" * 43
REPORT = "r" * 43
BASE = "/v2/services/orders"
RULES = TENANT + "/validation/rules"
REVIEW = TENANT + "/release-reviews/"
SHA = "a" * 40


def at(seconds=0):
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()


def specs(*cases):
    body = {
        "type": "object",
        "properties": {
            "carrier": {"type": "string", "maxLength": 30},
            "weight": {"type": "number", "minimum": 0},
            "sku": {"type": "string"},
        },
    }
    op = {
        "parameters": [{"name": "region", "in": p, "schema": {"type": "string"}} for p in ("query", "header")],
        "requestBody": {"content": {"application/json": {"schema": body}}},
        "responses": {"200": response({"type": "object", "properties": {"tracking_code": {"type": "string"}}})},
    }
    old = contract({"/orders": {"post": deepcopy(op)}})
    for p in op["parameters"]:
        if p["in"] in cases:
            p["required"] = True
    props = body["properties"]
    if "length" in cases:
        props["carrier"]["maxLength"] = 5
    if "minimum" in cases:
        props["weight"]["minimum"] = 10
    if "request" in cases:
        del props["carrier"]
    if "response" in cases:
        del op["responses"]["200"]["content"]["application/json"]["schema"]["properties"]["tracking_code"]
    if "required" in cases:
        body["required"] = ["sku"]
    if "pattern" in cases:
        props["sku"]["pattern"] = "^[a-z]$"
    return dict(
        baseline=old,
        candidate=contract({"/orders": {"post": op}}),
        candidate_git_sha=SHA,
        environment="production",
        field_level=True,
    )


def ok(result):
    assert result.is_success, result.text
    return result.json()


def analyze(client, *changes):
    return ok(client.post(BASE + "/impact-reports", json=specs(*changes)))


def observe(client):
    event = dict(
        **OP,
        kind="interaction_seen",
        consumer_id="client_a",
        source="application",
        identity_kind="pseudonymous",
        environment="production",
        status_code=200,
        observed_at=at(3),
        event_id=str(uuid4()),
        request_fields=[{"path": "/carrier"}, {"path": "/weight"}],
        response_fields=[{"path": "/tracking_code"}],
    )
    ok(client.post(BASE + "/evidence", json={"events": [event]}))


@pytest.mark.parametrize(
    "case,kind",
    [
        ("header", "parameter_required"),
        ("query", "parameter_required"),
        ("length", "max_length_changed"),
        ("minimum", "minimum_changed"),
        ("request", "property_removed"),
        ("response", "property_removed"),
    ],
)
def test_six_release_checks(backend, case, kind):
    observe(backend)
    report = analyze(backend, case)
    assert report["analysis_status"] == "complete", report["analysis_gaps"]
    (finding,) = report["findings"]
    assert finding["change"]["change_type"] == kind and finding["change"]["breaking"]
    if case != "response":
        assert report["compatibility_rules"][finding["change"]["change_id"]]
    if case in ("header", "query"):
        assert finding["change"]["metadata"]["in"] == case and not finding.get("field_evidence")
    if case == "request":
        assert finding["field_evidence"]["observed_in_request"] == 1
        assert "Distinct request senders | 1" in comment(
            HistoricalImpactReport.model_validate_json(json.dumps(report)), False
        )
    if case == "response":
        assert report["review_counts"]["response_recipients"] == 1


def test_partial_survives_another_supported_change(backend):
    report = analyze(backend, "minimum", "pattern")
    assert report["analysis_status"] == "partial"
    assert any("pattern" in reason for reason in report["analysis_gaps"])
    assert any(f["change"]["change_type"] == "compatibility_rule" for f in report["findings"])
    assert ok(backend.get(BASE + "/impact-reports/" + report["report_id"])) == report


@pytest.fixture
def team(backend):
    provision(backend)
    register(backend, INGEST, REPORT)
    for key in ("a", "b"):
        insert(backend, account("shop_" + key, "72"))
        map_consumer(backend, "shop_" + key, "client_" + key, environment="production")
    observe(backend)
    return backend


def rules(client):
    report = analyze(client, "length", "minimum", "query", "header", "required")
    ids = [f["change"]["change_id"] for f in report["findings"]]
    assert len(ids) == 5, report["findings"]
    data = dict(**OP, service_id="orders", report_id=report["report_id"], sample_rate=1, approved_change_ids=ids)
    assert client.post(RULES, json=data, headers=auth(READER)).status_code == 403
    assert client.post(RULES, json=data | {"path_template": "/other"}, headers=auth(ADMIN)).status_code == 422
    bundle = ok(client.post(RULES, json=data, headers=auth(ADMIN)))
    assert ok(client.get(BASE + "/validation-rules/" + bundle["bundle_id"], headers=auth(INGEST))) == bundle
    return report, bundle


def test_local_review_and_export(team):
    report, bundle = rules(team)
    collector = FastAPICollector(
        impact_url="https://local.test",
        service_id="orders",
        ingest_token=INGEST,
        environment="production",
        rules={("POST", "/orders", 200): ["/tracking_code"]},
        request_rules={("POST", "/orders"): ["/carrier"]},
        review=bundle,
    )
    writes, exports = [], []

    def sink(request):
        exports.append((request.url.path, json.loads(request.content)))
        return httpx2.Response(200)

    @asynccontextmanager
    async def lifespan(app):
        async with collector.run(transport=httpx2.MockTransport(sink)):
            yield

    host = FastAPI(lifespan=lifespan)
    host.router.route_class = collector.route_class()

    @host.post("/orders")
    async def submit(request: Request, body: dict):
        writes.append(body["carrier"])
        if body.get("user"):
            request.state.api_impact_consumer_id = body["user"]
        return {"tracking_code": "private-response"}

    with TestClient(host) as client:
        for carrier, user in [
            ("sensitive", "client_a"),
            ("x" * 31, "client_a"),
            ("ok", "client_b"),
            ("abc", None),
        ]:
            good = user == "client_b"
            result = client.post(
                "/orders?region=private-query" if good else "/orders",
                headers={"region": "private-header"} if good else {},
                json=dict(carrier=carrier, weight=40, user=user, **({"sku": "ok"} if good else {})),
            )
            assert result.json() == {"tracking_code": "private-response"}
    assert len(writes) == 4
    assert not any(
        value in json.dumps(exports)
        for value in ["sensitive", "private-header", "private-response", "private-query"]
    )
    for url, data in exports:
        assert ok(team.post(url, headers=auth(INGEST), json=data))["inserted"] == len(data["events"])
        assert ok(team.post(url, headers=auth(INGEST), json=data))["inserted"] == 0
        if url.endswith("validation-counts"):
            data["events"][0]["counts"]["dropped"] += 1
            assert team.post(url, headers=auth(INGEST), json=data).status_code == 409
    url = RULES + "/" + bundle["bundle_id"]
    assert team.get(url, headers=auth(INGEST)).status_code == 401
    summary = ok(team.get(url, headers=auth(READER)))
    assert summary["counts"]["preexisting"] == 1
    assert summary["counts"]["missing_identity"] == 1
    assert summary["counts"]["baseline_valid"] == 2
    assert summary["counts"]["would_fail"] == 1 and sum(summary["counts"]["by_rule"].values()) == 4
    assert summary["mapped_partners"] == 1 and summary["failure_percent"] == 50
    assert all("corrected" in cases for cases in summary["fixtures"].values())
    business = save_report(team, report["report_id"])
    saved = ok(team.get(REVIEW + business["report_id"], headers=auth(READER)))
    assert saved["validation"]["counts"] == summary["counts"]
    from impact.business_models import BusinessReport

    advisory = comment(
        HistoricalImpactReport.model_validate_json(json.dumps(report)),
        False,
        BusinessReport.model_validate_json(json.dumps(business)),
        saved,
        "https://example.test",
    )
    assert "1 of 2 baseline-valid requests" in advisory and "50.0%" in advisory
    assert "shop_a" not in advisory and "client_a" not in advisory and "72.00" not in advisory
    assert saved["comparison"] == [] and "shop_a" in saved["predicted"]
    assert saved["evidence_labels"]["shop_b"] == "insufficient_sample"
    assert saved["coverage"][0]["accounts"]["shop_b"]["evaluated"] == 1
    assert len(report["compatibility_rules"]) == 5
    assert analyze(team, "length", "minimum")["review_counts"]["request_senders"] == 2
    with pytest.raises(ValueError):
        RuleSet.model_validate(bundle | {"rules": [bundle["rules"][0] | {"field": "/authorization"}]})
    with pytest.raises(ValueError):
        RuleSet.model_validate(bundle | {"rules": [bundle["rules"][0] | {"code": "invalid"}]})
    assert evaluate(RuleSet.model_validate(bundle).rules, {"carrier": 5}, {}, {}).unsupported == 1


def test_partner_approval_scope_and_confirmation(team):
    report = analyze(team, "response")
    review = save_report(team, report["report_id"])
    change = report["findings"][0]["change"]["change_id"]
    base = REVIEW + review["report_id"]
    data = dict(
        consumer_id="client_a", change_id=change, owner="manager", due_date="2030-01-01", action="update_client"
    )
    assert team.post(base + "/tasks", json=data, headers=auth(READER)).status_code == 403
    task = ok(team.post(base + "/tasks", json=data, headers=auth(ADMIN)))
    url = TENANT + "/partner-tasks/" + task["task_id"]
    assert team.get(url, headers=auth(OTHER_ADMIN)).status_code == 401

    def key(purpose):
        return ok(team.post(url + "/keys", headers=auth(ADMIN), json={"purpose": purpose}))

    ci, inbox = key("client_test"), key("notice")
    assert team.get(url + "/notice", headers=auth(inbox["token"])).status_code == 404
    assert team.post(url + "/publish?revision=1", headers=auth(ADMIN)).status_code == 409
    detail = ok(team.get(url, headers=auth(ADMIN)))
    assert detail["client_verdict"] == "untested"
    ok(
        team.post(
            url + "/approve", json=dict(message_digest=detail["message_digest"], revision=1), headers=auth(ADMIN)
        )
    )
    ok(team.post(url + "/publish?revision=1", headers=auth(ADMIN)))
    notice = ok(team.get(url + "/notice", headers=auth(inbox["token"])))
    assert "tracking_code" in notice["message"] and "shop_a" not in notice["message"]
    assert team.get(url + "/notice", headers=auth(ci["token"])).status_code == 401
    sample = dict(
        test_id=str(uuid4()),
        observed_at=at(),
        client_version="1.2",
        test_reference="ci-283",
        provenance="ci",
        baseline="passed",
        candidate="failed",
    )

    def submit(token, payload):
        return team.post(url + "/client-tests", headers=auth(token), json=payload)

    for token in (INGEST, REPORT, inbox["token"], ADMIN):
        assert submit(token, sample).status_code == 401
    assert ok(submit(ci["token"], sample))["inserted"]
    assert not ok(submit(ci["token"], sample))["inserted"]
    assert analyze(team, "response")["review_counts"]["confirmed_consumers"] == 0
    explicit = sample | dict(observed_at=at(), test_id=str(uuid4()), confirms_dependency=True, status_code=200)
    assert ok(submit(ci["token"], explicit))["inserted"]
    assert analyze(team, "response")["review_counts"]["confirmed_consumers"] == 1
    assert ok(team.get(url, headers=auth(READER)))["client_verdict"] == "failed"
    assert (
        ok(team.delete(TENANT + "/business-impact/reports", params={"before": at()}, headers=auth(ADMIN)))[
            "deleted"
        ]
        == 0
    )
    ok(team.delete(url + "/keys/" + ci["key_id"], headers=auth(ADMIN)))
    assert submit(ci["token"], sample).status_code == 401
    ok(
        team.put(
            url + "?revision=1", headers=auth(ADMIN), json={k: data[k] for k in ("owner", "action", "due_date")}
        )
    )
    assert team.get(url + "/notice", headers=auth(inbox["token"])).status_code == 404


def test_release_versions_comparison_outcomes_and_controls(team):
    tech = analyze(team, "request")
    business = save_report(team, tech["report_id"])
    path = REVIEW + business["report_id"]
    url = TENANT + "/runtime/deployments?service_id=orders"
    deployment = dict(
        deployment_id="release",
        version="v2",
        commit_sha=SHA,
        deployed_at=at(180),
        technical_report_id=tech["report_id"],
        status="success",
    )
    assert team.post(url, json=deployment | {"commit_sha": "b" * 40}, headers=auth(ADMIN)).status_code == 409
    ok(team.post(url, json=deployment, headers=auth(ADMIN)))
    workflow = dict(**OP, service_id="orders", name="label_created", deadline_seconds=15)
    ok(team.post(TENANT + "/release-workflows", json=workflow, headers=auth(ADMIN)))
    events, flows = [], []
    for consumer, code, age, version, lag in [
        ("client_a", 200, 280, "v1", 5),
        ("client_b", 200, 260, "v1", None),
        ("client_a", 400, 130, "v2", 40),
        ("client_a", 422, 100, "v2", None),
        ("client_b", 200, 90, "v2", 4),
        ("client_a", 422, 70, "v1", None),
    ]:
        row = dict(consumer_id=consumer, api_version=version, environment="production", observed_at=at(age))
        events.append(dict(**row, **OP, event_id=str(uuid4()), status_code=code, duration_ms=5))
        flows.append(dict(**row, correlation_id=str(uuid4()), phase="started", name="label_created"))
        if lag:
            flows.append(flows[-1] | dict(phase="completed", observed_at=at(age - lag)))
    ok(team.post("/v1/services/orders/telemetry", headers=auth(INGEST), json={"events": events}))
    assert (
        team.post(
            BASE + "/completions", headers=auth(INGEST), json={"events": [flows[0] | {"name": "unknown"}]}
        ).status_code
        == 404
    )
    for inserted in (len(flows), 0):
        assert (
            ok(team.post(BASE + "/completions", headers=auth(INGEST), json={"events": list(reversed(flows))}))[
                "inserted"
            ]
            == inserted
        )
    compare = dict(
        **OP,
        deployment_id="release",
        baseline_version="v1",
        workflow="label_created",
        comparison_accounts=["shop_b"],
        comparison_reason="Separate known unaffected integration verified in client test",
    )
    result = ok(team.post(path + "/rollout", headers=auth(READER), json=compare))
    risk = result["cohorts"]["predicted"]
    assert risk["before"]["samples"] == 1 and risk["after"]["samples"] == 2
    assert risk["delta"]["rate_422"] == risk["delta"]["rate_400"] == 0.5
    assert risk["after"]["late"] == risk["after"]["missing"] == 1
    assert result["partners"]["shop_b"]["after"]["completion_rate"] == 1
    assert result["cohorts"]["comparison"]["after"]["rate_422"] == 0
    assert result["excluded_or_unmapped"]["after_version_mismatch"] >= 1

    def decide(customer, verdict):
        return team.post(
            path + "/decisions",
            headers=auth(ADMIN),
            json=dict(
                customer_id=customer,
                decision=verdict,
                owner="lead",
                evidence_reference="case-1",
                event_id=str(uuid4()),
            ),
        )

    ok(decide("shop_a", "mitigated_before_release"))
    assert decide("shop_a", "reviewed_false_alarm").status_code == 409
    ok(decide("shop_b", "confirmed_failure"))
    assert ok(team.get(path, headers=auth(READER)))["confirmed_misses"] == ["shop_b"]
    merged = ok(
        team.post(path + "/merged", headers=auth(ADMIN), json=specs("length") | {"candidate_git_sha": "b" * 40})
    )
    assert merged["technical_report"]["candidate_git_sha"] == "b" * 40
    assert (
        team.post(REVIEW + merged["report_id"] + "/rollout", headers=auth(READER), json=compare).status_code
        == 409
    )


def test_assigned_migration_proof_and_approved_notice_delivery(team, database):
    from impact.api import create_app
    from impact.runtime_notify import SignedWebhook
    from test_api import TOKEN
    from test_lifecycle import manual, MIGRATIONS

    original = dict(
        **OP, kind="response_field", pointer="/tracking_code", api_version="v1", response_status="200"
    )
    record = manual(
        team,
        component=original,
        plan={
            "replacement": original | {"pointer": "/label"},
            "instructions": "Use label",
            "verification": {"min_days_after_report": 0, "min_replacement_observations": 1},
        },
    )
    migration = ok(
        team.post(
            MIGRATIONS,
            headers=auth(ADMIN),
            json=dict(deprecation_id=record["deprecation_id"], consumer_id="client_a"),
        )
    )
    ok(
        team.patch(
            MIGRATIONS + "/" + migration["migration_id"],
            headers=auth(ADMIN),
            json={"status": "migration_reported_complete"},
        )
    )
    tech = analyze(team, "response")
    report = save_report(team, tech["report_id"])
    task = ok(
        team.post(
            REVIEW + report["report_id"] + "/tasks",
            headers=auth(ADMIN),
            json=dict(
                owner="owner",
                action="verify_replacement",
                consumer_id="client_a",
                due_date="2030-01-01",
                migration_id=migration["migration_id"],
                change_id=tech["findings"][0]["change"]["change_id"],
            ),
        )
    )
    url = TENANT + "/partner-tasks/" + task["task_id"]
    before = ok(team.get(url, headers=auth(READER)))
    assert not before["traffic_verification"]["verified"]

    def send_fields(*fields):
        event = dict(
            **OP,
            kind="interaction_seen",
            consumer_id="client_a",
            source="fastapi",
            status_code=200,
            identity_kind="pseudonymous",
            environment="production",
            observed_at=at(),
            event_id=str(uuid4()),
            response_fields=[{"path": p} for p in fields],
        )
        ok(team.post(BASE + "/evidence", json={"events": [event]}))

    send_fields("/label")
    assert ok(team.get(url, headers=auth(READER)))["traffic_verification"]["verified"]
    send_fields("/label", "/tracking_code")
    assert not ok(team.get(url, headers=auth(READER)))["traffic_verification"]["verified"]
    sent = []

    def sink(request):
        sent.append(request)
        return httpx2.Response(200)

    adapter = SignedWebhook("https://partner.test/inbox", b"x" * 32, transport=httpx2.MockTransport(sink))
    with TestClient(
        create_app(
            db_path=database[0],
            database_url=database[1],
            api_token=TOKEN,
            partner_destinations={("workspace_a", "shop_a"): adapter},
        )
    ) as sender:
        sender.headers.update(auth(ADMIN))
        assert sender.post(url + "/send?revision=1").status_code == 409
        assert not sent
        ok(sender.post(url + "/approve", json={"message_digest": before["message_digest"], "revision": 1}))
        ok(sender.post(url + "/publish?revision=1"))
        for _ in range(2):
            assert ok(sender.post(url + "/send?revision=1"))["delivery"] == "delivered"
    assert len(sent) == 1 and "X-Impact-Signature" in sent[0].headers
    assert json.loads(sent[0].content)["message"] == task["message"]
    assert b"shop_a" not in sent[0].content and b"client_a" not in sent[0].content


def test_empty_expired_and_conflicting_counts(team):
    report, bundle = rules(team)
    target = BASE + "/validation-counts"
    minute = datetime.fromisoformat(bundle["issued_at"].replace("Z", "+00:00")).replace(second=0, microsecond=0)
    bucket = dict(
        event_id=str(uuid4()),
        bundle_id=bundle["bundle_id"],
        consumer_id="client_a",
        minute=minute.isoformat(),
        counts={"baseline_valid": 1},
    )
    expired = bucket | dict(event_id=str(uuid4()), minute=(minute - timedelta(minutes=1)).isoformat())
    assert team.post(target, json={"events": [bucket, expired]}, headers=auth(INGEST)).status_code == 422
    assert team.post(target, json={"events": [bucket | {"body": "raw"}]}, headers=auth(INGEST)).status_code == 422
    assert (
        team.post(
            target, json={"events": [bucket | {"counts": {"would_fail": 1}}]}, headers=auth(INGEST)
        ).status_code
        == 422
    )
    old = save_report(team, report["report_id"])
    base = REVIEW + old["report_id"]
    assert ok(team.get(base, headers=auth(READER)))["validation"]["failure_percent"] is None
    assert ok(team.post(target, json={"events": [bucket]}, headers=auth(INGEST)))["inserted"] == 1
    assert ok(team.get(base, headers=auth(READER)))["validation"]["counts"]["baseline_valid"] == 0


def test_unsupported_and_busy_body_budgets():
    from types import SimpleNamespace
    from impact.shadow import LocalReview

    review = LocalReview(
        RuleSet.model_validate(
            dict(
                service_id="orders",
                environment="production",
                revision=SHA,
                baseline_digest=SHA + "a" * 24,
                candidate_digest="b" * 64,
                bundle_id=str(uuid4()),
                issued_at=at(1),
                expires_at=at(-60),
                **OP,
                sample_rate=1,
                rules=[dict(change_id="c" * 64, field="/carrier", source="json", check="maxLength", after=5)],
            )
        )
    )
    request = SimpleNamespace(
        scope={"headers": []}, state=SimpleNamespace(api_impact_consumer_id="client"), headers={}, query_params={}
    )
    assert review.active("POST", "/orders") and not review.active("POST", "/orders/2")
    review.record(request, None, True, False)
    review.record(
        request,
        SimpleNamespace(complete=True, capture=True, body=b'{"carrier":"abc","carrier":"x"}'),
        True,
        False,
    )
    review.record(request, None, False, False)
    review.record(request, None, True, True)
    assert sum(c.skipped_body for c in review.pending.values()) == 1
    assert sum(c.unsupported for c in review.pending.values()) == 1
    assert sum(c.sampled_out for c in review.pending.values()) == 1
    assert sum(c.dropped for c in review.pending.values()) == 1


def test_partner_evidence_gates_and_multiple_rule_sets():
    from types import SimpleNamespace as Obj
    from impact.releases import _assessment

    now = datetime.now(timezone.utc)
    evidence = Obj(change_id="x", exposure="observed", consumer=Obj(confirmation_freshness="unknown"))
    partner = Obj(account=Obj(customer_id="partner"), evidence=[evidence],
                  mappings=[Obj(consumer_id=c) for c in ("first","second")])
    report = Obj(customers=[partner],calculated_at=now,technical_report=Obj(analysis_status="complete"),
                 breaking_findings=[Obj(change=Obj(change_id="x",method="POST",path_template="/orders"))])
    sample = dict(bundle=dict(method="POST",path_template="/orders",bundle_id="new",rules=[dict(change_id="x")],
                  expires_at=(now+timedelta(hours=1)).isoformat(),sample_rate=1),
                  consumers={"first":{"baseline_valid":1}},counts=dict(missing_identity=0,dropped=0),
                  measured_minutes={"first":15,"second":16},last_evaluated={c:now.isoformat() for c in ("first","second")})
    snapshot = {"validation":sample}

    def label():
        result = _assessment(report,snapshot)
        assert result["predicted"]==["partner"] and not result["comparison"]
        return result["evidence_labels"]["partner"]

    assert label()=="insufficient_sample"
    sample["consumers"]["first"]["baseline_valid"]=20
    assert label()=="insufficient_sample"
    sample["consumers"]["second"]={"baseline_valid":20}
    assert label()=="clean_sample"
    report.technical_report.analysis_status="partial"
    assert label()=="insufficient_sample"
    report.technical_report.analysis_status="complete"
    sample["last_evaluated"]["first"]=(now-timedelta(minutes=11)).isoformat()
    assert label()=="insufficient_sample"
    sample["last_evaluated"]["first"]=now.isoformat()
    evidence.consumer.confirmation_freshness="stale"
    assert label()=="stale_confirmation"
    old = deepcopy(sample)
    old["bundle"].update(bundle_id="old",expires_at=now.isoformat())
    old["consumers"]["first"]["would_fail"]=1
    snapshot["other_validations"]=[old]
    assert label()=="would_fail"
    assert len(_assessment(report,snapshot)["coverage"])==2
