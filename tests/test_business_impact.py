from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256

from test_api import FIELD, confirmed, observed, specs
from test_phase1_analysis import contract, operation
from test_phase1_history import analyze, auth, backend, database
from test_phase2 import confirmation, interaction, path


TENANT = "/v3/tenants/workspace_a"
OTHER = "/v3/tenants/workspace_b"
ADMIN = "biz_" + "A" * 43
READER = "biz_" + "R" * 43
OTHER_ADMIN = "biz_" + "B" * 43
OTHER_READER = "biz_" + "S" * 43
REPORTS = f"{TENANT}/business-impact/reports"


def provision(client, tenant=TENANT, service="orders", admin=ADMIN, reader=READER):
    result = client.put(f"{tenant}/credentials", json={
        "admin_sha256": sha256(admin.encode()).hexdigest(), "reader_sha256": sha256(reader.encode()).hexdigest(),
    })
    assert result.json() == {"updated": True}
    assert client.put(f"{tenant}/services/{service}").json() == {"created": True}


def today():
    return datetime.now(timezone.utc).date()


def account(customer, mrr=None, currency="USD", **extra):
    return {
        "customer_id": customer, "organization_name": f"Test account {customer}", "account_status": "active",
        "billing_as_of": today().isoformat() if mrr is not None else None, "billing_currency": currency,
        "mrr": mrr, **extra,
    }


def insert(client, data, tenant=TENANT, token=ADMIN):
    result = client.post(f"{tenant}/customers", headers=auth(token), json=data)
    assert result.status_code == 201, result.text
    return result.json()


def map_consumer(client, customer, consumer, service="orders", **extra):
    result = client.post(f"{TENANT}/customers/{customer}/consumers", headers=auth(ADMIN), json={
        "service_id": service, "consumer_id": consumer, **extra,
    })
    assert result.status_code == 200, result.text
    return result.json()


def save_report(client, technical):
    response = client.post(REPORTS, headers=auth(ADMIN), json={"service_id": "orders", "technical_report_id": technical})
    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def test_exposure_deduplication_currencies_scenarios_and_history(backend, specs):
    provision(backend)
    assert backend.put(f"{TENANT}/services/second").json() == {"created": True}
    for data in (
        account("alpha", "2000", arr="30000", contract_renewal=(today() + timedelta(days=8)).isoformat()),
        account("beta", "1000.25"), account("gamma", "500.50"), account("delta", "750", currency="EUR"),
        account("epsilon", currency=None),
        account("stale", "10000", billing_as_of=(today() - timedelta(days=55)).isoformat()),
        account("archived", "25", account_status="churned"),
    ):
        insert(backend, data)
    for owner, consumer in (
        ("alpha", "verified"), ("alpha", "second_alpha"), ("beta", "received"), ("gamma", "seen"),
        ("delta", "dormant"), ("epsilon", "no_billing"), ("stale", "stale_bill"), ("archived", "former"),
    ):
        assert map_consumer(backend, owner, consumer, api_version="v1")["created"]
    assert map_consumer(backend, "alpha", "verified", service="second")["created"]
    assert backend.post("/v1/services/orders/evidence", json={"events": [
        confirmed("verified", FIELD, "customer_confirmation"), observed("second_alpha", [FIELD]),
        observed("received", [FIELD]), observed("seen", []), observed("no_billing", []),
        observed("stale_bill", [FIELD]), observed("former", [FIELD]), observed("unlinked", [FIELD]),
        observed("dormant", [FIELD], observed_at="2026-12-04T00:00:00Z"),
    ]}).status_code == 200

    technical = analyze(backend, specs, freshness_days=3)["report_id"]
    report = save_report(backend, technical)
    rows = {item["account"]["customer_id"]: item for item in report["customers"]}
    assert report["technical_report"]["report_id"] == technical and report["unlinked_evidence_consumers"] == 1
    assert rows["alpha"]["exposure"] == "confirmed" and rows["alpha"]["priority"] in {"critical", "high"}
    assert any("renewal" in reason for reason in rows["alpha"]["priority_reasons"])
    assert {ref["consumer"]["consumer_id"] for ref in rows["alpha"]["evidence"]} == {"verified", "second_alpha"}
    assert rows["beta"]["exposure"] == "observed" and rows["gamma"]["exposure"] == "unknown"
    assert rows["delta"]["exposure"] == "no_recent_evidence" and rows["epsilon"]["billing_freshness"] == "missing"
    assert any(ref["consumer"]["field_observation_freshness"] == "stale" for ref in rows["delta"]["evidence"])
    assert rows["stale"]["billing_freshness"] == "stale" and rows["stale"]["counted_mrr"] is None
    assert rows["archived"]["counted_mrr"] is None
    assert rows["beta"]["arr_basis"] == "annualized_mrr" and rows["alpha"]["arr_basis"] == "reported"
    summary = report["summary"]
    currencies = {item["currency"]: item for item in summary["currencies"]}
    usd, eur = currencies["USD"], currencies["EUR"]
    assert summary["total_accounts"] == 7 and summary["known_paying_accounts"] == 4
    assert summary["affected_known_paying_accounts"] == 2 and summary["accounts_missing_counted_mrr"] == 2
    for bucket, expected in {
        "total_customer_revenue": "3500.75", "confirmed": "2000", "potential": "1000.25",
        "unknown": "500.50", "estimated_exposure": "3000.25", "requiring_assessment": "3500.75",
    }.items():
        assert Decimal(usd[bucket]["mrr"]) == Decimal(expected)
    assert Decimal(usd["confirmed"]["arr"]) == 30000
    assert Decimal(usd["potential"]["arr"]) == 12003
    assert Decimal(usd["percent_known_mrr_exposed"]) == Decimal("85.70")
    assert Decimal(eur["no_recent_evidence"]["mrr"]) == 750 and Decimal(eur["estimated_exposure"]["mrr"]) == 0
    assert Decimal(summary["percent_accounts_affected"]) == Decimal("57.14")

    report_url = f"{REPORTS}/{report['report_id']}"
    assert backend.get(report_url, headers=auth(READER)).json() == report
    table = f"{report_url}/customers"
    page = backend.get(table, headers=auth(READER), params={"limit": 1}).json()
    assert page["customers"][0]["account"]["customer_id"] == "alpha"
    following = backend.get(table, headers=auth(READER), params={"limit": 1, "after": page["next_after"]}).json()
    assert following["customers"][0]["account"]["customer_id"] != "alpha"
    unknown = backend.get(table, headers=auth(READER), params={"exposure": "unknown"}).json()["customers"]
    assert {item["account"]["customer_id"] for item in unknown} == {"gamma", "epsilon"}
    result = backend.patch(f"{TENANT}/customers/alpha", headers=auth(ADMIN), json={"mrr": "2500.10", "subscription_plan": "annual"})
    assert result.status_code == 200, result.text
    assert backend.get(report_url, headers=auth(READER)).json() == report
    map_consumer(backend, "alpha", "verified", api_version="v2")
    newer = save_report(backend, technical)
    compare = backend.get(f"{REPORTS}/compare", headers=auth(READER), params={
        "previous": report["report_id"], "current": newer["report_id"], "limit": 1,
    }).json()
    assert compare["changes"] == [{
        "previous": "confirmed", "current": "confirmed", "customer_id": "alpha", "revenue_inputs_changed": True,
        "previous_api_versions": ["v1"], "current_api_versions": ["v1", "v2"],
    }]
    change = next(item for item in compare["currencies"] if item["currency"] == "USD")
    assert Decimal(change["confirmed_change"]["mrr"]) == Decimal("500.10")
    assert Decimal(change["prior_revenue_no_longer_confirmed"]["mrr"]) == 0
    assert backend.get(f"{TENANT}/business-impact/summary", headers=auth(READER),
                       params={"service_id": "orders"}).json()["report_id"] == newer["report_id"]
    history = f"{TENANT}/customers/alpha/impact"
    first_page = backend.get(history, headers=auth(READER), params={"limit": 1}).json()
    older_page = backend.get(history, headers=auth(READER), params={"limit": 1, "before": first_page["next_before"]}).json()
    assert older_page["reports"][0]["impact"]["account"]["mrr"] == "2000.0000"

    for kind in ("deploy_now", "delay", "migration_period", "backward_compatible", "migrate_before_deprecation"):
        scenario = {"report_id": report["report_id"], "scenario": kind}
        if kind in ("delay", "migration_period"):
            scenario["planned_date"] = (today() + timedelta(days=30)).isoformat()
        if kind == "migrate_before_deprecation":
            scenario["migrated_customer_ids"] = ["alpha"]
        result = backend.post(f"{TENANT}/business-impact/scenarios", headers=auth(READER), json=scenario)
        assert result.status_code == 200, result.text
        body = result.json()
        assert body["breaking_findings"] and body["engineering_actions"]
        immediate = body["immediate"]["accounts_requiring_assessment"]
        assert ("alpha" in immediate) == (kind == "deploy_now")
        if kind == "migrate_before_deprecation":
            later = body["at_deprecation"]["accounts_requiring_assessment"]
            assert "alpha" not in later and "beta" in later
            later_usd = next(item for item in body["at_deprecation"]["summary"]["currencies"] if item["currency"] == "USD")
            assert Decimal(later_usd["confirmed"]["mrr"]) == 0 and Decimal(later_usd["potential"]["mrr"]) == Decimal("1000.25")

    expired = backend.delete(REPORTS, params={"before": datetime.now(timezone.utc).isoformat()}, headers=auth(ADMIN))
    assert expired.json() == {"deleted": 2}
    assert backend.get(report_url, headers=auth(READER)).status_code == 404
    assert backend.get(history, headers=auth(READER)).json()["reports"] == []


def test_tenant_boundaries_and_roles(backend, specs):
    provision(backend)
    provision(backend, OTHER, "other", OTHER_ADMIN, OTHER_READER)
    insert(backend, account("shared", "20"))
    insert(backend, account("shared", "5", currency="EUR"), OTHER, OTHER_ADMIN)
    assert backend.put(f"{OTHER}/services/orders").status_code == 409
    assert backend.get(f"{TENANT}/customers").status_code == 401
    assert backend.get(f"{TENANT}/customers", headers=auth(OTHER_READER)).status_code == 401
    assert backend.patch(f"{TENANT}/customers/shared", headers=auth(READER), json={"mrr": "999"}).status_code == 403
    assert backend.get(f"{TENANT}/business-impact/audit", headers=auth(READER)).status_code == 403
    assert backend.get("/v2/services/orders/impact-reports", headers=auth(READER)).status_code == 401
    assert backend.post(f"{TENANT}/customers/shared/consumers", headers=auth(ADMIN), json={
        "service_id": "other", "consumer_id": "consumer",
    }).status_code == 404
    assert map_consumer(backend, "shared", "consumer") == {"created": True}
    insert(backend, account("second", "10"))
    assert backend.post(f"{TENANT}/customers/second/consumers", headers=auth(ADMIN), json={
        "service_id": "orders", "consumer_id": "consumer",
    }).status_code == 409
    technical = analyze(backend, specs)["report_id"]
    report = save_report(backend, technical)
    denied = backend.get(f"{OTHER}/business-impact/reports/{report['report_id']}", headers=auth(OTHER_READER))
    assert denied.status_code == 404 and denied.headers["cache-control"] == "no-store"
    assert backend.get(f"{OTHER}/business-impact/reports/{report['report_id']}/customers",
                       headers=auth(OTHER_READER)).status_code == 404
    assert backend.post(f"{OTHER}/business-impact/reports", headers=auth(OTHER_ADMIN), json={
        "service_id": "orders", "technical_report_id": technical,
    }).status_code == 404
    assert backend.post(f"{TENANT}/business-impact/scenarios", headers=auth(READER), json={
        "report_id": report["report_id"], "scenario": "migrate_before_deprecation", "migrated_customer_ids": ["unmapped"],
    }).status_code == 422
    technical_payload = backend.get(f"/v2/services/orders/impact-reports/{technical}").json()
    assert "customers" not in technical_payload and "billing_currency" not in str(technical_payload)


def test_csv_idempotency_validation_atomicity_and_redacted_audit(backend):
    provision(backend)
    url, newline = f"{TENANT}/customers/import", chr(10)
    headers = auth(ADMIN) | {"Content-Type": "text/csv"}
    columns = "customer_id,organization_name,external_crm_id,account_status,billing_currency,mrr,billing_as_of"
    row = f'csv_a,"Test, account",tenant-crm-key,active,EUR,125.75,{today().isoformat()}'
    sample = newline.join((columns, row))
    assert backend.post(url, headers=headers, content=sample).json() == {"inserted": 1, "unchanged": 0}
    assert backend.post(url, headers=headers, content=sample).json() == {"inserted": 0, "unchanged": 1}
    assert backend.post(url, headers=auth(ADMIN), content=sample).status_code == 415
    assert backend.post(url, headers=headers, content=b"x" * 262_145).status_code == 413
    for lines in (
        ("customer_id,organization_name,card_number", "bad,Test,123456"),
        ("customer_id,organization_name", "bad,=dangerous"),
        ("customer_id,organization_name", "one,First", "one,Second"),
        ("customer_id,organization_name,organization_name", "one,First,Second"),
        ("customer_id,organization_name,mrr", "one,First,99.99"),
        ("customer_id,organization_name", "one"),
    ):
        failure = backend.post(url, headers=headers, content=newline.join(lines))
        assert failure.status_code == 422
        assert "123456" not in failure.text and "=dangerous" not in failure.text
    conflict = newline.join((columns, f"new,Test,,active,EUR,1.00,{today().isoformat()}", row.replace("125.75", "125.76")))
    assert backend.post(url, headers=headers, content=conflict).status_code == 409
    assert backend.get(f"{TENANT}/customers/new", headers=auth(READER)).status_code == 404
    assert backend.patch(f"{TENANT}/customers/csv_a", headers=auth(ADMIN), json={"billing_currency": None}).status_code == 422
    assert backend.patch(f"{TENANT}/customers/csv_a", headers=auth(ADMIN), json={"mrr": "140.25"}).status_code == 200
    log = backend.get(f"{TENANT}/business-impact/audit", headers=auth(ADMIN))
    assert log.json()["events"][0]["changed_fields"] == ["mrr"]
    assert not any(value in log.text for value in ("140.25", "125.75", "tenant-crm-key"))


def test_phase2_request_confirmation_is_preserved_in_business_snapshot(backend):
    provision(backend)
    insert(backend, account("mapped", "100"))
    map_consumer(backend, "mapped", "sender", environment="production")
    assert backend.post("/v2/services/orders/evidence", json={"events": [
        interaction("sender", [path("/role")], [path("/id")]), confirmation("sender", "request", path("/role")),
    ]}).status_code == 200
    previous, current = operation({"type": "object"}, request=True), operation({"type": "object"}, request=True)
    previous["requestBody"]["content"]["application/json"]["schema"] = {
        "type": "object", "properties": {"role": {"type": "string"}},
    }
    current["requestBody"]["content"]["application/json"]["schema"] = {"type": "object"}
    technical = analyze(backend, {
        "baseline": contract({"/orders": {"post": previous}}),
        "candidate": contract({"/orders": {"post": current}}),
    }, field_level=True, environment="production")
    report = save_report(backend, technical["report_id"])
    item = report["customers"][0]
    assert report["environment"] == "production" and item["exposure"] == "confirmed"
    assert item["evidence"][0]["consumer"]["field_evidence"]["direction"] == "request"
    assert item["evidence"][0]["consumer"]["active_confirmation_sources"] == ["client_test"]

    removed = analyze(backend, {
        "baseline": contract({"/orders": {"post": previous}}), "candidate": contract({}),
    }, field_level=True, environment="production")
    endpoint = save_report(backend, removed["report_id"])["customers"][0]
    assert endpoint["exposure"] == "confirmed" and endpoint["priority"] == "critical"
    assert endpoint["evidence"][0]["consumer"]["endpoint_confirmation_path_sample"] == ["request:/role"]
