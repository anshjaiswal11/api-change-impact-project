"""Publish API change impact to a GitHub pull request from trusted workflow code."""

import base64
import html
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID


_MAX_JSON = 8 * 1024 * 1024
_MAX_SPEC_BYTES = 1_000_000
_SHA = re.compile(r"[0-9a-f]{40}")
_CLASSIFICATIONS = (
    ("confirmed_dependency", "Confirmed dependency"),
    ("observed_in_response", "Field observed in response"),
    ("unknown", "Unknown dependency"),
)


class WorkflowError(RuntimeError):
    pass


class RequestFailure(WorkflowError):
    def __init__(self, service: str, status: int):
        self.status = status
        super().__init__(f"{service} returned HTTP {status}.")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


@dataclass
class JsonApi:
    base_url: str
    token: str
    name: str
    github: bool = False

    def request(self, method: str, path: str, body: dict | None = None):
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json" if self.github else "application/json",
            "User-Agent": "api-change-impact-pr/3",
        }
        data = None
        if self.github:
            headers["X-GitHub-Api-Version"] = "2026-03-10"
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body, allow_nan=False).encode()
        request = Request(self.base_url + path, data=data, headers=headers, method=method)
        try:
            with build_opener(NoRedirect()).open(request, timeout=20) as response:
                content = response.read(_MAX_JSON + 1)
        except HTTPError as exc:
            exc.close()
            raise RequestFailure(self.name, exc.code) from None
        except OSError:
            raise WorkflowError(f"Could not reach {self.name}.") from None
        if len(content) > _MAX_JSON:
            raise WorkflowError(f"{self.name} returned more data than this job can process.")
        try:
            return json.loads(content)
        except (ValueError, RecursionError):
            raise WorkflowError(f"{self.name} did not return valid JSON.") from None


@dataclass(frozen=True)
class PullRevision:
    base_sha: str
    head_sha: str
    same_repository: bool

    @classmethod
    def from_response(cls, pull: dict):
        head = pull["head"]
        base = pull["base"]
        base_sha, head_sha = base["sha"], head["sha"]
        if not all(isinstance(sha, str) and _SHA.fullmatch(sha) for sha in (base_sha, head_sha)):
            raise WorkflowError("GitHub did not provide valid base and head commit IDs.")
        base_id = (base.get("repo") or {}).get("id")
        head_id = (head.get("repo") or {}).get("id")
        return cls(base_sha, head_sha, base_id is not None and base_id == head_id)


@dataclass
class PullRequest:
    api: JsonApi
    repository: str
    number: int

    @property
    def repo_path(self) -> str:
        return f"/repos/{self.repository}"

    @property
    def comments_path(self) -> str:
        return f"{self.repo_path}/issues/{self.number}/comments"

    def get(self) -> dict:
        pull = self.api.request("GET", f"{self.repo_path}/pulls/{self.number}")
        if pull.get("state") != "open":
            return pull
        base = pull.get("base") or {}
        branch = base.get("ref")
        base_repository = (base.get("repo") or {}).get("full_name")
        if not isinstance(branch, str) or not branch or (base_repository or "").lower() != self.repository.lower():
            raise WorkflowError("The pull request's target branch could not be resolved.")
        current = self.api.request("GET", f"{self.repo_path}/git/ref/heads/{quote(branch)}")
        # Pull metadata can retain an older base SHA after the target branch advances.
        return {**pull, "base": {**base, "sha": current["object"]["sha"]}}

    def find_comment(self, marker: str) -> int | None:
        page = 1
        while True:
            results = self.api.request("GET", f"{self.comments_path}?per_page=100&page={page}")
            for comment in results:
                author = comment.get("user") or {}
                if author.get("login") == "github-actions[bot]" and (comment.get("body") or "").startswith(marker + "\n"):
                    return comment["id"]
            if len(results) < 100:
                return None
            page += 1

    def publish(self, comment_id: int | None, body: str) -> None:
        payload = {"body": body}
        if comment_id is None:
            self.api.request("POST", self.comments_path, payload)
        else:
            self.api.request("PATCH", f"{self.repo_path}/issues/comments/{comment_id}", payload)


@dataclass
class MergeSource:
    remote_url: str
    token: str = ""

    def read_specs(
        self, pull_request: PullRequest, pull: dict, revision: PullRevision, spec_path: str,
    ) -> tuple[dict, dict, str] | None:
        environment = {
            name: value for name, value in os.environ.items()
            if not name.startswith("GIT_") and name not in {
                "GITHUB_TOKEN", "API_IMPACT_REPORT_TOKEN", "API_IMPACT_LIFECYCLE_TENANT_TOKEN",
            }
        }
        environment.update(
            GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0",
        )
        if self.token:
            auth = base64.b64encode(f"x-access-token:{self.token}".encode()).decode()
            environment.update(
                GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.extraHeader",
                GIT_CONFIG_VALUE_0=f"Authorization: Basic {auth}",
            )

        with tempfile.TemporaryDirectory(prefix="pr-impact-") as directory:
            def git(*args: str, allow_failure: bool = False) -> bytes | None:
                try:
                    result = subprocess.run(
                        ["git", "--literal-pathspecs", "-c", "http.followRedirects=false", *args],
                        cwd=directory, env=environment, capture_output=True, timeout=25, check=False,
                    )
                except subprocess.TimeoutExpired:
                    if allow_failure:
                        return None
                    raise WorkflowError("Git took too long to read the merge preview.") from None
                except OSError:
                    raise WorkflowError("Git could not run on this workflow runner.") from None
                if result.returncode:
                    if allow_failure:
                        return None
                    raise WorkflowError("Git could not read the verified merge preview.")
                return result.stdout

            def spec(commit: str) -> dict:
                entry = git("ls-tree", "-z", commit, "--", spec_path)
                if not entry:
                    raise WorkflowError("The configured OpenAPI file is missing from one of the compared commits.")
                mode, object_type, blob = entry.split(b"\t", 1)[0].split()
                if object_type != b"blob" or mode not in {b"100644", b"100755"}:
                    raise WorkflowError("The configured OpenAPI path must be a regular file.")
                oid = blob.decode("ascii")
                if int(git("cat-file", "-s", oid)) > _MAX_SPEC_BYTES:
                    raise WorkflowError("The configured OpenAPI file must be at most 1 MB.")
                try:
                    data = json.loads(git("cat-file", "blob", oid), parse_constant=_invalid_constant)
                    if not isinstance(data, dict) or not isinstance(data.get("openapi"), str):
                        raise ValueError
                    return data
                except (ValueError, RecursionError):
                    raise WorkflowError("The configured OpenAPI file must contain a bundled OpenAPI JSON object.") from None

            git("init", "--bare", "--quiet", "--template=")
            ref = f"refs/pull/{pull_request.number}/merge"
            parents = f"{revision.base_sha} {revision.head_sha}".encode()
            for delay in (0, 1, 2, 3):
                if delay:
                    time.sleep(delay)
                    pull = pull_request.get()
                if pull.get("state") != "open" or PullRevision.from_response(pull) != revision:
                    return None
                if pull.get("mergeable") is False:
                    raise WorkflowError("GitHub could not prepare a clean merge preview.")
                result = git(
                    "fetch", "--quiet", "--depth=2", "--no-tags", "--no-recurse-submodules",
                    "--", self.remote_url, ref, allow_failure=True,
                )
                if result is not None and git("show", "-s", "--format=%P", "FETCH_HEAD").strip() == parents:
                    merge_sha = git("rev-parse", "FETCH_HEAD").strip().decode("ascii")
                    if not _SHA.fullmatch(merge_sha):
                        raise WorkflowError("Git did not provide a valid merge commit ID.")
                    return spec(revision.base_sha), spec(merge_sha), merge_sha

        raise WorkflowError("GitHub's merge preview is unavailable or has stale commit parents. Rerun the workflow.")


def _invalid_constant(_: str):
    raise ValueError("Non-JSON constant.")


def _code(value: str, limit: int = 200) -> str:
    text = " ".join(str(value).split())
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return "<code>" + html.escape(text).replace("@", "&#64;") + "</code>"


def _change_lines(change: dict, show_ids: bool) -> list[str]:
    endpoint = _code(f"{change['method']} {change['path_template']}")
    field = _code(change["field"])
    if change["change"] == "field_removed":
        summary = "Field removed"
    elif change["change"] == "field_type_changed":
        types = [", ".join(change[key]) or "unspecified" for key in ("types_removed", "types_added")]
        summary = f"Field type changed ({_code(types[0], 80)} → {_code(types[1], 80)})"
    else:
        raise ValueError("Unrecognized change.")

    coverage = change["coverage"]
    lines = [
        "",
        f"#### {summary} · {endpoint} · HTTP {int(change['status_code'])} · {field}",
        f"Endpoint accounts observed: {int(coverage['response_consumers'])}. "
        f"Accounts with field exposure: {int(coverage['consumers_sent_field'])}.",
    ]
    for classification, label in _CLASSIFICATIONS:
        accounts = [row["consumer_id"] for row in change["consumers"] if row["classification"] == classification]
        listing = ""
        if show_ids and accounts:
            listing = " — " + ", ".join(_code(account, 64) for account in accounts[:8])
            if len(accounts) > 8:
                listing += f" and {len(accounts) - 8} more"
        lines.append(f"- **{label}: {len(accounts)}**{listing}")
    return lines


def render_comment(
    marker: str, revision: PullRevision, report: dict | None, error: str | None, show_ids: bool,
) -> str:
    lines = [
        marker,
        "### API customer impact",
        "",
        f"Head {_code(revision.head_sha[:12])} · Base {_code(revision.base_sha[:12])} · Advisory",
    ]
    if error:
        lines.extend(["", f"**Analysis unavailable.** {error}"])
    elif report is None:
        lines.extend(["", "The configured API contract is unchanged in the proposed merge."])
    elif not report["changes"]:
        lines.extend(["", "No supported response-field removals or type changes were found in the proposed merge."])
    else:
        changes = report["changes"]
        start = _code(report["window_start"][:10])
        end = _code(report["window_end"][:10])
        lines.extend([
            "",
            f"{len(changes)} field change(s) · Evidence window {start} to {end} UTC.",
            "",
            "Field exposure shows that the API produced the field for a customer. "
            "A dependency requires separate confirmation. Evidence gaps leave impact unknown.",
        ])
        if not show_ids:
            lines.append("Customer IDs are limited to private, same-repository pull requests.")
        for change in changes[:15]:
            lines.extend(_change_lines(change, show_ids))
        if len(changes) > 15:
            lines.extend(["", f"{len(changes) - 15} further change(s) omitted from this comment."])
    lines.extend(["", "Scope covers removed fields and type changes in successful JSON object responses."])
    return "\n".join(lines)


def render_staging_comment(
    marker: str, revision: PullRevision, report: dict | None, error: str | None,
    affected: dict[str, list[dict]] | None = None,
) -> str:
    lines = [
        marker, "### API customer impact · staging v2", "",
        f"Head {_code(revision.head_sha[:12])} · Base {_code(revision.base_sha[:12])} · Advisory",
    ]
    if error:
        lines.extend(["", f"**Analysis unavailable.** {error}"])
        return "\n".join(lines)
    if report is None:
        lines.extend(["", "The configured API contract is unchanged in the proposed merge."])
        return "\n".join(lines)

    report_id = str(UUID(report["report_id"]))
    start, end = (_code(report[key][:10]) for key in ("window_start", "window_end"))
    lines.extend([
        "",
        f"Saved report {_code(report_id)} · Merge {_code(report['candidate_git_sha'][:12])}"
        f" · Evidence window {start} to {end} UTC.",
        "",
        "Staging counts reflect available evidence. Field exposure records what the API returned. "
        "A dependency requires separate confirmation. Release safety is undetermined.",
    ])
    if report.get("analysis_status") == "partial":
        lines.append("**Partial analysis.** Review unsupported changes in the saved report.")
    if counts := report.get("review_counts"):
        lines.append(f"Distinct request senders {int(counts['request_senders'])} · "
                     f"response recipients {int(counts['response_recipients'])} · "
                     f"confirmed consumers {int(counts['confirmed_consumers'])}.")
    findings = sorted(
        report["findings"],
        key=lambda row: not (row["change"].get("breaking") and row["change"].get("field_path")),
    )
    if not findings:
        lines.extend(["", "No supported changes were found in the proposed merge."])
    for finding in findings[:12]:
        change, coverage, confidence = (finding[key] for key in ("change", "coverage", "confidence"))
        endpoint = _code(f"{change['method']} {change['path_template']}")
        scope = " · ".join(
            _code(part) for part in (change.get("status_code"), change.get("field_path")) if part is not None
        )
        description = _code(change["description"])
        lines.extend([
            "",
            f"#### {description} · {endpoint}" + (f" · {scope}" if scope else ""),
            f"Severity {_code(change['severity'].replace('_', ' '))}"
            f" · Telemetry {_code(confidence['telemetry_scope'].replace('_', ' '))}"
            f" · Confidence {_code(confidence['assessment'].replace('_', ' '))}.",
            f"- Endpoint accounts in the evidence window: {int(coverage['consumers_observed_in_window'])}",
            f"- Accounts with field exposure: {int(coverage['consumers_with_field_exposure'])}",
            f"- Accounts with confirmed dependencies: {int(coverage['consumers_with_confirmed_dependencies'])}",
            f"- Accounts with unknown dependencies: {int(coverage['consumers_with_unknown_dependencies'])}",
            f"- Historical accounts outside the window: {int(coverage['consumers_classified_not_observed'])}",
        ])
        if evidence := finding.get("field_evidence"):
            lines.extend([
                f"- Accounts with observed request usage: {int(evidence['observed_in_request'])}",
                f"- Fresh field evidence: {int(confidence['consumers_with_fresh_field_evidence'])} accounts"
                f" · Stale evidence: {int(coverage['stale_evidence_count'])} accounts",
                f"- Field capture coverage: {int(evidence['captured_interactions'])}/"
                f"{int(evidence['endpoint_interactions'])} observed interactions"
                f" · Strongest evidence score: {int(evidence['strongest_score'])}/100 (heuristic)",
                f"- Next action — {_code(evidence['next_action'])}",
            ])
            if limitation := evidence.get("coverage_limitation"):
                lines.append(f"- Coverage — {_code(limitation)}")
        if affected and (consumers := affected.get(change["change_id"])):
            accounts = ", ".join(
                f"{_code(row['consumer_id'], 64)} ({_code(row['classification'].replace('_', ' '))})" for row in consumers[:8]
            )
            lines.append(f"- Affected accounts in the first page: {accounts}")
    if len(findings) > 12:
        lines.extend(["", f"The saved report includes {len(findings) - 12} further findings."])
    return "\n".join(lines)


def lifecycle_lines(
    findings: list[dict], private_reports: dict[str, dict], share_revenue: bool,
) -> str:
    if not findings:
        return ""
    lines = ["", "", "### Deprecation and migration preview", "Advisory review of the proposed contract."]
    for row in findings[:8]:
        change = row["change"]
        subject = change["component"]
        location = " ".join(filter(None, (subject.get("method"), subject.get("path_template"), subject.get("pointer"))))
        lines.extend([
            "", f"- {_code(change['event'])} · {_code(location or subject['kind'])} · Version {_code(subject['api_version'])}",
            f"  - Confirmed consumers {int(row['confirmed'])} · Observed {int(row['observed'])}"
            f" · Unknown {int(row['unknown'])} · No recent evidence {int(row['no_recent_evidence'])}",
            f"  - Tracked migrations outstanding {int(row['outstanding_migrations'])}"
            f" · Last saved readiness {_code(row.get('readiness') or 'no saved assessment')}",
            f"  - {_code(row['action'])}",
        ])
        progress = row.get("migrations") or {}
        if progress:
            lines.append(
                f"  - Verified {int(progress.get('migration_verified', 0))}"
                f" · Reported complete {int(progress.get('migration_reported_complete', 0))}"
                f" · In progress {int(progress.get('migration_in_progress', 0))}"
                f" · Blocked {int(progress.get('migration_blocked', 0))}"
            )
        replacement = change.get("replacement")
        if replacement:
            target = " ".join(filter(None, (replacement.get("method"), replacement.get("path_template"),
                                              replacement.get("pointer"))))
            lines.append(f"  - Replacement {_code(target or replacement['kind'])} · Version {_code(replacement['api_version'])}")
        if change.get("sunset_on"):
            lines.append(f"  - Sunset {_code(change['sunset_on'])}")
        if change.get("previous_sunset_on"):
            lines.append(f"  - Previous sunset {_code(change['previous_sunset_on'])}")
        if change.get("documentation_url"):
            lines.append(f"  - Migration documentation {_code(change['documentation_url'], 300)}")
        private = private_reports.get(row.get("deprecation_id"))
        if private:
            lines.append(f"  - Saved assessment covers {int(private['affected_customers'])} accounts;"
                         f" {int(private['customers_outstanding'])} have outstanding work.")
            if share_revenue and private.get("revenue"):
                for currency in private["revenue"]["currencies"][:8]:
                    lines.append(
                        f"  - {_code(currency['currency'])} MRR exposure · Confirmed {_code(currency['confirmed']['mrr'])}"
                        f" · Observed {_code(currency['potential']['mrr'])} · Unknown {_code(currency['unknown']['mrr'])}"
                    )
                lines.append("  - Amounts come from the saved assessment and represent exposure estimates.")
    if len(findings) > 8:
        lines.append(f"\n{len(findings) - 8} additional lifecycle changes are available through the preview API.")
    return "\n".join(lines)


def run(
    pull_request: PullRequest, impact: JsonApi, source: MergeSource, service: str, spec_path: str, lookback_days: int,
    *, staging_v2: bool = False, field_environment: str | None = None,
    lifecycle_environment: str | None = None, lifecycle_tenant: str | None = None,
    lifecycle_reader: JsonApi | None = None, share_revenue: bool = False,
) -> int:
    pull = pull_request.get()
    if pull.get("state") != "open":
        print("The pull request is closed.")
        return 0
    revision = PullRevision.from_response(pull)
    report = None
    error = None
    lifecycle = []
    try:
        specs = source.read_specs(pull_request, pull, revision, spec_path)
        if specs is None:
            print("The pull request moved before the merge preview was available.")
            return 0
        baseline, candidate, merge_sha = specs
        if baseline != candidate:
            payload = {
                "baseline": baseline, "candidate": candidate, "lookback_days": lookback_days,
            }
            if staging_v2:
                payload.update(baseline_git_sha=revision.base_sha, candidate_git_sha=merge_sha)
                if field_environment:
                    payload.update(field_level=True, environment=field_environment)
            api_version, findings_key = ("v2", "findings") if staging_v2 else ("v1", "changes")
            report = impact.request("POST", f"/{api_version}/services/{service}/impact-reports", payload)
            if not isinstance(report, dict) or not isinstance(report.get(findings_key), list):
                raise WorkflowError("The impact backend returned an invalid report.")
            if staging_v2 and (
                report.get("schema_version") != 2 or report.get("service_id") != service
                or report.get("baseline_git_sha") != revision.base_sha or report.get("candidate_git_sha") != merge_sha
                or (field_environment and report.get("environment") != field_environment)
            ):
                raise WorkflowError("The staging report did not match the verified service and merge revision.")
            if lifecycle_environment:
                response = impact.request("POST", f"/v2/services/{service}/lifecycle-preview", {
                    "baseline": baseline, "candidate": candidate, "environment": lifecycle_environment,
                    "baseline_git_sha": revision.base_sha, "candidate_git_sha": merge_sha,
                })
                if not isinstance(response, dict) or not isinstance(response.get("findings"), list) or (
                    response.get("baseline_git_sha") != revision.base_sha or response.get("candidate_git_sha") != merge_sha
                ):
                    raise WorkflowError("The lifecycle preview did not match the verified merge revision.")
                lifecycle = response["findings"]
    except WorkflowError as exc:
        error = str(exc)

    channel = "api-change-impact-staging-v2" if staging_v2 else "api-change-impact"
    marker = f"<!-- {channel}:{service.encode().hex()} -->"
    comment_id = pull_request.find_comment(marker)
    if comment_id is None and report is None and error is None:
        print("The configured API contract is unchanged.")
        return 0

    show_ids = False
    if not staging_v2 and not error and report and report["changes"] and revision.same_repository:
        repository = pull_request.api.request("GET", pull_request.repo_path)
        show_ids = repository.get("visibility") == "private"
    try:
        if staging_v2:
            affected = {}
            if report and not error and field_environment and revision.same_repository:
                repository = pull_request.api.request("GET", pull_request.repo_path)
                if repository.get("visibility") == "private":
                    report_id = str(UUID(report["report_id"]))
                    for finding in [row for row in report["findings"] if row.get("field_evidence")][:5]:
                        change_id = finding["change"]["change_id"]
                        if not re.fullmatch(r"[0-9a-f]{64}", change_id):
                            raise ValueError("Invalid finding ID.")
                        page = impact.request(
                            "GET", f"/v2/services/{service}/impact-reports/{report_id}/findings/{change_id}/consumers?limit=25",
                        )
                        affected[change_id] = [
                            row for row in page["consumers"] if row["classification"] in
                            ("confirmed_dependency", "observed_in_response", "observed_in_request")
                        ]
            body = render_staging_comment(marker, revision, report, error, affected)
        else:
            body = render_comment(marker, revision, report, error, show_ids)
        if lifecycle and not error:
            private = {}
            if staging_v2 and lifecycle_reader and lifecycle_tenant and revision.same_repository:
                repository = pull_request.api.request("GET", pull_request.repo_path)
                if repository.get("visibility") == "private":
                    for finding in lifecycle[:8]:
                        record_id = finding.get("deprecation_id")
                        if not record_id or record_id in private:
                            continue
                        identifier = str(UUID(record_id))
                        try:
                            snapshot = lifecycle_reader.request("GET", f"/v3/tenants/{lifecycle_tenant}/lifecycle/sunset-readiness/{identifier}")
                        except RequestFailure as exc:
                            if exc.status == 404:
                                continue
                            raise
                        record = snapshot["deprecation"]
                        if (record["tenant_id"], record["service_id"], record["environment"], record["deprecation_id"]) != (
                            lifecycle_tenant, service, lifecycle_environment, identifier,
                        ):
                            raise WorkflowError("Lifecycle readiness did not match the verified service scope.")
                        private[record_id] = snapshot
            body += lifecycle_lines(lifecycle, private, share_revenue)
    except (KeyError, AttributeError, TypeError, ValueError, WorkflowError):
        error = "The impact backend returned an invalid report."
        body = (
            render_staging_comment(marker, revision, None, error)
            if staging_v2 else render_comment(marker, revision, None, error, False)
        )

    current = pull_request.get()
    if current.get("state") != "open" or PullRevision.from_response(current) != revision:
        print("The pull request moved during analysis. Its report will refresh on the next workflow run.")
        return 0
    pull_request.publish(comment_id, body)
    if error:
        print(error, file=sys.stderr)
        return 1
    print("Published the staging v2 impact comment." if staging_v2 else "Published the API customer impact comment.")
    return 0


def _https_url(name: str) -> str:
    value = os.environ[name]
    url = urlsplit(value)
    if url.scheme != "https" or not url.hostname or url.username is not None or url.query or url.fragment:
        raise WorkflowError(f"{name} must be an HTTPS base URL without credentials, query or fragment.")
    return value.rstrip("/")


def workflow_run_pr(github: JsonApi, repository: str, workflow_run: dict) -> int | None:
    if workflow_run.get("event") != "pull_request" or workflow_run.get("conclusion") != "success":
        return None
    if workflow_run.get("path") != ".github/workflows/api-impact-request.yml":
        return None
    head = workflow_run.get("head_sha")
    branch = workflow_run.get("head_branch")
    owner = ((workflow_run.get("head_repository") or {}).get("owner") or {}).get("login")
    if not isinstance(head, str) or not _SHA.fullmatch(head) or not branch or not owner:
        return None
    query = urlencode({"state": "open", "head": f"{owner}:{branch}", "per_page": 100})
    candidates = github.request("GET", f"/repos/{repository}/pulls?{query}")
    matches = [pull["number"] for pull in candidates if pull.get("head", {}).get("sha") == head]
    associated = {pull["number"] for pull in (workflow_run.get("pull_requests") or [])}
    if associated:
        matches = [number for number in matches if number in associated]
    return matches[0] if len(matches) == 1 else None


def main() -> int:
    try:
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())
        staging_v2 = os.environ.get("API_IMPACT_REPORT_MODE") == "staging-v2"
        if staging_v2 and os.environ.get("GITHUB_EVENT_NAME") != "workflow_dispatch":
            raise WorkflowError("Staging v2 reporting requires a manual workflow dispatch.")
        field_environment = None
        if staging_v2 and os.environ.get("API_IMPACT_FIELD_LEVEL") == "true":
            field_environment = os.environ.get("API_IMPACT_REPORT_ENVIRONMENT") or "production"
            if not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", field_environment):
                raise WorkflowError("Set a valid API_IMPACT_REPORT_ENVIRONMENT.")
        lifecycle_environment = None
        if os.environ.get("API_IMPACT_LIFECYCLE") == "true":
            lifecycle_environment = os.environ.get("API_IMPACT_REPORT_ENVIRONMENT") or "production"
            if not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", lifecycle_environment):
                raise WorkflowError("Set a valid API_IMPACT_REPORT_ENVIRONMENT.")
        number_value = event.get("number") or (event.get("inputs") or {}).get("pull_request", "")
        repository = os.environ["GITHUB_REPOSITORY"]
        service = os.environ.get("API_IMPACT_SERVICE_ID", "")
        spec = os.environ.get("API_IMPACT_SPEC_PATH") or "openapi.json"
        lookback = int(os.environ.get("API_IMPACT_LOOKBACK_DAYS") or 14)
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
            raise WorkflowError("GITHUB_REPOSITORY must identify the base repository.")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", service):
            raise WorkflowError("Set API_IMPACT_SERVICE_ID to a valid service ID.")
        if not spec.endswith(".json") or "\\" in spec or any(part in {"", ".", ".."} for part in spec.split("/")):
            raise WorkflowError("Set API_IMPACT_SPEC_PATH to a repository-relative .json path.")
        if not 1 <= lookback <= 90:
            raise WorkflowError("API_IMPACT_LOOKBACK_DAYS must be between 1 and 90.")
        if not os.environ.get("GITHUB_TOKEN") or not os.environ.get("API_IMPACT_REPORT_TOKEN"):
            raise WorkflowError("Set GITHUB_TOKEN and the API_IMPACT_REPORT_TOKEN repository secret.")

        github = JsonApi(_https_url("GITHUB_API_URL"), os.environ["GITHUB_TOKEN"], "GitHub", github=True)
        impact = JsonApi(_https_url("API_IMPACT_URL"), os.environ["API_IMPACT_REPORT_TOKEN"], "the impact backend")
        tenant = os.environ.get("API_IMPACT_LIFECYCLE_TENANT") or ""
        reader_token = os.environ.get("API_IMPACT_LIFECYCLE_TENANT_TOKEN") or ""
        lifecycle_reader = None
        if staging_v2 and lifecycle_environment and reader_token:
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", tenant):
                raise WorkflowError("Set a valid API_IMPACT_LIFECYCLE_TENANT.")
            lifecycle_reader = JsonApi(impact.base_url, reader_token, "the private impact backend")
        if event.get("workflow_run") is not None:
            number_value = workflow_run_pr(github, repository, event["workflow_run"])
            if number_value is None:
                print("The completed request does not identify exactly one current open pull request.")
                return 0
        if not re.fullmatch(r"[1-9][0-9]{0,9}", str(number_value)):
            raise WorkflowError("Provide a valid GitHub pull request number.")
        source = MergeSource(f"{_https_url('GITHUB_SERVER_URL')}/{repository}.git", os.environ["GITHUB_TOKEN"])
        return run(
            PullRequest(github, repository, int(number_value)), impact, source, service, spec, lookback,
            staging_v2=staging_v2, field_environment=field_environment, lifecycle_environment=lifecycle_environment,
            lifecycle_tenant=tenant, lifecycle_reader=lifecycle_reader,
            share_revenue=os.environ.get("API_IMPACT_LIFECYCLE_SHARE_REVENUE") == "true",
        )
    except WorkflowError as exc:
        print(str(exc), file=sys.stderr)
    except (KeyError, AttributeError, ValueError, TypeError, OSError):
        print("Check workflow configuration and the GitHub event payload.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
