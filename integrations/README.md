# Pilot integrations

- [Express collector](express/apiImpact.js). This is the middleware used in the Express pilots. It uses `@vercel/functions` and takes its service ID, ingest token, account identity key, and optional controlled probe token from environment variables. Add account observation middleware after the API's own authentication, and configure the route template and approved field paths.
- [Public GitHub workflow examples](github/public-repo). These files show the separate unprivileged PR signal and trusted impact reporter used by the public pilot repositories. The monitor contains the two original pilots' service mappings and PR numbers. Adapt those values to the intended repo and route before installing it.
