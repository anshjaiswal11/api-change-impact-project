from bisect import bisect_left, bisect_right
from itertools import accumulate
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from math import ceil

from .business_store import BusinessLimit
from .runtime_models import Anomaly, Group, Objectives, Policy, Scope, SECONDS, Window
from .runtime_store import Sample


def windows(samples: list[Sample], end: datetime, window: Window):
    start = end - timedelta(seconds=SECONDS[window])
    before = [s for s in samples if s.at < start]
    after = [s for s in samples if s.at >= start]
    return before, after


def group_samples(samples: list[Sample], group: Group) -> dict[str, list[Sample]]:
    groups = defaultdict(list)
    for sample in samples:
        key = "service" if group == "service" else getattr(sample, group)
        if key is None and group in ("consumer", "customer"):
            continue
        groups[key or "(unversioned)"].append(sample)
    if len(groups) > 10000:
        raise BusinessLimit("Narrow the runtime query to 10,000 groups or fewer.")
    return groups


def metrics(samples: list[Sample], start: datetime, end: datetime, minimum: int) -> dict:
    statuses, errors, histogram = Counter(), Counter(), Counter()
    for row in samples:
        histogram[row.duration] += row.weight
        errors[row.error] += row.weight
        if row.status is not None:
            statuses[row.status] += row.weight
    latencies = sorted(histogram)
    cumulative = [0, *accumulate(histogram[t] for t in latencies)]
    size = cumulative[-1]
    failures = [row for row in samples if row.failed]
    failed = sum(row.weight for row in failures)
    clients = sum(count for status, count in statuses.items() if 400 <= status < 500)
    servers = sum(count for status, count in statuses.items() if status >= 500)
    rates = {name: count / size if size else None for name, count in (
        ("success_rate", size - failed), ("error_rate", failed),
        ("rate_4xx", clients), ("rate_5xx", servers),
    )}
    distribution = {f"p{p}_ms": latencies[bisect_left(cumulative, ceil(p * size / 100)) - 1] if size else None for p in (50, 90, 95, 99)}
    return {
        "start": start, "end": end, "requests": size, "successful": size - failed, "failed": failed,
        "status_codes": dict(statuses), "timeouts": errors["timeout"], "connection_failures": errors["connection"],
        "application_errors": errors["application"], "errors_4xx": clients, "errors_5xx": servers, **rates,
        "latency_distribution": [
            {"upper_ms": high, "requests": cumulative[bisect_right(latencies, high)] - cumulative[bisect_right(latencies, low)]}
            for low, high in zip((-1, 50, 100, 250, 500, 1000), (50, 100, 250, 500, 1000, 2500))
        ] + [{"upper_ms": None, "requests": size - cumulative[bisect_right(latencies, 2500)]}],
        "average_ms": sum(r.total_ms if r.total_ms is not None else r.duration for r in samples)/size if size else None, "min_ms": min((r.fastest if r.fastest is not None else r.duration for r in samples), default=None),
        "max_ms": latencies[-1] if size else None, **distribution,
        "unique_consumers": len({s.consumer for s in samples if s.consumer}),
        "unique_customers": len({s.customer for s in samples if s.customer}),
        "affected_consumers": len({s.consumer for s in failures if s.consumer}),
        "affected_customers": len({s.customer for s in failures if s.customer}),
        "failed_endpoints": sorted({s.endpoint for s in failures})[:100],
        "last_success_at": max((s.at for s in samples if not s.failed), default=None),
        "last_failure_at": max((s.at for s in failures), default=None),
        "coverage": {
            "sufficient_samples": size >= minimum, "minimum_samples": minimum,
            "identified": sum(s.weight for s in samples if s.consumer is not None),
            "mapped": sum(s.weight for s in samples if s.customer is not None),
            "first_at": min((s.first or s.at for s in samples), default=None), "last_at": max((s.at for s in samples), default=None),
            "min_sample_rate": min((s.sampling for s in samples), default=None),
            "max_sample_rate": max((s.sampling for s in samples), default=None),
        },
    }


def comparison(before, after, start: datetime, end: datetime, policy: Policy) -> dict:
    previous = metrics(before, start - (end - start), start, policy.min_samples)
    current = metrics(after, start, end, policy.min_samples)
    comparable = all(row["coverage"]["sufficient_samples"] for row in (previous, current))
    delta = {name: current[name] - previous[name] if comparable else None
             for name in ("rate_5xx", "error_rate", "p95_ms", "p99_ms", "requests")}
    return {"baseline": previous, "observed": current, "comparable": comparable, "delta": delta}


def health(pair: dict, policy: Policy, incidents: int) -> dict:
    current, prior = pair["observed"], pair["baseline"]
    weights = policy.weights.model_dump()
    result = {"heuristic": True, "score": None, "status": "insufficient_data", "contributions": {},
              "weights": weights, "active_incidents": incidents}
    if not current["coverage"]["sufficient_samples"]:
        return result
    objective = policy.objectives
    stability = None
    if pair["comparable"] and comparable_sampling(current, prior):
        stability = max(0, 1 - abs(current["requests"] / prior["requests"] - 1))
    values = {
        "success": current["success_rate"],
        "server_errors": max(0, 1 - current["rate_5xx"] / max(0.001, objective.max_5xx_rate)),
        "p95": min(1, objective.max_p95_ms / max(0.001, current["p95_ms"])),
        "p99": min(1, objective.max_p99_ms / max(0.001, current["p99_ms"])),
        "traffic": stability,
        "incidents": 1 / (1 + incidents),
        "coverage": current["coverage"]["min_sample_rate"] * (1 if pair["comparable"] else 0.5),
    }
    available = sum(weights[name] for name, value in values.items() if value is not None)
    if not available:
        return result
    points = {name: round(100 * weights[name] * value / available, 4) if value is not None else None
              for name, value in values.items()}
    score = round(sum(value or 0 for value in points.values()), 2)
    result.update(score=score, status="degraded" if score < policy.min_health else "healthy", contributions=points)
    return result


def error_budget(observed: dict, objectives: Objectives) -> dict:
    allowed = (1 - Decimal(str(objectives.availability))) * observed["requests"]
    used = observed["failed"]
    sufficient = observed["coverage"]["sufficient_samples"]
    breaches = []
    if sufficient:
        if used > allowed:
            breaches.append("availability")
        if observed["p95_ms"] > objectives.max_p95_ms:
            breaches.append("p95_ms")
        if observed["rate_5xx"] > objectives.max_5xx_rate:
            breaches.append("rate_5xx")
    return {
        "objectives": objectives, "observed": observed, "sla_compliance": "unassessed",
        "allowed_failures": float(allowed), "remaining": float(allowed - used),
        "consumed_fraction": float(used / allowed) if allowed else None,
        "exhausted": (used >= allowed and used > 0) if sufficient else None,
        "breaches": breaches if sufficient else None,
    }


def comparable_sampling(current, baseline):
    rates = {row["coverage"][key] for row in (current, baseline) for key in ("min_sample_rate", "max_sample_rate")}
    return len(rates - {None}) == 1


def detect(before: list[Sample], after: list[Sample], end: datetime, policy: Policy, scope: Scope) -> list[Anomaly]:
    span = timedelta(seconds=SECONDS[policy.window])
    start = end - span
    findings = []

    def flag(group, subject, metric, current, previous, threshold, *, peers=False):
        observed, baseline = current[metric], previous[metric]
        if metric == "requests":
            size = abs(observed - baseline) / baseline / policy.traffic_change
        else:
            size = (observed - baseline) / max(threshold - baseline, 1e-9)
        severity = "critical" if size >= 4 else "high" if size >= 2 else "medium" if size >= 1.25 else "low"
        findings.append(Anomaly(
            service_id=scope.service_id, environment=scope.environment, group=group, subject=subject,
            metric=metric, observed=observed, baseline=baseline, threshold=threshold,
            severity=severity, started_at=start, last_detected_at=end, window_start=start,
            baseline_start=start if peers else start - span, samples=current["requests"],
            baseline_samples=previous["requests"], detection_method="peer_comparison" if peers else "previous_window",
        ))
        if len(findings) > 500:
            raise BusinessLimit("Narrow the scope or increase thresholds before evaluating over 500 anomalies.")

    def distribution(rows):
        totals = Counter()
        for row in rows:
            totals[row.duration] += row.weight
        times = sorted(totals)
        return times, [0, *accumulate(totals[t] for t in times)]

    durations, cumulative = distribution(after)
    total_failed = sum(s.weight for s in after if s.failed)
    for group in ("service", "endpoint", "version", "consumer", "customer"):
        older, newer = group_samples(before, group), group_samples(after, group)
        for subject in sorted(older.keys() | newer.keys()):
            prior, recent = older.get(subject, []), newer.get(subject, [])
            new_size = sum(row.weight for row in recent)
            old_size = sum(row.weight for row in prior)
            enough = new_size >= policy.min_samples
            history = old_size >= policy.min_samples
            if not enough and not history:
                continue
            current = metrics(recent, start, end, policy.min_samples)
            baseline = metrics(prior, start - span, start, policy.min_samples)
            if history and comparable_sampling(current, baseline):
                difference = new_size - old_size
                if abs(difference) >= policy.traffic_change * old_size:
                    direction = 1 if difference > 0 else -1
                    flag(group, subject, "requests", current, baseline, old_size * (1 + direction * policy.traffic_change))
            if not enough:
                continue
            if history:
                for metric in ("rate_5xx", "p95_ms", "p99_ms"):
                    value = baseline[metric]
                    threshold = (value + policy.error_increase if metric == "rate_5xx"
                                 else max(1, value * (1 + policy.latency_increase)))
                    if current[metric] >= threshold:
                        flag(group, subject, metric, current, baseline, threshold)
            if group in ("consumer", "customer") and cumulative[-1] - new_size >= policy.min_samples:
                # Compare with other requests in the same window, excluding this cohort.
                count = cumulative[-1] - new_size
                cohort, excluded = distribution(recent)
                # Rank in the service distribution minus rank in the excluded cohort.
                rank = ceil(0.95 * count)
                lo, hi = 0, len(durations) - 1
                while lo < hi:
                    mid = (lo + hi) // 2
                    value = durations[mid]
                    if cumulative[bisect_right(durations, value)] - excluded[bisect_right(cohort, value)] < rank:
                        lo = mid + 1
                    else:
                        hi = mid
                peer = {"requests": count, "error_rate": (total_failed - current["failed"]) / count,
                        "p95_ms": durations[lo]}
                if current["error_rate"] >= peer["error_rate"] + policy.error_increase:
                    flag(group, subject, "error_rate", current, peer, peer["error_rate"] + policy.error_increase, peers=True)
                threshold = max(1, peer["p95_ms"] * (1 + policy.latency_increase))
                if current["p95_ms"] >= threshold:
                    flag(group, subject, "p95_ms", current, peer, threshold, peers=True)
    return findings
