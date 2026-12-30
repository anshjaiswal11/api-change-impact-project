"""Opt-in self-service workspaces for the isolated testing console."""
import base64
import hashlib
import hmac
import json
import os
import secrets
from datetime import datetime, timezone
from time import time
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken
from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import Field, SecretStr, field_validator

from .business_models import ConsumerMapping, CustomerInput, TenantCredentials
from .business_store import BusinessConflict, BusinessStore
from .lifecycle_models import Component, LifecycleCreate
from .lifecycle_store import LifecycleStore
from .models import InteractionObservation, ObservedField, ScopedConfirmation, StrictModel, utc_timestamp
from .store import EvidenceStore


class Login(StrictModel):
    handle: str = Field(min_length=3, max_length=40, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
    password: SecretStr = Field(min_length=12, max_length=128)

    @field_validator("password")
    @classmethod
    def meaningful(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("Empty password.")
        return value


class Signup(Login):
    demo: bool = Field(default=True, strict=True)


class WorkspaceAccess(StrictModel):
    workspace: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{2,39}$")
    admin: SecretStr = Field(max_length=64)
    report: SecretStr = Field(max_length=64)
    ingest: SecretStr = Field(max_length=64)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _keys(password: SecretStr, salt: str) -> dict[str, str]:
    # Version 1. Each role has a different key. Only their digests go to the credential stores.
    root = hashlib.scrypt(password.get_secret_value().encode(), salt=bytes.fromhex(salt),
                          n=32768, r=8, p=3, maxmem=64 * 1024 * 1024, dklen=32)
    def derive(role: str) -> str:
        raw = hmac.digest(root, ("impact/console/v1/" + role).encode(), "sha256")
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    return {"admin": "biz_" + derive("admin"), "ingest": derive("ingest"), "report": derive("report")}


def _consume(store: EvidenceStore, limits: list[tuple[str, int, int]]) -> None:
    now = int(time())
    with store._connection() as conn:
        store._execute(conn, "DELETE FROM console_limits WHERE expires <= ?", (now,))
        for bucket, seconds, maximum in limits:
            result = store._execute(conn, """INSERT INTO console_limits VALUES (?, ?, 1)
                ON CONFLICT (bucket) DO UPDATE SET hits = console_limits.hits + 1
                WHERE console_limits.hits < ?""", (bucket, now + seconds, maximum))
            if not result.rowcount:
                raise HTTPException(429, "Workspace limit reached. Please try again later.",
                                    headers={"Retry-After": str(seconds)})


def limit_workspace_write(store: EvidenceStore, request: Request, identifier: str) -> None:
    if request.method in ("GET", "HEAD") or not identifier.startswith(("trial_", "svc_")):
        return
    column = "tenant_id" if identifier.startswith("trial_") else "service_id"
    with store._connection() as conn:
        row = store._execute(conn, f"SELECT tenant_id FROM console_workspaces WHERE {column} = ?",
                             (identifier,)).fetchone()
    if row:
        if request.url.path.endswith(("/evidence", "/telemetry", "/validation-counts", "/completions")):
            # Keep pilot traffic bounded without starving analysis and admin writes.
            _consume(store, [("capture:" + row[0], 86400, 2400), ("capture_burst:" + row[0], 60, 120)])
            return
        _consume(store, [("writes:" + row[0], 86400, 120), ("burst:" + row[0], 60, 30)])


def _seed(store: EvidenceStore, tenant: str, service: str, now: datetime) -> None:
    business = LifecycleStore(store)
    accounts = [("atlas", "Atlas Supply", "800"), ("nova", "Nova Retail", "350"), ("orbit", "Orbit Labs", "120")]
    business.import_customers(tenant, [
        CustomerInput(customer_id=cid, organization_name=name, account_status="active", billing_currency="USD",
                      mrr=amount, billing_as_of=now.date()) for cid, name, amount in accounts
    ])
    events = []
    for cid, _, _ in accounts:
        business.map_consumer(tenant, cid, ConsumerMapping(service_id=service, environment="sandbox", consumer_id=cid))
        common = dict(consumer_id=cid, identity_kind="pseudonymous", environment="sandbox", method="GET",
                      path_template="/orders/{id}", observed_at=now, status_code=200)
        tracking = ObservedField(path="/tracking_code")
        fields = [ObservedField(path="/id")]
        if cid != "orbit":
            fields.append(tracking)
        events.append(InteractionObservation(**common, event_id=uuid4(), kind="interaction_seen",
                                             source="application", response_fields=fields))
        if cid == "atlas":
            events.append(ScopedConfirmation(**common, event_id=uuid4(), kind="field_dependency_confirmed",
                                             direction="response", field=tracking, source="client_test"))
    store.save(service, events)
    business.create_record(tenant, LifecycleCreate(
        service_id=service, environment="sandbox", status="deprecated",
        component=Component(kind="endpoint", api_version="v1", method="GET", path_template="/orders/{id}"),
    ))


def provision(store: EvidenceStore, data: Signup) -> dict:
    handle = data.handle.lower()
    tenant, service = "trial_" + uuid4().hex, "svc_" + uuid4().hex
    salt = secrets.token_hex(24)
    keys = _keys(data.password, salt)
    now = datetime.now(timezone.utc)
    with store.provisioning_transaction() as scoped:
        conn = scoped._bound
        if scoped._execute(conn, "SELECT 1 FROM console_workspaces WHERE handle = ?", (handle,)).fetchone():
            raise BusinessConflict("That workspace name is taken. Sign in or choose another name.")
        business = BusinessStore(scoped)
        business.set_credentials(tenant, TenantCredentials(
            admin_sha256=_digest(keys["admin"]), reader_sha256=_digest("biz_" + secrets.token_urlsafe(32)),
        ))
        scoped.register_credentials(service, _digest(keys["ingest"]), _digest(keys["report"]))
        business.bind_service(tenant, service)
        scoped._execute(conn, "INSERT INTO console_workspaces VALUES (?, ?, ?, ?, ?, ?)",
                        (handle, tenant, service, salt, int(data.demo), utc_timestamp(now)))
        if data.demo:
            _seed(scoped, tenant, service, now)
    return dict(keys, workspace=handle, tenant_id=tenant, service_id=service, demo=data.demo)


def _workspace(store: EvidenceStore, handle: str):
    with store._connection() as conn:
        return store._execute(conn, """SELECT tenant_id, service_id, salt, demo FROM console_workspaces
                                      WHERE handle = ?""", (handle,)).fetchone()


def login(store: EvidenceStore, data: Login) -> dict:
    handle = data.handle.lower()
    row = _workspace(store, handle)
    keys = _keys(data.password, row[2] if row else secrets.token_hex(24))
    return _access(store, handle, row, keys)


def _access(store: EvidenceStore, handle: str, row, keys: dict[str, str]) -> dict:
    if not row or BusinessStore(store).role_for(row[0], _digest(keys["admin"])) != "admin":
        raise HTTPException(401, "Check your workspace name and password.")
    tenant, service, _, demo = row
    if not all(store.matches_service_credential(service, role, _digest(keys[role])) for role in ("ingest", "report")):
        raise BusinessConflict("This workspace’s service keys have changed. Contact the operator.")
    return dict(keys, workspace=handle, tenant_id=tenant, service_id=service, demo=bool(demo))


def add_workspace_routes(app: FastAPI, store: EvidenceStore, limiter_key: bytes) -> None:
    enabled = os.getenv("API_IMPACT_SELF_SERVICE") == "1"

    # Only explicit browser sign-ins opt in. Preserve the token-only API for other clients.
    cipher = Fernet(base64.urlsafe_b64encode(hmac.digest(limiter_key, b"specferry/console/session/v1", "sha256")))
    cookie = "specferry_session"
    path = "/v3/console/"
    week = 7 * 86400

    def browser(request: Request) -> None:
        if (request.headers.get("sec-fetch-site") not in (None, "same-origin")
                or request.headers.get("x-impact-console") != "1"):
            raise HTTPException(403, "Open the console on this site.")

    def secure(request: Request) -> bool:
        return request.url.scheme == "https" or request.url.hostname not in ("localhost", "127.0.0.1", "::1")

    def save(request: Request, response: Response, data: dict) -> dict:
        mode = request.headers.get("x-impact-session")
        if mode in ("browser", "remember"):
            lifetime = week if mode == "remember" else 12 * 3600
            raw = json.dumps({"host": request.url.netloc, "until": int(time()) + lifetime, "data": data})
            response.set_cookie(cookie, cipher.encrypt(raw.encode()).decode(), path=path,
                                max_age=week if mode == "remember" else None,
                                secure=secure(request), httponly=True, samesite="strict")
        return data

    def read(request: Request) -> dict | None:
        value = request.cookies.get(cookie)
        if enabled and value:
            try:
                session = json.loads(cipher.decrypt(value.encode(), ttl=week))
            except InvalidToken:
                return None
            if session["host"] == request.url.netloc and session["until"] > time():
                return session["data"]
        return None

    @app.get("/v3/console/config")
    def config(request: Request) -> dict:
        return {"self_service": enabled, "signed_in": read(request) is not None}

    def check(request: Request, creating: bool) -> None:
        if not enabled:
            raise HTTPException(403, "Self-service access is disabled on this deployment.")
        browser(request)
        address = request.client.host if request.client else "unknown"
        if os.getenv("VERCEL") == "1":
            address = request.headers.get("x-vercel-forwarded-for", address).split(",")[0].strip()
        fingerprint = hmac.digest(limiter_key, ("console/ip/" + address).encode(), "sha256").hex()
        limits = [("auth", 60, 90), ("client:" + fingerprint, 600, 24)]
        if creating:
            limits.extend([("signup", 86400, 100), ("new:" + fingerprint, 3600, 6)])
        _consume(store, limits)

    @app.post("/v3/console/workspaces", status_code=201)
    def create(request: Request, response: Response, data: Signup) -> dict:
        check(request, True)
        return save(request, response, provision(store, data))

    @app.post("/v3/console/login")
    def sign_in(request: Request, response: Response, data: Login) -> dict:
        check(request, False)
        return save(request, response, login(store, data))

    @app.post("/v3/console/session")
    def resume(request: Request, response: Response, backup: WorkspaceAccess | None = None) -> dict:
        browser(request)
        if backup:
            check(request, False)
            handle = backup.workspace
            keys = {name: getattr(backup, name).get_secret_value() for name in ("admin", "report", "ingest")}
        else:
            data = read(request)
            if not data:
                raise HTTPException(401, "Please sign in again.")
            handle = data["workspace"]
            keys = {name: data[name] for name in ("admin", "report", "ingest")}
        # Verify current role and service keys even for a previously valid session.
        verified = _access(store, handle, _workspace(store, handle), keys)
        return save(request, response, verified) if backup else verified

    @app.post("/v3/console/logout", status_code=204)
    def sign_out(request: Request, response: Response) -> None:
        browser(request)
        response.delete_cookie(cookie, path=path, secure=secure(request), httponly=True, samesite="strict")
