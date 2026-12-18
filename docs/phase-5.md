# Phase 5 runtime health and customer diagnostics

## What changed

The original collectors observed selected successful JSON fields. They could not supply an error denominator, duration, or an outage timeline. The new middleware observes outcomes separately, including anonymous requests on approved operations. Field exposure still needs field evidence. A runtime request cannot confirm a dependency.

The implementation follows this path.

1. The FastAPI and Express collectors buffer sampled metadata and retry batches outside request handling.
2. `impact/runtime_store.py` uses the existing database, service locks and credentials. `impact/models.py` validates events. `impact/runtime_models.py` defines policies, anomaly, incident, deployment and delivery records.
3. `impact/runtime_metrics.py` computes exact sample distributions, baseline comparisons, health and budgets. `impact/runtime_engine.py` connects anomalies to existing reports and deployment records.
4. `impact/runtime_api.py` adds a private JSON dashboard and management operations to the Phase 3 tenant router. `impact/runtime_notify.py` supplies a signed webhook and an adapter interface. Phase 4's delivery error handling is shared.
5. A trusted scheduled job evaluates each configured service. Operators decide which findings belong together and when recovery is confirmed.

This branch includes Phase 4. Migration 6 expects the earlier revisions, including the tenant assignments and lifecycle tables. Customer mapping, business reports, deployment events and lifecycle records are optional context. Each missing source limits the hypothesis. No new broker, external analytics database or hosted provider is required.

## Migrate and start

Back up the target database. Rehearse on an isolated copy first. Use Python 3.11+, Node for the Express tests, and oasdiff 1.45.0 on PATH or set `OASDIFF_BIN`. Set `API_IMPACT_TOKEN` from a secret store. Use `API_IMPACT_DATABASE_URL` for PostgreSQL and `API_IMPACT_DB` for a local SQLite path. Keep the migration and server pointed at the same database, including when other platform database variables are present.

```sh
python -m pip install -r requirements-dev.txt
python -m impact.migrate
python -m uvicorn impact.api:create_app --factory --host 127.0.0.1 --port 8000 --no-access-log
```

For an explicit SQLite path use `python -m impact.migrate --sqlite-path data/evidence.sqlite3`. Expect revision 6. Migration 6 adds `runtime_events` with time, route and consumer indexes, `runtime_ingestion_limits` for the shared service quota, `runtime_policies` for scoped settings and retention cutoffs, and `runtime_records` for validated operational records. The latter uses recent and group indexes and a partial unique index for open alert and anomaly groups. Existing observations, customer mappings and reports remain intact. Earlier binaries reject newer migration histories. For rollback stop collectors and jobs, preserve the revision 6 database and restore the pre-upgrade backup separately before switching the older server over. Reconcile intervening writes before cutover. Never edit the migration ledger by hand.

Use the existing [service onboarding](../README.md#onboard-a-customer) and [tenant provisioning](phase-3.md) procedures. Bind the globally unique service to its tenant before enabling monitoring. Match consumer IDs and environment to the Phase 3 mapping. Reader credentials see all accounts in their tenant. These are internal operator endpoints. Do not give downstream customers tenant tokens.

## Collect metadata

`POST /v1/services/{service_id}/telemetry` accepts a service ingestion bearer token. The existing trusted operator also has ingestion rights. The collector credential cannot read runtime records or modify configuration. Send 1–500 events per batch, at most 4 MiB per request. A synthetic example follows. Generate a new UUID and current timestamp for every new observation.

```json
{"events":[{
  "event_id":"7d97ba6d-6271-46df-9fc8-6920d0125368",
  "service_id":"orders","environment":"production","consumer_id":"acct_a",
  "method":"GET","path_template":"/orders/{id}","api_version":"v2",
  "observed_at":"2026-12-17T10:04:00Z","status_code":503,
  "duration_ms":900,"sample_rate":1.0
}]}
```

Supply a status (100–599) or a failure category (`timeout`, `connection` or `application`). Both may be present. Duration is finite and between 0 and 86,400,000 ms. Consumer, version and body service ID are optional. The service must match the URL when supplied. Use an ISO timestamp with offset. Clock skew above two minutes into the future is rejected. The default sampling probability is 1. An identical retry counts toward `duplicates`. Conflicting IDs within a service reject the entire batch (409). Success returns `inserted` and `duplicates`. Other failures include 401/403 credentials, 404 scope, 413 size, 422 validation or analysis limits and 429 quota. The database permits 600 committed ingestion batches per service per UTC minute. Also rate-limit at the edge before body parsing, especially invalid requests and expensive tenant analyses.

### FastAPI

```python
import os
from contextlib import asynccontextmanager
from fastapi import FastAPI
from impact.collector import FastAPICollector

collector = FastAPICollector(
    impact_url=os.environ["API_IMPACT_URL"], service_id="orders",
    ingest_token=os.environ["API_IMPACT_INGEST_TOKEN"], rules={},
    environment="production", api_version="v2", sample_rate=1.0,
    runtime_routes=[("GET", "/orders/{id}")],
)

@asynccontextmanager
async def lifespan(app):
    async with collector.run():
        yield

app = FastAPI(lifespan=lifespan)
app.add_middleware(collector.runtime_middleware)
```

For an existing collector, retain its field rules and lifespan. Set `request.state.api_impact_consumer_id` from authentication to a stable pseudonym. Never use a bearer token, customer name, or raw email. Without a valid opaque ID the request is anonymous. The ASGI middleware uses the matched route and a monotonic clock through the last response body, preserving application exceptions. An unhandled application failure before response start is recorded as an inferred 500. A timeout or connection exception can have no status. Native background work after the final body is excluded from duration.

### Express

```js
const { observeRuntime } = require('./apiImpact');
const runtime = observeRuntime({
  path: '/orders/{id}', method: 'GET', environment: 'production',
  apiVersion: 'v2', impactUrl: process.env.API_IMPACT_URL, sampleRate: 1,
  accountId: req => req.user?.accountId,
});
app.get('/orders/:id', runtime, authenticate, getOrder);
```

Use the existing `@vercel/functions` dependency and set `API_IMPACT_SERVICE_ID`, `API_IMPACT_INGEST_TOKEN` and a private `API_IMPACT_IDENTITY_KEY`. The callback must return a trusted account string. The collector applies the existing keyed pseudonym function. Mount once on each approved route. It measures from middleware entry until finish, timeout or premature close. HTTP errors alone do not establish their root cause. Requests rejected before instrumentation and connections that never reach the app remain invisible.

Both exporters require HTTPS outside loopback for runtime use. Their default queue limit is 1,024 per stream or middleware instance. They batch up to 50 events, retry transient failures with short backoff and drop excess work. Queue delivery is best effort. Watch `collector.stats()` (runtime-prefixed counters) or `runtime.stats()` for queued, delivered and dropped events. FastAPI allows five seconds to drain. Stop accepting Express requests and call `await runtime.close()` at shutdown. A frozen or terminated process can lose events. Never pass concrete URLs, queries, request or response payloads, sensitive identifiers, or credentials to the event API. The service validates syntax but cannot infer whether a caller substituted an actual ID in a path.

## Runtime API

Use `/v3/tenants/{tenant_id}/runtime` followed by a route below. Always supply `?service_id=orders&environment=production` or the matching service and environment. Environment defaults to production. Readers and admins can GET. Mutations require a tenant admin. Scoped records use the tenant, bound service and environment together. Responses use `Cache-Control: no-store`. Sensitive mutations append a tenant audit entry. The app's `/docs` describes request models.

| Method and suffix | Purpose |
| --- | --- |
| GET `/dashboard` | Service, first ten endpoints, customers and versions, up to 20 active anomalies and incidents, three recent deployments and SLO. |
| GET `/metrics` or `/health` | Current and previous metrics with deltas, health contributions, linked anomaly and open incident IDs. |
| GET `/metrics/endpoints`, `/metrics/consumers`, `/metrics/customers` | The same analysis grouped by the indicated dimension. |
| GET, PUT `/policy` | Read or replace the entire policy. Read first because omitted settings take defaults. |
| GET, POST `/slo` and GET `/slo/error-budget` | Read or replace the objective and inspect the observed budget. |
| POST `/evaluate` or `/alerts` | Persist detections and grouped alerts and return an incident hypothesis when anomalies exist. |
| GET `/anomalies`, GET or PATCH `/anomalies/{id}` | Review detections, acknowledge or resolve. |
| GET, POST `/incidents`, GET or PATCH `/incidents/{id}` | Create from a summary, severity and optional anomaly IDs, route templates or consumer IDs. Update severity, summary or status. |
| POST `/incidents/{id}/resolve` | Provide `resolution_notes` after checking recovery. |
| GET, POST `/deployments`, GET `/deployments/{id}` | Record a release and inspect its before and after windows. |
| GET `/alerts`, PATCH `/alerts/{id}` | Review, acknowledge or resolve. Resolve the incident itself for incident alerts. |
| GET `/deliveries`, POST `/deliveries/{id}/retry` | Filter by `alert_id` or status, attempt an external delivery. |
| DELETE `/telemetry` | Remove up to 10,000 expired samples. Repeat until fewer are deleted. |

Use `limit` (1–100, default 25), `offset` and returned `next_offset` for lists. Operational lists accept `status`. Metrics also accept `group_by` (service, endpoint, method, version, consumer, customer), `method`, `path_template`, `consumer_id`, `customer_id`, `api_version`, `window` and historical `end`. URL-encode timestamps and templates. A service and environment are fixed per query. Compare environments using separate calls. Anonymous events count toward service totals. Consumer and customer groups require the relevant identifier. Mapping changes affect later queries, including historical ones. Saved incident evidence retains the original snapshot.

```sh
root="$API_IMPACT_RUNTIME_URL/v3/tenants/$API_IMPACT_TENANT/runtime"
scope="service_id=orders&environment=production"
curl -fsS -H "Authorization: Bearer $READER" "$root/metrics/customers?$scope&window=15m"
curl -fsS -H "Authorization: Bearer $ADMIN" -X POST "$root/evaluate?$scope"
curl -fsS -H "Authorization: Bearer $ADMIN" -H 'Content-Type: application/json' \
  -d '{"severity":"high","summary":"Investigate rising order errors","affected_endpoints":["/orders/{id}"]}' \
  "$root/incidents?$scope"
```

## Interpretation

Each metric window is half-open in UTC, ending at the requested time or now. Supported widths are 1m, 5m, 15m, 1h, 24h and 7d. The baseline immediately precedes the window. Durations use exact nearest rank on retained observations, selecting sorted item `ceil(p × count)` using one-based ranks. The SLO query computes p95 in SQL. Other queries sort bounded sample sets in memory. Counts are sampled observations without extrapolation. A request fails on any reported error, missing status or HTTP status ≥400. A 503 with an application error counts as one failure. 4xx and 5xx rates use all observed requests as denominator. Failure counts by consumer and customer exclude anonymous and unmapped identities respectively.

Coverage records include sample thresholds, first and last event times and the range of sampling rates. Group diagnostics include identified and mapped counts. Coverage cannot detect every missing interval or reconstruct dropped traffic. Empty rates and percentiles are null. Check collector drops before interpreting a sudden decline.

### Detection and triage

The default evaluator uses two adjacent five-minute windows. Each cohort needs at least 20 observations in both for latency and 5xx comparisons. It checks service, method plus route, API version, consumer and mapped customer. Flag 5xx increases of at least five percentage points or p95/p99 reaching 1.5 times baseline with a minimum threshold of 1 ms. Traffic changes of at least 50% need a sufficient baseline and consistent reported sampling probabilities. A fall to zero can indicate a broken collector. Peer detections compare a consumer or customer with all other requests in the same window, requiring 20 samples on each side, using overall error rate and p95. Severity uses the ratio of observed change to configured change. Threshold crossings are low, 1.25× medium, 2× high and 4× critical.

Repeated detections update an open group and retain its original start and ID. Each anomaly holds its latest evidence window. An operator can group up to 100 anomaly IDs in an incident. Review the failing operations, compare peers and check release timing. Correlation includes nearby successful deployments, matching operations in explicitly linked v2 reports, version and lifecycle context, and the latest saved business assessment for mapped accounts if available. Check `matches_deployed_contract` and the assessment date before using currency exposure. These amounts describe exposure only. The service does not infer lost revenue or blame a PR.

Incidents begin `detected`. Move to `investigating` or `identified`, then `monitoring` as appropriate. Investigation may resume. Resolving requires human notes. Only resolved incidents can be closed. A single healthy interval cannot close an incident. Anomaly and alert reviews accept `{"status":"acknowledged"}` or `{"status":"resolved"}`.

### Health and objectives

Health is a heuristic on a 0–100 scale. The score sums available weighted contributions normalized to 100. Weights must sum to one. A score below 75 defaults to degraded. An insufficient current sample or zero available weight returns `insufficient_data` with no score.

| Factor | Default weight | Value before weighting |
| --- | ---: | --- |
| Success | 30% | Successful fraction |
| Server errors | 20% | max(0, 1 − 5xx rate / max(0.001, objective)) |
| p95 and p99 | 15% and 10% | min(1, latency target / max(0.001 ms, observed percentile)) |
| Traffic | 10% | max(0, 1 − absolute fractional volume change), omitted without a comparable sampled baseline |
| Incidents | 10% | 1 / (1 + linked incidents open at window end) |
| Coverage | 5% | Minimum reported sampling probability, halved without enough baseline observations |

The default internal SLO is 99.9% observed success, p95 ≤500 ms and 5xx ≤1% over 24 hours. The 1,000 ms p99 target contributes to health. Allowed failures equal requests × (1 − availability target). The consumed fraction is failures divided by that unrounded allowance, or null with zero allowance. A positive failure count reaching the allowance exhausts it. Exceeding it breaches availability. Without enough requests, exhaustion and breaches remain unknown. A `customer_sla_reference` is only a comparison target. SLA compliance is always unassessed. Eligibility, exclusions and contract-specific measurement rules are outside this phase.

## Scheduled monitoring and releases

[Runtime health workflow](../.github/workflows/runtime-health.yml) runs only on the default branch with `API_IMPACT_RUNTIME_ENABLED=true`. Before enabling it, configure the variables `API_IMPACT_RUNTIME_URL` (trusted HTTPS base), `API_IMPACT_TENANT`, `API_IMPACT_SERVICE_ID`, `API_IMPACT_REPORT_ENVIRONMENT` and the private tenant admin secret `API_IMPACT_RUNTIME_ADMIN`. Use a trusted private repository and protect workflow changes. Keep this credential out of pull request jobs, logs and customer repositories. The sample job evaluates one scope roughly every five minutes, prunes expired data and tries queued deliveries. GitHub scheduling can be delayed. Use a dedicated timer for tighter cadence or one-minute windows. For a separate runner use the following commands with those environment variables.

```sh
python -I integrations/github/runtime.py prune
python -I integrations/github/runtime.py evaluate
python -I integrations/github/runtime.py deliver
```

After a successful trusted deployment set `API_VERSION` and run `python -I integrations/github/runtime.py deployed` from a checkout containing the script and adjacent `pr_impact.py`. Use the deployed commit as `GITHUB_SHA`, a unique `DEPLOYMENT_ID` or `GITHUB_RUN_ID`, and supply the actual `DEPLOYED_AT` in UTC for repeatable retries. Otherwise the registration time is used. `TECHNICAL_REPORT_ID` and `CONTRACT_REVISION` are optional. Another CI system can POST the same metadata directly.

```json
{"deployment_id":"run_42","version":"v2","commit_sha":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
 "deployed_at":"2026-12-17T10:00:00Z","status":"success","contract_revision":"2.4.0"}
```

Deployment states are pending, success, failed or cancelled. An identical replay is safe. A pending deployment can be finalized with the same version and commit. A linked report must match the service, environment and candidate SHA when present. Comparison uses equal pre/post durations up to one configured window on either side. A third preceding window supports pre-release health. The API flags potential 5xx or latency regressions only for successful deployments with enough evidence on both sides. These are service-level comparisons during a rollout. Inspect version groups when multiple versions coexist. There is no automatic rollback.

### Alert delivery

Anomalies, high service 5xx or p95, degraded health, exhausted budget and incident changes produce scoped alerts. Repeated evaluations of an unchanged open condition reuse its alert. Severity changes and manual resolutions generate delivery events. Reopening after resolution has a configurable 30-minute default cooldown. In-app delivery is the default. Configure `channels` on the policy only after installing external adapters.

```python
from impact.api import create_app
from impact.runtime_notify import SignedWebhook
import os

app = create_app(runtime_adapters={
    "team": {"webhook": SignedWebhook(
        os.environ["TEAM_ALERT_URL"], os.environ["TEAM_SIGNING_SECRET"].encode()
    )}
})
```

Only trusted server configuration can set a destination. Restrict outbound network access to approved hosts. Verify `X-Impact-Signature` as `sha256=` followed by the HMAC-SHA256 hex digest of the raw JSON with a private random key of at least 32 bytes. Deduplicate by `Idempotency-Key`, the notification UUID. Requests do not follow redirects. Email requires a host-supplied `RuntimeAdapter.deliver(notification, *, idempotency_key)`. Exceptions are sanitized. Adapters run after the delivery claim commits. A five-minute lease recovers abandoned claims, with three attempts maximum. The job inspects the first 100 records per external state and attempts up to 25 per run. Check the private outbox for backlogs, final failures and retries outside that page. Missing adapters fail visibly. Only mocked transports were used for integration testing.

## Example reports from synthetic fixtures

**Incident investigation.** In the five minutes before the orders release there were 30 successful requests at 10 ms. In the next five minutes, 30 of 60 requests returned 503 and p95 reached 900 ms. The endpoint was `GET /orders/{id}`. The service 5xx rate rose by 50 percentage points. Version v2 and the rollout overlap the evidence. Inspect the operation identified in the linked technical report, check recent deprecation records and compare the failing consumer with the healthy peer before assigning a cause.

**Customer diagnostics.** The mapped test account `paying` had 30 requests from `consumer_a`, 30 failures and p95 of 900 ms in the second window. The other 30 requests succeeded. One mapped account was affected. The peer was unmapped, so the number of healthy paying customers is unknown. Check the last failure timestamp and the incident IDs returned by `/metrics/customers`. The account's private business report supplies context for prioritization. Neither fixture represents production traffic.

## Verification and operating limits

Run with `API_IMPACT_TEST_DATABASE_URL` set to a disposable PostgreSQL database capable of creating schemas for both database variants.

```sh
python -m pytest -q
node --test tests/test_express_collector.cjs
python -m pytest -q -s tests/test_runtime.py -k concurrent_batches_and_load
actionlint
```

Local verification passed 103 Python cases across SQLite and PostgreSQL and two Node tests. The 10,000-event test includes concurrent retries of one batch, then 19 additional batches. On the local test machine SQLite took 0.72 s to ingest and 0.11 s to return service metrics. PostgreSQL took 1.91 s and 0.20 s. Both backends also returned the exact p95 of a 100,001-event SLO window. These timings include local test-client overhead and exclude remote network costs. PostgreSQL is a reasonable pilot starting point within the bounds below. Sustained hosted throughput and concurrent multi-tenant load remain unmeasured.

- Grouped queries admit 100,000 observations per read across the required windows and 10,000 groups per window. Large queries fail explicitly. Reduce the window or filter metrics. Tune the evaluator window or sampling for high traffic. The SQL SLO calculation avoids the application row cap but still sorts on the database. The evaluation limit is 500 anomalies. Historical health reconstruction is limited to 500 candidate incidents. Diagnostic links and hypotheses are bounded previews. Use paginated records for investigation.
- Default retention is 30 days, configurable from 1 to 365 days and long enough for the configured baseline and SLO. Read and ingest paths enforce the time limit. Scheduled pruning physically deletes expired rows and advances a non-reversible cutoff for that scope. Operational snapshots and audits survive sample pruning. Set a separate archive policy for those records and backups. Never put sensitive data in incident notes. Suppress access logs containing query filters.
- Historical calculations use current policy and mappings. An anomaly keeps its first detection and latest measurements, so a later update can supersede prior deployment links. Saved incident snapshots retain their evidence. Application-level monitoring cannot prove uptime, contractual compliance or causation.
- Before a broader rollout, test real traffic with authorization, baseline thresholds, validate alert delivery and measure dropped events and database load. Phase 6 candidates include partitioned PostgreSQL retention, versioned mappings, anomaly occurrence history and mergeable latency distributions validated against retained observations. Consider a durable queue or time-series store only if measured load or delivery requirements justify it.
