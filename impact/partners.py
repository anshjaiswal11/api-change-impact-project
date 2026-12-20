"""Partner assignments and narrowly scoped attestations for saved release reviews."""

from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
import secrets
from typing import Annotated, Literal
from uuid import UUID, uuid4, uuid5

from fastapi import Depends, HTTPException, Query
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import Field, ValidationError

from .business_store import BusinessConflict, BusinessLimit, BusinessNotFound
from .lifecycle_intelligence import verify_replacement
from .lifecycle_models import LifecycleRecord, MigrationRecord
from .lifecycle_store import LifecycleStore
from .models import (
    ApiVersion,
    ContentDigest,
    IsoTimestamp,
    ObservedField,
    OpaqueId,
    ScopedConfirmation,
    Status,
    StrictModel,
    approve_pointer,
    utc_timestamp,
)
from .store import EventIdConflict, EvidenceExpired
from .workspaces import _consume


class Assignment(StrictModel):
    owner: OpaqueId
    due_date: date
    action: Literal["test_candidate", "update_client", "verify_replacement", "confirm_usage"]
    migration_id: UUID | None = None


class NewTask(Assignment):
    consumer_id: OpaqueId
    change_id: ContentDigest


class PartnerTask(NewTask):
    task_id: UUID
    review_id: UUID
    customer_id: OpaqueId
    created_at: IsoTimestamp
    updated_at: IsoTimestamp
    revision: int = 1
    approved_at: IsoTimestamp | None = None
    published_at: IsoTimestamp | None = None
    message: str
    delivery: Literal["unsent", "sending", "delivered", "failed"] = "unsent"


class PartnerNotice(StrictModel):
    notification_id: UUID
    event: Literal["migration_notice"] = "migration_notice"
    updated_at: IsoTimestamp
    message: str


class KeyRequest(StrictModel):
    purpose: Literal["client_test", "notice"]
    lifetime_hours: int = Field(default=24, strict=True, ge=1, le=720)


class ClientTest(StrictModel):
    test_id: UUID
    client_version: ApiVersion
    observed_at: IsoTimestamp
    test_reference: ApiVersion
    provenance: Literal["ci", "partner", "pact", "sdk"]
    baseline: Literal["passed", "failed", "untested"]
    candidate: Literal["passed", "failed", "untested"]
    confirms_dependency: bool = Field(default=False, strict=True)
    status_code: Status | None = None


class SignOff(StrictModel):
    revision: int = Field(ge=1, strict=True)
    message_digest: ContentDigest


def digest(text: str) -> str:
    return sha256(text.encode()).hexdigest()


def now():
    return datetime.now(timezone.utc)


def mapping(report):
    return {m.consumer_id: item.account.customer_id for item in report.customers for m in item.mappings}


def _finding(report, change_id):
    for finding in report.breaking_findings:
        if finding.change.change_id == change_id:
            return finding.change
    raise BusinessLimit("Choose a risky finding in this review.")


def _message(data, change, identifier):
    # Only allow the reviewed field and operation. Never interpolate account facts or arbitrary prose.
    field = change.field_path or ""
    if field:
        try:
            approve_pointer(field)
        except ValueError:
            raise BusinessLimit("Credential fields cannot be shared in guidance.") from None
    action = data.action.replace("_", " ")
    example = ""
    if change.change_type == "max_length_changed":
        example = f" Maximum length changes from {change.metadata['before']} to {change.metadata['after']}."
    elif change.change_type == "minimum_changed":
        example = f" Minimum changes from {change.metadata['before']} to {change.metadata['after']}."
    return (
        f"Please {action} by {data.due_date.isoformat()} for {change.method} {change.path_template} "
        f"{change.metadata.get('in', change.schema_location)} {field} ({change.change_type.replace('_', ' ')}).{example} "
        f"Task {identifier}. Evidence {data.change_id}."
    )


def _fetch(store, conn, tenant, task_id):
    row = store._execute(
        conn, "SELECT task_json FROM partner_tasks WHERE tenant_id=? AND task_id=?", (tenant, str(task_id))
    ).fetchone()
    if row is None:
        raise BusinessNotFound
    return PartnerTask.model_validate_json(row[0])


def _update(store, conn, tenant, task, action):
    store._execute(
        conn,
        "UPDATE partner_tasks SET task_json=? WHERE tenant_id=? AND task_id=?",
        (task.model_dump_json(), tenant, str(task.task_id)),
    )
    store._audit(conn, tenant, "admin", action, str(task.task_id))


def _check_mapping(store, conn, tenant, report, task):
    if not store._execute(
        conn,
        """SELECT 1 FROM business_consumer_mappings WHERE tenant_id=? AND service_id=?
        AND environment=? AND consumer_id=? AND customer_id=?""",
        (tenant, report.service_id, report.environment, task.consumer_id, task.customer_id),
    ).fetchone():
        raise BusinessConflict("The original mapping changed. Review the new owner before proceeding.")


def _migration(store, conn, tenant, report, task, change):
    if not task.migration_id:
        return None, None
    migration = store._one(
        conn, "lifecycle_migrations", "migration_id", tenant, task.migration_id, MigrationRecord
    )
    record = store._one(
        conn, "lifecycle_records", "deprecation_id", tenant, migration.deprecation_id, LifecycleRecord
    )
    comp = record.component
    if (
        (record.service_id, record.environment, migration.consumer_id, migration.customer_id)
        != (report.service_id, report.environment, task.consumer_id, task.customer_id)
        or (comp.method, comp.path_template, comp.pointer)
        != (change.method, change.path_template, change.field_path)
        or comp.response_status
        and comp.response_status != change.status_code
        or comp.kind == "response_field"
        and change.schema_location != "response"
        or comp.kind == "request_parameter"
        and change.schema_location != "request"
    ):
        raise BusinessConflict("Migration and task must describe the same partner and component.")
    return record, migration


def _confirm(store, conn, report, task, result):
    change = _finding(report, task.change_id)
    if (
        change.media_type != "application/json"
        or not change.field_path
        or not result.status_code
        or report.environment == "legacy"
        or result.baseline != "passed"
        or (change.schema_location == "response" and change.status_code != str(result.status_code))
    ):
        raise BusinessLimit("An explicit dependency needs a passing baseline and matching JSON field and status.")
    try:
        event = ScopedConfirmation(
            event_id=uuid4(),
            kind="field_dependency_confirmed",
            observed_at=result.observed_at,
            method=change.method,
            path_template=change.path_template,
            status_code=result.status_code,
            consumer_id=task.consumer_id,
            identity_kind="pseudonymous",
            environment=report.environment,
            direction=change.schema_location,
            source="client_test",
            field=ObservedField(
                path=change.field_path,
                array_positions=[i for i, p in enumerate(change.field_path[1:].split("/")) if p == "*"],
            ),
        )
        store.evidence.bound(conn).save(report.service_id, [event])
        return event.event_id
    except (EventIdConflict, EvidenceExpired, ValidationError):
        raise BusinessLimit("Cannot record confirmation for this scope or retention window.") from None


def add_partner_routes(router, evidence, role, admin, bearer, destinations=None):
    store = LifecycleStore(evidence)
    write, read = [Depends(admin)], [Depends(role)]
    auth = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]
    prefix = "/release-reviews/{review_id}/tasks"
    path = "/partner-tasks/{task_id}"

    @router.post(prefix, dependencies=write, status_code=201)
    def assign(tenant_id: OpaqueId, review_id: UUID, data: NewTask) -> PartnerTask:
        report, _ = store.review(tenant_id, review_id)
        customer = mapping(report).get(data.consumer_id)
        if not customer:
            raise BusinessLimit("Map the partner and create a new review first.")
        change = _finding(report, data.change_id)
        key = uuid4()
        task = PartnerTask(
            **data.model_dump(),
            task_id=key,
            customer_id=customer,
            review_id=review_id,
            created_at=now(),
            updated_at=now(),
            message=_message(data, change, key),
        )
        with store._write(tenant_id) as conn:
            _check_mapping(store, conn, tenant_id, report, task)
            _migration(store, conn, tenant_id, report, task, change)
            created = store._execute(
                conn,
                """INSERT INTO partner_tasks VALUES (?,?,?,?,?,?)
                ON CONFLICT DO NOTHING""",
                (tenant_id, str(key), str(review_id), task.consumer_id, task.change_id, task.model_dump_json()),
            )
            if not created.rowcount:
                raise BusinessConflict("A task already exists for this partner and change.")
            store._audit(conn, tenant_id, "admin", "task_created", str(key))
        return task

    @router.get(prefix, dependencies=read)
    def tasks(
        tenant_id: OpaqueId,
        review_id: UUID,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ):
        with evidence._connection() as conn:
            rows = store._execute(
                conn,
                """SELECT task_json FROM partner_tasks WHERE tenant_id=? AND review_id=?
                ORDER BY task_id LIMIT ? OFFSET ?""",
                (tenant_id, str(review_id), limit + 1, offset),
            ).fetchall()
        return {
            "items": [PartnerTask.model_validate_json(r[0]) for r in rows[:limit]],
            "next_offset": offset + limit if len(rows) > limit else None,
        }

    @router.get(path, dependencies=read)
    def detail(tenant_id: OpaqueId, task_id: UUID):
        with evidence._connection() as conn:
            task = _fetch(store, conn, tenant_id, task_id)
            results = [
                json.loads(r[0])
                for r in store._execute(
                    conn,
                    """SELECT result_json FROM partner_tests
                WHERE tenant_id=? AND task_id=? ORDER BY observed_at DESC, test_id DESC LIMIT 101""",
                    (tenant_id, str(task_id)),
                )
            ]
            report, _ = store.review(tenant_id, task.review_id)
            record, migration = _migration(store, conn, tenant_id, report, task, _finding(report, task.change_id))
        traffic = None
        if migration and migration.reported_at:
            try:
                traffic = verify_replacement(evidence, record, migration, now())
            except ValueError as exc:
                traffic = {"verified": False, "reasons": [str(exc)]}
        return dict(
            task=task,
            message_digest=digest(task.message),
            client_tests=results[:100],
            more_tests=len(results) > 100,
            traffic_verification=traffic,
            migration=migration,
            client_verdict=results[0]["candidate"] if results else "untested",
            limitation="A fixture result covers only that version and example. Traffic is assessed separately.",
        )

    @router.put(path, dependencies=write)
    def revise(tenant_id: OpaqueId, task_id: UUID, data: Assignment, revision: int) -> PartnerTask:
        with store._write(tenant_id) as conn:
            task = _fetch(store, conn, tenant_id, task_id)
            if task.revision != revision or (
                task.delivery == "sending" and now() - task.updated_at < timedelta(minutes=5)
            ):
                raise BusinessConflict("Stale task revision or delivery in progress.")
            report, _ = store.review(tenant_id, task.review_id)
            change = _finding(report, task.change_id)
            task = task.model_copy(
                update={
                    **data.model_dump(),
                    "revision": revision + 1,
                    "updated_at": now(),
                    "published_at": None,
                    "approved_at": None,
                    "delivery": "unsent",
                }
            )
            _migration(store, conn, tenant_id, report, task, change)
            task.message = _message(task, change, task_id)
            _update(store, conn, tenant_id, task, "task_revised")
            return task

    @router.post(path + "/approve", dependencies=write)
    def approve(tenant_id: OpaqueId, task_id: UUID, data: SignOff) -> PartnerTask:
        with store._write(tenant_id) as conn:
            task = _fetch(store, conn, tenant_id, task_id)
            if task.revision != data.revision or digest(task.message) != data.message_digest:
                raise BusinessConflict("Review the exact current message.")
            if not task.approved_at:
                task.approved_at = task.updated_at = now()
                _update(store, conn, tenant_id, task, "notice_approved")
            return task

    @router.post(path + "/publish", dependencies=write)
    def publish(tenant_id: OpaqueId, task_id: UUID, revision: int) -> PartnerTask:
        with store._write(tenant_id) as conn:
            task = _fetch(store, conn, tenant_id, task_id)
            if not task.approved_at or task.revision != revision:
                raise BusinessConflict("Obtain approval for this revision before publishing.")
            _check_mapping(store, conn, tenant_id, store.report(tenant_id, task.review_id), task)
            if not task.published_at:
                task.published_at = task.updated_at = now()
                _update(store, conn, tenant_id, task, "notice_published")
            return task

    @router.post(path + "/send", dependencies=write)
    def send(tenant_id: OpaqueId, task_id: UUID, revision: int):
        with store._write(tenant_id) as conn:
            task = _fetch(store, conn, tenant_id, task_id)
            if not task.published_at or not task.approved_at or task.revision != revision:
                raise BusinessConflict("Only a published, approved revision may be sent.")
            _check_mapping(store, conn, tenant_id, store.report(tenant_id, task.review_id), task)
            destination = (destinations or {}).get((tenant_id, task.customer_id))
            if destination is None:
                raise BusinessConflict("No private partner destination configured for this account.")
            if task.delivery == "delivered":
                return task
            if task.delivery == "sending" and now() - task.updated_at < timedelta(minutes=5):
                raise BusinessConflict("Delivery in progress.")
            task.delivery, task.updated_at = "sending", now()
            _update(store, conn, tenant_id, task, "notice_sending")
        delivery = PartnerNotice(
            notification_id=uuid5(task_id, str(revision)), updated_at=task.published_at, message=task.message
        )
        try:
            destination.deliver(delivery, idempotency_key=str(delivery.notification_id))
            status = "delivered"
        except Exception:
            status = "failed"
        with store._write(tenant_id) as conn:
            current = _fetch(store, conn, tenant_id, task_id)
            if current.revision != revision or current.updated_at != task.updated_at:
                raise BusinessConflict("Delivery claim was superseded.")
            current.delivery, current.updated_at = status, now()
            _update(store, conn, tenant_id, current, "notice_" + status)
        if status == "failed":
            raise HTTPException(502, "Partner delivery failed. Check the configured destination before retrying.")
        return current

    @router.post(path + "/keys", dependencies=write, status_code=201)
    def issue(tenant_id: OpaqueId, task_id: UUID, data: KeyRequest):
        key, secret = uuid4(), "sf_" + secrets.token_urlsafe(32)
        expires = now() + timedelta(hours=data.lifetime_hours)
        with store._write(tenant_id) as conn:
            task = _fetch(store, conn, tenant_id, task_id)
            _check_mapping(store, conn, tenant_id, store.report(tenant_id, task.review_id), task)
            store._execute(
                conn,
                "INSERT INTO partner_keys VALUES (?,?,?,?,?,?)",
                (tenant_id, str(task_id), str(key), digest(secret), data.purpose, utc_timestamp(expires)),
            )
            store._audit(conn, tenant_id, "admin", "partner_key_issued", str(key), [data.purpose])
        return dict(key_id=key, token=secret, expires_at=expires, purpose=data.purpose)

    @router.delete(path + "/keys/{key_id}", dependencies=write)
    def revoke(tenant_id: OpaqueId, task_id: UUID, key_id: UUID):
        with store._write(tenant_id) as conn:
            revoked = store._execute(
                conn,
                "DELETE FROM partner_keys WHERE tenant_id=? AND task_id=? AND key_id=?",
                (tenant_id, str(task_id), str(key_id)),
            )
            if revoked.rowcount:
                store._audit(conn, tenant_id, "admin", "partner_key_revoked", str(key_id))
            return {"revoked": bool(revoked.rowcount)}

    def authorize(conn, tenant, task_id, credentials, purpose):
        supplied = digest(credentials.credentials if credentials else "")
        row = store._execute(
            conn,
            """SELECT digest,key_id FROM partner_keys WHERE digest=? AND tenant_id=?
            AND task_id=? AND purpose=? AND expires_at>?""",
            (supplied, tenant, str(task_id), purpose, utc_timestamp(now())),
        ).fetchone()
        if not secrets.compare_digest(supplied, row[0] if row else "0" * 64) or not row:
            raise HTTPException(401, "A valid partner credential is required.")
        task = _fetch(store, conn, tenant, task_id)
        report = store.report(tenant, task.review_id)
        _check_mapping(store, conn, tenant, report, task)
        return task, report, row[1]

    @router.get(path + "/notice")
    def inbox(tenant_id: OpaqueId, task_id: UUID, credentials: auth):
        with evidence._connection() as conn:
            task, _, _ = authorize(conn, tenant_id, task_id, credentials, "notice")
        if not task.approved_at or not task.published_at:
            raise BusinessNotFound
        return dict(message=task.message, task_id=task_id, revision=task.revision, published_at=task.published_at)

    @router.post(path + "/client-tests")
    def attest(tenant_id: OpaqueId, task_id: UUID, data: ClientTest, credentials: auth):
        with evidence._connection() as conn:
            _, _, key = authorize(conn, tenant_id, task_id, credentials, "client_test")
        _consume(evidence, [("test:" + key, 60, 30), ("test_daily:" + key, 86400, 500)])
        with store._write(tenant_id) as conn:
            task, report, key = authorize(conn, tenant_id, task_id, credentials, "client_test")
            previous = store._execute(
                conn,
                "SELECT result_json FROM partner_tests WHERE tenant_id=? AND test_id=?",
                (tenant_id, str(data.test_id)),
            ).fetchone()
            result = {**data.model_dump(mode="json"), "key_id": key, "task_id": str(task_id)}
            if previous:
                existing = json.loads(previous[0])
                if any(existing.get(k) != v for k, v in result.items()):
                    raise BusinessConflict("Client test ID already used.")
                return {"inserted": False, "test_id": data.test_id}
            if not task.created_at <= data.observed_at <= now():
                raise BusinessLimit("Record a test run after assignment and no later than now.")
            if data.confirms_dependency:
                result["confirmation_id"] = str(_confirm(store, conn, report, task, data))
            store._execute(
                conn,
                "INSERT INTO partner_tests VALUES (?,?,?,?,?,?)",
                (
                    tenant_id,
                    str(task_id),
                    str(data.test_id),
                    key,
                    utc_timestamp(data.observed_at),
                    json.dumps(result),
                ),
            )
            return {"inserted": True, "test_id": data.test_id}
