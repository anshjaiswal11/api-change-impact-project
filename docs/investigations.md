# Node monitoring and investigations

Use the [Node quick start](../integrations/express/README.md). The host serves a deterministic npm archive at `GET /console/specferry-node.tgz`. It includes runtime code, type declarations, documentation and a package manifest. This is direct URL installation. No public npm registry release is required. Keep your lockfile for reproducible deployment.

## Read the evidence

In **Investigate**, check the environment, time range and optional version. Look at request counts before drawing conclusions. A 401 or 403 is an authentication or authorization signal. A 400 or 422 can have multiple explanations. The activation panel measures elapsed time from the first observation to the first 2xx within this window for each identified consumer who succeeded. It cannot measure historical onboarding time without that history.

Select **Customers** to connect an account to a stable, trusted consumer ID. Mappings are evaluated at query time. A later success requires the same consumer, method, template and reported release after that consumer's last matching failure. Two missing version labels are grouped together. A later 2xx can be an unrelated transaction, and an absence of later success can simply mean no retry was observed.

Use `app.use(sf.errors)` after Express routes or `sf.captureException(req, err)` inside an existing handler. Fastify uses the onError hook. Grouping is based on route, version, HTTP status, transport outcome and optional exception fingerprint. Source locations can change between builds or collide. Only failed HTTP outcomes enter failure groups. The SDK hashes a small stack projection locally. There is no stack reconstruction, request replay or customer payload archive.

Dependency rows compare requests hitting the same alias on the same endpoint and API version. A request with multiple attempts counts once in the error cohort if any attempt failed. A parent failure following an upstream failure is a co-failure. Incomplete parents are excluded from cohort denominators. Requests without a matching dependency are excluded. Compare sample counts in both groups, consider traffic mix and sampling, and verify the cause independently.

## API

With a tenant reader or administrator token, send GET requests under `/v3/tenants/{tenant_id}/runtime`.

- `/investigations?service_id=...&environment=sandbox&window=5m` returns route inventory, activation, coverage, failure groups, dependency cohorts and previous-window counts.
- `/observed-openapi?service_id=...&environment=sandbox&window=5m` returns an OpenAPI 3.0.3 draft with observed status codes and placeholder path parameters. Missing traffic and unsupported patterns cannot exclude undocumented behavior. Fill in request and response schemas, authentication and parameter types before using it as a contract.

Both use the existing metrics filters for method, path template, API version, consumer, customer and UTC end. Pin end for stable paging. Investigation lists have independent totals with shared limit and offset (25 by default). Account ID lists show the first 20 per group. The draft is one document with up to 1,000 paths. The existing 100,000-observation query limit applies, plus 32 MiB of diagnostic text and limits of 10,000 groups per dimension. A query can span two periods. Narrow the filter if over budget.

The v1 telemetry endpoint accepts optional bounded `diagnostics`. The existing service token, transactional idempotency, environment filters and retention apply. The workspace pilot limits are 120 capture batches per minute and 2,400 per day across capture types. Runtime ingestion also enforces 600 requests per minute per service. Use sampling for continuous traffic. Review counts and telemetry consume separate batches. Watch the SDK drop and error counters. No persistent queue or guaranteed delivery is included.

## Upgrade and verification

Back up the target database. Stop old workers before applying revision 11. Use `python -m impact.migrate` with the target `API_IMPACT_DATABASE_URL` or `python -m impact.migrate --sqlite-path ./data/specferry.sqlite3`. Startup also takes the existing migration lock. The new nullable `runtime_events.diagnostics_json` column preserves existing records. Older binaries reject newer schema revisions. Use an application build supporting revision 11 or restore the verified backup when rolling back.

```sh
python -m pytest -q
npm ci --prefix integrations/express --ignore-scripts
node --test tests/test_node_sdk.cjs tests/test_express_collector.cjs tests/test_github_console.mjs tests/test_specferry_console.mjs
```

Set `OASDIFF_BIN` and a disposable `API_IMPACT_TEST_DATABASE_URL` for PostgreSQL coverage. Never run tests against the hosted database.
