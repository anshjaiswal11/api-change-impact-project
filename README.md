# API Change Impact

A backend for release reviewers who need to know which customer integrations a REST API change could affect. It compares two bundled OpenAPI specs with oasdiff, then joins response-field changes to evidence stored in SQLite. Version 3 adds a GitHub pull request comment backed by the same live evidence collected by the FastAPI integration.

[Project overview and roadmap status](project.md)

The hosted backend source is at the repository root. The separate [live Orders demo](demos/live-orders/README.md) can be deployed from its own directory. [Express and public GitHub pilot integrations](integrations/README.md) are included as reference code.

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

The workflow runs code from the trusted workflow revision. It fetches the test merge into a temporary bare Git repository and reads only the configured OpenAPI file as JSON data. It needs repository contents read and pull requests write. Customer impact remains advisory. A missing or stale merge preview produces an unavailable report for the analyzed revision. Reviewers can identify that revision from the base and head SHAs in the comment. [GitHub workflow security guidance](https://docs.github.com/en/actions/reference/security/securely-using-pull_request_target)

## Run locally

Use Python 3.11 or later and the [oasdiff 1.45.0 executable for your platform](https://github.com/oasdiff/oasdiff/releases/tag/v1.45.0). Extract the executable and put it on PATH or provide its absolute path in `OASDIFF_BIN`.

From this directory in PowerShell:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:OASDIFF_BIN = 'C:\path\to\oasdiff.exe'
$env:API_IMPACT_TOKEN = 'local-demo-token-2026'
$env:API_IMPACT_INGEST_TOKENS = '{"pilot-orders":"local-collector-token-2026"}'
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
| `POST /v1/services/{service_id}/impact-reports` | Compare two specs and return customer impact by changed field. |

The POST endpoints take an `Authorization: Bearer <token>` header. The operator token can generate reports and ingest any evidence across services. A collector token can submit `response_seen` evidence only for its configured service. A report token can generate reports only for its configured service. Confirmed dependencies require the operator token.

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

## Scope and pilot measurement

The initial analyzer covers property removals and type changes on object fields, including nested objects, in explicit successful `application/json` responses on matching paths and methods. Endpoint and response removals, array items, composed-schema branches, request changes, and other media types are beyond this analyzer's scope. An empty report means zero findings within that scope.

During the pilot, pick one upcoming change and record how long it takes the team to identify customers using its current tools. Compare the report's endpoint account count with accounts that have field evidence. Record any release decision the report changes and check collector drops or skips before drawing conclusions.

## Verification

Install `requirements-dev.txt` in the same environment, keep oasdiff on PATH or set `OASDIFF_BIN`, and run:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```
