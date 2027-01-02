"""Bounded, read-only investigations on the runtime store's tenant snapshot."""

import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta

from .business_store import BusinessLimit
from .runtime_metrics import comparable_sampling, comparison, group_samples, windows
from .runtime_models import IssueQuery, MetricsQuery, SECONDS
from .runtime_store import RuntimeSession, Sample


def _group(row: Sample) -> tuple:
    meta = row.diagnostics
    cause = row.error or f"http_{row.status}"
    return (row.endpoint, row.version, cause, row.status, meta.fingerprint if meta else None)


def _scope(row: Sample) -> tuple:
    return row.consumer, row.endpoint, row.version


def _problem(key, rows, previous, successes, totals, prior_totals, minimum):
    operation, version, cause, status, fingerprint = key
    latest = {}
    for row in rows:
        if row.consumer:
            latest[_scope(row)] = max(row.at, latest.get(_scope(row), row.at))
    # A subsequent 2xx on a different version, route or other consumer is not recovery evidence.
    followed = sum(successes.get(k, at) > at for k, at in latest.items())
    current_n, prior_n = totals[key[:2]], prior_totals[key[:2]]
    accounts = sorted({r.customer for r in rows if r.customer})
    return dict(operation=operation, api_version=version, category=cause, status_code=status,
                fingerprint=fingerprint, exception=rows[0].diagnostics.exception if fingerprint else None,
                failures=sum(r.weight for r in rows), previous_failures=previous[key], requests=current_n, previous_requests=prior_n,
                first_seen=min(r.first or r.at for r in rows), last_seen=max(r.at for r in rows),
                absent_from_previous_window=not previous[key] if prior_n >= minimum else None,
                consumers_with_later_success=followed, consumers_without_later_success=len(latest) - followed,
                unattributed_failures=sum(r.weight for r in rows if not r.consumer),
                affected_accounts=len(accounts), accounts=accounts[:20])


def _dependency_rows(samples: list[Sample], minimum: int) -> list[dict]:
    # Keep one outcome per parent request and alias, even if the client retried it.
    groups = defaultdict(Counter)
    customers = defaultdict(set)
    for row in samples:
        if not row.diagnostics or not row.diagnostics.tracking:
            continue
        calls = defaultdict(list)
        for call in row.diagnostics.dependencies:
            calls[call.alias].append(call)
        for name, attempts in calls.items():
            key = (row.endpoint, row.version, name)
            stats = groups[key]
            if len(groups) > 10000:
                raise BusinessLimit("Narrow the query to 10,000 dependency groups or fewer.")
            stats["calls"] += len(attempts)
            failed = sum(c.error is not None or c.status_code >= 400 for c in attempts)
            stats["failed_calls"] += failed
            if row.diagnostics.omitted_calls:
                stats["incomplete"] += 1
                continue
            cohort = "with_errors" if failed else "without_errors"
            stats[cohort] += 1
            stats[cohort + "_failed"] += int(row.failed)
            if failed and row.failed and row.customer:
                customers[key].add(row.customer)
    result = []
    for key, c in groups.items():
        bad, good = c["with_errors"], c["without_errors"]
        ids = sorted(customers[key])
        result.append(dict(operation=key[0], api_version=key[1], dependency=key[2], calls=c["calls"],
                           failed_calls=c["failed_calls"], incomplete_requests=c["incomplete"],
                           with_errors=bad, without_errors=good, co_failures=c["with_errors_failed"],
                           failed_without_errors=c["without_errors_failed"],
                           failure_rate_with_errors=c["with_errors_failed"]/bad if bad else None,
                           failure_rate_without_errors=c["without_errors_failed"]/good if good else None,
                           sufficient_samples=min(bad, good) >= minimum, affected_accounts=len(ids), accounts=ids[:20]))
    return sorted(result, key=lambda r: (-r["co_failures"], -r["calls"], r["operation"],
                                         r["api_version"] or "", r["dependency"]))


def _samples(session: RuntimeSession, query: MetricsQuery, end: datetime):
    span = timedelta(seconds=SECONDS[query.window])
    start = end - span
    samples = None
    if isinstance(query, IssueQuery) and not any((query.path_template,query.method,query.api_version,query.consumer_id,query.customer_id)):
        from .rollups import compressed
        samples, _ = compressed(session,start-span,end,issues=True)
    if samples is None:
        samples = session.samples(start - span, end, query, diagnostics=True)
    before, after = windows(samples, end, query.window)
    return before, after, start


def _problems(before, after, minimum, query: MetricsQuery, start: datetime, end: datetime):
    previous, totals, prior_totals = Counter(), Counter(), Counter()
    for r in before:
        prior_totals[r.endpoint,r.version] += r.weight
        if r.failed:
            previous[_group(r)] += r.weight
    for r in after:
        totals[r.endpoint,r.version] += r.weight
    failures, successes = defaultdict(list), {}
    for row in after:
        if row.failed:
            failures[_group(row)].append(row)
        elif row.consumer and 200 <= row.status < 300 and row.diagnostics_route_known:
            successes[_scope(row)] = max(row.at, successes.get(_scope(row), row.at))
    if len(failures) > 10000:
        raise BusinessLimit("Narrow the query to 10,000 failure groups or fewer.")
    issues = sorted(failures, key=lambda k: (-sum(r.weight for r in failures[k]), str(k)))
    page = slice(query.offset, query.offset + query.limit)
    if not isinstance(query, IssueQuery):
        return [_problem(k, failures[k], previous, successes, totals, prior_totals, minimum)
                for k in issues[page]], len(issues)

    # Filter and rank across all groups before pagination. Only aggregate detail for the visible page.
    rates = defaultdict(set)
    for row in before + after:
        rates[row.endpoint, row.version].add(row.sampling)
    term = query.search.casefold().strip()
    matches = []
    for key in issues:
        rows = failures[key]
        problem = _problem(key, rows, previous, successes, totals, prior_totals, minimum)
        if len(rates[key[:2]]) > 1:
            problem["absent_from_previous_window"] = None
        client = 400 <= (key[3] or 0) < 500
        if query.category == "client" and not client or query.category == "server" and client:
            continue
        if query.category == "new" and not problem["absent_from_previous_window"]:
            continue
        if query.category == "unrecovered" and not problem["consumers_without_later_success"]:
            continue
        if term and term not in " ".join(str(v) for v in (*key, problem["exception"]) if v is not None).casefold():
            continue
        matches.append((key, problem))
    if query.sort != "events":
        field = "affected_accounts" if query.sort == "customers" else "last_seen"
        matches.sort(key=lambda item: item[1][field], reverse=True)
    result = []
    for key, item in matches[page]:
        buckets = [0] * 10
        upstream = Counter()
        for row in failures[key]:
            buckets[min(9, int(10 * ((row.at - start) / (end - start))))] += row.weight
            if row.diagnostics and row.diagnostics.tracking:
                upstream.update({c.alias:row.weight for c in row.diagnostics.dependencies if c.error or (c.status_code or 0) >= 400})
        result.append(dict(item, occurrences=buckets, upstream_failures=[
            {"alias": alias, "requests": count} for alias, count in upstream.most_common(5)]))
    return result, len(matches)


def issue_inbox(session: RuntimeSession, query: IssueQuery, end: datetime) -> dict:
    before, after, start = _samples(session, query, end)
    items, total = _problems(before, after, session.policy.min_samples, query, start, end)
    stop = query.offset + query.limit
    return dict(items=items, total=total, start=start, end=end, requests=sum(r.weight for r in after),
                next_offset=stop if stop < total else None)


def investigate(session: RuntimeSession, query: MetricsQuery, end: datetime) -> dict:
    before, after, start = _samples(session, query, end)
    span = end - start
    minimum = session.policy.min_samples
    page = slice(query.offset, query.offset + query.limit)
    problems, total_problems = _problems(before, after, minimum, query, start, end)
    dependency = _dependency_rows(after, minimum)
    prior = group_samples(before, "endpoint")
    current = group_samples(after, "endpoint")
    operations = sorted(current.keys() | prior.keys(), key=lambda k: (-len(current.get(k, ())), k))
    inventory = []
    for op in operations[page]:
        old, new = prior.get(op, []), current.get(op, [])
        pair = comparison(old, new, start, end, session.policy)
        measured = pair["observed"]
        comparable = pair["comparable"] and comparable_sampling(measured, pair["baseline"])
        inventory.append(dict(operation=op, requests=len(new), previous_requests=len(old),
                              state="new_to_window" if not old else "active" if new else "not_seen",
                              failed=measured["failed"], p95_ms=measured["p95_ms"],
                              customers=measured["unique_customers"], status_codes=measured["status_codes"],
                              error_rate_change=pair["delta"]["error_rate"] if comparable else None,
                              p95_change_ms=pair["delta"]["p95_ms"] if comparable else None))
    # First observed success in this window is not the customer's historical activation time.
    first, success = {}, {}
    for r in after:
        if not r.consumer:
            continue
        first[r.consumer] = min(first.get(r.consumer, r.at), r.at)
        if not r.failed and 200 <= r.status < 300:
            success[r.consumer] = min(success.get(r.consumer, r.at), r.at)
    delays = sorted((at-first[k]).total_seconds() for k, at in success.items())
    n = len(delays)
    return dict(service_id=query.service_id, environment=query.environment, start=start, end=end,
                previous_start=start-span, retained_from=session.since(start-span), minimum_samples=minimum,
                coverage=dict(requests=len(after), mapped=sum(bool(r.customer) for r in after),
                              sampled=sum(r.sampling < 1 for r in after),
                              templates=sum(r.diagnostics_route_known for r in after),
                              dependencies_enabled=sum(bool(r.diagnostics and r.diagnostics.tracking) for r in after),
                              omitted_calls=sum(r.diagnostics.omitted_calls for r in after if r.diagnostics)),
                activation=dict(identified=len(first), with_success=n, without_success=len(first)-n,
                                median_seconds_to_success=(delays[n//2]+delays[(n-1)//2])/2 if n else None,
                                auth_failures=sum(r.status in (401, 403) for r in after),
                                validation_responses=sum(r.status in (400, 422) for r in after)),
                operations=inventory, problems=problems, dependencies=dependency[page],
                total_operations=len(operations), total_problems=total_problems, total_dependencies=len(dependency),
                next_offset=page.stop if max(total_problems, len(operations), len(dependency)) > page.stop else None,
                interpretation="Observed samples only. Co-failures do not establish cause. Later success does not prove resolution.")


def observed_contract(session: RuntimeSession, query: MetricsQuery, end: datetime) -> dict:
    rows = session.samples(end - timedelta(seconds=SECONDS[query.window]), end, query, diagnostics=True)
    paths = {}
    skipped = 0
    shape = {}
    for row in sorted(rows, key=lambda r: r.endpoint):
        path = row.route
        if (not row.diagnostics_route_known or row.status is None or row.method not in
                {"GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD", "TRACE"} or
                not re.fullmatch(r"/(?:[a-zA-Z0-9_./~-]|\{[a-zA-Z_][a-zA-Z0-9_]*\})*", path)):
            skipped += 1
            continue
        signature = re.sub(r"\{[^}]+\}", "{}", path)
        if shape.setdefault(signature, path) != path:
            skipped += 1
            continue
        entry = paths.setdefault(path, {})
        if len(paths) > 1000:
            raise BusinessLimit("Filter the draft to 1,000 observed paths or fewer.")
        if "parameters" not in entry and "{" in path:
            entry["parameters"] = [{"name": name, "in": "path", "required": True, "schema": {"type": "string"}}
                                   for name in sorted(set(re.findall(r"\{([^}]+)\}", path)))]
        responses = entry.setdefault(row.method.lower(), {"responses": {}})["responses"]
        responses[str(row.status)] = {"description": "Observed HTTP status"}
    return {"openapi": "3.0.3", "info": {"title": "Observed API draft", "version": "0.0.0",
            "description": "Observed routes and statuses only. Review path types and add schemas before use."},
            "paths": paths, "x-specferry-skipped-observations": skipped}
