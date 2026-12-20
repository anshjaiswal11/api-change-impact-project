"""Version-matched rollout cohorts and explicit workflow completion evidence."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import json
from typing import Literal
from uuid import UUID

from fastapi import Depends, HTTPException
from pydantic import Field

from .business_models import BusinessRequest
from .business_store import BusinessConflict, BusinessLimit, BusinessNotFound
from .contract_diff import InvalidSpec, DiffUnavailable, _serialize_spec
from .historical_reports import create_report
from .models import (
    ApiVersion,
    Environment,
    IsoTimestamp,
    Method,
    OpaqueId,
    ReportAnalysisRequest,
    Route,
    StrictModel,
    utc_timestamp,
)
from .partners import mapping
from .runtime_models import MetricsQuery, Scope
from .runtime_store import RuntimeStore


class Workflow(Scope):
    method: Method
    path_template: Route
    name: OpaqueId
    deadline_seconds: int = Field(ge=1, le=86400, strict=True)


class Completion(StrictModel):
    environment: Environment
    name: OpaqueId
    correlation_id: UUID
    phase: Literal["started", "completed"]
    observed_at: IsoTimestamp
    consumer_id: OpaqueId
    api_version: ApiVersion


class Completions(StrictModel):
    events: list[Completion] = Field(min_length=1, max_length=250)


class Comparison(StrictModel):
    deployment_id: OpaqueId
    baseline_version: ApiVersion
    method: Method
    path_template: Route
    window_minutes: int = Field(default=60, strict=True, ge=1, le=10080)
    workflow: OpaqueId | None = None
    comparison_accounts: list[OpaqueId] = Field(default_factory=list, max_length=100)
    minimum_samples: int = Field(default=20, ge=1, le=100000, strict=True)


class Decision(StrictModel):
    event_id: UUID
    customer_id: OpaqueId
    evidence_reference: ApiVersion
    owner: OpaqueId
    decision: Literal[
        "review_required",
        "accepted",
        "deferred",
        "dismissed",
        "support_report",
        "confirmed_failure",
        "mitigated_before_release",
        "unaffected_with_evidence",
        "reviewed_false_alarm",
        "unresolved",
    ]


def ingest(store, service, data):
    with store._connection() as conn:
        store._lock_service_write(conn, service)
        inserted = 0
        now = datetime.now(timezone.utc)
        for e in data.events:
            args = (service, e.environment, str(e.correlation_id))
            if not now - timedelta(days=30) <= e.observed_at <= now:
                raise BusinessLimit("Completion event outside the 30-day window.")
            if not store._execute(
                conn,
                """SELECT 1 FROM review_workflows WHERE service_id=? AND environment=?
                AND name=?""",
                (service, e.environment, e.name),
            ).fetchone():
                raise BusinessNotFound
            duplicate = False
            for (raw,) in store._execute(
                conn,
                """SELECT payload FROM outcome_events WHERE service_id=? AND
                    environment=? AND correlation_id=?""",
                args,
            ):
                other = Completion.model_validate_json(raw)
                if other == e:
                    duplicate = True
                elif (
                    other.phase == e.phase
                    or (other.name, other.consumer_id, other.api_version)
                    != (e.name, e.consumer_id, e.api_version)
                    or (
                        other.observed_at > e.observed_at
                        if e.phase == "completed"
                        else other.observed_at < e.observed_at
                    )
                ):
                    raise BusinessConflict("Completion identity, sequence or version conflict.")
            if not duplicate:
                store._execute(
                    conn,
                    "INSERT INTO outcome_events VALUES (?,?,?,?,?,?)",
                    (*args, e.phase, utc_timestamp(e.observed_at), e.model_dump_json()),
                )
                inserted += 1
        store._execute(
            conn,
            "DELETE FROM outcome_events WHERE service_id=? AND at_time<?",
            (service, utc_timestamp(now - timedelta(days=30))),
        )
    return {"inserted": inserted, "duplicates": len(data.events) - inserted}


def _workflow(session, name):
    row = session.store._execute(
        session.conn,
        """SELECT settings FROM review_workflows
        WHERE service_id=? AND environment=? AND name=?""",
        (*session.scope[1:], name),
    ).fetchone()
    if not row:
        raise BusinessNotFound
    return Workflow.model_validate_json(row[0])


def _predictions(report, snapshot, operation=None):
    predicted = set()
    owners = mapping(report)

    def matches(method, path):
        return operation is None or operation == (method, path)

    ids = {
        f.change.change_id for f in report.breaking_findings if matches(f.change.method, f.change.path_template)
    }
    confirmed = set()
    for item in report.customers:
        for evidence in item.evidence:
            if evidence.change_id not in ids:
                continue
            if evidence.exposure in {"observed", "confirmed"}:
                predicted.add(item.account.customer_id)
            if evidence.exposure == "confirmed":
                confirmed.add(item.account.customer_id)
    validation = snapshot["validation"]
    controls = set()
    if validation and matches(validation["bundle"]["method"], validation["bundle"]["path_template"]):
        # Presence alone does not identify a request that would violate a validation rule.
        sampled = defaultdict(Counter)
        for consumer, counts in validation["consumers"].items():
            if consumer in owners:
                sampled[owners[consumer]].update({k: v for k, v in counts.items() if k != "by_rule"})
        checked = {r["change_id"] for r in validation["bundle"]["rules"]}
        for account, c in sampled.items():
            if c["would_fail"]:
                predicted.add(account)
            elif (
                ids
                and ids <= checked
                and c["baseline_valid"]
                and not any(c[k] for k in ("preexisting", "unsupported", "skipped_body", "dropped"))
            ):
                if account not in confirmed and report.technical_report.analysis_status == "complete":
                    predicted.discard(account)
                    controls.add(account)
    return predicted, controls


def _metrics(values):
    def rate(n, d):
        return round(n / d, 6) if d else None

    total = values["samples"]
    starts = values["started"]
    result = {
        key: values[key]
        for key in ("samples", "400", "422", "sampled", "started", "completed", "late", "pending", "missing")
    }
    for code in ("400", "422"):
        result["rate_" + code] = rate(values[code], total)
    result["completion_rate"] = rate(values["completed"], starts - values["pending"])
    return result


def compare(session, report, snapshot, data):
    deployment = session.get("deployment", data.deployment_id)
    tech = report.technical_report
    if (
        deployment.status != "success"
        or tech.candidate_git_sha != deployment.commit_sha
        or deployment.technical_report_id != tech.report_id
    ):
        raise BusinessConflict(
            "Use the successful deployment's exact report and SHA. Reanalyze a different artifact."
        )
    pair = (data.method, data.path_template)
    if not any((f.change.method, f.change.path_template) == pair for f in report.breaking_findings):
        raise BusinessLimit("Select an operation with a risky change.")
    predicted, controls = _predictions(report, snapshot, pair)
    owners = mapping(report)
    declared = set(data.comparison_accounts)
    if declared & predicted or declared - set(owners.values()):
        raise BusinessLimit("Comparison accounts must be distinct mapped partners outside the predicted cohort.")
    controls |= declared
    mid = deployment.deployed_at
    now = datetime.now(timezone.utc)
    span = min(timedelta(minutes=data.window_minutes), now - mid)
    if span.total_seconds() <= 0:
        raise BusinessLimit("The rollout has no post-deployment window yet.")
    start, end = mid - span, mid + span
    groups = {k: defaultdict(Counter) for k in ("predicted", "comparison", "unclassified")}
    partners = {customer: defaultdict(Counter) for customer in set(owners.values())}
    unknown = Counter()
    daily = defaultdict(Counter)

    def cohort(account):
        return "predicted" if account in predicted else "comparison" if account in controls else "unclassified"

    def record(at, consumer, version, values):
        period = "before" if at < mid else "after"
        prefix = period if "samples" in values else period + "_workflow"
        if version != (data.baseline_version if at < mid else deployment.version):
            unknown[prefix + ("_version_mismatch" if version else "_missing_version")] += 1
            return
        account = owners.get(consumer)
        if account:
            partners[account][period].update(values)
        else:
            unknown[prefix + ("_unmapped" if consumer else "_missing_identity")] += 1
        group = cohort(account)
        groups[group][period].update(values)
        daily[(at.date().isoformat(), group, period)].update(values)

    query = MetricsQuery(
        service_id=report.service_id, environment=report.environment, method=pair[0], path_template=pair[1]
    )
    for s in session.samples(start, end, query):
        counts = {"samples": 1, "sampled": int(s.sampling < 1)}
        if s.status in (400, 422):
            counts[str(s.status)] = 1
        record(s.at, s.consumer, s.version, counts)
    if data.workflow:
        workflow = _workflow(session, data.workflow)
        if (workflow.method, workflow.path_template) != pair:
            raise BusinessLimit("Workflow belongs to a different operation.")
        rows = session.store.evidence._stream(
            session.conn,
            """SELECT a.payload,b.at_time FROM outcome_events a
            LEFT JOIN outcome_events b ON b.service_id=a.service_id AND b.environment=a.environment
            AND b.correlation_id=a.correlation_id AND b.phase='completed'
            WHERE a.service_id=? AND a.environment=? AND a.phase='started' AND a.at_time>=? AND a.at_time<?
            LIMIT 100001""",
            (*session.scope[1:], utc_timestamp(start), utc_timestamp(end)),
        )
        for i, (raw, done) in enumerate(rows):
            if i >= 100000:
                raise BusinessLimit("Narrow the completion window.")
            event = Completion.model_validate_json(raw)
            if event.name != data.workflow:
                continue
            deadline = event.observed_at + timedelta(seconds=workflow.deadline_seconds)
            state = (
                ("completed" if datetime.fromisoformat(done) <= deadline else "late")
                if done
                else ("pending" if now < deadline else "missing")
            )
            record(event.observed_at, event.consumer_id, event.api_version, {"started": 1, state: 1})

    def summary(periods):
        before, after = (_metrics(periods[k]) for k in ("before", "after"))
        delta = {
            key: round(after[key] - before[key], 6)
            if before[key] is not None and after[key] is not None
            else None
            for key in ("rate_400", "rate_422", "completion_rate")
        }
        return dict(
            before=before,
            after=after,
            delta=delta,
            low_sample=min(before["samples"], after["samples"]) < data.minimum_samples,
        )

    cautions = [
        "Timing is a hypothesis. Traffic mix, sampling and client releases may explain differences.",
        "No completion event can mean incomplete instrumentation. A passing sample covers only reviewed rules.",
    ]
    if not controls or not all(groups["comparison"][p]["samples"] for p in ("before", "after")):
        cautions.append("No comparison cohort with observations in both periods.")
    if session.since(start) > utc_timestamp(start):
        cautions.append("The runtime retention window truncates the baseline.")
    if unknown or deployment.version == data.baseline_version:
        cautions.append("Review missing identities, version coverage and rollout attribution.")
    if not snapshot["validation"]:
        cautions.append("Predictions use field evidence only.")
    support = session.store._execute(
        session.conn,
        """SELECT decision_json FROM release_decisions
        WHERE tenant_id=? AND review_id=? AND recorded_at>=? AND recorded_at<? LIMIT 10000""",
        (report.tenant_id, str(report.report_id), utc_timestamp(mid), utc_timestamp(end)),
    )
    support_reports = [event for (row,) in support if (event := json.loads(row))["decision"] == "support_report"]
    return dict(
        review_id=report.report_id,
        deployment=deployment,
        baseline_version=data.baseline_version,
        support_reports=support_reports,
        method=pair[0],
        path_template=pair[1],
        start=start,
        end=end,
        minimum_samples=data.minimum_samples,
        declared_comparison_accounts=sorted(declared),
        excluded_or_unmapped=unknown,
        caveats=cautions,
        cohorts={k: summary(v) for k, v in groups.items()},
        partners={k: {"cohort": cohort(k), **summary(v)} for k, v in partners.items()},
        daily=[dict(day=d, cohort=g, period=p, **_metrics(c)) for (d, g, p), c in sorted(daily.items())],
    )


def add_release_routes(app, router, evidence, role, admin, ingestion, diff):
    store = RuntimeStore(evidence)
    write, read = [Depends(admin)], [Depends(role)]
    prefix = "/release-reviews/{review_id}"

    @router.post("/release-workflows", dependencies=write, status_code=201)
    def register(tenant_id: OpaqueId, data: Workflow):
        with store.session(tenant_id, data, write=True) as session:
            store._execute(
                session.conn,
                """INSERT INTO review_workflows VALUES (?,?,?,?)
                ON CONFLICT DO NOTHING""",
                (data.service_id, data.environment, data.name, data.model_dump_json()),
            )
            if _workflow(session, data.name) != data:
                raise BusinessConflict("Use a new versioned name for changed workflow semantics.")
            session.audit("workflow_approved", data.name)
        return data

    @app.post("/v2/services/{service_id}/completions", dependencies=[Depends(ingestion)])
    def events(service_id: OpaqueId, data: Completions):
        return ingest(evidence, service_id, data)

    @router.get(prefix, dependencies=read)
    def get(tenant_id: OpaqueId, review_id: UUID):
        business, snapshot = store.review(tenant_id, review_id)
        predicted, controls = _predictions(business, snapshot)
        with evidence._connection() as conn:
            rows = store._execute(
                conn,
                """SELECT recorded_at,decision_json FROM release_decisions
                WHERE tenant_id=? AND review_id=? ORDER BY recorded_at,event_id LIMIT 10001""",
                (tenant_id, str(review_id)),
            )
            history = [{"recorded_at": t, **json.loads(payload)} for t, payload in rows]
        if len(history) > 10000:
            raise BusinessLimit("Decision history exceeds the review size limit.")
        resolved = {}
        outcomes = {
            "confirmed_failure",
            "mitigated_before_release",
            "unaffected_with_evidence",
            "reviewed_false_alarm",
            "unresolved",
        }
        for item in history:
            if item["decision"] in outcomes:
                resolved[item["customer_id"]] = item["decision"]
        labels = {account: resolved.get(account, "unresolved") for account in set(mapping(business).values())}
        return dict(
            business=business,
            **snapshot,
            predicted=sorted(predicted),
            comparison=sorted(controls),
            decisions=history,
            outcomes=labels,
            totals=Counter(labels.values()),
            confirmed_misses=sorted(
                k for k, v in labels.items() if v == "confirmed_failure" and k not in predicted
            ),
        )

    @router.post(prefix + "/decisions", dependencies=write)
    def decide(tenant_id: OpaqueId, review_id: UUID, data: Decision):
        business, snapshot = store.review(tenant_id, review_id)
        predicted, _ = _predictions(business, snapshot)
        if data.customer_id not in mapping(business).values():
            raise BusinessNotFound
        with store._write(tenant_id) as conn:
            key = (tenant_id, str(review_id))
            prior = [
                Decision.model_validate_json(raw)
                for (raw,) in store._execute(
                    conn,
                    "SELECT decision_json FROM release_decisions WHERE tenant_id=? AND review_id=? LIMIT 10001",
                    key,
                )
            ]
            for item in prior:
                if item.event_id == data.event_id:
                    if item != data:
                        raise BusinessConflict("Decision ID conflict.")
                    return {"inserted": False}
            if len(prior) >= 10000:
                raise BusinessLimit("Decision limit reached.")
            existing = {item.decision for item in prior if item.customer_id == data.customer_id}
            if (
                (
                    data.decision == "reviewed_false_alarm"
                    and (
                        data.customer_id not in predicted
                        or existing & {"mitigated_before_release", "confirmed_failure"}
                    )
                )
                or data.decision in {"mitigated_before_release", "confirmed_failure"}
                and "reviewed_false_alarm" in existing
            ):
                raise BusinessConflict("A prevented incident or confirmed failure cannot be a false alarm.")
            store._execute(
                conn,
                "INSERT INTO release_decisions VALUES (?,?,?,?,?)",
                (*key, str(data.event_id), utc_timestamp(datetime.now(timezone.utc)), data.model_dump_json()),
            )
            return {"inserted": True}

    @router.post(prefix + "/rollout", dependencies=read)
    def rollout(tenant_id: OpaqueId, review_id: UUID, data: Comparison):
        report, snapshot = store.review(tenant_id, review_id)
        with store.session(
            tenant_id, Scope(service_id=report.service_id, environment=report.environment)
        ) as session:
            return compare(session, report, snapshot, data)

    @router.post(prefix + "/merged", dependencies=write, status_code=201)
    def merged(tenant_id: OpaqueId, review_id: UUID, data: ReportAnalysisRequest):
        business, snapshot = store.review(tenant_id, review_id)
        tech = business.technical_report
        if not data.candidate_git_sha or not data.field_level or data.environment != business.environment:
            raise BusinessLimit("Supply the merged SHA, original environment and field-level analysis.")
        try:
            from hashlib import sha256

            if sha256(_serialize_spec(data.baseline).encode()).hexdigest() != tech.baseline_digest:
                raise BusinessConflict("The deployment comparison needs the original baseline.")
            report = create_report(business.service_id, data, evidence, diff)
        except InvalidSpec as exc:
            raise BusinessLimit(str(exc)) from None
        except DiffUnavailable:
            raise HTTPException(503, "Contract comparison unavailable.") from None
        request = BusinessRequest(service_id=business.service_id, technical_report_id=report.report_id)
        return store.assess(tenant_id, request, source="merged", pull=snapshot["pull"])[0]
