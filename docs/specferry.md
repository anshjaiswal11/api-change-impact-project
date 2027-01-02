# SpecFerry release review

Version 0.9.0 implements the first 30 days of backend work for a free, single-service pilot. No subscription, checkout or model key is required. Account values are optional private data that an API provider can import for its own customers.

| Engineering window | Workflow available in this branch | Verification |
| --- | --- | --- |
| Days 1–7 | Review bundled contracts, inspect unsupported differences, connect request and response capture, join business reports and publish an aggregate advisory. | Six isolated changes in `test_six_release_checks`, the manual preview and the signed GitHub App lifecycle tests |
| Days 8–15 | Approve a rule set for one FastAPI operation, validate fixtures, then measure sampled successful requests locally. | `test_local_review_and_export` checks overlapping violations, privacy, duplicates, two partners and a fixed snapshot. |
| Days 16–30 | Assign a partner, attest a client test, approve a notice, check migration traffic and compare a rollout. | The partner, migration, notice and rollout tests in `tests/test_specferry.py` |

## Run locally

Use Python 3.14, Node and the pinned oasdiff 1.45.0 binary. Set `OASDIFF_BIN` to the absolute executable path on your machine. The Linux deployment build uses `python deploy/fetch_oasdiff.py`. In a fresh PowerShell session with no hosted database variables, run these commands from the repository root.

```powershell
python -m venv .venv
$py = (Resolve-Path .venv/Scripts/python.exe).Path
& $py -m pip install -r requirements-dev.txt
$env:OASDIFF_BIN = (Get-Command oasdiff -CommandType Application).Source
$env:API_IMPACT_DB = Join-Path (Get-Location) 'data/specferry.sqlite3'
$env:API_IMPACT_TOKEN = & $py -c "import secrets; print(secrets.token_urlsafe(48))"
$env:API_IMPACT_SELF_SERVICE = '1'
& $py -m impact.migrate --sqlite-path $env:API_IMPACT_DB
& $py -m uvicorn app:app --host 127.0.0.1 --port 8000
```

Open [the local API reference](http://127.0.0.1:8000/docs) for schemas and [the console](http://127.0.0.1:8000/) to create an empty workspace. Use a persistent operator secret and persistent PostgreSQL for a hosted instance. Configure the GitHub App on an HTTPS origin as described in [the console guide](console.md). Local verification does not need a GitHub installation.

```powershell
& $py check_release_impact.py --samples 50000
& $py -m pytest -q
node --test tests/test_express_collector.cjs tests/test_github_console.mjs tests/test_specferry_console.mjs
```

For both drivers, supply `API_IMPACT_TEST_DATABASE_URL` pointing at an isolated disposable PostgreSQL database before running pytest. The fixture creates and drops its own random schemas. The benchmark times the local measurement function only, including parsing and in-process aggregation. It excludes networking, ASGI handling and storage. The suite also exercises ingestion and analysis of 10,000 events per driver.

## Using the dashboard

**Overview** shows the service health assessment, request and error trends, the three largest failure groups, endpoint metrics, latency distribution and recent contract changes. Select a failure to see when it started in this window, affected accounts, upstream errors on the same requests and suggested checks. **Create incident** opens a prefilled form. Review the summary and severity before saving. Incidents track the route template, which can cover more than one HTTP method or version.

**Issues** searches route templates, HTTP codes, versions and error groups. Filter for new problems or consumers with no later success. New means absent from the preceding equal period with enough route and version traffic and consistent sampling. A later 2xx counts only after that consumer’s last failure in the group, on the same route, method and version. Anonymous requests cannot establish recovery. Upstream errors are correlations. Confirm the cause separately.

**Endpoints** ranks operations by traffic, failure count, P95 latency or route name. Select a route for response counts, a latency histogram, affected accounts and related issues. The first ten operations on Overview are a subset. Use Endpoints to explore all pages.

Use **Sign up free** or **Sign in** on the homepage. **Explore demo** opens a read-only example with synthetic data calculated in the browser. **Open a workspace file** accepts an existing backup for this origin. Refresh restores a signed-in workspace and its dashboard view. See [session lifetime and sign-out](console.md#returning-to-a-workspace). Press Ctrl+K to find pages and previously loaded customers or endpoints.

Use **Customers → Add customer → Link consumer** to associate the collector's opaque ID with an organization in the selected environment. **Traffic flow** groups observed requests by mapped account and endpoint, including a separate unmapped group. The dashboard returns the 100 busiest pairs and an omitted-request count. Each side of the diagram shows up to three nodes. Select a node to filter the opposite side and the route table. The trend chart covers two periods. The dashed divider separates the previous and current periods. Rate changes are in percentage points.

Use **API contracts** to inspect two JSON documents as expandable trees, then select **Analyze impact**. Trees display at most 450 entries to depth 12 without fetching references. **Release reviews** opens persisted snapshots, validation, decisions, migration tasks and approved inbox publication. Publishing to the inbox and outbound delivery are separate actions. The API instructions below cover operator setup and additional automation.

## 1. Start with one change

In this guide, `T` means `/v3/tenants/{tenant_id}` and `S` means `/v2/services/{service_id}`. Send bearer credentials in the Authorization header. Workspace admin manages reviews, rules and tasks. Tenant readers can view private reports. Technical report access, ingestion, client tests and partner notices use distinct credentials. Do not distribute the workspace backup to partners.

1. Map a trusted opaque API identity using `POST T/customers` and `POST T/customers/{customer_id}/consumers`. Use the same service and environment as the collector. The existing [CSV importer](phase-3.md) handles customer metadata.
2. Open a same-repository PR with the GitHub App installed or call `POST S/impact-reports` with the report key, bundled `baseline` and `candidate` documents, `field_level=true`, `environment=production` and the full `candidate_git_sha`. Use actual Git revisions. Verify changes in `findings` before approving rules.
3. The app automatically saves the business review. For a technical-only analysis call `POST T/business-impact/reports` with `service_id` and `technical_report_id`. Its returned `report_id` is the **review ID**. Use `GET T/release-reviews/{review_id}` for the immutable business and validation snapshots, partner predictions, decision history and outcome labels. Reassessing creates a new snapshot. The original technical report and business report remain addressable independently.
4. The app and manual preview identify changes and distinct consumers separately. The same consumer may be a sender, recipient and confirmed dependent. A recipient only shows the API delivered a field. A sender only shows the client supplied a field. No observation can prove absence of dependency. A request constraint needs local validation to establish a violation.

The analyzer uses structured JSON paths and the pinned breaking rules with a single 15-second process budget, external references disabled and bounded output. Header and query names are distinguished by `metadata.in`. JSON bounds include `before` and `after`. Equivalent checks share the structured change's ID. The report keeps matched rule IDs in `compatibility_rules`. Ambiguous matches stay visible as compatibility findings. Unscoped rules appear in coverage warnings. Unsupported deltas such as patterns, security settings, composition details, callbacks and unsupported parameters mark the analysis partial when detected. Completeness is relative to the emitted diff and supported keywords. The engine cannot certify undocumented behavior or all OpenAPI semantics. Older reports default to unassessed. GitHub stays advisory even with complete analysis.

## 2. Approve local measurements

Use the admin credential to `POST T/validation/rules`. The request explicitly selects up to 16 reviewed change IDs for one method and path.

```json
{
  "service_id": "orders",
  "report_id": "<technical report UUID>",
  "method": "POST",
  "path_template": "/orders",
  "approved_change_ids": ["<change ID from findings>"],
  "sample_rate": 0.05,
  "expires_in_minutes": 60
}
```

Use `GET T/validation/rules/{bundle_id}` to review the generated passing, failing and corrected synthetic examples before deployment. The fixture checks cover the projected baseline and candidate constraint only. The validator cannot certify an arbitrary full request. Use the ingestion key to fetch `GET S/validation-rules/{bundle_id}` over HTTPS during deployment. Mount the resulting JSON read-only as an approved configuration. Keep the config under your control. Pin its ID, service, operation, environment and revision. The API process never downloads or executes PR code.

```python
import json
import os
from pathlib import Path
from api_impact_collector.collector import FastAPICollector
from api_impact_collector.shadow import RuleSet

approved = RuleSet.model_validate_json(Path("approved-rules.json").read_bytes())
if str(approved.bundle_id) != os.environ["APPROVED_BUNDLE_ID"]:
    raise ValueError("Unexpected rule set")
collector = FastAPICollector(
    impact_url=os.environ["IMPACT_ORIGIN"],
    service_id=os.environ["API_IMPACT_SERVICE_ID"],
    ingest_token=os.environ["API_IMPACT_INGEST_TOKEN"],
    environment="production",
    rules={("POST", "/orders", 200): ["/tracking_code"]},
    request_rules={("POST", "/orders"): ["/carrier", "/weight"]},
    runtime_routes=[("POST", "/orders")],
    api_version=os.environ["DEPLOYED_VERSION"],
    review=approved,
)
```

Download the updated collector from `/console/collectors.zip` and install its `collector` directory. Use [the collector lifecycle](phase-2.md) with `async with collector.run()`, `app.add_middleware(collector.runtime_middleware)` and `app.router.route_class = collector.route_class()` before registering routes. Populate `request.state.api_impact_consumer_id` from trusted authentication. To measure validation failures, establish the identity in authentication middleware before framework body validation. Use `collector.flush` as a background task on request-scoped runtimes. Omit `review` to disable validation.

Only sampled 2xx responses enter the local check. Parameter checks inspect presence. JSON checks cover object requiredness, string length and numeric minimum, including nested object pointers. Arrays, unsupported types, malformed or duplicate-key JSON, missing identities and oversized or unread bodies stay out of the denominator. Only application-consumed bytes are tapped. There is no replay. The local cap is 64 KiB for validation, 128 headers, an 8 KiB query, 12 field segments and 16 rules. The two-millisecond elapsed guard discards slow results after evaluation. It cannot interrupt a running JSON parser. The collector bounds active captures, queue size and pending identity buckets. Its existing sample rate and observation window also apply.

The collector drains counts every minute, on flush and on graceful shutdown to `POST S/validation-counts`. Export includes bucket ID, minute, approved bundle ID, opaque consumer and counts. It excludes bodies, values and credentials. `would_fail / baseline_valid` counts each affected sample once across rules. The per-rule counts can overlap. Missing, skipped, sampled-out, dropped, unsupported and pre-existing failures stay separate. Transport failures remain in local collector statistics. Abrupt shutdown can lose pending counts.

Re-run the PR or create a fresh business review to attach the matching rule-set snapshots. Matching requires service, environment, SHA and both document digests. Multiple bundles are never summed. Compare the same rule set when interpreting daily results. An empty denominator yields a null failure rate.

## 3. Assign and verify partners

Use `POST T/release-reviews/{review_id}/tasks` with mapped `consumer_id`, risky `change_id`, opaque `owner`, ISO `due_date`, `action` and optional `migration_id`. Supported actions are `test_candidate`, `update_client`, `verify_replacement` and `confirm_usage`. GET the same path with limit and offset to list tasks. For the following calls, `P` means `T/partner-tasks/{task_id}`.

| Call | Effect |
| --- | --- |
| GET P | Returns current message and digest, latest 100 client test records and separate lifecycle evidence. |
| PUT P?revision=N | Reassign owner, date, action and migration. A revision invalidates approval and publication. |
| POST P/keys | Use purpose `client_test` or `notice` and `lifetime_hours` from 1 to 720. Store the one-time token in the appropriate partner's secret manager. |
| DELETE P/keys/{key_id} | Immediately revoke access. Historical results retain their key ID. |
| POST P/client-tests | A task-specific CI key accepts versioned baseline and candidate results. A failure by itself never confirms usage. |
| POST P/approve | Admin submits the exact `revision` and `message_digest` after human review. |
| POST P/publish?revision=N | Publish the approved revision to this partner's inbox. |
| GET P/notice | A separate task-specific notice credential reads only the approved published message. |
| POST P/send?revision=N | Explicitly deliver the published notice to the configured customer webhook. No automatic outbound send occurs. |

Run the partner's own parser against old and proposed synthetic fixtures in its CI. Submit a fresh UUID, timezone-aware time after assignment, `client_version`, opaque `test_reference`, `provenance` (ci, partner, sdk or pact), `baseline` and `candidate` (passed, failed or untested). Only set `confirms_dependency=true` with an explicit assertion, passing baseline and matching 2xx `status_code`. This writes scoped client-test evidence atomically for future analyses. The result describes that version and fixture. The server trusts the submitting partner's attestation. It never runs partner code. Link a [lifecycle migration](phase-4.md) to check replacement traffic, continued use of the old field and capture gaps separately. Explicit migration verification still uses the existing verification endpoint.

Optional `SPECFERRY_NOTICE_ROUTES` is a server-side JSON list of tenant ID, customer ID, trusted HTTPS URL and signing secret under the keys `tenant_id`, `customer_id`, `url` and `secret`. Use a distinct high-entropy signing secret of at least 32 bytes per destination. Receivers verify the HMAC-SHA256 signature in `X-Impact-Signature` over the exact body and deduplicate `Idempotency-Key`. Destinations are never taken from a PR or user request. A failed send needs an explicit retry.

## 4. Check the released artifact

On a signed merged PR event the app rechecks GitHub, compares the merged artifact with the original baseline and saves a separate review without replacing the PR prediction. Find `merge_state` and `merge_review_id` on `GET T/github`. If the live baseline has already changed, use `POST T/release-reviews/{review_id}/merged` with the original baseline, bundled merged candidate, environment, field-level flag and merged SHA. A mismatched baseline is rejected.

1. Register a successful deployment at `POST T/runtime/deployments?service_id=...&environment=...` with deployment ID, version, commit SHA, deployment timestamp, status and the exact technical report ID. See [runtime setup](phase-5.md).
2. Optionally approve one workflow via `POST T/release-workflows` with service ID, environment, method, path template, name and deadline in seconds. Send `events` to `POST S/completions` using the ingestion key. Each event has `environment`, `name`, opaque UUID `correlation_id`, `phase` (started or completed), `observed_at`, `consumer_id` and `api_version`. The same correlation ID must represent a single operation, version and consumer.
3. Call `POST T/release-reviews/{review_id}/rollout` with `deployment_id`, `baseline_version`, `method`, `path_template`, `window_minutes`, optional `workflow`, optional `comparison_accounts` and `minimum_samples`. The service checks the exact artifact and compares equal durations before and after deployment. Rates are fractions. Deltas are after minus before. Review sample counts, missing versions, late outcomes, missing completions, daily breakdowns and low-sample flags. A comparison group requires explicitly declared eligible accounts and a nonempty `comparison_reason`. See the [evidence gates and release runbook](production-review.md). Unclassified traffic stays separate. Timing alone cannot establish causation.
4. Append a review or outcome to `POST T/release-reviews/{review_id}/decisions` with `event_id`, `owner`, `customer_id`, `evidence_reference` and `decision`. Use `support_report` for a support reference. Distinguish confirmed failures, mitigations before release, evidenced unaffected accounts, reviewed false alarms and unresolved cases. A dismissed alert is not automatically a false alarm. GET the review for confirmed misses and the full decision trail.

## Migration and operating limits

Back up the database before rollout. Run `python -m impact.migrate` using `API_IMPACT_DATABASE_URL` for PostgreSQL. Revision 10 appends rule, count, review, assignment, credential, result, decision, workflow and completion tables and four GitHub job columns. Existing report IDs, credentials and contracts remain valid. Startup applies pending migrations under the existing lock. Older binaries reject unknown revisions, so use a coordinated rollout and restore a verified pre-upgrade backup for rollback.

The technical analyzer caps synchronous work at 300 findings, 250,000 scanned evidence events and 25,000 consumer rows. Retained history can contribute to the scan. Runtime comparisons cap at 100,000 observations. A validation summary caps at 100,000 buckets and 2,500 consumers. The latest reviewed rule set per revision is used for a single route. Daily summaries are calculated on read. Completion records older than 30 days are pruned on subsequent ingestion. Existing business-report pruning skips reviews with task or decision history. Review counts, tests, audit history and partner assignments need an operator retention plan before larger rollouts. Local validation applies to FastAPI. Express supports request and response presence capture. Durable queues, automatic retries for partner notices, and Express validation parity are outside the first 30 days.
