# Get started with Impact

The [console](https://api-impact-console.vercel.app/) and [FastAPI reference](https://api-impact-console.vercel.app/docs) share the same origin. The Vercel project `api-impact-console` uses a dedicated Neon database. The existing staging and pilot projects are separate. Use this deployment for testing with synthetic data only.

## Access

1. Visit the console, enter a unique workspace name and choose a password of 12–128 characters. Names are case-insensitive and must start with a letter or digit. Use 3–40 letters, digits, hyphens or underscores.
2. Keep **Start with sample data** checked to get an isolated demo with three customer accounts, example billing and field evidence, a deprecation, and a simulated traffic run. Clear it to create an empty workspace instead.
3. Choose **Create workspace**. The demo opens on Overview. Empty workspaces open on Workspace, where you can copy an ingestion key, review collector settings or send one test event. Only put the ingestion key on your test server. Use the generated service ID and `sandbox` environment.
4. Choose **Sign in** and use your name and password to return. Reloading or signing out clears the current in-memory credentials. Use a password manager. There is no email or password reset service.

**Workspace → Download workspace file** saves an optional `.impact.json` access file for that site. Select **Open a workspace file** on a trusted device to restore access. This file contains scoped keys and grants admin access. Keep it outside Git. It does not contain the password or a copy of the database. The original private launcher and Orders file still open the original shared demo. They do not grant access to newly created workspaces.

The browser checks the configured origin against the current site, then authenticates through the existing endpoints. The JSON file stays on your device. Its three tokens are sent as scoped bearer headers for the appropriate operations. No account keys are embedded in the hosted JavaScript. If a file is exposed, have the operator revoke the affected credentials. Revocation or rotation outside the console can also disable password sign-in for that workspace.

## Manual checks

1. Choose **Run test → 503 errors & latency spike → Send test traffic**. The client submits 480 synthetic request observations over ten minutes, then evaluates the five-minute policy. The overview compares two rolling windows. Counts drift as the clock advances. Switch the chart between p95, volume and 5xx rate. The dashboard API accepts an optional `window` and returns 20 equal time buckets with coverage across both periods. Changing the view leaves the evaluation policy unchanged.
2. In **Customers**, inspect Atlas Supply and compare with Nova Retail and Orbit Labs. The error scenario targets Atlas on `GET /orders/{id}`. Select **Incidents → Investigate** on a detection, create the incident, inspect its saved evidence, and resolve with notes. Try **Alerts → Acknowledge**.
3. Open **Contracts**, then **Analyze impact**. The example removes `/tracking_code`. The seeded field evidence includes a synthetic confirmation for Atlas, response exposure for Nova, and a response without that field for Orbit. The billing amounts are synthetic. Edit the OpenAPI JSON to test another change. Use **History** to reopen recent persisted reports and review the example deprecation.
4. Choose **Disconnect** when finished. Runs add data to the current workspace. Use a fresh time window to isolate tests. Healthy requests do not close incidents or remove previous failures. Reports, alerts and incident changes persist in PostgreSQL. No outbound notification providers or background monitoring jobs are enabled. This console exercises the ingestion and analysis APIs without sending requests to a customer server.

## Deployment

The FastAPI factory serves the HTML and three allowlisted assets in `impact/console`. There is no separate frontend build. See [Phase 5](phase-5.md) for migration, tests and startup. Apply `python -m impact.migrate` on a backed-up test database. Revision 7 adds `console_workspaces` and `console_limits`. It does not rewrite existing accounts. Older servers reject the newer ledger. For a rollback keep the revision 7 database intact and restore the pre-upgrade backup separately. Set `API_IMPACT_SELF_SERVICE=1` only on the isolated testing deployment. Other deployments default to file access.

Signup and login use `POST /v3/console/workspaces` and `POST /v3/console/login` with the `X-Impact-Console: 1` header. A server-generated tenant and service are registered in one transaction. The server derives separate role keys from a salted scrypt result using HMAC-SHA256. It stores the salt and existing role digests. Requests require HTTPS in hosted use. Suppress request and response bodies in logs and use edge rate limits. Workspaces are single-owner, with no account recovery or automatic expiration. Keep them away from production data.

The pilot permits 6 signup attempts per client per hour, 100 across the deployment per day, 24 authentication attempts per client in ten minutes and 90 across the deployment per minute. Each self-service workspace permits 30 writes per minute and 120 per day. These limits suit manual testing. Use a separately provisioned service for continuous collection.

The hosting project uses manual deployments to avoid replacing this branch with older main-branch code. Confirm the target before publishing.

```sh
vercel link --project api-impact-console
vercel deploy --prod
```
