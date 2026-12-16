"""Watch a draft until authenticated account-route evidence appears."""
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pr_impact import JsonApi, MergeSource, PullRequest, PullRevision, WorkflowError


MONITORS = {
    "anshjaiswal11/coderev": (6, "coderev-backend-pilot", "/api/analytics/summary", "/avgRiskScore"),
    "anshjaiswal11/Devfolio_ansh": (2, "devfolio-client-portal-pilot", "/api/client-auth/me", "/portal/isActive"),
}
ACCOUNT = re.compile(r"acct_[a-f0-9]{40}")
MONITOR = "monitor-customer-evidence.yml"
ORIGIN = "https://api-change-impact.vercel.app"


def gh(repository, *args):
    try:
        subprocess.run(["gh", "workflow", *args, "--repo", repository], check=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        raise WorkflowError("GitHub could not manage the requested workflow.") from None


def matching_count(report, route, pointer):
    findings = [
        change for change in report["changes"]
        if (change["method"], change["path_template"], change["status_code"], change["field"])
        == ("GET", route, 200, pointer)
    ]
    if len(findings) != 1:
        raise WorkflowError("The draft no longer contains the intended customer-route change.")
    return sum(
        bool(ACCOUNT.fullmatch(row["consumer_id"]))
        and bool(row["last_response_with_field_at"] or row["classification"] == "unknown")
        for row in findings[0]["consumers"]
    )


def verified_comment(body, route, pointer, revision, expected):
    if (
        f"Head <code>{revision.head_sha[:12]}</code>" not in body
        or f"Base <code>{revision.base_sha[:12]}</code>" not in body
    ):
        return False
    for section in body.split("\n#### ")[1:]:
        heading, _, content = section.partition("\n")
        if f"<code>GET {route}</code>" in heading and f"<code>{pointer}</code>" in heading:
            found = re.search(r"Endpoint accounts observed: ([0-9]+)\.", content)
            return found is not None and int(found[1]) >= expected
    return False


def main():
    repo = os.environ["GITHUB_REPOSITORY"]
    number, service, route, pointer = MONITORS[repo]
    if os.environ["API_IMPACT_SERVICE_ID"] != service or os.environ["API_IMPACT_URL"] != ORIGIN:
        raise WorkflowError("The report service does not match this monitor.")
    token = os.environ["GH_TOKEN"]
    github = JsonApi("https://api.github.com", token, "GitHub", github=True)
    pull_request = PullRequest(github, repo, number)
    pull = pull_request.get()
    if pull.get("state") != "open" or pull.get("draft") is not True:
        raise WorkflowError("The verification PR must remain open as a draft.")
    revision = PullRevision.from_response(pull)
    merge = MergeSource(f"https://github.com/{repo}.git", token)
    specs = merge.read_specs(pull_request, pull, revision, "backend/openapi.impact.json")
    if specs is None:
        raise WorkflowError("The draft changed during the evidence check. The monitor will retry.")
    baseline, candidate = specs
    impact = JsonApi(ORIGIN, os.environ["API_IMPACT_REPORT_TOKEN"], "the impact backend")
    report = impact.request("POST", f"/v1/services/{service}/impact-reports", {
        "baseline": baseline, "candidate": candidate,
        "lookback_days": int(os.environ.get("API_IMPACT_LOOKBACK_DAYS") or 14),
    })
    count = matching_count(report, route, pointer)
    if not count:
        print(f"No authenticated customer observations on GET {route} yet.")
        return

    marker = f"<!-- api-change-impact:{service.encode().hex()} -->"
    confirmed_after = datetime.now(timezone.utc) - timedelta(seconds=1)
    gh(repo, "run", "api-change-impact.yml", "--ref", "main", "-f", f"pull_request={number}")

    deadline = time.monotonic() + 150
    while time.monotonic() < deadline:
        comment_id = pull_request.find_comment(marker)
        if comment_id is not None:
            comment = github.request("GET", f"{pull_request.repo_path}/issues/comments/{comment_id}")
            updated = datetime.fromisoformat(comment["updated_at"].replace("Z", "+00:00"))
            if updated >= confirmed_after and verified_comment(comment["body"], route, pointer, revision, count):
                summary = f"Verified API impact on {count} authenticated account(s). [PR comment]({comment['html_url']})."
                print(summary)
                if summary_path := os.environ.get("GITHUB_STEP_SUMMARY"):
                    with open(summary_path, "a", encoding="utf-8") as summary_file:
                        summary_file.write(summary + "\n")
                gh(repo, "disable", MONITOR)
                return
        time.sleep(8)
    raise WorkflowError("The rerun comment did not verify yet. The monitor will retry.")


if __name__ == "__main__":
    try:
        main()
    except WorkflowError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from None
