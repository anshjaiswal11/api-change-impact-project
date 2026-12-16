import json
import os
import time
from pathlib import Path
from urllib.request import Request, urlopen

from .demo import post


def main() -> None:
    impact_url = os.environ.get("API_IMPACT_URL", "http://127.0.0.1:8000").rstrip("/")
    orders_url = os.environ.get("PILOT_ORDERS_URL", "http://127.0.0.1:8001").rstrip("/")
    service = os.environ.get("PILOT_SERVICE_ID", "pilot-orders")
    token = os.environ.get("API_IMPACT_TOKEN")
    if not token:
        raise SystemExit("Set API_IMPACT_TOKEN to the operator token used by the impact backend.")

    for order, key in [(1, "demo-key-acme"), (2, "demo-key-bay"), (3, "demo-key-cove")]:
        request = Request(f"{orders_url}/orders/{order}", headers={"X-API-Key": key})
        with urlopen(request, timeout=5) as response:
            assert json.load(response)["order_id"] == str(order)

    root = Path(__file__).resolve().parent
    specs = {
        name: json.loads((root / f"{name}.json").read_text(encoding="utf-8"))
        for name in ("baseline", "candidate")
    }
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        report = post(f"{impact_url}/v1/services/{service}/impact-reports", token, specs)
        date_field = next(change for change in report["changes"] if change["field"] == "/delivery/estimated_date")
        if date_field["coverage"]["response_consumers"] >= 3:
            break
        time.sleep(0.25)
    else:
        raise SystemExit("The report did not receive three customers in time. Check the service ID, tokens and collector stats.")

    with urlopen(f"{orders_url}/collector-stats", timeout=5) as response:
        stats = json.load(response)
    print(json.dumps({"collector": stats, "report": report}, indent=2))


if __name__ == "__main__":
    main()
