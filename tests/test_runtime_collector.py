import json
from contextlib import asynccontextmanager

import httpx2
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from impact.collector import FastAPICollector


def test_runtime_only_routes_include_errors_preserve_responses_and_drain():
    calls = []
    collector = FastAPICollector(impact_url="https://impact.test", ingest_token="sample-collector-token",
                                 service_id="orders", environment="production", api_version="v1", rules={},
                                 runtime_routes=[("GET", "/orders/{code}")])

    def sink(request):
        assert request.url.path == "/v1/services/orders/telemetry"
        calls.append(json.loads(request.content))
        return httpx2.Response(503 if len(calls) == 1 else 200)

    @asynccontextmanager
    async def lifespan(_):
        async with collector.run(transport=httpx2.MockTransport(sink)):
            yield

    app = FastAPI(lifespan=lifespan)
    app.add_middleware(collector.runtime_middleware)

    @app.get("/orders/{code}")
    async def get_order(code: int, request: Request):
        request.state.api_impact_consumer_id = "acct_a"
        if code == 500:
            raise ValueError("private-message")
        if code != 200:
            raise HTTPException(code, "private-message")
        return {"result": "private-body"}

    with TestClient(app, raise_server_exceptions=False) as client:
        for code in (200, 403, 500):
            assert client.get(f"/orders/{code}?key=secret").status_code == code
        client.get("/other")
    assert calls[0] == calls[1]
    events = [event for call in calls[1:] for event in call["events"]]
    assert [e["status_code"] for e in events] == [200, 403, 500]
    assert all(e["duration_ms"] >= 0 and e["path_template"] == "/orders/{code}" for e in events)
    assert events[-1]["error"] == "application"
    assert collector.stats()["runtime_delivered"] == 3
    assert "private" not in str(events) and "secret" not in str(events)



def test_runtime_queue_overflow_and_sampling_are_fail_open():
    import asyncio
    import pytest

    options = dict(ingest_token="sample-collector-token", service_id="orders", environment="production",
                   rules={}, runtime_routes=[("GET", "/orders")], queue_size=1)
    with pytest.raises(ValueError, match="HTTPS"):
        FastAPICollector(impact_url="http://remote.test", **options)

    async def exercise(rate):
        collector = FastAPICollector(impact_url="https://impact.test", sample_rate=rate, **options)
        received = []

        async def target(scope, receive, send):
            await send({"type": "http.response.start", "status": 200})
            await send({"type": "http.response.body", "body": b"ok"})

        async def send(message):
            received.append(message)

        middleware = collector.runtime_middleware(target)
        route = type("Route", (), {"path_format": "/orders"})()
        async with collector.run(transport=httpx2.MockTransport(lambda request: httpx2.Response(204))):
            for _ in range(10):
                await middleware({"type": "http", "method": "GET", "route": route}, None, send)
        assert len(received) == 20
        return collector.stats()

    counts = asyncio.run(exercise(1))
    assert counts["runtime_dropped"] == 9 and counts["runtime_delivered"] == 1
    assert asyncio.run(exercise(0))["runtime_queued"] == 0
