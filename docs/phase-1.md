# Phase 1 API change impact engine

## Audit and implementation

| Area | Existing implementation reused | Phase 1 change |
| --- | --- | --- |
| Collection | FastAPI and Express collectors, allowlisted JSON Pointers, opaque account IDs, and operator-only confirmation events | Event and collector contracts continue to accept existing pilot traffic. The analyzer interprets observation and confirmation timestamps separately. |
| Contract analysis | Pinned oasdiff runner, bundled specifications, existing v1 comparison | V2 validates each spec and normalizes the structured diff with stable finding IDs and severity. |
| Reports | Service-scoped reporting credentials, legacy JSON format, and GitHub comment renderer | V2 saves contract metadata, findings, evidence coverage, confidence, and paginated consumer snapshots. |
| Storage | SQLite/PostgreSQL adapter, event UUID deduplication, transactional batches, response-window index, and digest-based credentials | Numbered migrations add report history, retention state, query indexes, and transactional rotation. |
| Operations | Existing FastAPI routes and hosted entry point | Bounded request bodies and analysis, sanitized errors, and a CI job exercising both databases. |

V1 analysis remains an on-demand operation with the original response shape. Existing customer GitHub workflows post the same advisory comment and retain their current privacy rules. To adopt history, call the v2 create endpoint with the same two specs and service report credential. Existing v1 output was never stored and has no historical snapshots to backfill.

## Analysis and report history

1. The endpoint authorizes one service using the existing report or operator credential. It validates input and passes local temporary files to oasdiff 1.45.0. The v2 call validates both documents before comparing them.
2. The normalizer maps structured oasdiff changes to a Pydantic finding. The finding ID hashes method, route, schema location, status, media type, field path, array context, and change kind. It also includes the composition keyword when needed to distinguish findings.
3. A read transaction captures a consistent evidence snapshot. The store counts known accounts by service in SQL and streams events for the affected operations using the service and operation indexes. PostgreSQL uses a server-side cursor and repeatable-read isolation. SQLite uses a WAL read transaction. [PostgreSQL isolation](https://www.postgresql.org/docs/current/transaction-iso.html) · [SQLite WAL](https://www.sqlite.org/wal.html)
4. Classification and confidence aggregate retained evidence through the requested `as_of` time. The report and its consumer snapshots commit together. Subsequent reads use the saved data, so new evidence and raw evidence retention never recalculate an old report.
5. Comparisons match stable finding IDs and report introduced and resolved IDs. For findings present in both reports, changed contract details are flagged separately from changes to affected account classifications. Affected means field exposure or confirmed dependency. A null classification in a comparison indicates that the account was outside that affected cohort in the corresponding snapshot.

Reports record both canonical contract digests and version labels, plus full Git SHAs when the caller supplies them. Store the corresponding specs in source control to rerun a contract comparison later. Saved reports preserve the evidence summaries and findings used in the original decision. Raw specs, raw API payloads, and complete event ledgers are outside the report snapshot.

### Evidence interpretation

| Classification | Condition |
| --- | --- |
| `confirmed_dependency` | At least one explicit `client_test`, `sdk_signal`, or `customer_confirmation` timestamp is inside the monitoring window and the configured freshness period. |
| `observed_in_response` | The field appeared on a matching response during the monitoring window. The report also indicates whether the latest exposure is fresh or stale. |
| `unknown` | The consumer has relevant in-window activity and neither field exposure nor active confirmation applies. An expired in-window confirmation leaves the dependency unknown when there is no field exposure. |
| `not_observed` | The consumer has relevant retained history through `as_of` and no relevant in-window response or confirmation. |

The most recent timestamp per source is used regardless of arrival order. Reports preserve the last relevant response, field exposure, and confirmation timestamps even when they precede the monitoring window. The effective freshness cutoff is the later of the window start and `as_of - freshness_days`, and these boundaries are inclusive. A confirmation can stay active until it ages out even if subsequent responses omit the field. There is no confirmation retraction event in the current collector contract.

Coverage counts are based on retained evidence. The service total includes opaque consumers found on any service route through `as_of`. Per-finding counts use the matching operation and, where applicable, success status and exact JSON Pointer. Accounts seen only elsewhere contribute to the service total. Reports also record the last committed ingestion that inserted new events, as known when the snapshot was taken. Migrated legacy rows have no trustworthy ingestion timestamp. They still contribute their original observation timestamps.

Confidence reports evidence source, freshness, frequency, scoped coverage, and counts by active confirmation source. An explicit signal establishes a dependency for the matching account and field. A fresh exposure supports an exposure-only assessment. A sparse, empty, or stale result leaves the telemetry assessment insufficient. Confidence is descriptive, and release safety remains undetermined.

### Analysis boundaries

- Endpoint and HTTP method removals are breaking. Response-field removals, incompatible type changes, request property removals, newly required request properties, and composition changes can break consumers. Optional property additions are generally non-breaking. For nullability and requiredness, the analyzer considers whether the schema describes a request or a response.
- Response status and response enum changes are flagged as potentially breaking. Request enum changes distinguish narrowing, introducing a constraint, and widening. The raw diff can omit unchanged enum values and client behavior. Review the reported value deltas against the source specs. The `old_type` and `new_type` lists reflect removed and added types supplied by oasdiff.
- A similar removal and addition remain separate findings. The engine makes no rename claim. Composition reports the affected keyword and branch counts. Array-item findings use `*` in structural paths, with array context stored as metadata. There is no per-array-item or branch evidence.
- Media types and request bodies can have contract findings. Exact response-field correlation is limited to explicit 2xx `application/json` object fields using the existing collector contract. Request changes and non-JSON or non-explicit success responses use endpoint-level activity only. A confidence breakdown reports the evidence scope.
- Bundled local JSON Pointer references and valid recursive schemas are supported through oasdiff. External documents, named anchors, dynamic reference semantics, and remote resolution are outside the supported scope. Broken references and invalid v2 specs produce HTTP 422.
- Header and parameter schema changes, webhooks, callbacks, security requirements, general JSON Schema constraint changes, and composition branch compatibility proofs are outside the normalized finding set. An empty finding list means that the analyzer found no supported changes.
- Synchronous reports are bounded to 300 findings, 250,000 scanned operation events, and 25,000 saved consumer–finding rows. An oversized analysis fails with a validation detail and no partial report. Split large comparisons by operation. Service-wide account counting still reads retained evidence in the database and can be a bottleneck on large services.

## Database revisions

| Revision | Changes |
| --- | --- |
| 1 | Registers the existing `evidence`, `service_credentials`, and response-window index if absent. Existing rows and credential hashes are adopted in place. |
| 2 | Adds `impact_reports`, `impact_report_consumers`, `service_evidence_state`, and service/time and operation/time indexes. Creates evidence-state rows for existing services without guessing ingestion timestamps. |

`schema_migrations` records applied revisions. Migration transactions serialize with an advisory lock on PostgreSQL and WAL plus an immediate write transaction on SQLite. There are no column drops, type rewrites, or automatic deletions. The report table is keyed by service and report UUID. Consumer rows are keyed by service, report, finding, and consumer. Report history uses a time-and-UUID cursor to page across timestamp ties. Evidence ingestion still uses the original event UUID contract and rejects an ID reused for different content atomically across a batch.

## Migrate and deploy

1. Back up the database and run the same migration on a staging copy. For SQLite use the SQLite backup API or take the database offline before copying it. For a busy PostgreSQL database, schedule the initial migration during a low-traffic window because index creation and backfill can hold locks.
2. Set `API_IMPACT_DATABASE_URL` for PostgreSQL, or `API_IMPACT_DB` for SQLite. The migration command also honors `DATABASE_URL` and `POSTGRES_URL` in the hosted configuration. The production migration role needs schema creation and modification permissions. The server checks migrations at startup.
3. Run the migration, start the service, and verify `/healthz`, scoped ingestion, v2 create/read/compare, and the existing GitHub comment on a staging PR. The legacy backend can still read its original tables if a rollback is needed. Keep the additive schema in place and pause retention during rollout or rollback so older application workers cannot bypass the cutoff. Recovering physically deleted evidence requires a backup.

```powershell
python -m pip install -r requirements-dev.txt
$env:OASDIFF_BIN = 'C:\path\to\oasdiff.exe'
$env:API_IMPACT_DB = 'data/evidence.sqlite3'
$env:API_IMPACT_TOKEN = '<set-from-your-secret-manager>'
python -m impact.migrate
python -m uvicorn app:app --host 127.0.0.1 --port 8000
python -m pytest -q
```

For PostgreSQL, supply `API_IMPACT_DATABASE_URL` through your deployment secrets before running the same migration and server commands. Use a separate disposable database for automated tests. The PostgreSQL cases create and drop isolated test schemas.

```powershell
$env:API_IMPACT_TEST_DATABASE_URL = 'postgresql://user:password@127.0.0.1:5432/disposable_test_db'
python -m pytest -q
python -m pytest -q -s tests/test_phase1_history.py -k large_dataset
```

### Credential rotation and retention

- To rotate database-managed credentials, generate two fresh 32-byte URL-safe tokens using the same scheme as onboarding. Submit their SHA-256 digests as `ingest_sha256` and `report_sha256` to `POST /v2/services/{service_id}/credentials/rotate` with the operator credential. The swap is atomic and repeating the same pair is safe. Coordinate the collector and GitHub secret update with the swap. Old tokens stop authorizing new requests on commit. In-flight requests can finish. Rotate environment-managed tokens through the existing deployment secrets.
- To enforce a cutoff, call `DELETE /v2/services/{service_id}/evidence?before=<URL-encoded ISO timestamp>` as the operator. Choose the date according to the service's retention agreement. The first successful call makes earlier evidence unavailable for new analysis and rejects replayed events earlier than the cutoff. Each request physically removes up to 1,000 rows. Repeat with the same cutoff until fewer than 1,000 rows are removed. The cutoff only moves forward. There is no automatic retention job or automatic saved-report deletion.
- Saved reports retain opaque IDs and evidence summaries after raw evidence expires. Apply separate policies to report archives and database backups. Service IDs with historical evidence or saved reports remain reserved after credentials are revoked.

### Production safeguards

- Enforce TLS, use distinct operator, collector, and report secrets, and redact authorization headers and bodies at the edge. The API compares fixed-length token digests in constant time and strips submitted values from validation errors.
- Bound request bodies at the reverse proxy or WAF as well as in the application. Configure separate request budgets for `POST /v1/services/*/evidence` and the v1/v2 report POSTs. Size those budgets for collector bursts and GitHub Actions traffic. For Vercel, use a method-and-path custom rule with a rate-limit action and HTTP 429. Keep all public access behind the configured edge, and test the 429 path from a staging collector and workflow. The application does not implement a distributed request quota. [Vercel WAF custom rules](https://vercel.com/docs/vercel-firewall/vercel-waf/custom-rules) · [Vercel rate limiting](https://vercel.com/docs/vercel-firewall/vercel-waf/rate-limiting)
- The app bounds write bodies to 4 MiB and each serialized spec to 1 MB, 64 levels, and 100,000 JSON nodes. Oasdiff uses a fixed local executable and arguments, external references disabled, a shared 15-second validation and diff budget, and two concurrent comparisons per application process. Its output is bounded before parsing. Run the backend with least-privilege operating system permissions and restrict process egress to required services.
- Use PostgreSQL for multiple application instances. Monitor database timeouts, collector delivery drops, response coverage, and report size. Establish a production service-level objective with workload-specific measurements.
