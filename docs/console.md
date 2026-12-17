# Orders sandbox

The [console](https://api-impact-console.vercel.app/) and [FastAPI reference](https://api-impact-console.vercel.app/docs) share the same origin. The Vercel project `api-impact-console` uses a dedicated Neon database. The existing staging and pilot projects are separate. This build is a private test console for `sandbox / orders / sandbox`. Use synthetic data only.

## Access

Open the local private launcher and select **Open dashboard**, or visit the hosted console and choose the private `Orders.impact.json` file. On a mobile browser, import the file only on a trusted device. The console keeps keys in memory until reload or disconnect. Keep both files private. They contain the sandbox admin and service test credentials. The operator credential remains separate.

The browser checks the configured origin against the current site, then authenticates through the existing endpoints. The JSON file stays on your device. Its three tokens are sent as scoped bearer headers for the appropriate operations. No account keys are embedded in the hosted JavaScript. If a file is exposed, rotate the service and tenant credentials and replace the local copies.

## Manual checks

1. Choose **Run test → 503 errors & latency spike → Send test traffic**. The client submits 480 synthetic request observations over ten minutes, then evaluates the five-minute policy. The overview compares two rolling windows. Counts drift as the clock advances. Switch the chart between p95, volume and 5xx rate. The dashboard API accepts an optional `window` and returns 20 equal time buckets with coverage across both periods. Changing the view leaves the evaluation policy unchanged.
2. In **Customers**, inspect Atlas Supply and compare with Nova Retail and Orbit Labs. The error scenario targets Atlas on `GET /orders/{id}`. Select **Incidents → Investigate** on a detection, create the incident, inspect its saved evidence, and resolve with notes. Try **Alerts → Acknowledge**.
3. Open **Contracts**, then **Analyze impact**. The example removes `/tracking_code`. The seeded field evidence includes a synthetic confirmation for Atlas, response exposure for Nova, and a response without that field for Orbit. The billing amounts are synthetic. Edit the OpenAPI JSON to test another change. Use **History** to reopen recent persisted reports and review the example deprecation.
4. Choose **Disconnect** when finished. Runs add data to this shared sandbox. Use a fresh time window to isolate tests. Healthy requests do not close incidents or remove previous failures. Reports, alerts and incident changes persist in PostgreSQL. No outbound notification providers or background monitoring jobs are enabled. This console exercises the ingestion and analysis APIs without sending requests to a customer server.

## Deployment

The FastAPI factory serves the HTML and three allowlisted assets in `impact/console`. There is no separate frontend build. See [Phase 5](phase-5.md) for migration, tests and startup. For a fresh sandbox use an isolated database, service credentials, tenant binding, mapped synthetic accounts and scoped evidence. The workspace JSON needs `origin` (exact HTTPS origin), `workspace` (`orders-sandbox`), `admin`, `ingest` and `report`. Never include the operator token. Keep private files outside the repository.

The hosting project uses manual deployments to avoid replacing this branch with older main-branch code. Confirm the target before publishing.

```sh
vercel link --project api-impact-console
vercel deploy --prod
```
