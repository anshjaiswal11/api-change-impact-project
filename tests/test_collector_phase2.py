import json
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import httpx2
import pytest
from fastapi import APIRouter, FastAPI, Request
from fastapi.testclient import TestClient

from impact.collector import FastAPICollector


def application(**config):
    exported = []
    options = {
        "impact_url": "http://impact.test", "service_id": "service", "ingest_token": "collector-test-token",
        "environment": "staging", "request_rules": {("POST", "/orders"): ["/cart/*/role", "/cart/0/role"]},
        "rules": {("POST", "/orders", 200): ["/details/a~1b~0c", "/cart/*/id"]}, "max_body_bytes": 192,
    }
    collector = FastAPICollector(**(options | config))

    def sink(request):
        assert request.url.path == "/v2/services/service/evidence"
        exported.append(json.loads(request.content))
        return httpx2.Response(200)

    @asynccontextmanager
    async def lifespan(_):
        async with collector.run(transport=httpx2.MockTransport(sink)):
            yield

    app = FastAPI(lifespan=lifespan)
    router = APIRouter(route_class=collector.route_class())

    @router.post("/orders")
    async def order(request: Request, body: dict):
        request.state.api_impact_consumer_id = "app_account"
        return {"cart": [{"id": body["cart"][0]["role"]}], "details": {"a/b~c": "response-value"}}

    @router.post("/unread")
    async def unread(request: Request):
        request.state.api_impact_consumer_id = "app_account"
        return {"ok": True}

    app.include_router(router)
    return app, exported


def test_fastapi_captures_request_and_response_paths_without_body_values():
    app, exported = application()
    with TestClient(app) as client:
        response = client.post("/orders?access_token=query-value", json={
            "cart": [{"role": "caller-value"}], "password": "secret-value",
        }, headers={"Cookie": "incoming-cookie"})
        assert response.json()["cart"][0]["id"] == "caller-value"
        assert client.post("/orders", json={"cart": [{"role": "x"}], "padding": "z" * 300}).status_code == 200
    events = [row for request in exported for row in request["events"]]
    assert len(events) == 2
    assert events[0]["request_fields"] == [
        {"path": "/cart/*/role", "array_positions": [1]}, {"path": "/cart/0/role", "array_positions": [1]},
    ]
    assert events[0]["response_fields"] == [
        {"path": "/cart/*/id", "array_positions": [1]}, {"path": "/details/a~1b~0c", "array_positions": []},
    ]
    assert events[0]["environment"] == "staging"
    assert events[1]["request_fields"] is None
    serialized = json.dumps(events)
    for private in ("caller-value", "secret-value", "query-value", "incoming-cookie", "response-value"):
        assert private not in serialized


@pytest.mark.parametrize("options", [
    {"sample_rate": 0},
    {"observe_until": datetime(2000, 1, 1, tzinfo=timezone.utc)},
])
def test_sampling_and_windows_do_not_change_application_behaviour(options):
    app, exported = application(**options)
    with TestClient(app) as client:
        assert client.post("/orders", json={"cart": [{"role": "caller-value"}]}).status_code == 200
    assert exported == []


def test_unread_request_is_neither_consumed_nor_counted_as_empty_capture():
    app, exported = application(
        request_rules={("POST", "/unread"): ["/visible"]},
        rules={("POST", "/unread", 200): ["/ok"]},
    )
    with TestClient(app) as client:
        assert client.post("/unread", json={"visible": "value"}).json() == {"ok": True}
    event = exported[0]["events"][0]
    assert event["request_fields"] is None
    assert event["response_fields"] == [{"path": "/ok", "array_positions": []}]


def test_fastapi_rejects_sensitive_rules_before_instrumenting():
    with pytest.raises(ValueError, match="credential"):
        application(request_rules={("POST", "/orders"): ["/nested/private_key"]})
