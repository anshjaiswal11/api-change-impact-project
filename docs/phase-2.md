# Phase 2 field intelligence

## Architecture

Phase 2 reuses the Phase 1 service credentials, event UUIDs, retention cutoff, normalized OpenAPI findings, report history, and GitHub merge verification. Its new read APIs and interaction ingestion live under `/v2/services/{service_id}`. V1 collectors and the default report mode retain their existing behavior.

An interaction ties a trusted application's opaque consumer ID to an environment, method, route template, status, observation time, collector source, and identity provenance. A consumer inventory entry groups retained observations by consumer, environment, method, and endpoint. The ID itself can be the pseudonym. Set it from the host's authenticated account mapping or a stable pseudonymous identifier derived from that mapping. IP addresses, user agents, and raw API keys are unsuitable identity inputs.

Request and response paths are separate. A list with zero entries indicates successful capture of that side with no allowlisted fields found. A null indicates that side could not be inspected or was outside the collector's rules. The server accepts operator-only confirmations separately. The successful HTTP status remains part of the response evidence scope. Requests correlate to supported JSON request-body changes across successful status codes.

## Collectors

FastAPI uses the existing `FastAPICollector` and its bounded queue, batch retries, and lifecycle. Set `environment` to opt in to the v2 event format. Request rules are keyed by method and route template. Existing response rules retain method, route template, and success status.

```python
collector = FastAPICollector(
    impact_url=impact_origin,
    service_id="orders",
    ingest_token=collector_token,
    environment="production",
    identity_kind="pseudonymous",
    rules={("POST", "/orders/{id}", 200): ["/id", "/items/*/sku"]},
    request_rules={("POST", "/orders/{id}"): ["/role", "/items/0/quantity"]},
    sample_rate=0.25,
)
```

Set `request.state.api_impact_consumer_id` after the host authenticates the account. Mount the existing collector route class and start `collector.run()` in the host lifespan. The request observer copies JSON only while the application reads the ASGI body, with at most 32 active request buffers per collector. Oversized, unread, encoded, non-JSON, and streaming bodies can leave a side unobserved. Response and request inspection each use the configured `max_body_bytes` (up to 1 MiB) and an 8,192-step pointer traversal budget. Optional timezone-aware `observe_from` and `observe_until` bound sampling with an inclusive start and exclusive end.

Express exposes `observeInteractionJson` alongside the existing response and probe middleware. Use it after authentication and a size-limited `express.json()` parser. Its account callback returns the trusted account identity, which the collector pseudonymizes with `API_IMPACT_IDENTITY_KEY`. Deliveries retry with the same event UUID and are bounded by `maxPending` per middleware configuration.

```javascript
router.post('/orders/:id', authenticateAccount, observeInteractionJson({
  impactUrl: process.env.API_IMPACT_URL,
  environment: 'production',
  method: 'POST',
  path: '/orders/{id}',
  accountId: (req) => req.account.id,
  requestFields: ['/role', '/items/0/quantity'],
  responseFields: ['/id', '/items/*/sku'],
  sampleRate: 0.25,
}), createOrder);
```

Use JSON Pointer escaping for object properties, decimal array indices for exact positions, and `*` as an array-only wildcard. The collector sends the configured path plus array segment positions. The engine can correlate an indexed observation to the canonical array schema pointer without treating numeric object keys as array indexes. Wildcard evidence establishes presence in at least one matching item. It does not establish any particular index or count the matching items. Literal object properties named `*` are outside Phase 2 capture. For heterogeneous arrays the collector records the first matching structural traversal per configured wildcard path.

The collectors send paths only. They avoid dynamic object traversal, skip obvious credential path names, never export payload values or full bodies, and deliver telemetry off the request's network path. A sampling rate below one, observation windows, omitted rules, parser limits, skipped identities, delivery failures, and workload differences can all reduce coverage. Configure rules and sampling to fit the service's privacy policies.

## API

Use a service's report bearer token for reads or its ingest token for interaction observations. Operators can submit explicit confirmations. The request path supplies the service ID, which scopes all lookups and saved reports. All paths below are relative to `/v2/services/{service_id}`.

| Method and route | Behavior |
| --- | --- |
| `POST /evidence` | Ingest idempotent interaction events or operator confirmations in a batch. |
| `GET /consumers` | List observed consumer-environment-endpoint inventory entries. |
| `GET /consumers/{consumer_id}` | List the selected consumer's observed endpoints. |
| `GET /consumers/{consumer_id}/dependencies` | List field observations and confirmations for a requested direction. An exact field filter also includes endpoint activity with unknown or missing field evidence. |
| `GET /fields/consumers` | Require `method`, `path_template`, and `field`. Return the operation's consumer cohort, including stale and unknown results for that field. |
| `GET /fields/impact` | Filter saved findings by `report_id`, `field`, and `direction`, with optional `method` and `path_template`. |
| `GET /coverage` | Summarize observed consumer identities, activity, and captured request and response counts. A field filter scopes the summary to interactions that recorded the field. |

Inventory and relationship endpoints accept `environment`, `method`, `path_template`, `field`, `direction`, `as_of`, `lookback_days`, and `freshness_days`. As-of timestamps require a UTC offset. Omitting environment returns separate cohorts per environment. The default report window is 14 days and can be set up to 90. Last-known observations before the window can establish stale or missing-in-window evidence. Lists use `limit` (1–100) and the returned opaque `next_after` cursor. Keep filters fixed across pages. Responses and confirmations at multiple successful statuses can contribute to the relationship view. Impact reports scope response evidence to the changed status. A consumer with confirmation only can appear in dependencies and saved impact, while endpoint inventory requires actual observed traffic.

```json
{
  "events": [{
    "event_id": "40a15bcc-0dbf-4c36-8d74-4b2fcb7a272f",
    "kind": "interaction_seen",
    "consumer_id": "acct_019",
    "identity_kind": "pseudonymous",
    "environment": "production",
    "source": "application",
    "observed_at": "2026-12-16T08:00:00Z",
    "method": "POST",
    "path_template": "/orders/{id}",
    "status_code": 200,
    "request_fields": [{"path": "/items/0/quantity", "array_positions": [1]}],
    "response_fields": [{"path": "/id"}]
  }]
}
```

An operator confirmation uses `kind: "field_dependency_confirmed"`, `direction`, one structured `field`, and `source` of `client_test`, `sdk_signal`, or `customer_confirmation` in place of the observation field lists and collector source.

## Impact and confidence

Send `field_level: true` and an optional `environment` to the existing v2 report POST. Field-level reports default to `production`; use `legacy` to analyze migrated v1 traffic. Providing an environment also selects field-level analysis. Report history saves findings and per-consumer evidence atomically. Use the existing paginated `.../findings/{change_id}/consumers` endpoint to inspect a specific saved cohort.

For a request change at `POST /orders/{id}` on `/items/*/quantity`, a consumer that sent `/items/0/quantity` can be `observed_in_request`. A separate fresh confirmation qualifies as `confirmed_dependency`. On the response side, a consumer that received `/profile/avatar` can be `observed_in_response`. A recently seen consumer without field evidence remains `unknown`. A known consumer whose relevant traffic is outside the window is `not_observed`. Stale and missing observations never establish non-usage.

The per-consumer heuristic exposes every factor on a 0–100 scale. A fresh active confirmation contributes 55 points. One, two to four, and five or more field observations contribute 8, 14, and 20. Freshness contributes 15; partial or complete capture among in-window endpoint observations contributes 5 or 10. Pseudonymous or application-account provenance contributes 5 or 7, and declared application or packaged-collector provenance contributes 1 or 3. The score caps at 100. Evidence levels are none at 0, limited at 1–29, moderate at 30–59, and strong at 60–100. Inventory uses the same factors with endpoint observations as the signal. Provenance is service-supplied, and the heuristic is separate from change severity, measured coverage, and release safety.

The public GitHub staging workflow preserves the original default and accepts `staging=true` with `field_level=true`. Set `API_IMPACT_REPORT_ENVIRONMENT` when staging data uses an environment other than `production`. The comment prioritizes breaking field findings, shows request and response counts, confirmation, freshness, capture coverage, scoring, and the next review action. Public and fork comments use aggregate counts. Private same-repository runs can include a limited sample of scoped opaque IDs. The saved report includes all accepted findings and paginated consumer cohorts.

## Migrate, verify, and operate

Migration 3 backfills `evidence_context` from retained legacy events and adds service-environment, operation, and consumer indexes. The context table references the original evidence event with cascading deletion. Event paths stay in the canonical existing evidence payload. A database insert trigger creates the context row in the same transaction, including writes from older collectors and in-flight backend processes. The migration preserves rows in the saved-report consumer table while widening its classification constraint for request observations.

```sh
python -m impact.migrate
python -m pytest -q
node --test tests/test_express_collector.cjs
```

Use a disposable PostgreSQL database via `API_IMPACT_TEST_DATABASE_URL` for both database paths. Back up production before applying the migration, and budget time for the retained-evidence backfill and saved-cohort table rebuild. Apply it on staging first. Phase 1 binaries that enforce a fixed migration version require their original database snapshot if rolled back. The existing per-service retention cutoff and batched expiry apply to both legacy and Phase 2 evidence. Saved reports retain their original snapshots under the Phase 1 history policy.

Queries use indexed service and optional environment, consumer, and operation filters. Field matching streams the scoped event log and groups up to 25,000 relationship or snapshot rows. Synchronous reads are bounded to 250,000 events and a processing budget. Narrow large queries by environment, operation, or consumer. Pagination bounds returned rows. A service with very large retained traffic may need incremental field aggregates or offline reports.

Eligible telemetry is limited to JSON request/response bodies and configured successful statuses. HTTP headers, query parameters, multipart bodies, streamed response bodies, and actual application reads of a response field are outside this collector scope. Verify staging on a representative authenticated endpoint, compare capture coverage with the application's telemetry, and then roll out the opt-in collector and reporter gradually.
