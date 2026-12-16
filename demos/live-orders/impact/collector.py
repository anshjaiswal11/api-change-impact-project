import asyncio
import json
from collections.abc import Mapping, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from urllib.parse import urlsplit
from uuid import uuid4

import httpx2
from fastapi import Request, Response
from fastapi.routing import APIRoute
from pydantic import TypeAdapter, ValidationError

from .models import JsonPointer, Method, OpaqueId, ResponseObservation, Route, Status


CaptureRules = Mapping[tuple[str, str, int], Sequence[str]]
_rule_key = TypeAdapter(tuple[Method, Route, Status])
_field_list = TypeAdapter(list[JsonPointer])
_consumer_id = TypeAdapter(OpaqueId)
_RETRY_DELAYS = (0, 0.25, 1)
_BATCH_SIZE = 50
_SHUTDOWN_GRACE = 5


def _contains(document: dict, path: tuple[str, ...]) -> bool:
    node = document
    for segment in path:
        if not isinstance(node, dict) or segment not in node:
            return False
        node = node[segment]
    return True


@dataclass
class _Stats:
    queued: int = 0
    delivered: int = 0
    dropped: int = 0
    skipped_identity: int = 0
    skipped_response: int = 0


class FastAPICollector:
    """Observe approved response fields in the API process and send evidence in the background."""

    def __init__(
        self,
        *,
        impact_url: str,
        service_id: str,
        ingest_token: str,
        rules: CaptureRules,
        queue_size: int = 1024,
        max_body_bytes: int = 256 * 1024,
    ):
        service_id = _consumer_id.validate_python(service_id)
        url = urlsplit(impact_url)
        if (
            url.scheme not in {"http", "https"} or not url.hostname or url.username is not None
            or url.query or url.fragment
        ):
            raise ValueError("Set impact_url to an HTTP or HTTPS base URL without credentials, query or fragment.")
        if len(ingest_token) < 16 or not all(33 <= ord(c) <= 126 for c in ingest_token):
            raise ValueError("Set ingest_token to at least 16 visible ASCII characters.")
        if queue_size < 1 or max_body_bytes < 1:
            raise ValueError("queue_size and max_body_bytes must be positive.")

        self._url = f"{impact_url.rstrip('/')}/v1/services/{service_id}/evidence"
        self._token = ingest_token
        self._queue_size = queue_size
        self._max_body_bytes = max_body_bytes
        self._queue: asyncio.Queue[ResponseObservation] | None = None
        self._stats = _Stats()
        self._rules = {}
        for key, pointers in rules.items():
            response = _rule_key.validate_python(key)
            fields = sorted(set(_field_list.validate_python(pointers)))
            if len(fields) > 256:
                raise ValueError("Configure at most 256 field pointers per response.")
            self._rules[response] = [
                (pointer, tuple(segment.replace("~1", "/").replace("~0", "~") for segment in pointer[1:].split("/")))
                for pointer in fields
            ]

    def stats(self) -> dict[str, int]:
        return asdict(self._stats)

    async def flush(self) -> None:
        """Give queued evidence time to finish before a request-scoped runtime freezes."""
        queue = self._queue
        if queue is not None:
            with suppress(TimeoutError):
                await asyncio.wait_for(queue.join(), timeout=_SHUTDOWN_GRACE)

    def route_class(self, base: type[APIRoute] = APIRoute) -> type[APIRoute]:
        collector = self

        class ObservedRoute(base):
            def get_route_handler(self):
                handle = super().get_route_handler()

                async def observe(request: Request) -> Response:
                    response = await handle(request)
                    collector._observe(request, self.path_format, response)
                    return response

                return observe

        return ObservedRoute

    def _observe(self, request: Request, path_template: str, response: Response) -> None:
        queue = self._queue
        rule = self._rules.get((request.method, path_template, response.status_code))
        if queue is None or rule is None:
            return

        try:
            consumer_id = _consumer_id.validate_python(getattr(request.state, "api_impact_consumer_id", None))
        except ValidationError:
            self._stats.skipped_identity += 1
            return

        if queue.full():
            self._stats.dropped += 1
            return

        media_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        encoding = response.headers.get("content-encoding", "identity").strip().lower()
        body = getattr(response, "body", None)
        if (
            media_type != "application/json" or encoding != "identity"
            or not isinstance(body, (bytes, memoryview)) or len(body) > self._max_body_bytes
        ):
            self._stats.skipped_response += 1
            return

        try:
            document = json.loads(bytes(body))
        except (ValueError, RecursionError):
            self._stats.skipped_response += 1
            return
        if not isinstance(document, dict):
            self._stats.skipped_response += 1
            return

        queue.put_nowait(ResponseObservation(
            kind="response_seen",
            event_id=uuid4(),
            consumer_id=consumer_id,
            observed_at=datetime.now(timezone.utc),
            method=request.method,
            path_template=path_template,
            status_code=response.status_code,
            fields=[pointer for pointer, path in rule if _contains(document, path)],
        ))
        self._stats.queued += 1

    @asynccontextmanager
    async def run(self, *, transport: httpx2.AsyncBaseTransport | None = None):
        """Start with the host app's lifespan and drain queued evidence on normal shutdown."""
        if self._queue is not None:
            raise RuntimeError("This collector is already running.")
        queue = asyncio.Queue(maxsize=self._queue_size)
        async with httpx2.AsyncClient(
            headers={"Authorization": f"Bearer {self._token}"},
            timeout=2,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        ) as client:
            self._queue = queue
            worker = asyncio.create_task(self._deliver(queue, client))
            try:
                yield
            finally:
                self._queue = None
                try:
                    await asyncio.wait_for(queue.join(), timeout=_SHUTDOWN_GRACE)
                except TimeoutError:
                    pass
                finally:
                    worker.cancel()
                    with suppress(asyncio.CancelledError):
                        await worker
                    while not queue.empty():
                        queue.get_nowait()
                        queue.task_done()
                        self._stats.dropped += 1

    async def _deliver(self, queue: asyncio.Queue[ResponseObservation], client: httpx2.AsyncClient) -> None:
        while True:
            batch = [await queue.get()]
            while len(batch) < _BATCH_SIZE and not queue.empty():
                batch.append(queue.get_nowait())
            delivered = False
            try:
                delivered = await self._send(client, batch)
            finally:
                if delivered:
                    self._stats.delivered += len(batch)
                else:
                    self._stats.dropped += len(batch)
                for _ in batch:
                    queue.task_done()

    async def _send(self, client: httpx2.AsyncClient, batch: Sequence[ResponseObservation]) -> bool:
        payload = {"events": [event.model_dump(mode="json") for event in batch]}
        for delay in _RETRY_DELAYS:
            if delay:
                await asyncio.sleep(delay)
            try:
                async with client.stream("POST", self._url, json=payload) as response:
                    if response.is_success:
                        return True
                    if response.status_code not in {408, 429} and response.status_code < 500:
                        return False
            except httpx2.RequestError:
                continue
        return False
