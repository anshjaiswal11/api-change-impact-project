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
    comparison_reason: str = Field(default="", max_length=240)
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


# A clean measurement is never itself a reason to choose a control.
MIN_EVALUATED = 20
MIN_SPAN = 15
MAX_IDLE = timedelta(minutes=10)


def _assessment(report, snapshot, operation=None):
    owners = mapping(report)
    integrations = defaultdict(set)
    for consumer, account in owners.items():
        integrations[account].add(consumer)

    def matches(method, path):
        return operation is None or operation == (method, path)

    ids = {f.change.change_id for f in report.breaking_findings if matches(f.change.method, f.change.path_template)}
    exposure, confirmed, stale, violations = set(), set(), set(), set()
    for item in report.customers:
        account = item.account.customer_id
        for evidence in item.evidence:
            if evidence.change_id not in ids:
                continue
            if evidence.exposure in {"observed", "confirmed"}:
                exposure.add(account)
            if evidence.exposure == "confirmed":
                confirmed.add(account)
            if evidence.consumer.confirmation_freshness == "stale":
                stale.add(account)
    coverage = []
    qualified = set()
    # Evaluate bundles independently. A request may have been evaluated in several.
    for sample in [snapshot.get("validation"), *snapshot.get("other_validations", [])]:
        if not sample:
            continue
        bundle = sample["bundle"]
        if not matches(bundle["method"], bundle["path_template"]):
            continue
        local_ids = {f.change.change_id for f in report.breaking_findings
                     if (f.change.method, f.change.path_template) == (bundle["method"], bundle["path_template"])}
        complete = bool(local_ids) and local_ids <= {r["change_id"] for r in bundle["rules"]}
        complete = complete and report.technical_report.analysis_status == "complete"
        active = report.calculated_at < datetime.fromisoformat(bundle["expires_at"])
        interrupted = any(sample["counts"][k] for k in ("missing_identity", "dropped"))
        rejected = snapshot.get("last_quota_rejection")
        if rejected and rejected >= int(datetime.fromisoformat(bundle["issued_at"]).timestamp()):
            interrupted = True
        rows = {}
        for account, consumers in integrations.items():
            counts = Counter()
            missing = []
            for consumer in sorted(consumers):
                c = sample["consumers"].get(consumer, {})
                counts.update({k:v for k,v in c.items() if k != "by_rule"})
                last = sample.get("last_evaluated", {}).get(consumer)
                if (c.get("baseline_valid", 0) < MIN_EVALUATED
                        or sample.get("measured_minutes", {}).get(consumer, 0) < MIN_SPAN
                        or not last or report.calculated_at - datetime.fromisoformat(last) > MAX_IDLE
                        or any(c.get(k) for k in ("preexisting","unsupported","skipped_body","dropped","sampled_out"))):
                    missing.append(consumer)
            sufficient = active and complete and not interrupted and not missing and bundle["sample_rate"] == 1
            if counts["would_fail"]:
                violations.add(account)
            elif sufficient:
                qualified.add(account)
            rows[account] = dict(evaluated=counts["baseline_valid"], violations=counts["would_fail"],
                                 skipped=counts["skipped_body"] + counts["unsupported"] + counts["preexisting"],
                                 sampled_out=counts["sampled_out"], dropped=counts["dropped"],
                                 missing_integrations=missing, sufficient=sufficient)
        coverage.append(dict(bundle_id=bundle["bundle_id"], method=bundle["method"],
                             path_template=bundle["path_template"], accounts=rows,
                             complete=complete, active=active, interrupted=interrupted))
    # One clean operation cannot qualify an entire multi-operation release.
    operations = {(f.change.method, f.change.path_template) for f in report.breaking_findings
                  if matches(f.change.method, f.change.path_template)}
    if len(operations)>1:
        qualified = {a for a in qualified if operations <= {
            (group["method"],group["path_template"]) for group in coverage if group["accounts"][a]["sufficient"]}}
    eligible = qualified - confirmed - violations - stale
    # Keep exposure and every failure visible until there is an explicit release decision.
    flagged = exposure | confirmed | violations | stale
    labels = {a: ("would_fail" if a in violations else "confirmed_dependency" if a in confirmed else
                  "stale_confirmation" if a in stale else "clean_sample" if a in eligible else
                  "insufficient_sample") for a in integrations}
    return dict(coverage=coverage, evidence_labels=labels, comparison_eligible=sorted(eligible),
                field_exposure=sorted(exposure), confirmed_dependencies=sorted(confirmed),
                stale_confirmations=sorted(stale), measured_violations=sorted(violations),
                predicted=sorted(flagged), comparison=[],
                sample_policy=dict(minimum_per_integration=MIN_EVALUATED, minimum_span_minutes=MIN_SPAN,
                                   maximum_idle_minutes=10, required_sample_rate=1))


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
    assessment = _assessment(report, snapshot, pair)
    predicted = set(assessment["predicted"])
    owners = mapping(report)
    declared = set(data.comparison_accounts)
    allowed = set(assessment["comparison_eligible"])
    if not assessment["coverage"] and tech.analysis_status == "complete":
        # Outside the evaluated population a reviewer must attest a separate control.
        allowed = set(owners.values()) - predicted
    if declared - allowed or (declared and not data.comparison_reason.strip()):
        raise BusinessLimit("Use only fully covered partners and give a comparison reason.")
    controls = declared
    predicted -= controls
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
        comparison_reason=data.comparison_reason,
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
        assessment = _assessment(business, snapshot)
        predicted = set(assessment["predicted"])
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
        from .validation import compile_rule

        supported = []
        for finding in business.breaking_findings:
            try:
                supported.append(compile_rule(finding.change).change_id)
            except BusinessLimit:
                continue  # Only offer constraints the collector can actually execute.
        return dict(
            supported_rule_ids=supported,
            business=business,
            **snapshot,
            **assessment,
            resolved_fraction=(sum(v != "unresolved" for v in labels.values()) / len(labels) if labels else None),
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
        predicted = _assessment(business, snapshot)["predicted"]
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
