"""Run from a trusted scheduler or a successful deployment job."""
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pr_impact import JsonApi, WorkflowError, _https_url


def run(action: str) -> None:
    tenant = os.environ["API_IMPACT_TENANT"]
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", tenant):
        raise WorkflowError("Invalid runtime tenant.")
    query = urlencode({"service_id": os.environ["API_IMPACT_SERVICE_ID"],
                       "environment": os.environ["API_IMPACT_REPORT_ENVIRONMENT"]})
    root = f"/v3/tenants/{tenant}/runtime"
    client = JsonApi(_https_url("API_IMPACT_RUNTIME_URL"), os.environ["API_IMPACT_RUNTIME_ADMIN"], "runtime backend")
    if action == "evaluate":
        result = client.request("POST", f"{root}/evaluate?{query}")
        print(f"Runtime evaluation completed with {len(result['anomalies'])} detected anomalies.")
    elif action == "prune":
        result = client.request("DELETE", f"{root}/telemetry?{query}")
        print(f"Expired {int(result['deleted'])} telemetry events.")
    elif action == "deliver":
        # A later scheduler tick retries transient errors, at most three attempts per delivery.
        ids = []
        for state in ("failed", "pending", "delivering"):
            page = client.request("GET", f"{root}/deliveries?{query}&status={state}&limit=100")
            for item in page["items"]:
                if state == "delivering":
                    updated = datetime.fromisoformat(item["updated_at"].replace("Z", "+00:00"))
                    if (datetime.now(timezone.utc) - updated).total_seconds() < 300:
                        continue
                elif item["attempts"] >= 3:
                    continue
                ids.append(str(UUID(item["notification_id"])))
        failed = 0
        for identifier in ids[:25]:
            result = client.request("POST", f"{root}/deliveries/{identifier}/retry?{query}")
            failed += result["status"] != "delivered"
        if failed:
            raise WorkflowError(f"{failed} external delivery attempts failed. Inspect the private outbox.")
        print(f"Delivered {min(len(ids), 25)} notifications.")
    elif action == "deployed":
        payload = {
            "deployment_id": os.environ.get("DEPLOYMENT_ID") or os.environ["GITHUB_RUN_ID"],
            "version": os.environ["API_VERSION"], "commit_sha": os.environ["GITHUB_SHA"],
            "deployed_at": os.environ.get("DEPLOYED_AT") or datetime.now(timezone.utc).isoformat(),
            "status": "success", "technical_report_id": os.environ.get("TECHNICAL_REPORT_ID") or None,
            "contract_revision": os.environ.get("CONTRACT_REVISION") or None,
        }
        client.request("POST", f"{root}/deployments?{query}", payload)
        print("Recorded the completed deployment.")
    else:
        raise WorkflowError("Choose evaluate, prune, deliver or deployed.")


if __name__ == "__main__":
    try:
        run(sys.argv[1])
    except WorkflowError as exc:
        raise SystemExit(str(exc)) from None
    except (KeyError, IndexError, ValueError, TypeError):
        raise SystemExit("Check the runtime job configuration and response format.") from None
