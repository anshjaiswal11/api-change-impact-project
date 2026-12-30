"""Live contract import and saved console connections. Manual GitHub tokens stay in the tab."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.client import HTTPException as ProtocolError, HTTPSConnection
from ipaddress import ip_address
import json
import re
import socket
from time import monotonic
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field, field_validator

from .business_store import BusinessConflict, BusinessNotFound, BusinessStore
from .contract_diff import InvalidSpec, _serialize_spec
from .models import OpaqueId, StrictModel, utc_timestamp


MAX_BYTES = 1_000_000


class LiveDocument(StrictModel):
    url: str = Field(max_length=500)

    @field_validator("url")
    @classmethod
    def public_spec(cls, value: str) -> str:
        # Restrict this endpoint to credential-free HTTPS contract URLs.
        match = re.fullmatch(r"https://([a-zA-Z0-9.-]{3,253})(/[A-Za-z0-9_./~-]*)?", value)
        if not match or "." not in match[1] or not all(
            re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", part)
            for part in match[1].split(".")
        ):
            raise ValueError("Provide a public HTTPS OpenAPI URL.")
        path = match[2] or "/"
        if path == "/":
            path = "/openapi.json"
        if not path.endswith((".json", "/openapi", "/api-docs")) or any(
            part in {"", ".", ".."} for part in path[1:].split("/")
        ):
            raise ValueError("Use a direct JSON document URL.")
        return "https://" + match[1].lower() + path


class RepositorySource(StrictModel):
    repository: str = Field(max_length=140, pattern=r"^[a-zA-Z0-9-]{1,39}/[a-zA-Z0-9_.-]{1,100}$")
    spec_path: str = Field(max_length=240, pattern=r"^[A-Za-z0-9_./-]+\.json$")
    pull: int | None = Field(None, strict=True, ge=1, le=2147483647)
    api: LiveDocument | None = None

    @field_validator("repository", "spec_path")
    @classmethod
    def safe_path(cls, value: str) -> str:
        if any(part in {"", ".", ".."} for part in value.split("/")):
            raise ValueError("Use a relative repository path.")
        return value


class Connection(RepositorySource):
    report_id: UUID


def save_settings(store, conn, tenant_id, data: Connection):
    store._execute(conn, """INSERT INTO console_connections (tenant_id, settings) VALUES (?, ?)
        ON CONFLICT (tenant_id) DO UPDATE SET settings = excluded.settings""",
        (tenant_id, data.model_dump_json()))
    store._audit(conn, tenant_id, "admin", "connection_saved", str(data.report_id))


def _public_address(host: str) -> str:
    addresses = [ip_address(row[4][0]) for row in socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)]
    if not addresses or any(not ip.is_global or ip.is_multicast or ip.is_reserved for ip in addresses):
        raise ValueError("Invalid address")
    return str(addresses[0])


def fetch_contract(document: LiveDocument) -> dict:
    target = urlsplit(document.url)
    try:
        # Pin the validated numeric address while TLS and Host use the original name.
        address = _public_address(target.hostname)
        with closing(HTTPSConnection(target.hostname, 443, timeout=6)) as connection:
            connection._create_connection = lambda _host, timeout, source_address: socket.create_connection(
                (address, 443), timeout, source_address)
            deadline = monotonic() + 10
            connection.request("GET", target.path, headers={"Accept": "application/json", "Accept-Encoding": "identity"})
            with connection.getresponse() as reply:
                if reply.status != 200 or reply.getheader("Content-Encoding", "identity").lower() != "identity":
                    raise ValueError("Expected direct response")
                if reply.length is not None and reply.length > MAX_BYTES:
                    raise ValueError("Oversized document")
                body = bytearray()
                while len(body) <= MAX_BYTES:
                    if monotonic() > deadline:
                        raise TimeoutError
                    chunk = reply.read1(65536)
                    if not chunk:
                        break
                    body.extend(chunk)
                if len(body) > MAX_BYTES:
                    raise ValueError("Oversized document")
        spec = json.loads(body)
        if not isinstance(spec, dict):
            raise ValueError("Not an object")
        _serialize_spec(spec)
        return spec
    except (ProtocolError, OSError, ValueError, RecursionError, InvalidSpec):
        raise HTTPException(422, "Cannot import this contract. Use a direct public HTTPS OpenAPI JSON URL "
                                 "without redirects, or upload a bundled JSON file under 1 MB.") from None


def add_connections(router: APIRouter, store: BusinessStore, admin) -> None:
    routes = APIRouter(prefix="/connection", tags=["API connections"], dependencies=[Depends(admin)])

    def workspace(conn, tenant: str):
        row = store._execute(conn, "SELECT service_id FROM console_workspaces WHERE tenant_id = ?", (tenant,)).fetchone()
        if not row:
            raise BusinessNotFound
        return row[0]

    @routes.post("/import")
    def preview(tenant_id: OpaqueId, data: LiveDocument) -> dict:
        with store.evidence._connection() as conn:
            workspace(conn, tenant_id)
        return fetch_contract(data)

    @routes.get("/status")
    def status(tenant_id: OpaqueId) -> dict[str, bool]:
        """Check setup without calculating a dashboard or returning customer data."""
        now = datetime.now(timezone.utc)
        start, end = utc_timestamp(now - timedelta(days=1)), utc_timestamp(now)
        with store.evidence._connection() as conn:
            service = workspace(conn, tenant_id)
            runtime = store._execute(conn, """SELECT 1 FROM runtime_events
                WHERE service_id = ? AND environment = 'production'
                AND observed_at >= ? AND observed_at <= ? LIMIT 1""", (service, start, end)).fetchone()
            if runtime:
                return {"traffic": True}
            # A dependency confirmation alone cannot verify an installed collector.
            _, cutoff = store.evidence._evidence_state(conn, service)
            kind = "e.event_json::json ->> 'kind'" if store.evidence.database_url else "json_extract(e.event_json, '$.kind')"
            interaction = store._execute(conn, f"""SELECT 1 FROM evidence_context c
                JOIN evidence e ON c.service_id = e.service_id AND c.event_id = e.event_id
                WHERE c.service_id = ? AND c.environment = 'production'
                AND c.observed_at >= ? AND c.observed_at <= ? AND {kind} = 'interaction_seen' LIMIT 1""",
                (service, max(start, cutoff or ""), end)).fetchone()
            return {"traffic": bool(interaction)}

    @routes.get("")
    def read(tenant_id: OpaqueId) -> Connection | None:
        with store.evidence._connection() as conn:
            row = store._execute(conn, "SELECT settings FROM console_connections WHERE tenant_id = ?",
                                 (tenant_id,)).fetchone()
        return Connection.model_validate_json(row[0]) if row else None

    @routes.put("")
    def save(tenant_id: OpaqueId, data: Connection) -> Connection:
        with store._write(tenant_id) as conn:
            service = workspace(conn, tenant_id)
            row = store._execute(conn, """SELECT metadata_json FROM impact_reports
                WHERE service_id = ? AND report_id = ?""", (service, str(data.report_id))).fetchone()
            if not row:
                raise BusinessNotFound
            metadata = json.loads(row[0])
            if metadata.get("environment") != "production" or not metadata.get("candidate_git_sha"):
                raise BusinessConflict("Link a production report with a GitHub revision.")
            if store._execute(conn, "SELECT 1 FROM github_links WHERE tenant_id = ?", (tenant_id,)).fetchone():
                raise BusinessConflict("Disable automatic comments before changing to a manual connection.")
            save_settings(store, conn, tenant_id, data)
        return data

    @routes.delete("")
    def disconnect(tenant_id: OpaqueId) -> dict:
        with store._write(tenant_id) as conn:
            store._execute(conn, "DELETE FROM github_links WHERE tenant_id = ?", (tenant_id,))
            store._execute(conn, "DELETE FROM github_sessions WHERE tenant_id = ?", (tenant_id,))
            result = store._execute(conn, "DELETE FROM console_connections WHERE tenant_id = ?", (tenant_id,))
            store._audit(conn, tenant_id, "admin", "connection_removed", tenant_id)
            return {"removed": bool(result.rowcount)}

    router.include_router(routes)
