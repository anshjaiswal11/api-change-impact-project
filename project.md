# SpecFerry · API Change Impact

## Production review · supervised pilot

The [pilot runbook](docs/production-review.md) covers the shipping example, evidence gates, dashboard capacity, team access, GitHub recovery and database revision 12. Commercial validation and unrestricted production rollout remain open.

## Node monitoring and investigations · 0.10.0

The [Node package](integrations/express/README.md) discovers served routes and supports customer mapping, local validation and opt-in upstream observations. The [investigation workflow](docs/investigations.md) groups exceptions, checks for later customer success and creates an observed OpenAPI draft. Explicit field confirmation is still separate.

## First 30 days of backend engineering

The [release review guide](docs/specferry.md) maps the engineering plan to working endpoints and tests. This free pilot supports a reviewed FastAPI operation, advisory GitHub reporting, local validation, partner ownership, approved notices and version-aware rollout checks. The graph and flow-tree interface is a separate pass. Pilot adoption still needs field verification.

## Earlier pilot baseline

**Product roadmap status on 16 December 2026 is early Pilot, the second stage in the strategy PDF.** The existing backend and GitHub workflow are live. At the last pilot verification, Devfolio had one authenticated account observation on the selected customer route and CodeRev had yet to receive its first one. Pilot adoption still needs independent verification.

## Self-service pilot

The [dashboard](https://api-impact-console.vercel.app/) compares a deployed OpenAPI contract with a GitHub default branch or open PR head. A user can create a workspace, save a first report and inspect changes before collecting traffic. The downloadable collector kit adds authenticated field exposure to subsequent snapshots. A GitHub App can now publish and update aggregate comments automatically from signed pull request events. The browser also supports a one-off manual comparison. The previous GitHub Actions integration remains available independently. Controlled test requests validate operation and do not count as customer adoption. [Setup and limits](docs/console.md)

## Phase 1 backend upgrade

The repository now includes a versioned contract analysis engine and report history. Phase 1 is an engineering milestone within the existing Pilot stage of the PDF.

| Capability | What Phase 1 adds |
| --- | --- |
| Evidence intelligence | Separates response-field exposure, explicit dependency confirmation, unknown dependency, and missing in-window observation. Records the last relevant timestamps and confirmation sources. |
| Contract analysis | Normalizes structured oasdiff findings for request and response schemas, endpoints, methods, statuses, and media types. Labels potentially breaking changes separately from additive changes. |
| Confidence and coverage | Shows data freshness, repeated observations, evidence sources, and the number of accounts covered. Missing telemetry leaves the safety assessment undetermined. |
| Report history | Stores an immutable report and consumer snapshots. Report IDs support pagination, retrieval, and comparison of findings and affected accounts. |
| Operations | Adds forward migrations, SQLite and PostgreSQL testing, database-managed credential rotation, operator-controlled evidence retention, and bounded analysis requests. |

Existing collectors and customer GitHub comments continue to use v1. The Phase 1 analyzer is available through the v2 API after deployment. Pilot traffic and release outcomes still need separate validation. [Phase 1 architecture and rollout](docs/phase-1.md)

## Phase 2 field intelligence

Phase 2 adds an environment-scoped inventory of consumers and endpoints, nested request and response field evidence, array-aware schema matching, and an explicit confidence breakdown. It also adds service-scoped query APIs and a manual field-level mode for the trusted GitHub staging reporter. The same saved-report store keeps the evidence behind each finding.

The engineering branch is ready for staged validation. Existing pilot observations and PDF roadmap status are unchanged by this implementation. Staging validation should compare real authenticated traffic, expected field capture, saved reports, and the redacted PR comment before the collector is enabled more broadly. [Phase 2 architecture, migration, and usage](docs/phase-2.md)

## Phase 3 business impact

Phase 3 connects explicitly mapped customer accounts and manual billing inputs to saved technical reports. It calculates separate confirmed, observed, unknown, and no-recent-evidence exposure by currency, ranks accounts with evidence-backed reasons, and compares stored assessments and deployment scenarios. The business data uses its own tenant credentials and private reports.

Live billing providers and authorized pilot billing imports are future rollout work. The engineering milestone alone does not advance the product beyond the PDF's Pilot stage. [Phase 3 architecture, methodology, and security](docs/phase-3.md)

## Phase 4 API lifecycle management

Phase 4 adds a tenant-scoped lifecycle inventory for API versions, endpoints, parameters, response fields, headers, and schema components. Teams can compare deprecation declarations, attach migration plans, and track consumers from reported completion through positive replacement verification. Saved sunset assessments combine evidence, progress, and optional frozen Phase 3 currency exposure.

The trusted GitHub workflow can show a read-only lifecycle preview. The notification outbox supports in-app records and delivery adapter interfaces. Live pilot verification, operational scheduling, and provider-backed email or webhook delivery remain rollout work. [Phase 4 architecture, API, and readiness rules](docs/phase-4.md)

## Phase 5 runtime health and incident diagnostics

Phase 5 adds an optional runtime collector to each supported framework. It measures successful requests, failures, and latency on selected routes. Private diagnostics compare service, endpoint, API version, consumer, and mapped customer cohorts. A release engineer can investigate a spike, check deployment timing, review related contract changes and lifecycle records, and track an incident through human-confirmed resolution.

The dashboard API includes coverage, heuristic health contributions, and observed error budgets. The scheduled evaluator and external deliveries require configuration. Historical field observations cannot supply missing request durations or failures. Live pilot traffic, alert delivery, and production capacity still need validation. This work remains in the PDF's Pilot stage. [Phase 5 architecture, example reports, and rollout](docs/phase-5.md)

## What this project does

API Change Impact helps B2B software teams review API changes before they merge. A contract comparison can flag a removed field or a changed type. This project connects that change to evidence from deployed APIs so the reviewer can see which integrations received the field, which have a confirmed dependency, and where the team needs more evidence.

For example, a pull request may remove portal.isActive. The report can show that an account called the endpoint in the review window and that none of its observed responses contained the field. That gives the reviewer an account to investigate. A dependency can be confirmed separately with a client integration test, a client-side signal, or a customer confirmation.

The broader product in the strategy PDF also covers customer-level API health and support diagnostics. The backend connects pre-merge review with post-deployment diagnostics and works alongside existing monitoring and debugging tools. The initial buyer described in the PDF is an engineering leader at a B2B SaaS company with active customer or partner integrations. Engineering and API owners use the review output. Support teams are a later audience for customer-safe diagnostics.

## How it works

1. **Observe a successful response.** A collector runs inside the API. For a configured route, it uses the account identity established by the API’s own authentication and checks whether approved JSON field paths appear in the response.
2. **Store account-level evidence.** The collector sends a route template, HTTP method and status, observation time, opaque account ID, and approved field paths. Response values, raw bodies, and incoming credentials stay in the application. The backend scopes evidence to a service and deduplicates retries using event IDs.
3. **Compare the API contracts.** GitHub Actions reads the bundled OpenAPI JSON file from the current target and GitHub’s proposed merge. The backend uses oasdiff to identify supported field removals and type changes, then joins them to observations by service, route, status, field, and time window. The default window is 14 days.
4. **Update the PR comment.** The workflow posts or updates one advisory comment for the service and includes the head and base commit IDs. Public repositories show aggregate counts. Opaque account IDs are only displayed on private pull requests opened from the same repository.

| Report category | What the evidence supports |
| --- | --- |
| Confirmed dependency | A separate client test, client-side signal, or customer confirmation identifies a dependency on the field. |
| Field observed in response | The API sent the field to that account. This establishes exposure. |
| Unknown dependency | The account received the response status on that route, and the report has no field exposure or dependency confirmation for it. |
| Zero accounts observed | The report has no qualifying account observations for that route, response status, and time window. Coverage may be incomplete. |

## What is built

| Component | Current implementation |
| --- | --- |
| Backend and storage | FastAPI on Vercel, with Neon PostgreSQL for hosted evidence and SQLite for local development. The API supports evidence ingestion, impact reporting, and operator-managed service credentials. |
| Collectors | A packaged FastAPI collector and route-specific Express collectors on the two pilot deployments. The Express integrations derive scoped pseudonymous account IDs after authentication. Controlled health probes use a separate identity. |
| GitHub | Draft PR comments work through GitHub Actions. On the two public pilot repositories, an unprivileged PR workflow signals a trusted reporting workflow. The reporter reads the proposed contract as data and checks the merge revision before publishing. |
| Onboarding | The operator issues separate ingest and report keys. The kit installs the FastAPI collector and helps configure the customer’s GitHub repository through a setup PR. New service credentials are stored as digests and can be revoked. |
| Pilot monitoring | Each pilot has an hourly GitHub check that waits for authenticated route evidence, reruns the report, and verifies the updated comment. The Devfolio check completed and stopped. CodeRev remains active, with a device-side follow-up for notification. |

The existing GitHub comment covers explicit successful JSON object response fields, including nested object fields. The v2 API also reports endpoint and method changes, request schema changes, array items, composed schemas, and other response media types within the documented oasdiff scope. Reports are advisory. Release reviewers decide what action to take.

### How a new API gets connected

1. The operator registers a service and shares its ingest and report credentials through a secret manager.
2. The API owner instruments one authenticated route, sets its allowlist, and deploys the collector. The collector uses the ingest key on `POST /v1/services/{service_id}/evidence`.
3. The repo maintainer supplies a bundled OpenAPI JSON spec and runs the GitHub installer. They review and merge its setup PR. The report key is stored in GitHub Actions and used on `POST /v1/services/{service_id}/impact-reports`.
4. The maintainer opens a draft API contract change. When authenticated observations are available, they verify the route counts and evidence categories in the comment.

## Pilot evidence

| Deployment and route | Latest verified result | GitHub |
| --- | --- | --- |
| **Devfolio Client Portal** · GET /api/client-auth/me · proposed removal of /portal/isActive | **1 authenticated account observed.** There were 0 responses containing the selected field, 0 confirmed dependencies, and 1 unknown dependency. The workflow succeeded and updated the existing comment. | [Draft PR #2 comment](https://github.com/anshjaiswal11/Devfolio_ansh/pull/2#issuecomment-7779231223) · [Successful rerun](https://github.com/anshjaiswal11/Devfolio_ansh/actions/runs/49860514034) |
| **CodeRev Backend** · GET /api/analytics/summary · proposed removal of /avgRiskScore | **0 authenticated accounts observed** in the latest verified comment. The live collector and reporting path passed a controlled health probe. The monitor is waiting for account traffic. | [Draft PR #6 comment](https://github.com/anshjaiswal11/coderev/pull/6#issuecomment-7779232719) · [Monitor runs](https://github.com/anshjaiswal11/coderev/actions/workflows/monitor-customer-evidence.yml) |

These are two selected deployments from the connected accounts. Both API-change PRs remain drafts. The controlled health probes verified the integration and are excluded from the customer counts. Devfolio supplies real production traffic evidence for one account, with the dependency still unknown. The project has yet to document an independently recruited or paid design partner, a prevented breakage, or time saved against the current review process.

## Where we are in the uploaded PDF

The **Product Roadmap on page 15** defines five stages. Its dates are suggested planning windows. The current stage is determined by the pilot evidence and the work still needed to meet its gate.

| PDF stage | What the PDF calls for | Project status |
| --- | --- | --- |
| **1. Discovery · weeks 1–3** | 20 buyer interviews, 5 workflow observations, and a prototype. At least 5 buyers report the same costly problem and 3 agree to pilot. | Prototype and workflow demonstration built. Interview and pilot-commitment targets remain unverified. |
| **2. Pilot · weeks 4–8** | Run with 3–5 design partners on real integrations. Map customer API usage, gather incident evidence, and learn whether at least 2 are willing to pay. | **Current stage.** Two deployments are instrumented. One has verified authenticated traffic on its selected route. Evidence coverage, incident reporting, design-partner usage, and payment intent still need validation. |
| **3. MVP · months 3–4** | Breaking-change analysis tied to observed usage, customer-safe diagnostics, essential alerts, and release comparison. Demonstrate faster impact identification or fewer support escalations. | Pre-merge analysis and PR reporting already work. Customer health views, error and latency monitoring, incident timelines, support diagnostics, and the outcome measurement remain open. |
| **4. Expansion · months 5–8** | Webhook reliability, onboarding analytics, customer service-level objectives, usage and plan context, and richer integrations. | Deferred until teams use the core workflow repeatedly. |
| **5. Scale · months 9–12** | Broader framework coverage, regional hosting, advanced security and enterprise controls, and repeatable sales. | Deferred until adoption, unit economics, and a repeatable sales process are established. |

Page 14 describes hands-on onboarding as the concierge pilot and recommends 3–5 paid design partners. Page 17 adds a founder decision gate of at least three paid pilot agreements and a measurable workflow benefit. Together, these gates explain why a deployed backend and one live observation put the project in **Pilot validation**.

## What moves us into MVP

1. **Collect repeat evidence.** Wait for CodeRev’s first authenticated observation and gather more representative traffic from both routes. Record which outcomes are field exposure, confirmed dependency, or unknown.
2. **Run a real release review with a partner.** Choose an upcoming API change, time the team’s current impact investigation, then repeat it using the PR report. Record whether the evidence changes the release, migration, or customer communication decision.
3. **Validate demand.** Complete the discovery interviews, bring 3–5 design partners into the pilot, and test willingness to pay. The PDF’s pricing ranges are hypotheses and can be tested through paid pilot offers.
4. **Use pilot feedback to finish the MVP.** Prioritize the customer-safe diagnostics, error and latency context, or alerts that help those partners investigate incidents and review releases.

Track time to first useful observation, time to identify potentially affected accounts, risky releases caught, support escalations shortened, and repeat use around releases.

## References and project files

- **Uploaded source** · API Monitoring & API Experience product strategy brief, 11 December 2026, uploaded as api_monitoring_product_strategy (1).pdf. See pp. 2–3 for the product and target customer, pp. 8–10 for scope and differentiation, p. 13 for pricing hypotheses, pp. 14–15 for go-to-market and roadmap, and p. 17 for the validation gate.
- **Implementation and operation** · [Backend repository and setup instructions](https://github.com/anshjaiswal11/api-change-impact) · [Hosted backend health check](https://api-change-impact.vercel.app/healthz) · [Customer onboarding guide](onboarding/customer-guide.md).
