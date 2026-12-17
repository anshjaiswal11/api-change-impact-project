# Pilot integrations

For runtime monitoring, enable only approved routes using `observeRuntime` or `FastAPICollector.runtime_middleware`. The [Phase 5 integration guide](../docs/phase-5.md) covers both collectors and the trusted scheduler and deployment hook in `github/runtime.py`. Never give the PR reporter access to tenant admin credentials.

- [Express collector](express/apiImpact.js). This is the middleware used in the Express pilots. It uses `@vercel/functions` and takes its service ID, ingest token, account identity key, and optional controlled probe token from environment variables. Add account observation middleware after the API's own authentication, and configure the route template and approved field paths.
- [Public GitHub workflow examples](github/public-repo). These files show the separate unprivileged PR signal and trusted impact reporter used by the public pilot repositories. The monitor contains the two original pilots' service mappings and PR numbers. Adapt those values to the intended repo and route before installing it.

## Staging v2 reports for public-repository pilots

The public-repository workflow can run the v2 reporter on manual dispatch. Set
`API_IMPACT_STAGING_URL` as an Actions variable and
`API_IMPACT_STAGING_REPORT_TOKEN` as a service-scoped Actions secret. Keep the
existing service ID and bundled spec path settings. Run the workflow from the
trusted branch that contains the v2 reporter.

```sh
gh workflow run api-change-impact.yml --ref api-impact/staging-v2 -f pull_request=2 -f staging=true
```

The reporter saves a v2 report for the verified base and test-merge commits
and posts a separate staging comment with its report ID and aggregate evidence.
Use an authorized report credential to retrieve the snapshot at
`GET /v2/services/{service_id}/impact-reports/{report_id}`. Routine live
reporting uses the existing credentials, comment, and v1 behavior.

On a Phase 2 staging backend, add `-f field_level=true` and set
`API_IMPACT_REPORT_ENVIRONMENT` to the collector environment when it differs
from `production`. The saved report contains the consumer evidence and the public PR
comment shows counts, freshness, confidence, and the next review action. The Express
collector's `observeInteractionJson` middleware uses request and response allowlists
with an authenticated account mapping. [Phase 2 configuration and examples](../docs/phase-2.md)
