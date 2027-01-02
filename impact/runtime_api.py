from datetime import datetime, timedelta, timezone
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from .business_store import BusinessConflict, BusinessLimit, BusinessNotFound
from .lifecycle_notify import MAX_ATTEMPTS, delivery_error
from .models import Environment, OpaqueId
from .runtime_engine import (
    budget, create_incident, deployment_comparison, diagnostics, evaluate, review_record, technical_report, timeline, traffic_flow, update_incident,
)
from .runtime_models import (
    Alert, Anomaly, Delivery, Deployment, EndpointQuery, Incident, IncidentInput, IncidentPatch, IssueQuery, MetricsQuery, Objectives, Policy,
    Resolve, Review, Scope, SECONDS, Window,
)
from .runtime_store import RuntimeStore
from .rollups import compressed
from .investigations import investigate, issue_inbox, observed_contract


def utcnow():
    return datetime.now(timezone.utc)


def runtime_scope(service_id: OpaqueId, environment: Environment = "production") -> Scope:
    return Scope(service_id=service_id, environment=environment)


Target = Annotated[Scope, Depends(runtime_scope)]
Filters = Annotated[MetricsQuery, Query()]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0)]
State = Annotated[str | None, Query(pattern=r"^[a-z_]{1,32}$")]


def add_runtime_routes(router: APIRouter, evidence, role, admin, adapters=None):
    store = RuntimeStore(evidence)
    api = APIRouter(prefix="/runtime", tags=["Runtime health"], dependencies=[Depends(role)])
    write = [Depends(admin)]

    def page(tenant, target, kind, limit, offset, status=None, key=None):
        with store.session(tenant, target) as session:
            rows = session.records(kind, status=status, limit=limit + 1, offset=offset, key=key)
            return {**target.model_dump(), "items": rows[:limit],
                    "next_offset": offset + limit if len(rows) > limit else None}

    @api.get("/metrics")
    @api.get("/health")
    def metrics(tenant_id: OpaqueId, query: Filters) -> dict:
        now = utcnow()
        if query.end and query.end > now:
            raise BusinessLimit("The measurement window cannot end in the future.")
        with store.session(tenant_id, query) as session:
            return {**Scope(service_id=query.service_id, environment=query.environment).model_dump(),
                    **diagnostics(session, query, query.end or now)}

    @api.get("/metrics/endpoints")
    def endpoints(tenant_id: OpaqueId, query: Annotated[EndpointQuery, Query()]) -> dict:
        return metrics(tenant_id, query.model_copy(update={"group_by": "endpoint"}))

    @api.get("/metrics/consumers")
    def consumers(tenant_id: OpaqueId, query: Filters) -> dict:
        return metrics(tenant_id, query.model_copy(update={"group_by": "consumer"}))

    @api.get("/metrics/customers")
    def customers(tenant_id: OpaqueId, query: Filters) -> dict:
        return metrics(tenant_id, query.model_copy(update={"group_by": "customer"}))

    def investigation(tenant_id, query, build):
        now = utcnow()
        if query.end and query.end > now:
            raise BusinessLimit("The measurement window cannot end in the future.")
        with store.session(tenant_id, query) as session:
            return build(session, query, query.end or now)

    @api.get("/investigations")
    def problems(tenant_id: OpaqueId, query: Filters) -> dict:
        return investigation(tenant_id, query, investigate)

    @api.get("/issues")
    def issues(tenant_id: OpaqueId, query: Annotated[IssueQuery, Query()]) -> dict:
        return investigation(tenant_id, query, issue_inbox)

    @api.get("/observed-openapi")
    def inventory(tenant_id: OpaqueId, query: Filters) -> dict:
        return investigation(tenant_id, query, observed_contract)

    @api.get("/capture-budget")
    def capture_status(tenant_id: OpaqueId, target: Target):
        from .workspaces import capture_budget
        with store.session(tenant_id,target) as session:
            if not store._execute(session.conn,"SELECT 1 FROM console_workspaces WHERE tenant_id=?", (tenant_id,)).fetchone():
                return {"limited": False}
            gap = store._execute(session.conn, "SELECT rejected_at,rejected_batches FROM capture_interruptions WHERE tenant_id=?",
                                 (tenant_id,)).fetchone()
        limits = capture_budget(evidence,tenant_id)
        return {"limited":True, **limits,
                 "last_rejected_at":datetime.fromtimestamp(gap[0],timezone.utc) if gap else None,
                "rejected_batches":gap[1] if gap else 0,
                "coverage":"unknown" if gap or any(not item["remaining"] for item in limits.values()) else "unverified"}

    @api.get("/dashboard")
    def dashboard(tenant_id: OpaqueId, target: Target, window: Window | None = None) -> dict:
        now = utcnow()
        with store.session(tenant_id, target) as session:
            query = MetricsQuery(**target.model_dump(), window=window or session.policy.window, limit=10)
            start = now - timedelta(seconds=2 * SECONDS[query.window])
            samples, rollup = compressed(session, start, now)
            if samples is None:
                samples = session.samples(start, now)
            panels = {group: diagnostics(session, query.model_copy(update={"group_by": group}), now, samples)
                      for group in ("service", "endpoint", "customer", "version")}
            releases = session.records("deployment", limit=3)
            series = timeline(samples, now - timedelta(seconds=2 * SECONDS[query.window]), now, session.policy.min_samples)
            flow = traffic_flow(samples, now - timedelta(seconds=SECONDS[query.window]))
            objective = session.policy.objectives
            if rollup and objective.window == query.window:
                from .runtime_metrics import error_budget
                slo = error_budget(panels["service"]["items"][0]["observed"], objective)
            else:
                slo = budget(session, now)
            return {**target.model_dump(), "as_of": now, "rollup": rollup, "flow": flow, **panels, "timeline": series, "error_budget": slo,
                    "active_anomalies": session.records("anomaly", active=True, limit=20),
                    "open_incidents": session.records("incident", active=True, limit=20),
                    "deployments": [deployment_comparison(session, release, now) for release in releases]}

    @api.get("/policy")
    def policy(tenant_id: OpaqueId, target: Target) -> Policy:
        with store.session(tenant_id, target) as session:
            return session.policy

    @api.put("/policy", dependencies=write)
    def configure(tenant_id: OpaqueId, target: Target, request: Policy) -> Policy:
        with store.session(tenant_id, target, write=True) as session:
            session.configure(request)
            return request

    @api.delete("/telemetry", dependencies=write)
    def prune(tenant_id: OpaqueId, target: Target) -> dict:
        with store.session(tenant_id, target, write=True) as session:
            return {"deleted": session.prune(utcnow()), "retained_since": session.cutoff}

    @api.get("/slo")
    def slo(tenant_id: OpaqueId, target: Target) -> Objectives:
        return policy(tenant_id, target).objectives

    @api.post("/slo", dependencies=write)
    def set_slo(tenant_id: OpaqueId, target: Target, request: Objectives) -> Objectives:
        with store.session(tenant_id, target, write=True) as session:
            if session.policy.retention_days * 86400 < SECONDS[request.window]:
                raise BusinessLimit("Increase the telemetry retention window first.")
            session.configure(session.policy.model_copy(update={"objectives": request}))
            return request

    @api.get("/slo/error-budget")
    def error_budget(tenant_id: OpaqueId, target: Target) -> dict:
        with store.session(tenant_id, target) as session:
            return budget(session, utcnow())

    @api.post("/evaluate", dependencies=write)
    @api.post("/alerts", dependencies=write)
    def run_evaluation(tenant_id: OpaqueId, target: Target) -> dict:
        with store.session(tenant_id, target, write=True) as session:
            result = evaluate(session, utcnow())
            session.audit("runtime_evaluated", "window")
            return {**target.model_dump(), **result}

    @api.get("/anomalies")
    def anomalies(tenant_id: OpaqueId, target: Target, limit: Limit = 25, offset: Offset = 0, status: State = None) -> dict:
        return page(tenant_id, target, "anomaly", limit, offset, status)

    @api.get("/anomalies/{anomaly_id}")
    def anomaly(tenant_id: OpaqueId, target: Target, anomaly_id: UUID) -> dict:
        with store.session(tenant_id, target) as session:
            item = session.get("anomaly", anomaly_id)
            return {**target.model_dump(), **item.model_dump()}

    @api.patch("/anomalies/{anomaly_id}", dependencies=write)
    def change_anomaly(tenant_id: OpaqueId, target: Target, anomaly_id: UUID, request: Review) -> Anomaly:
        with store.session(tenant_id, target, write=True) as session:
            return review_record(session, "anomaly", anomaly_id, request.status, utcnow())

    @api.post("/incidents", dependencies=write, status_code=201)
    def create(tenant_id: OpaqueId, target: Target, request: IncidentInput) -> Incident:
        with store.session(tenant_id, target, write=True) as session:
            return create_incident(session, request, utcnow())

    @api.get("/incidents")
    def incidents(tenant_id: OpaqueId, target: Target, limit: Limit = 25, offset: Offset = 0, status: State = None) -> dict:
        return page(tenant_id, target, "incident", limit, offset, status)

    @api.get("/incidents/{incident_id}")
    def incident(tenant_id: OpaqueId, target: Target, incident_id: UUID) -> Incident:
        with store.session(tenant_id, target) as session:
            return session.get("incident", incident_id)

    @api.patch("/incidents/{incident_id}", dependencies=write)
    def change_incident(tenant_id: OpaqueId, target: Target, incident_id: UUID, request: IncidentPatch) -> Incident:
        with store.session(tenant_id, target, write=True) as session:
            return update_incident(session, incident_id, request, utcnow())

    @api.post("/incidents/{incident_id}/resolve", dependencies=write)
    def resolve(tenant_id: OpaqueId, target: Target, incident_id: UUID, request: Resolve) -> Incident:
        return change_incident(tenant_id, target, incident_id,
                               IncidentPatch(status="resolved", resolution_notes=request.resolution_notes))

    @api.post("/deployments", dependencies=write)
    def deploy(tenant_id: OpaqueId, target: Target, request: Deployment) -> Deployment:
        if request.deployed_at > utcnow():
            raise BusinessLimit("Deployment timestamp cannot be in the future.")
        with store.session(tenant_id, target, write=True) as session:
            technical_report(session, request)
            try:
                existing = session.get("deployment", request.deployment_id)
            except BusinessNotFound:
                existing = None
            if existing == request:
                return existing
            if existing and (existing.status != "pending" or existing.commit_sha != request.commit_sha
                             or existing.version != request.version):
                raise BusinessConflict("Deployment ID already recorded.")
            session.audit("deployment_recorded", request.deployment_id)
            return session.save("deployment", request, request.deployed_at)

    @api.get("/deployments")
    def deployments(tenant_id: OpaqueId, target: Target, limit: Limit = 25, offset: Offset = 0, status: State = None) -> dict:
        return page(tenant_id, target, "deployment", limit, offset, status)

    @api.get("/deployments/{deployment_id}")
    def deployment(tenant_id: OpaqueId, target: Target, deployment_id: OpaqueId) -> dict:
        with store.session(tenant_id, target) as session:
            return deployment_comparison(session, session.get("deployment", deployment_id), utcnow())

    @api.get("/alerts")
    def alerts(tenant_id: OpaqueId, target: Target, limit: Limit = 25, offset: Offset = 0, status: State = None) -> dict:
        return page(tenant_id, target, "alert", limit, offset, status)

    @api.patch("/alerts/{alert_id}", dependencies=write)
    def change_alert(tenant_id: OpaqueId, target: Target, alert_id: UUID, request: Review) -> Alert:
        with store.session(tenant_id, target, write=True) as session:
            return review_record(session, "alert", alert_id, request.status, utcnow())

    @api.get("/deliveries")
    def deliveries(tenant_id: OpaqueId, target: Target, limit: Limit = 25, offset: Offset = 0,
                   status: State = None, alert_id: UUID | None = None) -> dict:
        return page(tenant_id, target, "delivery", limit, offset, status, str(alert_id) if alert_id else None)

    @api.post("/deliveries/{delivery_id}/retry", dependencies=write)
    def retry(tenant_id: OpaqueId, target: Target, delivery_id: UUID) -> Delivery:
        with store.session(tenant_id, target, write=True) as session:
            note = session.get("delivery", delivery_id)
            now = utcnow()
            if note.status == "delivering" and now - note.updated_at >= timedelta(minutes=5):
                note.status = "failed"
                if note.attempts >= MAX_ATTEMPTS:
                    note.last_error = "Final delivery attempt expired."
                    return session.save("delivery", note, now)
            if note.status not in ("pending", "failed") or note.attempts >= MAX_ATTEMPTS:
                raise BusinessConflict("Delivery is ineligible for retry.")
            note.status, note.updated_at = "delivering", now
            note.attempts += 1
            session.save("delivery", note, now)
        error = delivery_error(note, (adapters or {}).get(tenant_id, {}))
        with store.session(tenant_id, target, write=True) as session:
            current = session.get("delivery", delivery_id)
            if current.status != "delivering" or current.attempts != note.attempts:
                raise BusinessConflict("Delivery claim expired.")
            current.status, current.last_error = ("failed" if error else "delivered"), error
            current.updated_at = utcnow()
            session.audit("alert_delivery_attempt", str(delivery_id))
            return session.save("delivery", current, current.updated_at)

    router.include_router(api)
    return run_evaluation, prune, retry
