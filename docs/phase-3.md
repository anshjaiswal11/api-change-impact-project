# Phase 3 business impact

## Architecture and access

Phase 3 takes a saved v2 technical report and joins its findings and consumer snapshots to explicitly mapped customer accounts. A business assessment captures the source contract versions, monitoring window, technical findings, relevant evidence, mappings, account data, and all inputs used for currency totals and priority. It calculates independently of contract diffing, evidence ingestion, and GitHub comments.

Phase 1 and Phase 2 scope telemetry by service. Phase 3 adds a tenant layer for financial data. An operator assigns each globally unique service ID to one tenant. The binding is permanent in this phase because allowing a service to move could expose the old technical report history to a new tenant. A mapping for one consumer is unique within a service and environment. One account can have many mappings across the tenant's services. Map authenticated application identifiers or configured pseudonyms explicitly using the v3 API. The optional API version is a customer-provided label. The service does not infer it from traffic.

Generate separate random tenant admin and reader tokens in a secret manager using `"biz_" + secrets.token_urlsafe(32)`. Compute their SHA-256 hex digests over the complete tokens. The platform operator supplies those digests to provision or rotate access. The database stores digests. Operators can provision and bind services. Admins can write customer data, create assessments, manage retention, and read audit events. Readers can view authorized business reports, download their JSON, and run read-only scenarios. Service report and collector tokens continue to authorize their existing v1/v2 operations.

Every business query scopes database access to the authenticated tenant. A tenant token for one workspace cannot read an account or assessment in another workspace even when customer IDs match. Business responses use `Cache-Control: no-store`. Public and private GitHub technical reporters continue to use service credentials, which carry no billing access.

## Account data and import

Customer records support a stable customer ID, organization name, optional external CRM reference, segment, subscription plan, account status, billing currency, MRR, ARR, contract start and renewal dates, and server-generated timestamps. Leave unavailable fields null. Billing amounts are exact decimal strings with up to four fractional digits, such as `"2000.00"`. Amounts require a three-letter currency label and a `billing_as_of` date. Use a separate CRM reference per customer within a tenant and namespace it for the source system when appropriate.

Import manual JSON with `POST /customers`, or send UTF-8 `text/csv` to `POST /customers/import`. The CSV requires `customer_id` and `organization_name`. Other headers must come from the customer input schema. Maximum size is 256 KiB and 500 rows. Duplicate headers or customer rows, malformed CSV, formula-like cells, unexpected columns, and invalid monetary values cause the import to fail before writing. A repeat import of identical accounts is idempotent. A conflicting existing account aborts the entire batch. Use PATCH for explicit updates and nulls to clear optional fields.

Illustrative manual import data:

```csv
customer_id,organization_name,external_crm_id,segment,subscription_plan,account_status,billing_currency,mrr,arr,billing_as_of
example_a,Example account A,crm:example-a,mid_market,Standard,active,USD,2000.00,,2026-12-15
example_b,Example account B,crm:example-b,small_business,Standard,active,USD,1000.00,,2026-12-15
```

`CustomerInput` is the shared import contract for manual JSON and CSV. A future CRM or billing adapter can validate records against this model and use the same atomic import service. Provide source-aware customer IDs, currency, billing dates, and explicit mappings. Payment instruments and personal contact details are outside the account schema. Phase 3 ships no live CRM or billing-provider connections.

## Exposure and calculations

The engine evaluates the breaking and potentially breaking findings in the technical report. Across one account's mapped consumers and findings, it selects the strongest exposure below. Duplicate consumer interactions, findings, and mappings to other services never multiply an account's revenue within a report.

| Exposure | Rule |
| --- | --- |
| Confirmed | A saved consumer snapshot contains a fresh active explicit dependency confirmation on a changed field. Field-level technical reports also carry fresh confirmations from fields on a removed endpoint or method into the removal finding, with a bounded sample of supporting paths. |
| Observed | A recent snapshot records the changed field in a request or response, or records endpoint activity for an operation-level finding. |
| Unknown | Recent relevant telemetry exists, while the changed dependency remains unknown. For example, a consumer was seen on the endpoint but had no fresh observation of the changed field. |
| No recent evidence | The account is mapped in scope and has no qualifying recent evidence for the breaking findings. |
| No breaking changes | The source technical report contains no breaking or potentially breaking findings. |

Freshness follows the saved technical window and freshness cutoff. Business assessments list unmatched evidence consumers separately. An unmatched technical consumer has no known customer or revenue association. Scoped accounts are those mapped to the selected service and the technical report's environment. Customer percentages use all scoped accounts as the denominator. The affected percentage includes confirmed and observed accounts. Unknown and no-recent-evidence accounts remain visible separately.

Monetary totals include only active accounts with fresh, manually supplied billing data. The default maximum billing age is 45 days from assessment creation in UTC and can be set per assessment. Stale billing, unknown amounts, and out-of-scope account statuses stay visible in each account row. A positive qualifying MRR or ARR identifies a known paying account. A known zero and missing billing are distinguished. Explicit ARR takes precedence. When ARR is missing and a fresh MRR exists, estimated ARR is annualized as 12 times MRR with the basis recorded. MRR is never inferred from ARR.

Each currency receives its own totals and percentages. Estimated exposure sums the confirmed and observed buckets within that currency. The broader amount requiring assessment also includes the unknown and no-recent-evidence buckets. Percentages use the known qualifying portfolio MRR or ARR for that currency and are rounded to two decimals. A zero denominator returns null. Missing or stale amounts are counted separately so a partial portfolio total is visible. Currency conversion and actual losses are outside this methodology.

### Illustrative summary

For three fictional accounts with confirmed, observed, and unknown exposures, respectively, an example executive report would show the following amounts. These are example inputs for documentation and tests.

| Category | Accounts | USD MRR | USD ARR when annualized |
| --- | ---: | ---: | ---: |
| Confirmed | 1 | 2,000.00 | 24,000.00 |
| Observed / potential | 1 | 1,000.00 | 12,000.00 |
| Unknown | 1 | 500.00 | 6,000.00 |
| Estimated exposure | 2 | 3,000.00 | 36,000.00 |
| Requiring assessment | 3 | 3,500.00 | 42,000.00 |

Known-MRR exposure is 85.71% of the example portfolio. Technical evidence puts 66.67% of its accounts in the confirmed or observed cohort. The report's customer rows identify the evidence behind each category and record the billable input date, currency, and ARR basis.

| Example customer | Consumer | Breaking change | Evidence | Priority and next action |
| --- | --- | --- | --- | --- |
| A, Standard plan | `acct_example_a` | `GET /users/{id}` removes `/email` | Fresh client-test confirmation | High. Contact the integration owner and validate a compatibility path. |
| B, Standard plan | `acct_example_b` | Same field removal | Fresh response exposure | Medium. Test the client and prepare migration guidance. |
| C, plan unknown | `acct_example_c` | Same field removal | Recent endpoint activity with unknown field dependency | Insufficient evidence. Request confirmation and review capture coverage. |

The engineering section retains the complete breaking finding, evidence window, counts of observed consumers, and coverage limitations from the technical report.

### Priority and scenarios

An explicitly confirmed breaking finding or confirmation across multiple distinct potentially breaking fields is critical. A single potentially breaking confirmed field is high priority. Observed use across multiple distinct fields and consumers can also receive high priority. Other observed exposure is medium. Unknown or missing recent evidence receives insufficient evidence; a report without breaking findings is low.

Within a priority, exposure classification, distinct findings and consumers, and the freshest supporting evidence sort first. Near-term renewal (within 30 days) and segment are subsequent tie-breakers. Revenue is compared only within the same currency after those factors. Each account receives priority reasons and an engineering or customer-success action. The priority describes investigation and mitigation urgency.

Scenario analysis uses a saved business report and explicit assumptions:

- **Deploy now** uses the original exposure snapshot.
- **Delay** keeps the existing contract now and shows the original cohort at the planned deployment date.
- **Backward-compatible version** assumes the existing contract stays available to all mapped accounts.
- **Migration period** keeps the existing contract available until the specified date and shows the residual if no further migrations are assumed.
- **Migrate before deprecation** keeps the existing contract now and excludes only the explicitly listed migrated accounts at deprecation.

Outputs show immediate and, when applicable, deprecation exposure, affected account IDs, source findings with coverage, and recommended engineering actions. These calculations remain estimates based on assumptions supplied by the reviewer. They cause no rollout, subscription changes, or billing operations.

## API reference

Paths are relative to `/v3/tenants/{tenant_id}`.

| Method and path | Access and behavior |
| --- | --- |
| `PUT /credentials` | Platform operator. Supply `admin_sha256` and `reader_sha256` to provision or rotate both roles. |
| `PUT /services/{service_id}` | Platform operator. Permanently assign a technical service namespace to the tenant. |
| `POST /customers` · `PATCH /customers/{customer_id}` | Tenant admin. Create or update validated manual account and billing data. |
| `POST /customers/import` | Tenant admin. Submit an atomic `text/csv` import. |
| `GET /customers` · `GET /customers/{customer_id}` | Tenant reader or admin. List or retrieve account data. Lists support status, segment, and currency filters. |
| `POST /customers/{customer_id}/consumers` | Tenant admin. Map `service_id`, `consumer_id`, and `environment` with optional `source` and `api_version`. Environment defaults to `legacy` for v1 evidence. |
| `GET /customers/{customer_id}/consumers` | Tenant reader or admin. Page through explicit consumer mappings. |
| `DELETE /customers/{customer_id}/consumers/{consumer_id}` | Tenant admin. Remove mapping identified by the `service_id` and `environment` query parameters. |
| `GET /customers/{customer_id}/impact` | Tenant reader or admin. Page through the account's assessment history. |
| `POST /business-impact/reports` | Tenant admin. Supply `service_id`, `technical_report_id`, and optionally `max_billing_age_days`. |
| `GET /business-impact/summary` | Tenant reader or admin. Read the latest executive summary for a required `service_id` and optional `environment`. |
| `GET /business-impact/reports` · `GET /business-impact/reports/{report_id}` | Tenant reader or admin. List by service and environment or retrieve the full private report JSON. |
| `GET /business-impact/reports/{report_id}/customers` | Tenant reader or admin. Page through the saved priority table and optionally filter by `exposure` and `priority`. |
| `GET /business-impact/reports/compare` | Tenant reader or admin. Supply `previous` and `current` report IDs for the same service and environment. Includes account transitions, version-label changes, and per-currency exposure movements. |
| `POST /business-impact/scenarios` | Tenant reader or admin. Supply `report_id`, `scenario`, and its required assumptions. |
| `GET /business-impact/audit` | Tenant admin. Page through account, mapping, credential, and retention actions. |
| `DELETE /business-impact/reports?before=<ISO timestamp>` | Tenant admin. Delete up to 100 older assessments and their account projections per call. Repeat with the same cutoff for the next batch. |

Lists support `limit` (1–100) and the returned `next_after` or `next_before` cursor. Comparison includes previously confirmed revenue that is no longer confirmed in the later snapshot. A removed mapping or weaker evidence can produce this result, so a migration outcome requires separate verification. Audit events identify the role, action, target, time, and changed field names. Audit events retain no financial values, CSV rows, or token digests.

## Migration, verification, and rollout

Migration 4 adds tenant credentials, service assignments, customer accounts, consumer mappings, assessment and customer history, and audit tables to SQLite and PostgreSQL. Composite foreign keys protect tenant joins. Imports and writes are transactional. Assessments read technical and business inputs from a consistent database snapshot and then save the priced and unpriced cohorts together. The original technical report can change independently of billing data, and later updates leave stored business assessments reproducible.

```sh
python -m impact.migrate
python -m pytest -q
node --test tests/test_express_collector.cjs
```

Configure a disposable PostgreSQL URL through `API_IMPACT_TEST_DATABASE_URL` to exercise both databases. Back up the production database and validate migration 4 on a staging copy. Older binaries with fixed migration versions require their previous database snapshot if rolled back. Assessment creation caps mapped accounts at 2,500, mappings at 10,000, and the private JSON snapshot at 3.5 MB. Use service and environment boundaries to scope large assessments.

Keep tenant credentials in a secret manager, scope export access to roles that need financial data, and set report retention with explicit cutoffs. Account data and audit events remain until separately managed by the operator. A future phase can add named user roles, account erasure workflows, monitored billing connectors, and pre-aggregated reporting for large portfolios. Validate mappings and authoritative billing on staging before pilot rollout.
