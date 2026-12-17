# Phase 4 API deprecation and migration

## Architecture

Phase 4 extends the Phase 3 tenant API. It reuses operator-bound service namespaces, tenant admin and reader roles, audit logging, oasdiff's validated comparison path, Phase 2 evidence scopes, and Phase 3 currency summaries. An auth-scoped technical preview is available to GitHub's existing report credential. That preview uses aggregate evidence and migration counts.

Migration 5 is additive. It adds lifecycle records, consumer migrations, append-only lifecycle history, saved readiness snapshots, notification settings, and an outbox. Composite keys keep lifecycle and customer references inside a tenant. Existing technical and business reports retain their original shapes. A lifecycle record captures one component per service, environment, and API version. Migration progress belongs to a consumer on that component. Its customer association comes from the explicit Phase 3 mapping at creation. The readiness snapshot also considers the current scope's mappings so unmapped or untracked consumers remain visible.

Phase 4 does not deploy or remove APIs. Applying lifecycle metadata records what an authorized caller says was applied to the service. A draft PR only calls the read-only preview.

## Detect lifecycle changes

The engine runs the existing OpenAPI 3.0/3.1 validator and comparator and then reads lifecycle declarations from bundled specifications. It uses stable component keys to recognize declarations already present in the baseline. OpenAPI operation, parameter, header, response-field, and schema-component declarations are supported. Path-level parameters are inherited and operation-level declarations override them. Header names are normalized to lowercase. Response-field identity includes the status and media type when discovered from a contract. Internal references resolve within the validated document. Recursive branches are bounded.

Use `deprecated: true` on standard OpenAPI objects, and `info.x-deprecated: true` for the API version record. A version label change alone does not establish removal. When an API publishes multiple contract releases for the same interface, provide a stable `api_version` to the scanner. Otherwise it uses the baseline's version label.

| Optional extension | Meaning |
| --- | --- |
| `x-deprecated-on` | Recorded announcement date in `YYYY-MM-DD`. |
| `x-sunset` | Planned sunset date in `YYYY-MM-DD`. |
| `x-migration-url` | HTTPS migration documentation reference. The backend treats it as text. |
| `x-replacement` | A structured component selector such as `{"kind":"endpoint","api_version":"v2","path_template":"/v2/orders","method":"GET"}`. |

A new deprecation flag, added, changed, or cancelled sunset, candidate replacement endpoint, or removal of a previously declared deprecated component creates a lifecycle event. Unchanged declarations remain unchanged. An ordinary breaking change without a prior deprecation declaration does not create a removal record. The scanner bounds traversal and output and rejects unsafe external references and conflicting lifecycle declarations. For initial inventory, register existing declarations or compare against a baseline before the deprecation was announced.

Call the tenant detector with its default `applied_contract=false` to preview changes. After the contract is actually applied, an admin can submit the same comparison with `applied_contract=true`. Replaying the same baseline/candidate and transition is idempotent. A stored `sunset_scheduled` record becomes effectively `sunset_reached` on its UTC sunset date. The overview and readiness snapshot show that effective state. Only an explicit completed removal supplies `removed_on`. Migrations and technical findings remain advisory.

### Example deprecation report

| Component | Change | Date or replacement | Evidence follow-up |
| --- | --- | --- | --- |
| `GET /v1/orders`, version `v1` | Newly deprecated and sunset announced | `2027-02-01` · `GET /v2/orders` | Inventory consumers and validate the replacement with integration tests. |
| `GET /v1/orders` response, `/delivery` | Newly deprecated JSON field | Migration guide from the declaration | Investigate observed field exposure and ask unknown consumers to confirm. |
| `GET /v2/orders` | Declared replacement now appears in the candidate | Inspect both contracts | Record positive replacement evidence after reported completion. |

## Plans, progress, and verification

An admin attaches a structured plan to the lifecycle record. Include the replacement selector, instructions, documentation URL, examples or notes, configuration changes, compatibility limits, deadline, and verification requirements. A plan can be labeled `suggestion` for future recommendation producers. Suggestions are advisory and require a manual plan before verification. The system stores these fields as text and never executes them.

Consumer progress begins at `migration_not_started`. Owners, target dates, blockers, and reported completion can be recorded explicitly. An admin can report a migration complete and later reopen or block it. The verification action is the only path to `migration_verified`; attempts and state changes are recorded. Customer progress can be queried through the mapped customer ID. Consumers outside an enrolled or observed scope remain unknown.

Verification requires all of the following:

1. An authorized tenant admin supplies an opaque attestation reference for a recorded completion and an approved manual plan.
2. Old and replacement selectors are distinguishable and have supported endpoint or response-field telemetry.
3. The configured observation period after reported completion has elapsed.
4. The replacement has the configured minimum positive observations after reported completion, and its latest use is within seven days.
5. The service has recorded no old use or new explicit dependency confirmation after reported completion. For a deprecated response field, every matching interaction in this interval must include response capture. Missing captures prevent verification.

Changing the approved replacement or verification thresholds, or withdrawing the approved plan, reopens reported and verified migrations. The history records the old verification and the reopening. Editing instructions alone preserves progress.

The verification event saves the reference, evaluated plan revision, replacement, thresholds, observation counts and timestamps, and reasons. A plan or progress edit during verification causes the attempt to be retried. A later readiness snapshot flags old usage resumed after verification without rewriting the historical outcome.

### Example migration progress

| Consumer | Current status | Supporting evidence | Next action |
| --- | --- | --- | --- |
| `acct_a` | Verified | Attestation `TEST-123`, two replacement observations after completion, and no observed old activity in the verification interval | Monitor for resumed use. |
| `acct_b` | Reported complete | No replacement observations have been received | Verify the configured route and gather positive traffic evidence. |
| `acct_c` | Blocked | Client configuration could not be rolled out by the target date | Resolve the blocker and review the sunset date. |

## Exposure and sunset readiness

Endpoint activity and explicit field confirmations on that operation contribute to endpoint exposure. Successful JSON response fields use exact and array-schema paths and the selected response status. Query parameters, headers, schema components, and API-version selectors lack independent Phase 2 usage signals. For query and header changes the system can show endpoint activity as unknown dependency. Version and standalone schema cohorts are tracked through mappings and progress. Limited scopes cannot be verified with traffic and cannot be declared ready.

Each snapshot saves the lifecycle record, consumer evidence and migration records, evidence window, deadline, historical usage counters, and readiness policy version. It counts overdue and outstanding migrations, distinct affected and outstanding customers, the verified percentage, and average elapsed days for currently verified migrations with a recorded start. Empty or incomplete cohorts leave uncertainty visible. A later snapshot uses new evidence without rewriting a saved report.

Status rules are applied in this order:

| Status | Deterministic condition |
| --- | --- |
| `blocked` | An open blocker exists, an already verified consumer resumed old usage, or a confirmed dependency remains at or beyond sunset. |
| `at_risk` | A confirmed dependency, overdue migration, observed use near sunset, or outstanding use observed after sunset remains. Near sunset is at most 14 days. |
| `insufficient_evidence` | The component is active, the scope cannot verify independently, the cohort is empty, or one or more migrations remain unverified without a higher-priority blocker or risk. |
| `ready_with_warnings` | The tracked cohort is verified and no blocker remains. A sunset date or recent and sufficiently complete commercial data is missing. |
| `ready` | The tracked cohort is verified, with no open blocker or resumed usage and scoped billing coverage from a recent assessment. |

A readiness snapshot can reference an existing Phase 3 report for the same tenant, service, and environment. It reuses the report's frozen account mappings and priced inputs. Current deprecation evidence determines exposure classifications, and verified accounts cease contributing to outstanding exposure unless old use resumes. The snapshot copies the revenue basis and source timestamp so later financial edits and pruning do not change the historical result. Account order considers technical exposure before the Phase 3 priority ordering. Totals stay in their original currencies and describe estimated exposure.

### Example sunset readiness snapshot

| Metric | Illustrative value |
| --- | --- |
| Readiness | **Blocked** |
| Consumer migration | One verified, one reported complete, one blocked |
| Verification coverage | One of three consumers verified |
| Evidence | One consumer still has a confirmed dependency on the old operation |
| Business context | The saved USD assessment shows 2,000 confirmed MRR exposure from the outstanding cohort |
| Suggested action | Contact the confirmed consumer, resolve the blocked rollout, and verify the reported completion |

This is a synthetic example. A saved readiness status does not authorize a production change.

## Notifications

Tenant admins configure a plain template and channels through notification settings. Allowed placeholders are `event`, `component`, `announcement`, `sunset`, `documentation`, and `action`. Format conversions, attributes, and arbitrary interpolation are rejected. In-app notifications are stored and marked delivered. Tenant readers can list them. Identity fields contain opaque consumer and customer IDs scoped to the tenant. Messages include documentation and dates and exclude revenue.

Lifecycle changes, verification actions, and saved readiness evaluations enqueue deduplicated events. Evaluations emit approaching sunset and consumer deadline reminders within 14 days, overdue migrations, at-risk readiness, and observed use after sunset. Schedule authenticated readiness evaluations from an existing operational job to refresh those deadline signals. Enabling an outbox channel does not install its adapter.

The email and webhook adapter interfaces receive a notification and stable idempotency key. They require a separately configured provider or destination, protected credentials, bounded timeouts, and idempotent delivery. No email or webhook transport is configured in this phase. Admin retries claim an outbox record transactionally, cap delivery at three attempts, and record sanitized failures. An abandoned claim can be retried after five minutes. Keep webhook destinations, signing credentials, and allowlists in the external adapter's trusted configuration.

## API reference

Paths below are relative to `/v3/tenants/{tenant_id}`.

| Endpoint | Access and purpose |
| --- | --- |
| `POST /lifecycle/deprecations` | Admin. Register a component and its lifecycle metadata. |
| `POST /lifecycle/deprecations/detect` | Admin. Compare a baseline and candidate for a required `service_id`. Apply events only with the explicit applied-contract flag. |
| `GET /lifecycle/deprecations` · `GET /lifecycle/deprecations/{id}` | Reader. List or read lifecycle records. Status filters apply to stored lifecycle states. |
| `PATCH /lifecycle/deprecations/{id}` | Admin. Update dates, replacement, or the authored migration plan, or record removal. |
| `GET /lifecycle/deprecations/{id}/consumers` | Reader. List current consumer evidence and progress with a configurable lookback. |
| `GET /lifecycle/deprecations/{id}/history` | Reader. Read lifecycle events, snapshots, and source contract digests. |
| `POST /migrations` · `PATCH /migrations/{id}` | Admin. Create or update a consumer migration. |
| `GET /migrations` · `GET /migrations/{id}` | Reader. Filter by deprecation, status, and overdue state. |
| `POST /migrations/{id}/verify` | Admin. Evaluate positive verification with an attestation reference. |
| `GET /migrations/{id}/history` · `GET /customers/{id}/migrations` | Reader. Inspect progress changes and customer-scoped migrations. |
| `GET /lifecycle/sunset-readiness` | Reader. Dashboard counters and recent per-component readiness summaries. Financial summaries across components may overlap. |
| `POST /lifecycle/sunset-readiness/{id}` | Admin. Save an assessment and enqueue applicable notifications. Accepts an optional `business_report_id`. |
| `GET /lifecycle/sunset-readiness/{id}` · `GET /lifecycle/sunset-readiness/{id}/history` | Reader. Read the latest assessment or its paginated historical summaries. |
| `GET /lifecycle/readiness-reports/{report_id}` | Reader. Retrieve an immutable assessment. |
| `GET /notifications` · `GET /notifications/{id}` | Reader. Read tenant notifications. Lists can filter by delivery status. |
| `GET /notifications/settings` · `PUT /notifications/settings` | Admin. Read or configure channels and the plain template. |
| `POST /notifications/{id}/retry` | Admin. Retry eligible external delivery through a configured adapter. |
| `DELETE /lifecycle/snapshots?before=<UTC timestamp>` | Admin. Prune up to 100 old readiness snapshots and 100 terminal notifications per call. Lifecycle and migration history are retained. |

Lists use `limit` and the returned cursor. Pass chronological history cursors as `before` and forward ID cursors as `after`. Delivery adapters receive the stable notification ID as an idempotency key. Business and lifecycle responses preserve the tenant API's no-store cache policy.

## GitHub and deployment

Use the Phase 4 onboarding kit to install both reporters on the trusted branch. The workflow selects the enhanced reporter when `API_IMPACT_LIFECYCLE=true`. Set `API_IMPACT_REPORT_ENVIRONMENT` to match the collector (default `production`, use `legacy` for v1 evidence). Enable the variable for routine runs, or dispatch the public-repository staging template with `staging=true` and `lifecycle=true` on a Phase 4 backend. The workflow reuses the verified base and merge revision, calls `POST /v2/services/{service_id}/lifecycle-preview`, and reports the lifecycle transition, aggregate evidence counts, tracked migrations, latest saved readiness, and recommended action. It does not apply contract changes. A comment shows up to eight lifecycle entries and points to the preview for larger results.

For a private same-repository staging PR, configure `API_IMPACT_LIFECYCLE_TENANT` and its reader secret `API_IMPACT_LIFECYCLE_TENANT_TOKEN` to allow scoped saved customer-count summaries. Set `API_IMPACT_LIFECYCLE_SHARE_REVENUE=true` only if the private repository audience is authorized to see separate per-currency totals. Public and fork comments do not request the private tenant report. Use the tenant API for full customer and revenue detail.

```sh
python -m impact.migrate
python -m pytest -q
node --test tests/test_express_collector.cjs
```

Back up the database and validate migration 5 in staging before enabling the workflow. Configure a disposable PostgreSQL test database with `API_IMPACT_TEST_DATABASE_URL`. Phase 3 binaries that enforce a fixed revision require their original database snapshot if rolled back. Assessment responses are bounded to 3.5 MB, with explicit cohort and OpenAPI traversal limits. Evidence scans reuse the service, operation, and environment indexes; large services may need pre-aggregated snapshots.

Before pilot rollout, verify a representative authored plan against real replacement traffic. Potential Phase 5 work includes provider-backed delivery, an operational scheduling worker for readiness checks, version/header/parameter instrumentation, and named verification approvers. Any external provider must keep its destination and credentials out of lifecycle records.
