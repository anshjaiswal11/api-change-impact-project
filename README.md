# SpecFerry · API Change Impact

This checkout includes a free [supervised release-review pilot](docs/production-review.md). Open `/app#shipping` locally to compare two carrier limits without signing in. Review the revision 12 migration, worker, access changes and test results before deployment.

The [homepage](https://api-impact-console.vercel.app/) explains change impact with a sample report. [Explore the demo](https://api-impact-console.vercel.app/app) without credentials or [choose an integration](https://api-impact-console.vercel.app/#integrations). Use the [separate staging environment](https://api-change-impact-staging.vercel.app/) for test data.

The dashboard is at `/app`. Link to `/app#login`, `/app#signup` or `/app#setup=` followed by `node`, `fastapi`, `github` or `openapi`. Setup links open the live API view after authentication. The legacy file launcher and private report links at `/#connect` and `/#review=…` still work. Enable `API_IMPACT_SELF_SERVICE=1` for workspace creation. File-only deployments still require an existing workspace file.

## Node.js quick start · 0.10.0

Choose [Set up Node.js](https://api-impact-console.vercel.app/app#setup=node) and create a workspace or sign in. Copy the server variables, store the ingestion key in your secret manager and install the hosted package. You can begin without a GitHub repository or an OpenAPI document.

```sh
npm install https://api-impact-console.vercel.app/console/specferry-node.tgz
```

```js
const { monitor } = require('@specferry/node');
const sf = monitor(app); // before registering Express or Fastify routes
```

Restart the application, call a route, then refresh **Investigate**. Keep the workspace, host and ingestion key in the same environment. [Node setup and privacy limits](integrations/express/README.md) · [Failure analysis and database upgrade](docs/investigations.md)

[Free release review backend · setup, API calls, migration and verification](docs/specferry.md)

Version 0.9.0 brings proposed request checks into the customer's FastAPI process. A release owner can follow a GitHub advisory into a private partner report, assign migrations, review client tests and compare 400 and 422 rates after deployment. The technical and business APIs remain available. No subscription or payment is required.

> **For recruiters:** Know which customer integrations an API change could break — before you ship it. Compares OpenAPI specs, joins findings to usage evidence, and reports impact on GitHub pull requests.

**Problem:** API changes silently break customer integrations; reviewers cannot see who is affected from a diff alone.
**What I built:** OpenAPI diffing with oasdiff, field-level evidence, tenant-scoped business impact, deprecation/migration tracking, GitHub PR advisory comments, a hosted console, and runtime health diagnostics. Includes tests, demos, and Express/FastAPI collector integrations.
**Stack:** Python · FastAPI · PostgreSQL/SQLite · OpenAPI · GitHub Apps/PR comments
**Try it:** Hosted console linked in *Get your first impact report* below, or run locally — see *Run locally*.
**Author:** Ansh Jaiswal — Software Developer Intern @ AetherNova, B.Tech CSE 2027, LPU · [LinkedIn](https://www.linkedin.com/in/anshjais)

---
A backend for release reviewers who need to know which customer integrations a REST API change could affect. It compares bundled OpenAPI specifications with oasdiff and joins findings to privacy-conscious evidence in PostgreSQL or SQLite. It provides field-level evidence, tenant-scoped business impact, deprecation and migration tracking, and runtime health diagnostics for operators.

[Project overview and roadmap status](project.md) · [Phase 1 architecture and rollout](docs/phase-1.md) · [Phase 2 collector, API, and migration guide](docs/phase-2.md) · [Phase 3 business impact guide](docs/phase-3.md) · [Phase 4 lifecycle and migration guide](docs/phase-4.md) · [Phase 5 runtime health guide](docs/phase-5.md)

The hosted backend source is at the repository root. The separate [live Orders demo](demos/live-orders/README.md) can be deployed from its own directory. [Express and public GitHub pilot integrations](integrations/README.md) are included as reference code.

## Get your first impact report

1. Open [GitHub setup](https://api-impact-console.vercel.app/app#setup=github) and create a workspace. No workspace file is required.
2. Choose **Connect GitHub**, install the app on selected repositories, then authorize it on GitHub. If already installed, choose **Use existing installation**.
3. Select the repository, check the OpenAPI JSON path and supply a public API URL or an open PR number. Choose **Enable automatic comments & get report**. No personal token, repository secrets or workflow file is needed.
4. Open a same-repository PR. The app posts an aggregate advisory and updates it on new commits. Use **Release reviews** for the private findings. **Compare manually** remains available for one-off uploads.
5. Open **Set up FastAPI or Express** for the collector kit. Deploy the instrumented route, make an authenticated request and rerun the PR to include observed traffic. Without telemetry the impact is unknown.

The [console guide](docs/console.md) covers access, evidence interpretation, privacy and pilot limits. For an isolated example, check **Start with sample data** at signup.

## Monitor API health and customer failures

Phase 5 adds an opt-in runtime stream for FastAPI and Express. Apply migration 6, bind the service to a tenant, and enable approved route templates. The collector sends request duration, status, and an optional pseudonymous identity to `POST /v1/services/{service_id}/telemetry`. Existing field evidence remains separate.

Read `GET /v3/tenants/{tenant_id}/runtime/dashboard?service_id=orders&environment=production` with a private tenant token. An admin can run `POST /evaluate` under the same runtime prefix and query parameters to compare latency, traffic, and failures with a baseline, review anomalies, and group them into incidents. Continuous evaluation requires a scheduler. The included GitHub Actions job is disabled by default. [Setup, endpoint reference, scoring, and examples](docs/phase-5.md)

## Use Phase 4 lifecycle management

Apply migration 5 and use the existing tenant roles under `/v3/tenants/{tenant_id}` to record deprecations, assign migrations, verify replacement traffic, and save sunset readiness assessments. For advisory GitHub lifecycle previews, install the Phase 4 kit or copy its additional reporter at `integrations/github/public-repo/integrations/github/pr_impact.py` and set `API_IMPACT_LIFECYCLE=true`. Set `API_IMPACT_REPORT_ENVIRONMENT=legacy` for v1 collectors. Email and webhook delivery require configured adapters. [Lifecycle APIs, policy rules, and examples](docs/phase-4.md)

## Use Phase 2 field intelligence

Set a non-legacy `environment` on the FastAPI collector or configure the Express `observeInteractionJson` middleware. Enable specific request and response JSON Pointer allowlists after establishing a trusted account identity. Use `GET /v2/services/{service_id}/consumers`, `/fields/consumers`, and `/coverage` to inspect the resulting evidence. Send `field_level: true` and the matching environment to the existing v2 report POST to save a field-level report. [Configuration, evidence formats, and endpoint details](docs/phase-2.md)

## Use Phase 3 business impact

Run migration 4, provision a tenant and its service assignments, and import customer accounts through validated JSON or CSV. Explicitly map opaque consumer IDs to those accounts. Use a tenant admin credential to create a business assessment from a saved v2 technical report. Read currency-separated exposure, account priorities, and scenarios under `/v3/tenants/{tenant_id}`. Billing data stays in the private business API. [Tenant setup, endpoint reference, and example](docs/phase-3.md)

## Onboard a customer

Create a dedicated service and write its two scoped credentials to a path outside Git checkouts. The command reads the impact operator token from the environment or prompts for it without echoing it. Run the same command with the same file to recover from an interrupted setup.

```sh
python onboard_customer.py issue --service customer-orders --credentials /secure/path/customer.json
python onboarding/build_kit.py api-change-impact-customer-kit.zip
```

Share the kit and pass the credential file through your secret manager. The customer installs the collector on one authenticated FastAPI route and runs the kit's GitHub installer. The installer checks their default-branch spec, stores only the report credential in GitHub, and opens a draft setup PR for them to review and merge. After that one-time merge, their API change PRs can get impact comments.

Newly issued services use persistent PostgreSQL credentials in the hosted backend and do not require a deployment for each signup. To remove a service's scoped access, run `python onboard_customer.py revoke --service customer-orders` with the operator token. Evidence is retained.

## Enable GitHub pull request reports

1. Deploy the impact backend at an HTTPS address reachable by the GitHub Actions runner. Set `API_IMPACT_REPORT_TOKENS` in that backend to a JSON map with a distinct report token for each service. For example, `{"orders":"<generated-random-report-token>"}` allows the workflow to request reports for `orders`. Continue using your existing collector token for evidence.
2. Commit `.github/workflows/api-change-impact.yml` and `integrations/github/pr_impact.py` to the target repository's default branch. Keep an existing bundled OpenAPI 3.0 or 3.1 JSON file at the configured path.
3. Set the following in the repository's **Settings → Secrets and variables → Actions**.

| Setting | Kind | Value |
|---|---|---|
| `API_IMPACT_REPORT_TOKEN` | Secret | The report token configured for this service in the backend. |
| `API_IMPACT_URL` | Variable | Base HTTPS URL of the impact backend. |
| `API_IMPACT_SERVICE_ID` | Variable | Service ID that the backend collector uses, such as `orders`. |
| `API_IMPACT_SPEC_PATH` | Variable | Repository-relative bundled JSON spec path. Defaults to `openapi.json`. |
| `API_IMPACT_LOOKBACK_DAYS` | Variable | Evidence window from 1 to 90 days. Defaults to 14. |

Open a pull request that removes a response field or changes its type. The action compares the current target revision with GitHub's test merge and verifies its parent commits. It writes one advisory comment per service and updates that comment when the PR changes. The comment shows confirmed dependencies, accounts observed receiving the field, and accounts with unknown dependency. It shows opaque account IDs for private, same-repository PRs and counts for public, internal, and fork PRs. Use **Actions → API customer impact → Run workflow** with an open PR number to refresh after new evidence arrives or the target branch advances. [GitHub test merge behavior](https://docs.github.com/en/rest/pulls/pulls#get-a-pull-request) · [GitHub PR comments](https://docs.github.com/en/rest/issues/comments)

The repository workflow checks out the default branch at the PR base SHA. It fetches the test merge into a temporary bare Git repository and reads only the configured OpenAPI file as JSON data. It needs repository contents read and pull requests write. Automatic runs require a same-repository PR into the default branch and a configured backend URL or service ID. Run the workflow manually from the default branch to review an external contribution. Manual runs validate the full configuration. Customer impact remains advisory. A missing or stale merge preview produces an unavailable report for the analyzed revision. Reviewers can identify that revision from the base and head SHAs in the comment.

## Run locally

Use Python 3.11 or later and the [oasdiff 1.45.0 executable for your platform](https://github.com/oasdiff/oasdiff/releases/tag/v1.45.0). Extract the executable and put it on PATH or provide its absolute path in `OASDIFF_BIN`.

From this directory in PowerShell:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:OASDIFF_BIN = 'C:\path\to\oasdiff.exe'
$env:API_IMPACT_TOKEN = 'local-demo-token-2026'
$env:API_IMPACT_INGEST_TOKENS = '{"pilot-orders":"local-collector-token-2026"}'
.\.venv\Scripts\python.exe -m impact.migrate
.\.venv\Scripts\python.exe -m uvicorn impact.api:create_app --factory --host 127.0.0.1 --port 8000
```

Start the sample Orders API in a second PowerShell window from this directory.

```powershell
$env:PILOT_INGEST_TOKEN = 'local-collector-token-2026'
.\.venv\Scripts\python.exe -m uvicorn examples.pilot_api:create_app --factory --host 127.0.0.1 --port 8001
```

In a third window, call the Orders API and open the impact report.

```powershell
$env:API_IMPACT_TOKEN = 'local-demo-token-2026'
.\.venv\Scripts\python.exe -m examples.pilot_demo
```

The report shows three accounts observed on `GET /orders/{id}`. Two responses contained `/delivery/estimated_date` and evidence for that field is unknown for the third account. The demo also prints collector delivery and drop counters. Set `API_IMPACT_URL`, `PILOT_ORDERS_URL`, or `PILOT_SERVICE_ID` if using different addresses or a different service ID. Use the same service ID in the backend's collector token map.

Interactive API docs are available at [localhost:8000/docs](http://127.0.0.1:8000/docs). Set `API_IMPACT_DB` to choose a different SQLite file. The default is `data/evidence.sqlite3`. The original seeded-evidence demo remains available with `python examples/demo.py`.

## Hosted backend

The Vercel entry point is `app.py`. Its build downloads a checksum-pinned Linux oasdiff binary. The hosted service requires a PostgreSQL connection through `API_IMPACT_DATABASE_URL` or the Vercel storage integration's `DATABASE_URL`. Local runs default to SQLite. [FastAPI on Vercel](https://vercel.com/docs/frameworks/backend/fastapi)

Run `python -m impact.migrate` against the target database before release. The app also checks and applies pending migrations at startup for existing deployment setups. Back up the database, rehearse on a staging copy, and configure edge rate limits for ingestion and analysis before exposing the upgraded backend. [Migration and deployment steps](docs/phase-1.md#migrate-and-deploy) · [Phase 2 migration and verification](docs/phase-2.md#migrate-verify-and-operate)

Set `API_IMPACT_TOKEN` and the service-scoped `API_IMPACT_REPORT_TOKENS` map as production secrets. Use the operator token to import existing observations through the evidence endpoint. Keep event IDs and timestamps intact so retries preserve the original evidence. Confirm that the hosted report contains the expected accounts before switching the GitHub repository's `API_IMPACT_URL`, then dispatch the workflow against an open pull request.

## Connect a FastAPI service

Install this project in the FastAPI application's environment with `python -m pip install /path/to/api-change-impact`. The collector can run inside the application using its existing routes and authentication. Run oasdiff with the impact backend.

1. Set a unique ingest token for the service in the backend's `API_IMPACT_INGEST_TOKENS` JSON map. Give that credential to the service as a secret and use an HTTPS impact URL for remote deployments.
2. Configure explicit method, OpenAPI route template, status and JSON Pointer rules. Choose which fields to observe before collecting traffic.
3. Use `collector.route_class()` on the selected `APIRouter` before registering routes, and include `async with collector.run()` in the host application's lifespan. Pass an existing `APIRoute` subclass to `route_class()` to preserve its behavior. [FastAPI custom routing](https://fastapi.tiangolo.com/how-to/custom-request-and-route/)
4. Set `request.state.api_impact_consumer_id` to a stable opaque account ID after the application's own authentication has identified the caller.

```python
from fastapi import APIRouter
from impact.collector import FastAPICollector

collector = FastAPICollector(
    impact_url="https://impact.example.test",
    service_id="pilot-orders",
    ingest_token=secret_from_your_environment,
    rules={("GET", "/orders/{id}", 200): ["/delivery/estimated_date"]},
)
router = APIRouter(route_class=collector.route_class())
```

See `examples/pilot_api.py` for the complete lifecycle and authentication wiring. The collector examines rendered JSON objects inside the API process, before the network sends them. It queues only approved field paths and structural metadata. IDs must come from the host application's trusted account mapping. Streams, encoded responses, non-object JSON and bodies above the configured size limit are skipped.

A background worker batches observations and makes bounded retries using the same event IDs. `collector.stats()` reports enqueued, delivered, dropped and skipped observations per app process. The queue is in memory. Sustained delivery failures, overload and process loss can leave gaps in evidence. Use a dedicated impact backend per pilot environment where separate operator data access is required.

## API

| Endpoint | Purpose |
|---|---|
| `GET /healthz` | Check that the service is up. |
| `POST /v1/services/{service_id}/evidence` | Ingest evidence in batches of up to 500 events. |
| `POST /v1/services/{service_id}/impact-reports` | Compare two specs and return the legacy GitHub-compatible report. |
| `POST /v2/services/{service_id}/impact-reports` | Compare two specs and save a versioned report and its evidence snapshot. |
| `GET /v2/services/{service_id}/impact-reports` | List saved reports with a `before` cursor. |
| `GET /v2/services/{service_id}/impact-reports/compare` | Compare report IDs provided as `previous` and `current`. |
| `GET /v2/services/{service_id}/impact-reports/{report_id}` | Read a saved report. |
| `GET /v2/services/{service_id}/impact-reports/{report_id}/findings/{change_id}/consumers` | Page through the saved consumer evidence for a finding. |
| `POST /v2/services/{service_id}/credentials/rotate` | Atomically replace a service's database-managed credentials. Operator only. |
| `DELETE /v2/services/{service_id}/evidence?before=...` | Advance the retention cutoff and remove a batch of expired evidence. Operator only. |

The service endpoints take an `Authorization: Bearer <token>` header. The operator token can generate reports and ingest evidence across services. A collector token can submit `response_seen` evidence for its configured service. A report token can generate and read reports for its configured service. Confirmed dependencies require the operator token. Writes under `/v1` and `/v2` have a 4 MiB body limit. Analysis also limits each bundled OpenAPI document to 1 MB after serialization.

### Send evidence

```json
{
  "events": [
    {
      "event_id": "81afbda2-cf5d-4cf3-95be-cca1af184c02",
      "kind": "response_seen",
      "consumer_id": "customer_019",
      "observed_at": "2026-12-15T08:30:00Z",
      "method": "GET",
      "path_template": "/orders/{id}",
      "status_code": 200,
      "fields": ["/delivery/estimated_date", "/item_count"]
    }
  ]
}
```

Use a stable, opaque consumer ID and the route template from the OpenAPI spec. Emit evidence for `application/json` responses and send only approved structural field paths in JSON Pointer syntax. Strip values at the source and leave out concrete URLs, credentials, headers, and payloads. Preserve each event UUID across retries. Repeating equivalent evidence is accepted. Reusing an ID for different evidence returns 409 and rolls back the batch.

A `dependency_confirmed` event uses the same route and consumer fields with a single `field` and a `source` of `client_test`, `sdk_signal`, or `customer_confirmation`. Send it when that source confirms the dependency.

### Read a report

Send `baseline` and `candidate` as OpenAPI JSON objects. Set `lookback_days` (default 14, maximum 90) and optionally `as_of` as a timestamp with a UTC offset. Bundle references inside each document.

| Classification | Evidence within the selected window |
|---|---|
| `confirmed_dependency` | A client test, SDK signal, or customer confirmation identified a dependency on this field. |
| `observed_in_response` | The field was present in a response sent to this consumer. |
| `unknown` | The consumer received this response status on the endpoint, with no evidence for this field. |

Coverage counts show how many consumers received the response or field, and how many dependencies were confirmed. Consumer IDs without evidence in the selected window are outside the report's coverage. A finding with zero counts still requires release judgment.

### Create and compare saved reports

Use the same `baseline` and `candidate` objects with the v2 POST. It accepts `freshness_days` (default 14, maximum 90), optional `baseline_version` and `candidate_version` labels, and optional full `baseline_git_sha` and `candidate_git_sha` values. When labels are omitted, the backend uses each spec's `info.version`. The 201 response contains the report ID, contract digests, the analysis and monitoring timestamps, and normalized findings with coverage and confidence. Use the consumer endpoint to see the saved account classifications and timestamps. List and consumer endpoints accept `limit` from 1 to 100 and return the next cursor when more rows exist.

`not_observed` indicates a historical account whose relevant response or dependency evidence falls outside the selected window. `unknown` indicates in-window account activity without an active confirmation or field observation. An exposed field still requires a valid separate confirmation to establish a dependency. Freshness is evaluated against both the monitoring window and the configured age limit. A report's safety assessment is always undetermined.

## Scope and pilot measurement

The v1 analyzer covers property removals and type changes on object fields in explicit successful `application/json` responses. The v2 analyzer also covers endpoint and method changes, response statuses and media types, request bodies, requiredness, nullability, enum values, array items, and composed schemas where oasdiff provides a structured change. The collectors continue to record allowlisted response-object fields. Request changes, array item fields, and other media types get contract findings with narrower or endpoint-level evidence. [Detailed scope and limitations](docs/phase-1.md#analysis-boundaries)

During the pilot, pick one upcoming change and record how long it takes the team to identify customers using its current tools. Compare the report's endpoint account count with accounts that have field evidence. Record any release decision the report changes and check collector drops or skips before drawing conclusions.

## Verification

Install `requirements-dev.txt` in the same environment, keep oasdiff on PATH or set `OASDIFF_BIN`, and run:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
```

Set `API_IMPACT_TEST_DATABASE_URL` to a disposable PostgreSQL database to run the PostgreSQL cases alongside SQLite. The backend CI workflow provisions both.
