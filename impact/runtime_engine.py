from collections import Counter, defaultdict
from datetime import datetime, timedelta
from uuid import UUID

from .business_models import BusinessReport
from .business_store import BusinessConflict, BusinessLimit, BusinessNotFound
from .lifecycle_models import LifecycleRecord
from .models import HistoricalImpactReport, utc_timestamp
from .runtime_metrics import comparison, detect, error_budget, group_samples, health, metrics, windows
from .runtime_models import (
    Alert, Anomaly, Delivery, Deployment, Incident, IncidentInput, IncidentPatch, MetricsQuery, Scope, SECONDS,
)
from .runtime_store import RuntimeSession, Sample
from .rollups import compressed


def budget(session: RuntimeSession, end: datetime) -> dict:
    objectives = session.policy.objectives
    start = end - timedelta(seconds=SECONDS[objectives.window])
    count, failed, servers, p95, low, high, first, last = session.objective_counts(start, end)
    minimum = session.policy.min_samples
    return error_budget({
        "start": start, "end": end, "requests": count, "failed": failed, "successful": count - failed,
        "rate_5xx": servers / count if count else None, "p95_ms": p95,
        "success_rate": (count - failed) / count if count else None,
        "coverage": {"minimum_samples": minimum, "sufficient_samples": count >= minimum,
                     "min_sample_rate": low, "max_sample_rate": high, "first_at": first, "last_at": last},
    }, objectives)


def record_alert(session: RuntimeSession, condition: str, subject: str, severity: str, evidence: dict,
                 now: datetime, *, resolve=False) -> Alert | None:
    key = session.group_key(condition, "alert", subject)
    prior = session.records("alert", key=key, limit=1)
    alert = prior[0] if prior else None
    if resolve:
        if not alert or alert.status == "resolved":
            return alert
        alert.status = "resolved"
        event = "resolved"
    elif alert and alert.status != "resolved":
        if alert.severity == severity:
            return alert
        event = "severity_changed"
    else:
        if alert and now < alert.updated_at + timedelta(minutes=session.policy.cooldown_minutes):
            return None
        alert = Alert(condition=condition, subject=subject, severity=severity, evidence=evidence,
                      triggered_at=now, updated_at=now)
        event = "triggered"
    alert.updated_at, alert.severity, alert.evidence = now, severity, evidence
    session.save("alert", alert, now, key)
    for channel in session.policy.channels:
        note = Delivery(tenant_id=session.scope[0], service_id=session.scope[1], environment=session.scope[2],
                        alert_id=alert.alert_id, event=event, channel=channel,
                        status="delivered" if channel == "in_app" else "pending", updated_at=now,
                        message=f"{severity} · {condition} · {event}. Review the scoped runtime diagnostics.")
        session.save("delivery", note, now, str(alert.alert_id))
    return alert


def incidents_at(session: RuntimeSession, instant: datetime) -> list[Incident]:
    # An incident resolved later still affected the score at the requested time.
    stamp = utc_timestamp(instant)
    candidates = session.records("incident", active=True, until=stamp, limit=501)
    candidates.extend(session.records("incident", since=stamp, limit=501))
    if len(candidates) > 500:
        raise BusinessLimit("Too many incident records to reconstruct runtime health.")
    return [i for i in candidates if i.detected_at < instant and (not i.resolved_at or i.resolved_at >= instant)]


def evaluate(session: RuntimeSession, now: datetime) -> dict:
    policy = session.policy
    span = timedelta(seconds=SECONDS[policy.window])
    samples, _ = compressed(session, now-2*span, now, slots=2)
    if samples is None:
        samples = session.samples(now-2*span, now)
    before, after = windows(samples, now, policy.window)
    pair = comparison(before, after, now - span, now, policy)
    incidents = incidents_at(session, now)
    score = health(pair, policy, len(incidents))
    objectives = budget(session, now)
    anomalies = []
    scope = Scope(service_id=session.scope[1], environment=session.scope[2])
    for found in detect(before, after, now, policy, scope):
        metric = f"{found.metric}.{found.detection_method}"
        key = session.group_key(metric, found.group, found.subject)
        existing = session.records("anomaly", active=True, key=key, limit=1)
        if existing:
            old = existing[0]
            found.anomaly_id, found.status, found.started_at = old.anomaly_id, old.status, old.started_at
        session.save("anomaly", found, now, key)
        anomalies.append(found)
        record_alert(session, metric, f"{found.group}:{found.subject}", found.severity,
                     {"anomaly_id": str(found.anomaly_id), "observed": found.observed, "threshold": found.threshold}, now)

    observed = pair["observed"]
    if observed["coverage"]["sufficient_samples"]:
        for metric, value, threshold, breached in (
            ("high_5xx", observed["rate_5xx"], policy.objectives.max_5xx_rate,
             observed["rate_5xx"] > policy.objectives.max_5xx_rate),
            ("high_p95", observed["p95_ms"], policy.objectives.max_p95_ms, observed["p95_ms"] > policy.objectives.max_p95_ms),
            ("low_health", score["score"], policy.min_health, score["status"] == "degraded"),
        ):
            if breached:
                record_alert(session, metric, "service", "high", {"observed": value, "threshold": threshold,
                             "samples": sum(s.weight for s in after), "window": policy.window}, now)
    if objectives["exhausted"]:
        record_alert(session, "budget_exhausted", "service", "high", {
            "window": policy.objectives.window, "failed": objectives["observed"]["failed"],
            "allowed": objectives["allowed_failures"],
        }, now)
    hypothesis = None
    if anomalies:
        hypothesis = correlate_incident(session, anomalies, [], [], now)
    return {"metrics": pair, "health": score, "error_budget": objectives, "anomalies": anomalies,
            "incident_hypothesis": hypothesis, "active_alerts": session.records("alert", active=True)}


def deployment_comparison(session: RuntimeSession, deployment: Deployment, end: datetime) -> dict:
    span = timedelta(seconds=SECONDS[session.policy.window])
    at = deployment.deployed_at
    # Use the same elapsed duration on each side while a rollout is still recent.
    elapsed = max(timedelta(), min(span, end - at))
    samples, _ = compressed(session, at-2*elapsed, at+elapsed, slots=3)
    if samples is None:
        samples = session.samples(at - 2 * elapsed, at + elapsed)
    earlier = [s for s in samples if s.at < at - elapsed]
    before = [s for s in samples if at - elapsed <= s.at < at]
    after = [s for s in samples if s.at >= at]
    prior = comparison(earlier, before, at - elapsed, at, session.policy)
    pair = comparison(before, after, at, at + elapsed, session.policy)

    regressions = []
    if pair["comparable"] and deployment.status == "success":
        if pair["delta"]["rate_5xx"] >= session.policy.error_increase:
            regressions.append("rate_5xx")
        for key in ("p95_ms", "p99_ms"):
            if pair["delta"][key] >= max(1, pair["baseline"][key] * session.policy.latency_increase):
                regressions.append(key)
    # Evaluation may finish just after the rollout window. Match the measured interval.
    related = session.records("anomaly", since=utc_timestamp(at), until=utc_timestamp(at + elapsed + span), limit=500)
    related = [item for item in related if item.window_start < at + elapsed and item.last_detected_at > at]
    return {"deployment": deployment, **pair, "potential_regressions": regressions,
            "pre_health": health(prior, session.policy, len(incidents_at(session, at))),
            "post_health": health(pair, session.policy, len(incidents_at(session, at + elapsed))),
            "related_anomalies": [item.anomaly_id for item in related], "causation": "unverified"}


def technical_report(session: RuntimeSession, deployment: Deployment) -> HistoricalImpactReport | None:
    identifier = deployment.technical_report_id
    if not identifier:
        return None
    row = session.store._execute(session.conn, "SELECT report_json FROM impact_reports WHERE service_id = ? AND report_id = ?",
                                 (session.scope[1], str(identifier))).fetchone()
    if not row:
        raise BusinessNotFound
    report = HistoricalImpactReport.model_validate_json(row[0])
    if (report.environment or "legacy") != session.scope[2]:
        raise BusinessConflict("The contract report is for another environment.")
    if report.candidate_git_sha and report.candidate_git_sha != deployment.commit_sha:
        raise BusinessConflict("The contract report and deployment reference different commits.")
    return report


def correlate_incident(session: RuntimeSession, anomalies: list[Anomaly], routes: list[str],
                       consumers: list[str], now: datetime) -> dict:
    span = timedelta(seconds=SECONDS[session.policy.window])
    start = min((a.window_start for a in anomalies), default=now - span)
    end = max((a.last_detected_at for a in anomalies), default=now)
    samples = session.samples(start, end)
    subjects = defaultdict(set)
    for item in anomalies:
        subjects[item.group].add(item.subject)
    affected = []
    thresholds = {}
    for item in anomalies:
        if item.metric in ("p95_ms", "p99_ms"):
            key = (item.group, item.subject)
            thresholds[key] = min(thresholds.get(key, item.threshold), item.threshold)
    for sample in samples:
        matches = (not subjects or "service" in subjects or
                   any((getattr(sample, group) or "(unversioned)") in keys for group, keys in subjects.items()))
        if not matches or (routes and sample.route not in routes) or (consumers and sample.consumer not in consumers):
            continue
        if sample.failed or any(sample.duration >= thresholds.get(
            (group, "service" if group == "service" else getattr(sample, group) or "(unversioned)"), float("inf")
        ) for group in subjects):
            affected.append(sample)
    endpoints = {s.endpoint for s in affected} | subjects["endpoint"]
    consumers_seen = {s.consumer for s in affected if s.consumer} | set(consumers) | subjects["consumer"]
    customers = {s.customer for s in affected if s.customer} | subjects["customer"]
    paths = {s.route for s in affected} | set(routes) | {key.split(" ", 1)[1] for key in subjects["endpoint"]}
    releases = session.records("deployment", since=utc_timestamp(start - span), until=utc_timestamp(end),
                               status="success", limit=10)
    contract_changes = []
    report_ids = set()
    for deployment in releases:
        report = technical_report(session, deployment)
        if report:
            report_ids.add(report.report_id)
            for finding in report.findings:
                change = finding.change
                if f"{change.method} {change.path_template}" in endpoints or change.path_template in routes:
                    contract_changes.append({"report_id": str(report.report_id), "change_id": change.change_id,
                                             "endpoint": f"{change.method} {change.path_template}", "field": change.field_path})
    versions = {s.version for s in affected if s.version} | subjects["version"]
    lifecycle = []
    for (payload,) in session.execute(f"SELECT record_json FROM lifecycle_records WHERE {session.where} AND status <> 'active'"):
        record = LifecycleRecord.model_validate_json(payload)
        if (record.component.path_template in paths or
                (record.component.kind == "api_version" and record.component.api_version in versions)):
            lifecycle.append({"deprecation_id": str(record.deprecation_id), "status": record.effective_status(end.date())})
    billing = session.execute(f"""SELECT report_json FROM business_reports WHERE {session.where}
        AND created_at <= ? ORDER BY created_at DESC LIMIT 1""", utc_timestamp(now)).fetchone()
    exposure = None
    if billing:
        report = BusinessReport.model_validate_json(billing[0])
        exposure = {"business_report_id": str(report.report_id), "as_of": report.calculated_at.isoformat(),
                    "matches_deployed_contract": report.technical_report.report_id in report_ids,
                    "accounts": [{"customer_id": row.account.customer_id, "contract_exposure": row.exposure,
                                  "currency": row.account.billing_currency, "mrr": row.counted_mrr, "arr": row.counted_arr}
                                 for row in report.customers if row.account.customer_id in customers][:500]}
    return {
        "start": start.isoformat(), "end": end.isoformat(), "samples": len(samples),
        "affected_endpoints": sorted(endpoints)[:100], "routes": sorted(paths)[:100],
        "affected_consumers": sorted(consumers_seen)[:500], "affected_customers": sorted(customers)[:500],
        "consumer_count": len(consumers_seen), "customer_count": len(customers),
        "versions": sorted(versions),
        "total_mapped_customers": len({s.customer for s in samples if s.customer}),
        "deployments": [r.model_dump(mode="json") for r in releases], "contract_changes": contract_changes[:100],
        "lifecycle": lifecycle[:100], "business_context": exposure,
        "hypothesis": ("A successful deployment falls near this window. Compare its before and after metrics and inspect "
                       "the matching operations. Timing alone cannot establish causation." if releases else
                       "Check affected operations and consumer cohorts. No successful deployment is linked in this window."),
    }


def create_incident(session: RuntimeSession, request: IncidentInput, now: datetime) -> Incident:
    anomalies = [session.get("anomaly", identifier) for identifier in dict.fromkeys(request.anomaly_ids)]
    evidence = correlate_incident(session, anomalies, request.affected_endpoints, request.affected_consumers, now)
    data = request.model_dump()
    data.update(affected_endpoints=evidence["routes"], affected_consumers=evidence["affected_consumers"])
    incident = Incident(**data, tenant_id=session.scope[0], service_id=session.scope[1],
                        environment=session.scope[2], detected_at=now, updated_at=now, evidence=evidence)
    session.save("incident", incident, now)
    session.audit("incident_created", str(incident.incident_id))
    record_alert(session, "incident", str(incident.incident_id), incident.severity, {}, now)
    return incident


TRANSITIONS = {
    "detected": {"investigating", "identified", "resolved"},
    "investigating": {"identified", "monitoring", "resolved"},
    "identified": {"investigating", "monitoring", "resolved"},
    "monitoring": {"investigating", "identified", "resolved"},
    "resolved": {"closed"}, "closed": set(),
}


def update_incident(session: RuntimeSession, identifier: UUID, patch: IncidentPatch, now: datetime) -> Incident:
    incident = session.get("incident", identifier)
    status = patch.status or incident.status
    if incident.status == "closed" or (status != incident.status and status not in TRANSITIONS[incident.status]):
        raise BusinessConflict("Invalid incident transition.")
    if status == "resolved" and not (patch.resolution_notes or incident.resolution_notes):
        raise BusinessLimit("Human resolution requires notes.")
    if patch.resolution_notes and status != "resolved":
        raise BusinessLimit("Provide resolution notes when resolving the incident.")
    changed = patch.severity and incident.severity != patch.severity
    if status == "resolved":
        incident.resolved_at = incident.resolved_at or now
    incident.status, incident.updated_at = status, now
    incident.severity = patch.severity or incident.severity
    incident.summary = patch.summary or incident.summary
    incident.resolution_notes = patch.resolution_notes or incident.resolution_notes
    session.save("incident", incident, now)
    session.audit(f"incident_{status}", str(identifier))
    if status == "resolved" or (changed and status != "closed"):
        record_alert(session, "incident", str(identifier), incident.severity, {}, now, resolve=status == "resolved")
    return incident


def traffic_flow(samples: list[Sample], start: datetime, limit: int = 100) -> dict:
    """Show only measured account/operation pairs, never a Cartesian join of the panels."""
    pairs, failures = Counter(), Counter()
    total = 0
    for row in samples:
        if row.at < start:
            continue
        key = (row.customer, row.endpoint)
        pairs[key] += row.weight
        failures[key] += row.weight * int(row.failed)
        total += row.weight
    links = [
        {"customer": customer, "endpoint": endpoint, "requests": count, "failed": failures[customer, endpoint]}
        for (customer, endpoint), count in pairs.most_common(limit)
    ]
    return {"links": links, "omitted_requests": total - sum(link["requests"] for link in links)}


def timeline(samples: list[Sample], start: datetime, end: datetime, minimum: int) -> list[dict]:
    """Equal buckets across baseline and current window. Empty buckets remain unknown."""
    step = (end - start) / 20
    buckets = [[] for _ in range(20)]
    for row in samples:
        if start <= row.at < end:
            buckets[(row.at - start) // step].append(row)
    points = []
    for index, bucket in enumerate(buckets):
        at = start + step * index
        data = metrics(bucket, at, at + step, minimum)
        points.append({k: data[k] for k in ("start", "end", "requests", "p95_ms", "failed", "rate_5xx", "error_rate", "coverage")})
    return points


def diagnostics(session: RuntimeSession, query: MetricsQuery, end: datetime,
                samples: list[Sample] | None = None) -> dict:
    span = timedelta(seconds=SECONDS[query.window])
    start = end - span
    if samples is None and not any((query.path_template,query.method,query.api_version,query.consumer_id,query.customer_id)):
        samples, _ = compressed(session,start-span,end,slots=2)
    if samples is None:
        samples = session.samples(start - span, end, query)
    before, after = windows(samples, end, query.window)
    older, newer = group_samples(before, query.group_by), group_samples(after, query.group_by)
    keys = sorted(older.keys() | newer.keys())
    order = getattr(query, "sort", "name")
    if query.group_by == "endpoint" and order != "name":
        def rank(key):
            rows = newer.get(key, [])
            if order == "latency":
                return metrics(rows, start, end, 1)["p95_ms"] if rows else -1
            return sum(r.weight for r in rows if order != "failed" or r.failed)
        keys.sort(key=rank, reverse=True)
    if query.group_by == "service":
        keys = ["service"]
    incidents = incidents_at(session, end)
    anomalies = session.records("anomaly", since=utc_timestamp(start), until=utc_timestamp(end), limit=500)
    results = []
    for key in keys[query.offset:query.offset + query.limit]:
        current = newer.get(key, [])
        pair = comparison(older.get(key, []), current, start, end, session.policy)
        cohort = current or older.get(key, [])
        routes = {s.route for s in cohort}
        endpoints = {s.endpoint for s in cohort}
        consumers = {s.consumer for s in cohort if s.consumer}
        customers = {s.customer for s in cohort if s.customer}
        versions = {s.version or "(unversioned)" for s in cohort}
        service_wide = query.group_by == "service" and not any((
            query.path_template, query.consumer_id, query.customer_id, query.api_version, query.method,
        ))
        linked = []
        for item in incidents:
            if service_wide or (
                (not item.affected_endpoints or routes.intersection(item.affected_endpoints))
                and (not item.affected_consumers or consumers.intersection(item.affected_consumers))
            ):
                linked.append(item.incident_id)
        related = [a.anomaly_id for a in anomalies if service_wide or a.group == "service" or
                   (a.group == query.group_by and a.subject == key) or
                   (a.group == "version" and a.subject in versions) or
                   (a.group == "customer" and a.subject in customers) or
                   (a.group == "consumer" and a.subject in consumers) or
                   (a.group == "endpoint" and a.subject in endpoints)]
        results.append({"subject": key, **pair, "health": health(pair, session.policy, len(linked)),
                        "recent_anomaly_ids": related, "open_incident_ids": linked,
                        "slow_endpoints": sorted({s.endpoint for s in current
                                                  if s.duration > session.policy.objectives.max_p95_ms})[:100]})
    return {"group_by": query.group_by, "start": start, "end": end, "items": results,
            "total": len(keys), "next_offset": query.offset + query.limit if query.offset + query.limit < len(keys) else None}


def review_record(session: RuntimeSession, kind: str, identifier: UUID, status: str, now: datetime):
    item = session.get(kind, identifier)
    if item.status == status:
        return item
    if item.status == "resolved":
        raise BusinessConflict("The record has already been resolved.")
    if kind == "alert":
        if status == "resolved":
            if item.condition == "incident":
                raise BusinessConflict("Resolve the incident to resolve its alert.")
            item = record_alert(session, item.condition, item.subject, item.severity, item.evidence, now, resolve=True)
        else:
            item.status, item.updated_at = status, now
            session.save(kind, item, now)
    else:
        item.status = status
        session.save(kind, item, item.last_detected_at)
        if status == "resolved":
            record_alert(session, f"{item.metric}.{item.detection_method}", f"{item.group}:{item.subject}",
                         item.severity, {"anomaly_id": str(identifier)}, now, resolve=True)
    session.audit(f"{kind}_{status}", str(identifier))
    return item
