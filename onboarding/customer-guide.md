# Connect your API and GitHub repository

You need Python 3.11 or later, a FastAPI service, and a GitHub repository with a bundled OpenAPI 3.0 or 3.1 JSON file on its default branch. Your Api Change Impact operator provides a service credentials JSON file. Keep it outside your repositories and use its values in your secret stores.

## Connect one API route

Install the collector from this kit in your API application's environment.

~~~sh
python -m pip install ./collector
~~~

Set these in the application's deployment environment. The names on the right are keys in the credentials file.

| Environment variable | Credentials file key |
| --- | --- |
| API_IMPACT_URL | impact_url |
| API_IMPACT_SERVICE_ID | service_id |
| API_IMPACT_INGEST_TOKEN | ingest_token |

Use the collector on one authenticated, successful JSON operation. The method, OpenAPI path template, HTTP status, and allowed fields must match the operation you want to review.

~~~python
import os
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI
from api_impact_collector.collector import FastAPICollector

collector = FastAPICollector(
    impact_url=os.environ["API_IMPACT_URL"],
    service_id=os.environ["API_IMPACT_SERVICE_ID"],
    ingest_token=os.environ["API_IMPACT_INGEST_TOKEN"],
    rules={
        ("GET", "/orders/{id}", 200): ["/delivery/estimated_date"],
    },
)

@asynccontextmanager
async def lifespan(app):
    async with collector.run():
        yield

app = FastAPI(lifespan=lifespan)
router = APIRouter(route_class=collector.route_class())
# Register your existing selected route on this router.
app.include_router(router)
~~~

If your app already has a lifespan, wrap its existing startup and shutdown with the collector context. If it uses a custom APIRoute, pass that class into collector.route_class(). Set request.state.api_impact_consumer_id after authentication using your stable, opaque account identifier. Use account IDs that differ between customers and carry no credentials, email addresses, or other directly identifying data. The collector sends allowlisted field paths and request metadata from rendered responses. In request-scoped hosting, such as Vercel Functions, add collector.flush as a FastAPI background task on the instrumented endpoint.

Deploy the collector and let an authenticated customer call the selected route. A field appearing in a response establishes exposure. A confirmed dependency requires separate evidence such as a client integration test.

## Install the GitHub workflow

Sign in with gh auth login using an account that can create a branch, update workflows, and manage Actions variables and secrets in the target repository. Classic tokens need the workflow scope. The installer checks the spec and the report credential, configures repository variables, stores the report token in GitHub Actions secrets, and opens a draft setup PR. [GitHub CLI secret handling](https://cli.github.com/manual/gh_secret_set) · [GitHub Actions workflow security](https://docs.github.com/en/actions/reference/security/securely-using-pull_request_target)

~~~sh
python onboard_customer.py github --repo YOUR_ORG/YOUR_API --spec openapi.json --credentials /secure/path/customer.json
~~~

Review and merge the setup PR. Existing installations get a configuration check instead of a duplicate setup PR. The workflow reads the OpenAPI file as data from the proposed merge and updates one advisory comment per service. Private same-repo PRs show opaque account IDs. Public, internal, and fork PRs show aggregate counts.

For a Phase 4 backend, set the GitHub Actions variable `API_IMPACT_LIFECYCLE=true` to include an advisory deprecation preview. Set `API_IMPACT_REPORT_ENVIRONMENT=legacy` for the v1 collector in this kit, or use your Phase 2 collector's environment. A proposed sunset produces a preview only. Recording the applied change requires a tenant administrator.

## Verify your first impact comment

Open a draft PR that removes a response field you observed or changes its type in the bundled spec. Keep the running API unchanged during the test. Compare the comment with recent authenticated traffic on the matching route. The report distinguishes confirmed dependencies, field exposure, and unknown dependency. To refresh a PR after collecting more evidence, select Actions → API customer impact → Run workflow and enter its PR number.
