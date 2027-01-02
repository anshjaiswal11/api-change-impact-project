"""Opt-in self-service workspaces for the isolated testing console."""
import base64
import hashlib
import hmac
import json
import os
import secrets
from datetime import datetime, timezone
from time import time
from typing import Literal
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.twofactor.totp import TOTP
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


class SignIn(Login):
    code: SecretStr | None = Field(default=None, max_length=64)


class Enroll(StrictModel):
    password: SecretStr = Field(min_length=12, max_length=128)
    challenge: SecretStr = Field(max_length=1024)
    code: SecretStr = Field(max_length=6, min_length=6)


class Invite(StrictModel):
    member: str = Field(pattern=r"^[a-z][a-z0-9_-]{2,39}$")
    role: Literal["reader", "admin"] = "reader"


class MemberLogin(SignIn):
    member: str = Field(pattern=r"^[a-z][a-z0-9_-]{2,39}$")
    invitation: SecretStr | None = Field(default=None, max_length=64)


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
                                    headers={"Retry-After": str(max(1,store._execute(conn,"SELECT expires FROM console_limits WHERE bucket=?", (bucket,)).fetchone()[0]-now))})


def capture_budget(store, tenant):
    now = int(time())
    values = {}
    with store._connection() as conn:
        for label, prefix, limit in (("daily","capture:",2400),("minute","capture_burst:",120)):
            row = store._execute(conn, "SELECT hits,expires FROM console_limits WHERE bucket=? AND expires>?",
                                 (prefix+tenant,now)).fetchone()
            values[label] = {"remaining": limit - (row[0] if row else 0), "limit":limit,
                             "reset_in_seconds":row[1]-now if row else 0}
    return values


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
            try:
                _consume(store, [("capture:" + row[0], 86400, 2400), ("capture_burst:" + row[0], 60, 120)])
            except HTTPException:
                with store._connection() as conn:
                    store._execute(conn, """INSERT INTO capture_interruptions VALUES (?,?,1)
                        ON CONFLICT(tenant_id) DO UPDATE SET rejected_at=excluded.rejected_at,
                        rejected_batches=capture_interruptions.rejected_batches+1""", (row[0],int(time())))
                raise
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
    with store._connection() as conn:
        if store._execute(conn,"SELECT 1 FROM console_factors WHERE handle=? AND member=''",(handle,)).fetchone():
            raise HTTPException(401,"Use your authenticator to sign in through the dashboard.")
    tenant, service, _, demo = row
    if not all(store.matches_service_credential(service, role, _digest(keys[role])) for role in ("ingest", "report")):
        raise BusinessConflict("This workspace’s service keys have changed. Contact the operator.")
    return dict(keys, workspace=handle, tenant_id=tenant, service_id=service, demo=bool(demo))


def add_workspace_routes(app: FastAPI, store: EvidenceStore, limiter_key: bytes) -> None:
    enabled = os.getenv("API_IMPACT_SELF_SERVICE") == "1"

    # Only explicit browser sign-ins opt in. Preserve the token-only API for other clients.
    cipher = Fernet(base64.urlsafe_b64encode(hmac.digest(limiter_key, b"specferry/console/session/v1", "sha256")))
    factor_cipher = Fernet(base64.urlsafe_b64encode(hmac.digest(limiter_key, b"specferry/console/factors/v1", "sha256")))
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
        if reference(request):
            return issue(request,response,data["workspace"],_digest(data["admin"]))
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

    def reference(request):
        return request.headers.get("x-impact-access") == "reference"

    def session_digest(request):
        return _digest(request.cookies.get("specferry_ref", ""))

    def identity(request):
        if not enabled or not request.cookies.get("specferry_ref"):
            return None
        with store._connection() as conn:
            row = store._execute(conn, """SELECT w.handle,w.tenant_id,w.service_id,w.demo,s.member,m.role,f.handle
                FROM console_sessions s JOIN console_workspaces w ON w.handle=s.handle
                LEFT JOIN console_factors f ON f.handle=w.handle AND f.member=s.member
                LEFT JOIN console_members m ON m.handle=w.handle AND m.member=s.member
                JOIN business_credentials b ON b.tenant_id=w.tenant_id AND b.role='admin' AND b.digest=s.admin_digest
                JOIN service_credentials r ON r.service_id=w.service_id AND r.purpose='report' AND r.digest=s.report_digest
                JOIN service_credentials i ON i.service_id=w.service_id AND i.purpose='ingest' AND i.digest=s.ingest_digest
                WHERE s.digest=? AND s.host=? AND s.expires>?
                AND (s.member='' OR m.verifier IS NOT NULL)""",
                (session_digest(request),request.url.netloc,int(time()))).fetchone()
        if row:
            handle, tenant, service, demo, member, role, factor = row
            return dict(workspace=handle, tenant_id=tenant, service_id=service, demo=bool(demo),
                        session=True, mfa=bool(factor), member=member, role=role or "owner")

    def authorize(request, target, purpose):
        if not reference(request) or "authorization" in request.headers:
            return None
        browser(request)
        data = identity(request)
        if not data or target != data["tenant_id" if purpose == "tenant" else "service_id"]:
            return None
        role = "reader" if data["role"] == "reader" else "admin"
        if role == "reader" and (purpose == "ingest" or request.method not in ("GET","HEAD")):
            raise HTTPException(403, "Read-only workspace access.")
        limit_workspace_write(store, request, target)
        return role

    app.state.workspace_role = authorize

    def factor_code(seed, step):
        return TOTP(seed,6,hashes.SHA1(),30).generate(step * 30)

    def check_factor(conn, handle, member, code, current):
        pair = (handle,member)
        row = store._execute(conn,"SELECT seed,last_step,recovery FROM console_factors WHERE handle=? AND member=?",pair).fetchone()
        if not row:
            if code:
                raise HTTPException(401,"No authenticator is active. Sign in without a code.")
            return
        supplied = code.get_secret_value() if code else ""
        if secrets.compare_digest(_digest(supplied),row[2]):
            removed = store._execute(conn, "DELETE FROM console_factors WHERE handle=? AND member=? AND recovery=?",
                                     (*pair,row[2]))
            if removed.rowcount:
                store._execute(conn,"DELETE FROM console_sessions WHERE handle=? AND member=? AND digest<>?",(*pair,current))
                return
        else:
            try:
                seed = factor_cipher.decrypt(row[0].encode())
            except InvalidToken:
                raise HTTPException(503,"Use your recovery code or contact the workspace operator.") from None
            now = int(time())//30
            for step in (now,now-1,now+1):
                if step>row[1] and secrets.compare_digest(factor_code(seed,step),supplied.encode()):
                    changed = store._execute(conn,"""UPDATE console_factors SET last_step=?
                        WHERE handle=? AND member=? AND last_step<? AND seed=?""",(step,*pair,step,row[0]))
                    if changed.rowcount:
                        return
        raise HTTPException(401,"Enter a fresh authenticator code or your one-time recovery code.")

    @app.post("/v3/console/mfa/start")
    def start_factor(request: Request):
        check(request,False)
        user = identity(request)
        if not user or user["mfa"]:
            raise HTTPException(403,"Sign in without an enrolled authenticator first.")
        secret = base64.b32encode(secrets.token_bytes(20)).decode()
        challenge = factor_cipher.encrypt(json.dumps([session_digest(request),secret]).encode())
        return {"secret":secret,"challenge":challenge.decode()}

    @app.post("/v3/console/mfa/confirm")
    def confirm_factor(request: Request, data: Enroll):
        check(request,False)
        user = identity(request)
        if not user or user["mfa"]:
            raise HTTPException(403,"Authenticator enrollment unavailable.")
        try:
            session, secret = json.loads(factor_cipher.decrypt(data.challenge.get_secret_value().encode(),ttl=600))
        except InvalidToken:
            raise HTTPException(401,"Start authenticator enrollment again.") from None
        seed = base64.b32decode(secret)
        step = int(time())//30
        if session!=session_digest(request) or not secrets.compare_digest(factor_code(seed,step),data.code.get_secret_value().encode()):
            raise HTTPException(401,"Check your authenticator code.")
        handle, member = user["workspace"], user["member"]
        recovery = secrets.token_urlsafe(24)
        with store._connection() as conn:
            if member:
                row = store._execute(conn,"SELECT salt,verifier FROM console_members WHERE handle=? AND member=?",
                                     (handle,member)).fetchone()
            else:
                row = store._execute(conn,"""SELECT w.salt,b.digest FROM console_workspaces w JOIN business_credentials b
                    ON b.tenant_id=w.tenant_id WHERE w.handle=? AND b.role='admin'""",(handle,)).fetchone()
        if not row or not secrets.compare_digest(_digest(_keys(data.password,row[0])["admin"]),row[1]):
            raise HTTPException(401,"Check your password.")
        with store._connection() as conn:
            inserted = store._execute(conn,"""INSERT INTO console_factors
                SELECT handle,member,?,?,? FROM console_sessions WHERE digest=? AND expires>?
                ON CONFLICT DO NOTHING""",
                (factor_cipher.encrypt(seed).decode(),step,_digest(recovery),session,int(time())))
            if not inserted.rowcount:
                raise BusinessConflict("Start enrollment again.")
            store._execute(conn,"DELETE FROM console_sessions WHERE handle=? AND member=? AND digest<>?",
                           (handle,member,session))
        return {"recovery":recovery}

    def issue(request, response, handle, admin_digest=None, member="", verifier=None, code=None):
        mode = request.headers.get("x-impact-session", "browser")
        ref = secrets.token_urlsafe(32)
        now = int(time())
        expires = now + (week if mode == "remember" else 43200)
        with store._connection() as conn:
            store._lock_service_write(conn,"console:"+handle)
            store._execute(conn, "DELETE FROM console_sessions WHERE expires<=? OR digest=?",
                           (now,session_digest(request)))
            inserted = store._execute(conn, """INSERT INTO console_sessions
                SELECT ?,w.handle,?,?,?,b.digest,r.digest,i.digest FROM console_workspaces w
                JOIN business_credentials b ON b.tenant_id=w.tenant_id AND b.role='admin'
                JOIN service_credentials r ON r.service_id=w.service_id AND r.purpose='report'
                JOIN service_credentials i ON i.service_id=w.service_id AND i.purpose='ingest'
                WHERE w.handle=? AND ((?='' AND b.digest=?) OR EXISTS
                   (SELECT 1 FROM console_members WHERE handle=w.handle AND member=? AND verifier=?))""",
                (_digest(ref),member,request.url.netloc,expires,handle,member,admin_digest,member,verifier))
            if not inserted.rowcount:
                raise HTTPException(401, "Sign in again.")
            check_factor(conn,handle,member,code,_digest(ref))
        response.set_cookie("specferry_ref", ref, path="/", max_age=week if mode=="remember" else None,
                            secure=secure(request), httponly=True, samesite="strict")
        response.delete_cookie(cookie, path=path)
        request.cookies["specferry_ref"] = ref
        return identity(request)

    def owner(request):
        browser(request)
        data = identity(request)
        if not data or data["role"] != "owner":
            raise HTTPException(403, "Workspace owner required.")
        return data

    @app.post("/v3/console/rotate-ingestion")
    def rotate(request: Request, data: Login):
        workspace = owner(request)
        check(request, False)
        handle = workspace["workspace"]
        _, service, salt, _ = _workspace(store,handle)
        proof = _digest(_keys(data.password, salt)["admin"])
        if data.handle.lower()!=handle or BusinessStore(store).role_for(workspace["tenant_id"],proof)!="admin":
            raise HTTPException(401, "Verify your workspace password.")
        token = secrets.token_urlsafe(32)
        with store._connection() as conn:
            store._lock_service_write(conn, service)
            changed = store._execute(conn, """UPDATE service_credentials SET digest=?
                WHERE service_id=? AND purpose='ingest' AND digest=(SELECT ingest_digest
                FROM console_sessions WHERE digest=? AND admin_digest=?)""",
                (_digest(token),service,session_digest(request),proof))
            if not changed.rowcount:
                raise BusinessConflict("Sign in again before rotating.")
            store._execute(conn, "UPDATE console_sessions SET ingest_digest=? WHERE digest=?",
                           (_digest(token),session_digest(request)))
        return {"ingest":token}

    @app.post("/v3/console/invitations")
    def invite(request: Request, data: Invite):
        handle = owner(request)["workspace"]
        check(request,False)
        code = secrets.token_urlsafe(32)
        until = int(time())+86400
        with store._connection() as conn:
            added = store._execute(conn, """INSERT INTO console_members(handle,member,role,invitation,expires)
                VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING""",(handle,data.member,data.role,_digest(code),until))
            if not added.rowcount:
                raise BusinessConflict("Revoke the previous invitation or membership first.")
        return {"invitation":code,"expires":until}

    @app.delete("/v3/console/members/{member}",status_code=204)
    def revoke(request: Request, member: str):
        handle = owner(request)["workspace"]
        if not member.strip():
            raise HTTPException(422, "Member name required.")
        with store._connection() as conn:
            store._execute(conn, "DELETE FROM console_factors WHERE handle=? AND member=?", (handle,member))
            store._execute(conn, "DELETE FROM console_members WHERE handle=? AND member=?", (handle,member))
            store._execute(conn, "DELETE FROM console_sessions WHERE handle=? AND member=?", (handle,member))

    @app.post("/v3/console/member-login")
    def member_login(request: Request, response: Response, data: MemberLogin):
        check(request,False)
        handle = data.handle.lower()
        pair = (handle,data.member)
        with store._connection() as conn:
            row = store._execute(conn,"SELECT salt,verifier FROM console_members WHERE handle=? AND member=?",pair).fetchone()
        salt = (row and row[0]) or secrets.token_hex(24)
        proof = _digest(_keys(data.password,salt)["admin"])
        if data.invitation:
            with store._connection() as conn:
                accepted = store._execute(conn, """UPDATE console_members SET salt=?,verifier=?,invitation=NULL,expires=NULL
                    WHERE handle=? AND member=? AND invitation=? AND expires>? AND verifier IS NULL""",
                    (salt,proof,*pair,_digest(data.invitation.get_secret_value()),int(time())))
            valid = accepted.rowcount == 1
        else:
            valid = row and row[1] and secrets.compare_digest(proof,row[1])
        if not valid:
            raise HTTPException(401, "Check your invitation or member credentials.")
        return issue(request,response,handle,member=data.member,verifier=proof,code=data.code)

    @app.get("/v3/console/config")
    def config(request: Request) -> dict:
        return {"self_service": enabled, "signed_in": bool(identity(request) or read(request))}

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
    def sign_in(request: Request, response: Response, data: SignIn) -> dict:
        check(request, False)
        if reference(request):
            handle = data.handle.lower()
            row = _workspace(store,handle)
            proof = _digest(_keys(data.password,row[2] if row else secrets.token_hex(24))["admin"])
            return issue(request,response,handle,proof,code=data.code)
        return save(request, response, login(store, data))

    @app.post("/v3/console/session")
    def resume(request: Request, response: Response, backup: WorkspaceAccess | None = None) -> dict:
        browser(request)
        if reference(request) and not backup:
            current = identity(request)
            if not current:
                raise HTTPException(401,"Please sign in again.")
            return current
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
        if request.cookies.get("specferry_ref"):
            with store._connection() as conn:
                store._execute(conn,"DELETE FROM console_sessions WHERE digest=?", (session_digest(request),))
            response.delete_cookie("specferry_ref",path="/",secure=secure(request),httponly=True,samesite="strict")
        response.delete_cookie(cookie, path=path, secure=secure(request), httponly=True, samesite="strict")
