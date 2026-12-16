import asyncio
import json
from contextlib import asynccontextmanager
from threading import Event

import httpx2
from fastapi import APIRouter, BackgroundTasks, FastAPI, Request
from fastapi.testclient import TestClient
from starlette.responses import Response, StreamingResponse

from impact.collector import FastAPICollector


COLLECTOR_TOKEN = "orders-collector-test-token"


def pilot_app(sink, *, queue_size=8, flush_on_response=False):
    collector = FastAPICollector(
        impact_url="http://impact.test",
        service_id="orders",
        ingest_token=COLLECTOR_TOKEN,
        rules={
            ("GET", "/orders/{id}", 200): [
                "/optional", "/details/a~1b~0c", "/items/0/private",
            ],
            ("GET", "/stream", 200): ["/optional"],
        },
        queue_size=queue_size,
        max_body_bytes=256,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        async with collector.run(transport=httpx2.MockTransport(sink)):
            yield

    app = FastAPI(lifespan=lifespan)
    router = APIRouter(route_class=collector.route_class())

    @router.get("/orders/{id}")
    async def orders(id: str, request: Request, background: BackgroundTasks):
        if id != "no-identity":
            request.state.api_impact_consumer_id = "opaque-account"
        if flush_on_response:
            background.add_task(collector.flush)
        if id == "invalid-json":
            return Response(content="{", media_type="application/json")
        if id == "large":
            return {"secret": "x" * 500}
        if id == "absent":
            return {"secret": "sensitive example"}
        return {
            "id": id,
            "optional": None,
            "details": {"a/b~c": "private value", "private_key": "another secret"},
            "items": [{"private": "array value"}],
        }

    @router.get("/stream")
    async def stream(request: Request):
        request.state.api_impact_consumer_id = "opaque-account"
        return StreamingResponse(iter([b'{"optional":"streamed value"}']), media_type="application/json")

    @router.get("/unapproved")
    async def unapproved(request: Request):
        request.state.api_impact_consumer_id = "opaque-account"
        return {"optional": "skip this operation"}

    app.include_router(router)
    return app, collector


def test_collector_exports_only_approved_object_fields_and_retries_same_events():
    requests = []

    def sink(request):
        assert request.url.path == "/v1/services/orders/evidence"
        assert request.headers["Authorization"] == f"Bearer {COLLECTOR_TOKEN}"
        requests.append(json.loads(request.content))
        return httpx2.Response(503 if len(requests) == 1 else 200)

    app, collector = pilot_app(sink)
    with TestClient(app) as client:
        result = client.get("/orders/concrete-order?private=query", headers={"X-Api-Key": "incoming-key"})
        assert result.json()["details"]["a/b~c"] == "private value"
        assert client.get("/orders/absent").status_code == 200
        assert client.get("/orders/no-identity").status_code == 200
        assert client.get("/orders/invalid-json").text == "{"
        assert client.get("/orders/large").status_code == 200
        assert client.get("/stream").json() == {"optional": "streamed value"}
        assert client.get("/unapproved").status_code == 200

    assert requests[0] == requests[1]
    unique_events = {event["event_id"]: event for req in requests for event in req["events"]}
    assert len(unique_events) == 2
    assert {tuple(event["fields"]) for event in unique_events.values()} == {("/details/a~1b~0c", "/optional"), ()}
    for event in unique_events.values():
        assert set(event) == {
            "kind", "event_id", "observed_at", "consumer_id", "method", "path_template", "status_code", "fields",
        }
        assert event["consumer_id"] == "opaque-account"
        assert event["path_template"] == "/orders/{id}"
    assert collector.stats() == {
        "queued": 2, "delivered": 2, "dropped": 0, "skipped_identity": 1, "skipped_response": 3,
    }


def test_busy_exporter_does_not_hold_api_requests_or_grow_queue():
    started = Event()
    released = Event()

    async def sink(request):
        started.set()
        while not released.is_set():
            await asyncio.sleep(0.01)
        return httpx2.Response(200)

    app, collector = pilot_app(sink, queue_size=1)
    with TestClient(app) as client:
        try:
            assert client.get("/orders/first").status_code == 200
            assert started.wait(timeout=2)
            assert client.get("/orders/second").status_code == 200
            assert client.get("/orders/third").status_code == 200
            assert collector.stats()["delivered"] == 0
            assert collector.stats()["dropped"] == 1
        finally:
            released.set()
    assert collector.stats()["delivered"] == 2


def test_permanent_ingestion_failure_drops_without_redirect_or_retry():
    attempts = []

    def sink(request):
        attempts.append(str(request.url))
        return httpx2.Response(307, headers={"Location": "https://elsewhere.test/collect"})

    app, collector = pilot_app(sink)
    with TestClient(app) as client:
        assert client.get("/orders/first").status_code == 200

    assert len(attempts) == 1
    assert collector.stats()["dropped"] == 1


def test_response_background_can_drain_evidence_before_the_invocation_finishes():
    async def sink(request):
        await asyncio.sleep(0.05)
        return httpx2.Response(200)

    app, collector = pilot_app(sink, flush_on_response=True)
    with TestClient(app) as client:
        assert client.get("/orders/first").status_code == 200
        assert collector.stats()["delivered"] == 1
