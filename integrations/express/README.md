# SpecFerry for Node.js

Use Node 20 or later. From your signed-in SpecFerry workspace, open **Investigate** and copy the npm command for your host. No registry login, CLI, agents, postinstall scripts or runtime dependencies are required. In a checkout use `npm install ./integrations/express`. For deployments, pin the downloaded package in your lockfile.

Set these **server-side** environment variables. Never give your application the operator, reporting or workspace admin key.

- `API_IMPACT_URL` is the origin of your SpecFerry deployment.
- `API_IMPACT_SERVICE_ID` and `API_IMPACT_INGEST_TOKEN` come from the dashboard.
- `API_IMPACT_ENVIRONMENT` defaults to production. Set it explicitly to sandbox for tests.
- `API_IMPACT_VERSION` is optional. Set it to the actual version or release SHA to separate regressions.

```js
const express = require('express');
const { monitor } = require('@specferry/node');
const app = express();
const sf = monitor(app);             // before middleware, routers and routes
app.get('/items/:id', (req, res) => res.json({ok: true}));
app.use(sf.errors);                  // after routes, before your error handler
app.listen(3000);
```

For Fastify use `const sf = monitor(app)` on the root instance before registering plugins and routes. Fastify errors are observed automatically. TypeScript and ESM support `import { monitor } from '@specferry/node'`. For plain Node HTTP, pass the server and a synchronous `routeTemplate(req)` callback returning a trusted declared pattern, **never req.url**. Bare HTTP has no router. Unmatched requests keep status and duration in a shared bucket. No raw paths are inferred.

## Customer and upstream correlation

```js
const sf = monitor(app, {
  consumerId: req => req.auth?.opaqueConsumerId,
  dependencies: { carrier: 'https://carrier.example.com' },
  sampleRate: 1,
  maxPending: 2048
});
```

Only use an authenticated, stable opaque consumer ID (1–64 letters, digits, hyphens or underscores). Alternatively use `accountId: req => req.user?.accountId` returning a string with a stable random server-side `API_IMPACT_IDENTITY_KEY` (at least 16 characters). This matches the existing collector's keyed pseudonym. Link that pseudonym in Customers. Do not trust client-supplied headers. Anonymous counts work without either option. Never embed secrets in static route names, labels, versions or IDs.

Alias only approved origins. For Express and Fastify the SDK correlates Node fetch/undici and HTTP(S) client outcomes under the active request. It records up to eight calls and counts unfinished or excess calls separately. Durations measure time to response headers. A failed upstream and a failed request can coincide for many reasons. Exceptions use a category and local hash of up to four stack frames. The SDK sends no message, stack text, request URL, query values, headers or bodies. Call `sf.captureException(req, err)` when handling an exception yourself. Never count the same route twice with the old runtime middleware.

Optional `review` accepts a trusted, server-approved rule bundle downloaded for a single service, environment and operation. Pin its ID and revision in your deployment. It checks the parsed, application-visible request after successful responses, including required header/query/JSON, JSON maximum length and minimum. Use an ordinary JSON parser before the handler. Body checks need an identity-encoded JSON object with a known length up to 64 KiB. Parser transformations, duplicate keys collapsed by parsers and handler mutations affect these checks. A two-millisecond elapsed guard discards slow evaluations after the fact. Review sampling is independent of telemetry sampling. Only grouped counts leave the service. The separate `observeInteractionJson` export preserves explicitly approved field-presence capture in Express with the original environment variables.

## Operations

Call `await sf.close()` after draining HTTP on shutdown. Use `await sf.flush()` to force delivery. Serverless hosts should pass `waitUntil` from their runtime. `sf.stats()` exposes queue, capture, identity, dropped and delivery counts. Delivery batches up to 100 observations with a one-second coalescing window. Bounded retries reuse IDs. The queue is in memory. Monitor drops and reduce sampling under load.

Discovery covers **served** templates, including parameterized paths and directly mounted Express routers registered after installation. Regex, wildcard, array and unrecognized nested mounts can appear as unsupported. Requests terminated before routing can appear unmatched. Native HTTP has no automatic exception or upstream tracking. Use the dashboard's observed OpenAPI draft as a starting point, never as proof of a complete contract.

## Collect approved field presence alongside traffic

Use a single monitor on a persistent Express server. Supply service and ingestion credentials and a private identity key through server environment variables. Install the monitor before authentication and routes. Resolve the account from authenticated state and install the JSON parser before the handler.

```js
const sf = monitor(app, {
  accountId: req => req.user?.accountId == null ? undefined : String(req.user.accountId),
  flushIntervalMs: 90000,
  fields: {
    method: 'POST', path: '/orders', status: 200,
    requestFields: ['/carrier'], responseFields: ['/tracking_code']
  }
})
```

Replace an earlier monitor call. Avoid stacking standalone middleware. The combined path supports one approved Express JSON operation and uses the same identity for runtime, approved fields and optional validation. Each stream batches up to 100 observations. The coalescing interval accepts 100 through 120000 milliseconds and defaults to 1000. A long Retry-After pauses delivery and reports drops in stats. Serverless functions need a short interval and a lifetime hook. Watch the dashboard budget and the collector's local drops. The pilot quota is shared across streams.
