import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4


def post(url: str, token: str, body: dict) -> dict:
    request = Request(
        url,
        method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        data=json.dumps(body).encode(),
    )
    try:
        with urlopen(request, timeout=30) as response:
            return json.load(response)
    except HTTPError as error:
        raise SystemExit(f"HTTP {error.code}: {error.read().decode()}") from None
    except OSError as error:
        raise SystemExit(f"Could not reach the local API: {error}") from None


def main() -> None:
    token = os.environ.get("API_IMPACT_TOKEN")
    if not token:
        raise SystemExit("Set API_IMPACT_TOKEN to the same value used to start the backend.")
    local_url = os.environ.get("API_IMPACT_URL", "http://127.0.0.1:8000").rstrip("/")
    service_url = f"{local_url}/v1/services/demo-{uuid4().hex[:8]}"
    current = datetime.now(timezone.utc)
    evidence_time = (current - timedelta(days=1)).isoformat()
    changed_field = "/delivery/estimated_date"

    common = {
        "observed_at": evidence_time,
        "method": "GET",
        "path_template": "/orders/{id}",
        "status_code": 200,
    }
    events = [
        {
            **common,
            "event_id": str(uuid4()),
            "consumer_id": consumer_id,
            "kind": "response_seen",
            "fields": fields,
        }
        for consumer_id, fields in [
            ("acme", [changed_field, "/item_count"]),
            ("bay", [changed_field, "/item_count"]),
            ("cove", [changed_field]),
            ("delta", ["/item_count"]),
        ]
    ]
    events.append({
        **common,
        "event_id": str(uuid4()),
        "consumer_id": "acme",
        "kind": "dependency_confirmed",
        "field": changed_field,
        "source": "client_test",
    })
    ingestion = post(f"{service_url}/evidence", token, {"events": events})
    print(f"Evidence recorded: {ingestion['inserted']} events.")

    examples = Path(__file__).resolve().parent
    report = post(f"{service_url}/impact-reports", token, {
        "baseline": json.loads((examples / "baseline.json").read_text(encoding="utf-8")),
        "candidate": json.loads((examples / "candidate.json").read_text(encoding="utf-8")),
        "as_of": current.isoformat(),
    })
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
