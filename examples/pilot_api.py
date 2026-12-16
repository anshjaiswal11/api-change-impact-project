import os
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI, HTTPException, Request

from impact.collector import FastAPICollector


DEMO_CUSTOMERS = {
    "demo-key-acme": "acme",
    "demo-key-bay": "bay",
    "demo-key-cove": "cove",
}


def create_app() -> FastAPI:
    collector = FastAPICollector(
        impact_url=os.environ.get("API_IMPACT_URL", "http://127.0.0.1:8000"),
        service_id=os.environ.get("PILOT_SERVICE_ID", "pilot-orders"),
        ingest_token=os.environ["PILOT_INGEST_TOKEN"],
        rules={
            ("GET", "/orders/{id}", 200): ["/delivery/estimated_date", "/item_count"],
        },
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        async with collector.run():
            yield

    app = FastAPI(title="Pilot Orders API", lifespan=lifespan)
    router = APIRouter(route_class=collector.route_class())

    @router.get("/orders/{id}")
    async def order(id: str, request: Request) -> dict:
        consumer = DEMO_CUSTOMERS.get(request.headers.get("x-api-key", ""))
        if consumer is None:
            raise HTTPException(status_code=401, detail="Invalid demo API key.")
        request.state.api_impact_consumer_id = consumer

        delivery = {"method": "courier"}
        if consumer != "cove":
            delivery["estimated_date"] = "2027-01-15"
        return {
            "order_id": id,
            "contact_email": "demo-order@example.test",
            "item_count": 2,
            "delivery": delivery,
        }

    app.include_router(router)

    @app.get("/collector-stats")
    async def collector_stats() -> dict[str, int]:
        return collector.stats()

    return app
