# SpecFerry supervised pilot

This revision keeps the product free. Use a disposable database or an approved staging route. Reviews are advisory. The benchmark measures reads after aggregation, with synthetic events inserted by SQL. It does not establish ingestion throughput or safe production volume.

## First review

1. Open `/app#shipping` without an account. The same five successful synthetic calls to POST /orders are evaluated at two proposed carrier lengths. Three would fail at five characters. None would fail at ten. The third partner has no checks. The alternative is illustrative. Real rule sets are separate samples.
2. Choose **Review my last API change**. In API contracts upload bundled baseline and candidate JSON. A manual upload has no verified candidate SHA. For local validation connect the GitHub App, select an authorized repository and review its PR. Keep private customer names and financial data out of GitHub comments.
3. Use one collector per server. In Settings issue an ingestion key and save it directly in your server secret manager. Use a trusted account resolver after authentication. Map opaque consumer IDs in Customers. Approve only the field pointers needed for the change. Check the remaining batch budget on Overview. Receiving traffic alone tells you nothing about field capture.
4. Open the saved release review. Choose a supported request change, inspect the rule and select 5% exploratory or 100% sampling for an hour. Deploy the approved rule set separately. Reassess to create a fresh snapshot. Record an owner, decision and evidence reference. Ask for client tests for response dependencies.
5. Register a named workflow via `POST /v3/tenants/{tenant}/release-workflows` and send paired start and completion events. Check rollout against a successful deployment of the exact candidate SHA. Enter the workflow name to inspect 400 and 422 counts, starts, completions, pending outcomes and missing signals by partner. Enter explicit control partner IDs and a reason if appropriate. Review missing instrumentation and version exclusions before interpreting rates.

### Evidence gates

Presence, confirmation, stale confirmation and observed violations remain separate in the private API. Every matching rule set is shown independently, up to 32 sets. Never sum their denominators. A measured violation from an older matching set stays visible. Expiration only affects confidence in a passing sample. A server sending a response field cannot prove the client uses it.

For a clean label each mapped integration needs 20 baseline-valid checks over at least 15 elapsed minutes with a check in the last 10 minutes. The bundle must be active, fully sampled, cover all risky findings on that operation and have complete analysis. Unidentified requests, drops, a recorded quota interruption during the bundle or skipped checks for the integration prevent qualification. Historical snapshots without timing information remain inconclusive. The limits are conservative pilot rules, without statistical guarantees.

A pass never silently removes field exposure or makes an automatic comparison account. `comparison_accounts` on rollout now requires a nonblank `comparison_reason`. Omit both fields to leave controls empty. With matching validation only qualified partners without violations or confirmations are candidates. Without validation only an explicitly attested unflagged account in a complete analysis is eligible. Review the resolved fraction alongside misses. Unresolved decisions are unknown.

## Access and collection

- Browser requests use `X-Impact-Access: reference`, same-origin checks and an HttpOnly SameSite=Strict cookie bound to the host. References expire after 12 hours or seven days when remembered. Sign-out deletes the reference. Only digests are stored for session references. The browser no longer downloads reusable owner and reporting credentials.
- An owner can invite a named reader or administrator under Settings. Give the person the workspace and member names and the one-use invitation privately. Invitations expire after 24 hours. The member selects team sign-in on `/app#login` and chooses a personal password. Readers can view reports. The server blocks their writes. Owners can revoke and re-invite a member who loses access.
- Each person can enroll a time-based authenticator in Settings. Keep the recovery code separate. Using it with the password removes that factor, invalidates other sessions and allows enrollment again. It cannot recover a forgotten owner password. The deployment operator token derives the authenticator encryption key. Plan reenrollment before changing that secret. Keep it stable across workers.
- Existing bearer clients remain supported. Older login clients without the reference header can still obtain role credentials before MFA or ingestion rotation. Enrolling owner MFA disables legacy password and file restoration for that workspace. Existing bearer credentials are independent of MFA. Inventory and rotate exported credentials separately. Ingestion rotation invalidates the previous ingestion credential immediately, including old backup-file access. The owner can still sign in on the current dashboard.
- `GET /v3/tenants/{tenant}/runtime/capture-budget` takes service_id and environment. Self-service limits are shared across all streams, 2,400 writes per day and 120 per minute. A rejection leaves a persistent unknown-coverage warning with its timestamp. Re-check route-level coverage even after quotas reset. Check SDK drops too. A network or local queue loss may never reach the server.

## Release and operations

Revision 12 adds runtime summaries and watermarks, a GitHub delivery outbox, workspace sessions, invitations, authenticator records and rejected-batch history. The previous binary refuses a newer ledger. Stop writers, back up the database and test restoration on a different database before migrating. To roll back before reopening writes, restore the pre-upgrade backup and restart the matching binary. After reopening, reconcile newer writes first. Do not delete ledger entries or silently downgrade.

For a fresh local PowerShell session, use Python 3.14, Node 20+ and oasdiff 1.45.0 on PATH. Ensure hosted database variables are unset. For PostgreSQL, set API_IMPACT_DATABASE_URL explicitly to a disposable database instead.

```powershell
python -m pip install -r requirements-dev.txt
npm ci --prefix integrations/express --ignore-scripts
$env:API_IMPACT_DB = 'data/pilot.sqlite3'
$env:API_IMPACT_TOKEN = python -c "import secrets; print(secrets.token_urlsafe(48))"
$env:API_IMPACT_SELF_SERVICE = '1'
python -m impact.migrate
$env:SPECFERRY_MIGRATIONS = 'verify'
$env:SPECFERRY_EXTERNAL_WORKER = '1'
python -m impact.worker --once
python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

### Hosted recovery

On the primary installation the Runtime health workflow calls `POST /v3/internal/worker/run` on Vercel every five minutes. Keep inline GitHub processing enabled for immediate PR feedback. The hosted sweep recovers queued work, updates rollups, evaluates active scopes and retries eligible runtime deliveries. It cannot prune data or accept target arguments. The endpoint requires a separate bearer secret and returns aggregate counters. PostgreSQL rejects overlapping sweeps. A delayed GitHub schedule can delay retries. Use **Actions → Runtime health → Run workflow** to trigger an immediate pass.

For a new installation, update the workflow's fixed destination to your own trusted HTTPS host. Generate an independent high-entropy token and keep it only in the Actions secret `SPECFERRY_WORKER_TOKEN`. Configure its lowercase hex SHA-256 digest in production as `SPECFERRY_WORKER_SHA256`, redeploy and set the Actions variable `SPECFERRY_WORKER_ENABLED=true`. Do not reuse operator or tenant credentials. Without that variable, the existing single-service job remains available under its original opt-in flag.

### Standalone alternative

Use a secret manager to share the same configuration with one dedicated worker. Run `python -m impact.worker` continuously or schedule `python -m impact.worker --once` every minute. Add `--prune` only when retention is approved. Choose one scheduler for a database. Running the web server alone does not run the scheduler. Existing installations without the external-worker flag still attempt inline GitHub processing. The worker is needed for recovery.

The worker discovers active service and environment pairs from events, policies, outcomes and runtime records. Each pass advances at most one day of closed hours per scope. It evaluates health and retries eligible runtime deliveries. Inspect error counters, oldest queued age, rejected batches and watermarks. GitHub deliveries use a scoped unique ID, a 180-second lease and at most four attempts. A lost publish response triggers reconciliation by app ID and comment marker before another write. Reconciliation scans up to 1,000 comments. Test with the installed app before enabling automatic publication. Network partitions and missing GitHub attribution can still require manual review.

### Storage and retention

| Data | Handling |
|---|---|
| Runtime events and minute/hour summaries | Scope-specific retention. Prune removes at most 10,000 raw rows per scope per sweep. Reschedule until caught up. |
| Workflow events | 30 days with pruning enabled. |
| Field evidence, reports, decisions, customer imports, notifications, GitHub state and workspace accounts | Retained separately. Use the offline retirement inventory for a single self-service tenant. Runtime pruning preserves these records. |
| Database backups, exported evidence, external comments and delivered notifications | Outside the application database. Track separate expiry, purge and restore procedures. |

With writers stopped, run `python -m impact.retirement --tenant TENANT --service SERVICE --handle HANDLE` to inventory a workspace. Only an exact single-service console binding is eligible. Adding `--apply` permanently removes that scope in one transaction. Reapply approved retirements to restored copies before serving traffic again. There is no automatic deletion from third-party systems or archived backups.

### Verification

```powershell
python -m pytest -q
node --test tests/test_express_collector.cjs tests/test_github_console.mjs tests/test_specferry_console.mjs tests/test_node_sdk.cjs
python -m pip install playwright
python -m playwright install chromium
python tests/review_browser.py
$env:RUN_REVIEW_LOAD = '1'
python -m pytest -qs tests/test_runtime.py -k review_capacity
```

Set API_IMPACT_TEST_DATABASE_URL to a disposable PostgreSQL instance for those test cases. The browser test creates a temporary local database and removes hosted credentials from the server environment.

The two-reader fixture runs 20 dashboard requests after summarizing 48 hours. SQL totals and all timeline buckets are checked. Local p95 in seconds from one run follows.

| Observations per second | Events | SQLite | PostgreSQL |
|---|---:|---:|---:|
| 1 | 172,800 | 0.174 | 0.251 |
| 10 | 1,728,000 | 0.126 | 0.269 |

Dashboard quantiles above the raw cap use the upper observed latency per merged band. Raw edges and dirty hours remain queryable. Late arrivals reopen the affected hour. High cardinality still has a 100,000-group guard. Issues use bounded grouped SQL over raw diagnostics. Historical reports retain synchronous limits of 250,000 events and 25,000 consumer rows. A separate oversized-analysis queue, daily field summaries, managed connection pooling, live same-sample alternative rules, a hosted partner test page and a production backup and failover rehearsal remain open. No customer traffic, buyer outcomes or production uptime are implied by these tests.
