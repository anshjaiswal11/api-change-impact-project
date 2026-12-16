import json
import os
from contextlib import asynccontextmanager
from datetime import date

from fastapi import APIRouter, BackgroundTasks, FastAPI, HTTPException, Request
from pydantic import BaseModel

from impact.collector import FastAPICollector


class Delivery(BaseModel):
    method: str
    estimated_date: date | None = None


class Order(BaseModel):
    order_id: str
    item_count: int
    delivery: Delivery


def create_app() -> FastAPI:
    keys = json.loads(os.environ["DEMO_CLIENT_KEYS"])
    collector = FastAPICollector(
        impact_url=os.environ.get("API_IMPACT_URL", "https://api-change-impact.vercel.app"),
        service_id="demo-live-orders",
        ingest_token=os.environ["DEMO_INGEST_TOKEN"],
        rules={
            ("GET", "/orders/{id}", 200): ["/delivery/estimated_date", "/item_count"],
        },
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        async with collector.run():
            yield

    api = FastAPI(title="Collector Demo Orders API", version="1.0.0", lifespan=lifespan)
    router = APIRouter(route_class=collector.route_class())

    @router.get("/orders/{id}", response_model=Order, response_model_exclude_none=True)
    async def order(id: str, request: Request, background: BackgroundTasks) -> Order:
        consumer = keys.get(request.headers.get("x-api-key", ""))
        if consumer is None:
            raise HTTPException(status_code=401, detail="Invalid demo API key.")
        request.state.api_impact_consumer_id = consumer
        background.add_task(collector.flush)

        delivery = Delivery(method="courier")
        if consumer != "live-demo-cove":
            delivery.estimated_date = date(2027, 1, 15)
        return Order(order_id=id, item_count=2, delivery=delivery)

    api.include_router(router)

    @api.get("/healthz", include_in_schema=False)
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return api


app = create_app()
