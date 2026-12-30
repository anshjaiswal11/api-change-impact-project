# Get started with SpecFerry

## Why a score is pending

Open **Overview** and check the environment and time window. A health score needs the policy minimum (20 requests by default) for each service, endpoint or customer separately. Trend comparisons need enough requests in both periods.

- **No traffic** — select a longer window or open **Integrations**. Check the deployed collector’s service ID, ingestion key and environment. Call a monitored route, then refresh Overview. Keep credentials on the server.
- **Missing customers** — after authentication, associate each request with a stable pseudonymous consumer ID. Link it to an account under **Customers**. A route can have traffic even when customer mapping is incomplete.
- **Missing field evidence** — configure the collector to observe the relevant field on the authenticated operation. Run another comparison after traffic arrives. Prior reports retain their original evidence.
- **Missing PR reviews** — connect GitHub under **Integrations** and choose the repository and OpenAPI path. GitHub provides the proposed contract. Runtime metrics come from the collector.

Use **API contracts** to upload two bundled OpenAPI JSON files or paste the specifications. Each file may be up to 1 MB. Inspect the schema trees and analyze the change. Open a finding for its evidence breakdown. Suggested changes are guidance for manual review.

Start at the [homepage](https://api-impact-console.vercel.app/). Choose **Connect your API** to pick Node.js, FastAPI, GitHub or OpenAPI. **Explore demo** opens a read-only preview without credentials. Use [staging](https://api-change-impact-staging.vercel.app/) for tests with separate workspaces and keys. See the [dashboard guide](specferry.md#using-the-dashboard).

The [console](https://api-impact-console.vercel.app/) and [FastAPI reference](https://api-impact-console.vercel.app/docs) share the same origin. The Vercel project `api-impact-console` uses a dedicated Neon database. The existing staging and pilot projects are separate. Use one workspace per API. Only connect contracts and pseudonymous metadata that you have permission to process on the hosted pilot.

## Access

1. Select [Create workspace](https://api-impact-console.vercel.app/app#signup), enter a unique workspace name and choose a password of 12–128 characters. Names are case-insensitive and must start with a letter or digit. Use 3–40 letters, digits, hyphens or underscores.
2. Leave **Start with sample data** unchecked to work with your API. Check it for an isolated Orders sandbox with three sample accounts. Integration links skip this option and open the live setup for the selected method.
3. Choose **Create workspace**. An empty workspace opens **Integrations**. The sample opens **Overview**. Use **Settings** to switch views. Existing test integrations remain in the sandbox environment.
4. Use **Sign up free** or **Sign in** directly on the [homepage](https://api-impact-console.vercel.app/). A homepage signup opens an empty workspace. Use the [public demo](https://api-impact-console.vercel.app/app#demo) to explore sample data. Use a password manager. There is no email or password reset service.

### Returning to a workspace

Refresh restores a signed-in workspace, its last dashboard page, environment and monitoring window. The default browser session lasts up to 12 hours. Choose **Keep me signed in for 7 days** on a trusted device to return after a browser restart. Sign out when finished on shared devices. The homepage shows **Open dashboard** during an active session.

Only display preferences are written to local storage. The console uses an encrypted HttpOnly, SameSite=Strict cookie scoped to `/v3/console/` with Secure required outside local development. Passwords are never saved by the application. The cookie holds encrypted workspace credentials and expires at a fixed time. The backend checks current workspace and service credentials on each restore. The existing APIs still use the scoped keys in tab memory. Refresh clears manual GitHub tokens and unsaved edits.

Sign-out removes the browser cookie and tells other open tabs on the same origin to exit. It does not revoke a copied cookie or separately downloaded workspace credentials. Rotate compromised credentials to block restoration. Changing the operator secret invalidates all session cookies. The legacy shared sandbox launcher and deployments with self-service disabled still use in-memory access.

**Workspace → Download workspace file** saves an optional `.impact.json` access file for that site. Select **Open a workspace file** on a trusted device to restore access. This file contains scoped keys and grants admin access. Keep it outside Git. It does not contain the password or a copy of the database. The original private launcher and Orders file still open the original shared demo. They do not grant access to newly created workspaces.

The browser checks the configured origin against the current site, then authenticates through the existing endpoints. The JSON file stays on your device. Its three tokens are sent as scoped bearer headers for the appropriate operations. No account keys are embedded in the hosted JavaScript. If a file is exposed, have the operator revoke the affected credentials. Revocation or rotation outside the console can also disable password sign-in for that workspace.

## After connecting a project

When SpecFerry saves a GitHub App or manual repository connection and the first impact report, it opens **Overview** and shows **Integration complete**. Use **View integration** to return to the report. Reruns stay on the current page. Repository authorization alone does not finish setup.

For a collector, keep **Integrations** or **Investigate** open during installation and call a monitored production endpoint. The dashboard checks for new production telemetry or field observations every eight seconds for up to ten minutes while visible. Sandbox data and dependency confirmations do not count. Editing a setup form pauses automatic navigation to protect your work. Use **Check traffic** to verify manually. The check covers the last 24 hours and requires only one observation. The health score has its own sample threshold.

## Connect GitHub once

1. In **Integrations**, select **Connect GitHub**. Install the app on selected repositories, then authorize your GitHub identity. Return to the original dashboard tab. If it was already installed, select **Use existing installation**. Pop-ups must be allowed. Organization approval may be needed.
2. Select a repository you own or administer within ten minutes. Check the bundled JSON path (default `openapi.json`). Supply a public OpenAPI URL to compare the deployed contract with the GitHub revision, or leave it blank and enter an open PR number to compare its base and head. A repository without a PR number uses its default branch for the first comparison. For private APIs keep the contract in Git and use PR base comparison.
3. Mark controlled test data if applicable. **Enable automatic comments & get report** saves an initial private report. A new, reopened, updated or ready-for-review PR in the same repository triggers a bot comment. Forks are skipped. No code from the repository runs. A draft opened before connection can be checked through **Run on an existing PR**.
4. **Refresh status** lists the latest five PR jobs. View the comment or open its report. Use **Rerun** after new evidence, a GitHub outage or a failed delivery. An analysis that fails validation or loses its current head will not publish an advisory. Old comments identify their commit. The dashboard's top snapshot remains the last interactive analysis.
5. **Disable automatic comments** removes the workspace binding and job records. **Disconnect** also removes the comparison settings. Reports and published comments remain. Revoke access separately in GitHub installation settings. Do not also enable the older Actions bot unless you want both comments.

### Operator setup

Back up the database first. Migration 9 adds `github_sessions`, `github_links` and `github_jobs`. One workspace binds one service and one GitHub repository. A unique repository ID prevents duplicate bot connections. Existing manual connections work without the app secret.

To register a new app once, link the Vercel console project and run the following from the repository root. Replace the example values. Open the printed loopback URL in the same computer's browser and finish GitHub registration. The helper sends the app settings to the linked project's sensitive production environment via stdin. The helper does not print or save the private key. Run this only for a new installation of the platform.

```sh
python deploy/register_github.py --project YOUR_PROJECT --origin https://YOUR_HOST --owner YOUR_GITHUB_LOGIN
vercel deploy --prod
```

The `IMPACT_GITHUB_APP` setting is base64-encoded JSON containing `id`, `slug`, `origin`, `client_id`, `client_secret`, `webhook_secret` and `pem`. Base64 is transport encoding. Keep the value in a secret manager. Use the canonical HTTPS dashboard host for login and callback cookies. Exclude OAuth query strings, request bodies and credentials from logs.

The app requests Contents read, Metadata read and Pull requests write. `POST /v3/tenants/{tenant_id}/github/start` uses single-use state, an HttpOnly Secure SameSite cookie and PKCE. `/v3/github/installed` redirects to OAuth. `/v3/github/callback` checks the user's authorized installations and owned or administered repositories. The picker scans up to 100 installations and 500 repositories per installation. User tokens stay in memory only. Workspace admins use `GET /github`, `POST /github/connect`, `POST /github/pulls/{number}` and `DELETE /github` under the tenant prefix.

`POST /v3/github/webhook` validates the raw body using HMAC-SHA256 and matches both installation and repository IDs. Work runs in a FastAPI background task with persisted per-PR status. The app mints a short-lived token restricted to one repository. It reads the contract at immutable SHAs, rechecks the PR before publication and updates the stored comment ID. Uninstall, suspension and repository removal events unlink affected connections. Job limits are 20 attempts per minute and 120 per day per workspace. In-process tasks can be interrupted by host termination. Redeliver through GitHub or rerun from the dashboard if interrupted. An interruption between GitHub accepting a comment and saving its ID can require manual reconciliation.

## One-time manual comparison

Choose **Compare manually** on a new workspace. This path remains available for local files and browser-only GitHub access.

1. In **Integrations** paste a direct public HTTPS URL ending in `.json`, `/openapi` or `/api-docs`. A bare API origin loads `/openapi.json`. For private networks or protected docs, upload the deployed specification. The upload takes precedence and must be selected again after a reload. Use bundled OpenAPI 3.0 or 3.1 JSON, up to 1 MB per file. Remove secrets and private examples first. Both specs go to Impact for analysis.
2. Paste `owner/repo`, a repository URL, or an open same-repository pull request URL. Enter the exact relative JSON path. A repository selects its default branch. A PR selects the head commit, which can differ from the merge preview. The deployed version is the baseline. The dashboard never claims to know its Git SHA.
3. For private access, create a [fine-grained GitHub token](https://github.com/settings/personal-access-tokens/new) for just that repository. Allow Contents read and Pull requests read for PRs. A separate Pull requests write token can be supplied at publication. GitHub calls run in the browser. Reloading, signing out or forgetting the token clears it. Restoring a saved report requires only workspace access. To rerun a private comparison after reload, choose **Edit connection** and supply GitHub access again.
4. Choose **Get impact report**. A snapshot in **Release reviews** includes the candidate SHA, findings and evidence window. No field observations means impact is uncertain. Even a clean diff can miss unsupported changes. Only explicit dependency confirmations establish use.
5. Open **Set up FastAPI or Express**. Unzip the kit, store the ingestion key on your server and select an operation with a declared 2xx response. Review the suggested response pointer before enabling it. Use an opaque authenticated identity, never a client-supplied identifier. Integrate the example into your existing route and lifespan. Express also needs `@vercel/functions`, the displayed service ID and a private stable identity key. [Field collection details](phase-2.md) and [runtime details](phase-5.md).
6. Deploy that API and call the instrumented route with valid credentials. Choose **Check traffic**, then **Rerun report** to capture new evidence. Traffic counts cover the service. **Inspect consumers** shows classifications for the selected change. The **Customers** tab requires separate account mappings.
7. For a PR, review **Share on GitHub**. Mark controlled tests when applicable. Posting creates one aggregate comment as your GitHub user after rechecking the open PR and head SHA. It does not install a webhook or update the repository. Existing automatic workflow setup is separate.

### Connection lifecycle

Workspace admin access is required for `GET`, `PUT` and `DELETE /v3/tenants/{tenant_id}/connection` and `POST /v3/tenants/{tenant_id}/connection/import`. Import pins a public IPv4 address for TLS, refuses redirects, query parameters, credentials and custom ports, and checks document limits. Use a network egress policy as an additional boundary. One saved configuration per workspace holds repository, PR number, path, optional public API URL and the last linked report ID. Each analysis is persisted independently. If saving settings fails, check **Release reviews**. **Disconnect** forgets settings. Remove the collector and revoke credentials separately to stop ingestion. A different API needs a new workspace because historical evidence is scoped by service and environment.

## Runtime triage API

Use the existing tenant runtime read credentials and service/environment scope. No new collector configuration or database migration is required.

- `GET /v3/tenants/{tenant_id}/runtime/issues` accepts the usual metrics filters, `search` (up to 120 characters), `category` (all, new, client, server, unrecovered) and `sort` (events, customers, last_seen). Search only by non-sensitive route or diagnostic labels. The server filter includes network failures. Results group by operation, API version, error category, HTTP status and optional fingerprint. Each group includes ten equal time buckets, at most 20 account IDs and up to five upstream aliases with errors. Account totals cover mapped accounts only. Dependency diagnostics require collector support.
- `GET /v3/tenants/{tenant_id}/runtime/metrics/endpoints` accepts `sort` (name by default, requests, failed, latency). Sorting applies before pagination. Metrics include `latency_distribution` with inclusive upper bounds of 50, 100, 250, 500, 1000 and 2500 ms, then an unbounded final bucket.
- Use `limit` (1–100) and `offset` for both routes. Supply the same UTC `end` for consistent window boundaries while paging. Results reflect retained telemetry at query time. Narrow the window or scope if more than 10,000 groups match.

## Sandbox checks

1. Choose **Run test → 503 errors & latency spike → Send test traffic**. The client submits 480 synthetic request observations over ten minutes, then evaluates the five-minute policy. The overview compares two rolling windows. Counts drift as the clock advances. Switch the chart between p95, volume and 5xx rate. The dashboard API accepts an optional `window` and returns 20 equal time buckets with coverage across both periods. Changing the view leaves the evaluation policy unchanged.
2. In **Customers**, inspect Atlas Supply and compare with Nova Retail and Orbit Labs. The error scenario targets Atlas on `GET /orders/{id}`. Select **Incidents → Investigate** on a detection, create the incident, inspect its saved evidence, and resolve with notes. Try **Alerts → Acknowledge**.
3. Open **API contracts**, then **Analyze impact**. The example removes `/tracking_code`. The seeded field evidence includes a synthetic confirmation for Atlas, response exposure for Nova, and a response without that field for Orbit. The billing amounts are synthetic. Edit the OpenAPI JSON to test another change. Use **Release reviews** to reopen recent persisted reports and review the example deprecation.
4. Choose **Sign out** when finished. Runs add data to the current workspace. Use a fresh time window to isolate tests. Healthy requests do not close incidents or remove previous failures. Reports, alerts and incident changes persist in PostgreSQL. No outbound notification providers or background monitoring jobs are enabled. This console exercises the ingestion and analysis APIs without sending requests to a customer server.

## Deployment

The FastAPI factory serves the HTML and allowlisted assets in `impact/console`. There is no separate frontend build. See [Phase 5](phase-5.md) for migration, tests and startup. Apply `python -m impact.migrate` on a backed-up test database. Revision 7 adds `console_workspaces` and `console_limits`. Revision 8 adds `console_connections` keyed by workspace tenant. Revision 9 adds GitHub App authorization and job state. Revision 10 adds release reviews and migration evidence. Revision 11 adds nullable runtime diagnostics. Check `/healthz` for liveness and `/readyz` for read access to the expected migration ledger and the executable permission on oasdiff. Older servers reject the newer ledger. For a rollback keep the upgraded database intact and restore the pre-upgrade backup separately. Set `API_IMPACT_SELF_SERVICE=1` only on the isolated console deployment. Other deployments default to file access.

Signup and login use `POST /v3/console/workspaces` and `POST /v3/console/login` with the `X-Impact-Console: 1` header. A server-generated tenant and service are registered in one transaction. The server derives separate role keys from a salted scrypt result using HMAC-SHA256. It stores the salt and existing role digests. Requests require HTTPS in hosted use. Suppress request and response bodies in logs and use edge rate limits. Workspaces are single-owner, with no account recovery or automatic expiration. Review retention, access recovery and capacity before expanding beyond a pilot.

The pilot permits 6 signup attempts per client per hour, 100 across the deployment per day, 24 authentication attempts per client in ten minutes and 90 across the deployment per minute. Each self-service workspace permits 30 management and analysis writes per minute and 120 per day. Evidence and telemetry share a separate allowance of 120 batches per minute and 2,400 per day. A request may produce both kinds of batch. Collection is best effort. Use a separately provisioned service for higher volume.

The hosting project uses manual deployments to avoid replacing this branch with older main-branch code. Confirm the target before publishing.

```sh
vercel link --project api-impact-console
vercel deploy --prod
```
