import asyncio
import json
from collections.abc import Mapping, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from random import random
from urllib.parse import urlsplit
from uuid import uuid4

import httpx2
from fastapi import Request, Response
from fastapi.routing import APIRoute
from pydantic import TypeAdapter, ValidationError
from starlette.datastructures import Headers
from starlette.types import Receive, Scope, Send

from .models import (
    Environment, InteractionObservation, IsoTimestamp, JsonPointer, Method, ObservedField, OpaqueId,
    ResponseObservation, Route, Status, approve_pointer,
)


CaptureRules = Mapping[tuple[str, str, int], Sequence[str]]
_rule_key = TypeAdapter(tuple[Method, Route, Status])
_request_key = TypeAdapter(tuple[Method, Route])
_field_list = TypeAdapter(list[JsonPointer])
_consumer_id = TypeAdapter(OpaqueId)
_RETRY_DELAYS = (0, 0.25, 1)
_BATCH_SIZE = 50
_SHUTDOWN_GRACE = 5
_CAPTURE_KEY = "api_impact.capture"
_TRAVERSAL_BUDGET = 8192

Observation = ResponseObservation | InteractionObservation
PointerRule = list[tuple[str, tuple[str, ...]]]


def _contains(document: dict, path: tuple[str, ...]) -> bool:
    node = document
    for segment in path:
        if not isinstance(node, dict) or segment not in node:
            return False
        node = node[segment]
    return True


class CaptureBudget(ValueError):
    pass


def _compile(pointers: Sequence[str], enhanced: bool) -> PointerRule:
    fields = sorted(set(_field_list.validate_python(list(pointers))))
    if len(fields) > 256:
        raise ValueError("Configure at most 256 field pointers per rule.")
    if enhanced:
        for pointer in fields:
            approve_pointer(pointer)
            if pointer.count("/") > 64:
                raise ValueError("Field pointers may have at most 64 segments.")
    return [(item, tuple(part.replace("~1", "/").replace("~0", "~") for part in item[1:].split("/"))) for item in fields]


def _field_matches(body: bytes | bytearray | memoryview, rules: PointerRule) -> list[ObservedField] | None:
    visits = 0

    def walk(node, pointer: tuple[str, ...], offset: int, arrays: tuple[int, ...]) -> tuple[int, ...] | None:
        nonlocal visits
        visits += 1
        if visits > _TRAVERSAL_BUDGET:
            raise CaptureBudget
        if offset == len(pointer):
            return arrays
        name = pointer[offset]
        if isinstance(node, dict) and name != "*" and name in node:
            return walk(node[name], pointer, offset + 1, arrays)
        if isinstance(node, list):
            positions = (*arrays, offset)
            if name == "*":
                for item in node:
                    match = walk(item, pointer, offset + 1, positions)
                    if match is not None:
                        return match
            elif len(name) <= 9 and name.isascii() and name.isdecimal():
                index = int(name)
                if str(index) == name and index < len(node):
                    return walk(node[index], pointer, offset + 1, positions)
        return None

    try:
        document = json.loads(bytes(body))
        if not isinstance(document, (dict, list)):
            return None
        fields = []
        for path, segments in rules:
            match = walk(document, segments, 0, ())
            if match is not None:
                fields.append(ObservedField(path=path, array_positions=list(match)))
        return fields
    except (ValueError, RecursionError):
        return None


def _json_headers(headers: Headers) -> bool:
    return (headers.get("content-type", "").split(";", 1)[0].strip().lower() == "application/json"
            and headers.get("content-encoding", "identity").strip().lower() == "identity")


@dataclass
class _RequestCapture:
    rule: PointerRule
    body: bytearray
    capture: bool = True
    complete: bool = False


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
        request_rules: Mapping[tuple[str, str], Sequence[str]] | None = None,
        environment: str | None = None,
        identity_kind: str = "pseudonymous",
        sample_rate: float = 1.0,
        observe_from: datetime | None = None,
        observe_until: datetime | None = None,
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
        if not 0 <= sample_rate <= 1:
            raise ValueError("Set sample_rate between zero and one.")
        if environment is not None:
            environment = TypeAdapter(Environment).validate_python(environment)
        if environment == "legacy" or (request_rules and environment is None):
            raise ValueError("Configure a non-legacy environment to capture interaction evidence.")
        if environment is not None and max_body_bytes > 1024 * 1024:
            raise ValueError("Interaction capture supports up to 1 MiB per body.")
        if identity_kind not in {"pseudonymous", "application_account"}:
            raise ValueError("Set identity_kind to pseudonymous or application_account.")
        parse_timestamp = TypeAdapter(IsoTimestamp)
        start = parse_timestamp.validate_python(observe_from) if observe_from is not None else None
        end = parse_timestamp.validate_python(observe_until) if observe_until is not None else None
        if start and end and start >= end:
            raise ValueError("The observation window must end after it starts.")

        self._environment = environment
        version = "v2" if environment is not None else "v1"
        self._url = f"{impact_url.rstrip('/')}/{version}/services/{service_id}/evidence"
        self._token = ingest_token
        self._identity_kind = identity_kind
        self._sample_rate = sample_rate
        self._observe_from = start
        self._observe_until = end
        self._queue_size = queue_size
        self._max_body_bytes = max_body_bytes
        self._active_captures = 0
        self._queue: asyncio.Queue[Observation] | None = None
        self._stats = _Stats()
        self._rules = {_rule_key.validate_python(key): _compile(pointers, environment is not None) for key, pointers in rules.items()}
        self._request_rules = {_request_key.validate_python(key): _compile(pointers, True) for key, pointers in (request_rules or {}).items()}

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
            async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
                if collector._environment is None or collector._queue is None:
                    await super().handle(scope, receive, send)
                    return
                rule = collector._request_rules.get((scope["method"], self.path_format))
                timestamp = collector._timestamp()
                capture = None
                if (timestamp and rule is not None and collector._active_captures < min(32, collector._queue_size)
                        and not collector._queue.full() and _json_headers(Headers(scope=scope))):
                    capture = _RequestCapture(rule, bytearray())
                    collector._active_captures += 1
                scope[_CAPTURE_KEY] = (timestamp, capture)

                async def capture_receive():
                    message = await receive()
                    if message["type"] == "http.request" and capture.capture:
                        chunk = message.get("body", b"")
                        if len(capture.body) + len(chunk) <= collector._max_body_bytes:
                            capture.body.extend(chunk)
                            capture.complete = not message.get("more_body", False)
                        else:
                            capture.capture = False
                            capture.body.clear()
                    return message

                try:
                    await super().handle(scope, capture_receive if timestamp and capture else receive, send)
                finally:
                    scope.pop(_CAPTURE_KEY, None)
                    if capture is not None:
                        collector._active_captures -= 1

            def get_route_handler(self):
                handle = super().get_route_handler()

                async def observe(request: Request) -> Response:
                    response = await handle(request)
                    collector._observe(request, self.path_format, response)
                    return response

                return observe

        return ObservedRoute

    def _timestamp(self) -> datetime | None:
        now = datetime.now(timezone.utc)
        if (self._observe_from and now < self._observe_from) or (self._observe_until and now >= self._observe_until):
            return None
        if self._sample_rate < 1 and random() >= self._sample_rate:
            return None
        return now

    def _observe(self, request: Request, path_template: str, response: Response) -> None:
        queue = self._queue
        rule = self._rules.get((request.method, path_template, response.status_code))
        enhanced = self._environment is not None
        if queue is None or (not enhanced and rule is None):
            return
        timestamp, capture = request.scope.get(_CAPTURE_KEY, (None, None)) if enhanced else (self._timestamp(), None)
        if timestamp is None or (rule is None and capture is None) or not 200 <= response.status_code <= 299:
            return

        try:
            consumer_id = _consumer_id.validate_python(getattr(request.state, "api_impact_consumer_id", None))
        except ValidationError:
            self._stats.skipped_identity += 1
            return

        if queue.full():
            self._stats.dropped += 1
            return

        body = getattr(response, "body", None)
        inspect_response = _json_headers(response.headers) and isinstance(body, (bytes, memoryview)) and len(body) <= self._max_body_bytes
        if enhanced:
            request_fields = _field_matches(capture.body, capture.rule) if capture and capture.complete and capture.capture else None
            response_fields = _field_matches(body, rule) if inspect_response and rule is not None else None
            if request_fields is None and response_fields is None:
                self._stats.skipped_response += 1
                return
            queue.put_nowait(InteractionObservation(
                kind="interaction_seen", event_id=uuid4(), consumer_id=consumer_id, observed_at=timestamp,
                method=request.method, path_template=path_template, status_code=response.status_code,
                environment=self._environment, identity_kind=self._identity_kind, source="fastapi",
                request_fields=request_fields, response_fields=response_fields,
            ))
            self._stats.queued += 1
            return
        if not inspect_response:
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
            observed_at=timestamp,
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

    async def _deliver(self, queue: asyncio.Queue[Observation], client: httpx2.AsyncClient) -> None:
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

    async def _send(self, client: httpx2.AsyncClient, batch: Sequence[Observation]) -> bool:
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
