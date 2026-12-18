# Get started with Impact

The [console](https://api-impact-console.vercel.app/) and [FastAPI reference](https://api-impact-console.vercel.app/docs) share the same origin. The Vercel project `api-impact-console` uses a dedicated Neon database. The existing staging and pilot projects are separate. Use one workspace per API. Only connect contracts and pseudonymous metadata that you have permission to process on the hosted pilot.

## Access

1. Visit the console, enter a unique workspace name and choose a password of 12–128 characters. Names are case-insensitive and must start with a letter or digit. Use 3–40 letters, digits, hyphens or underscores.
2. Leave **Start with sample data** unchecked to work with your API. Check it for an isolated Orders sandbox with three sample accounts.
3. Choose **Create workspace**. An empty workspace opens **Connect**. The sample opens **Overview**. Use **Workspace** to switch views. Existing test integrations remain in the sandbox environment.
4. Choose **Sign in** and use your name and password to return. Reloading or signing out clears the current in-memory credentials. Use a password manager. There is no email or password reset service.

**Workspace → Download workspace file** saves an optional `.impact.json` access file for that site. Select **Open a workspace file** on a trusted device to restore access. This file contains scoped keys and grants admin access. Keep it outside Git. It does not contain the password or a copy of the database. The original private launcher and Orders file still open the original shared demo. They do not grant access to newly created workspaces.

The browser checks the configured origin against the current site, then authenticates through the existing endpoints. The JSON file stays on your device. Its three tokens are sent as scoped bearer headers for the appropriate operations. No account keys are embedded in the hosted JavaScript. If a file is exposed, have the operator revoke the affected credentials. Revocation or rotation outside the console can also disable password sign-in for that workspace.

## Compare your API with GitHub

1. In **Connect** paste a direct public HTTPS URL ending in `.json`, `/openapi` or `/api-docs`. A bare API origin loads `/openapi.json`. For private networks or protected docs, upload the deployed specification. The upload takes precedence and must be selected again after a reload. Use bundled OpenAPI 3.0 or 3.1 JSON, up to 1 MB per file. Remove secrets and private examples first. Both specs go to Impact for analysis.
2. Paste `owner/repo`, a repository URL, or an open same-repository pull request URL. Enter the exact relative JSON path. A repository selects its default branch. A PR selects the head commit, which can differ from the merge preview. The deployed version is the baseline. The dashboard never claims to know its Git SHA.
3. For private access, create a [fine-grained GitHub token](https://github.com/settings/personal-access-tokens/new) for just that repository. Allow Contents read and Pull requests read for PRs. A separate Pull requests write token can be supplied at publication. GitHub calls run in the browser. Reloading, signing out or forgetting the token clears it. Restoring a saved report requires only workspace access. To rerun a private comparison after reload, choose **Edit connection** and supply GitHub access again.
4. Choose **Get impact report**. A snapshot in **History** includes the candidate SHA, findings and evidence window. No field observations means impact is uncertain. Even a clean diff can miss unsupported changes. Only explicit dependency confirmations establish use.
5. Open **Set up FastAPI or Express**. Unzip the kit, store the ingestion key on your server and select an operation with a declared 2xx response. Review the suggested response pointer before enabling it. Use an opaque authenticated identity, never a client-supplied identifier. Integrate the example into your existing route and lifespan. Express also needs `@vercel/functions`, the displayed service ID and a private stable identity key. [Field collection details](phase-2.md) and [runtime details](phase-5.md).
6. Deploy that API and call the instrumented route with valid credentials. Choose **Check traffic**, then **Rerun report** to capture new evidence. Traffic counts cover the service. **Inspect consumers** shows classifications for the selected change. The **Customers** tab requires separate account mappings.
7. For a PR, review **Share on GitHub**. Mark controlled tests when applicable. Posting creates one aggregate comment as your GitHub user after rechecking the open PR and head SHA. It does not install a webhook or update the repository. Existing automatic workflow setup is separate.

### Connection lifecycle

Workspace admin access is required for `GET`, `PUT` and `DELETE /v3/tenants/{tenant_id}/connection` and `POST /v3/tenants/{tenant_id}/connection/import`. Import pins a public IPv4 address for TLS, refuses redirects, query parameters, credentials and custom ports, and checks document limits. Use a network egress policy as an additional boundary. One saved configuration per workspace holds repository, PR number, path, optional public API URL and the last linked report ID. Each analysis is persisted independently. If saving settings fails, check **History**. **Disconnect** forgets settings. Remove the collector and revoke credentials separately to stop ingestion. A different API needs a new workspace because historical evidence is scoped by service and environment.

## Sandbox checks

1. Choose **Run test → 503 errors & latency spike → Send test traffic**. The client submits 480 synthetic request observations over ten minutes, then evaluates the five-minute policy. The overview compares two rolling windows. Counts drift as the clock advances. Switch the chart between p95, volume and 5xx rate. The dashboard API accepts an optional `window` and returns 20 equal time buckets with coverage across both periods. Changing the view leaves the evaluation policy unchanged.
2. In **Customers**, inspect Atlas Supply and compare with Nova Retail and Orbit Labs. The error scenario targets Atlas on `GET /orders/{id}`. Select **Incidents → Investigate** on a detection, create the incident, inspect its saved evidence, and resolve with notes. Try **Alerts → Acknowledge**.
3. Open **Contracts**, then **Analyze impact**. The example removes `/tracking_code`. The seeded field evidence includes a synthetic confirmation for Atlas, response exposure for Nova, and a response without that field for Orbit. The billing amounts are synthetic. Edit the OpenAPI JSON to test another change. Use **History** to reopen recent persisted reports and review the example deprecation.
4. Choose **Sign out** when finished. Runs add data to the current workspace. Use a fresh time window to isolate tests. Healthy requests do not close incidents or remove previous failures. Reports, alerts and incident changes persist in PostgreSQL. No outbound notification providers or background monitoring jobs are enabled. This console exercises the ingestion and analysis APIs without sending requests to a customer server.

## Deployment

The FastAPI factory serves the HTML and allowlisted assets in `impact/console`. There is no separate frontend build. See [Phase 5](phase-5.md) for migration, tests and startup. Apply `python -m impact.migrate` on a backed-up test database. Revision 7 adds `console_workspaces` and `console_limits`. Revision 8 adds `console_connections` keyed by workspace tenant without rewriting existing accounts. Older servers reject the newer ledger. For a rollback keep the upgraded database intact and restore the pre-upgrade backup separately. Set `API_IMPACT_SELF_SERVICE=1` only on the isolated console deployment. Other deployments default to file access.

Signup and login use `POST /v3/console/workspaces` and `POST /v3/console/login` with the `X-Impact-Console: 1` header. A server-generated tenant and service are registered in one transaction. The server derives separate role keys from a salted scrypt result using HMAC-SHA256. It stores the salt and existing role digests. Requests require HTTPS in hosted use. Suppress request and response bodies in logs and use edge rate limits. Workspaces are single-owner, with no account recovery or automatic expiration. Review retention, access recovery and capacity before expanding beyond a pilot.

The pilot permits 6 signup attempts per client per hour, 100 across the deployment per day, 24 authentication attempts per client in ten minutes and 90 across the deployment per minute. Each self-service workspace permits 30 management and analysis writes per minute and 120 per day. Evidence and telemetry share a separate allowance of 120 batches per minute and 2,400 per day. A request may produce both kinds of batch. Collection is best effort. Use a separately provisioned service for higher volume.

The hosting project uses manual deployments to avoid replacing this branch with older main-branch code. Confirm the target before publishing.

```sh
vercel link --project api-impact-console
vercel deploy --prod
```
