# API Change Impact Live Demo

This sample Orders API runs separately from the impact backend and from the original seeded pilot. Its FastAPI collector observes approved response field paths and submits them to the hosted impact service under the demo-live-orders service ID. The test traffic comes from authenticated HTTP requests made with sample account keys.

The API uses DEMO_CLIENT_KEYS to map secret API keys to opaque sample identities and DEMO_INGEST_TOKEN for its service-scoped collector credential. The GitHub workflow uses a different report-only credential. Both credentials belong in the relevant secret store.

The baseline OpenAPI contract is in openapi.json. The draft PR removes delivery.estimated_date from the proposed release. The deployed API continues to serve the baseline while the workflow reports which sample accounts received the field. No dependency-confirmation events are seeded.
