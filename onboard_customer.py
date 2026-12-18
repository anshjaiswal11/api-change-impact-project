"""Issue customer credentials and install API impact reporting on a GitHub repo."""

import argparse
import base64
import getpass
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
from pathlib import Path, PurePosixPath
from urllib.error import HTTPError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


DEFAULT_ORIGIN = "https://api-change-impact.vercel.app"
KIT_ROOT = Path(__file__).resolve().parent
WORKFLOW_FILES = (
    ".github/workflows/api-change-impact.yml",
    "integrations/github/pr_impact.py",
    "integrations/github/public-repo/integrations/github/pr_impact.py",
)
SERVICE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")


class SetupError(RuntimeError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def _origin(value: str) -> str:
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None or parsed.query or parsed.fragment:
        raise SetupError("Use an HTTPS impact API URL without credentials, query parameters, or a fragment.")
    return value.rstrip("/")


def _service_id(value: str) -> str:
    if not SERVICE_ID.fullmatch(value):
        raise SetupError("Use 1–64 letters, digits, underscores, or hyphens for the service ID.")
    return value


def _read_credentials(path: Path) -> dict:
    try:
        data = json.loads(path.read_bytes())
        if set(data) != {"impact_url", "service_id", "ingest_token", "report_token"}:
            raise ValueError
        _origin(data["impact_url"])
        _service_id(data["service_id"])
        if not all(TOKEN.fullmatch(data[key]) for key in ("ingest_token", "report_token")):
            raise ValueError
    except (OSError, TypeError, ValueError, AttributeError):
        raise SetupError("Could not read a valid customer credentials file.") from None
    return data


def _impact(origin: str, service: str, action: str, token: str, method: str, body: dict | None = None):
    request = Request(
        f"{origin}/v1/services/{service}/{action}",
        method=method,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        data=json.dumps(body, allow_nan=False).encode() if body is not None else None,
    )
    try:
        with build_opener(NoRedirect()).open(request, timeout=30) as response:
            return json.load(response)
    except HTTPError as exc:
        exc.close()
        detail = {
            401: "Check that the token is valid for this service and action.",
            409: "The service ID or credentials are already in use. Reuse the original file or choose a new service ID.",
            422: "Check that the OpenAPI document is valid and its references are bundled.",
        }.get(exc.code, "Check the impact backend and retry.")
        raise SetupError(f"Impact API returned HTTP {exc.code}. {detail}") from None
    except (OSError, ValueError):
        raise SetupError("Could not get a valid response from the impact API.") from None


def _operator_token() -> str:
    token = os.environ.get("API_IMPACT_TOKEN") or getpass.getpass("Impact operator token: ")
    if not 16 <= len(token) or not all(33 <= ord(character) <= 126 for character in token):
        raise SetupError("Enter a valid impact operator token.")
    return token


def issue(args) -> None:
    service = _service_id(args.service)
    origin = _origin(args.impact_url)
    path = args.credentials.resolve()
    if any((directory / ".git").exists() for directory in path.parents):
        raise SetupError("Choose a credentials file outside Git checkouts.")
    token = _operator_token()
    if path.exists():
        credentials = _read_credentials(path)
        if (credentials["impact_url"], credentials["service_id"]) != (origin, service):
            raise SetupError("That file belongs to a different impact API or service ID.")
    else:
        credentials = {
            "impact_url": origin,
            "service_id": service,
            "ingest_token": secrets.token_urlsafe(32),
            "report_token": secrets.token_urlsafe(32),
        }
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        with os.fdopen(os.open(path, flags, 0o600), "w", encoding="utf-8") as file:
            json.dump(credentials, file, indent=2)
            file.write("\n")
    result = _impact(origin, service, "credentials", token, "PUT", {
        "ingest_sha256": hashlib.sha256(credentials["ingest_token"].encode()).hexdigest(),
        "report_sha256": hashlib.sha256(credentials["report_token"].encode()).hexdigest(),
    })
    verb = "Registered" if result["created"] else "Verified"
    print(f"{verb} {service}. Share the credentials file with the customer through your secret manager.\n{path}")


def revoke(args) -> None:
    service = _service_id(args.service)
    result = _impact(_origin(args.impact_url), service, "credentials", _operator_token(), "DELETE")
    print(f"Revoked scoped access for {service}." if result["revoked"] else f"No registered credentials for {service}.")


class GitHub:
    def __init__(self, repository: str):
        if not REPO.fullmatch(repository):
            raise SetupError("Specify the GitHub repository as OWNER/REPO.")
        self.repository = repository
        self.root = f"repos/{repository}"

    def _run(self, arguments: list[str], input_text: str | None = None, missing: bool = False) -> str | None:
        try:
            result = subprocess.run(
                ["gh", *arguments], input=input_text, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=45, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise SetupError("GitHub CLI could not run. Install gh and check gh auth status.") from None
        if result.returncode:
            status = re.search(r"\bHTTP ([0-9]{3})\b", result.stderr)
            if missing and status and status[1] == "404":
                return None
            suffix = f" (HTTP {status[1]})" if status else ""
            raise SetupError(f"GitHub {arguments[0]} failed{suffix}. Check repository access and workflow write permission.")
        return result.stdout

    def api(self, path: str, method: str = "GET", payload: dict | None = None, missing: bool = False):
        arguments = ["api", f"{self.root}/{path}", "--method", method]
        if payload is not None:
            arguments.extend(["--input", "-"])
        result = self._run(arguments, json.dumps(payload) if payload is not None else None, missing)
        return json.loads(result) if result else None

    def contents(self, path: str, revision: str) -> bytes | None:
        result = self.api(f"contents/{quote(path)}?{urlencode({'ref': revision})}", missing=True)
        if result is None:
            return None
        if not isinstance(result, dict) or result.get("type") != "file" or result.get("encoding") != "base64":
            raise SetupError(f"Expected an ordinary text file at {path}.")
        return base64.b64decode("".join(result["content"].split()), validate=True)

    def repository_info(self) -> dict:
        return json.loads(self._run(["api", self.root]))

    def variables(self) -> dict[str, str]:
        output = self._run(["variable", "list", "--repo", self.repository, "--json", "name,value"])
        return {item["name"]: item["value"] for item in json.loads(output)}

    def has_report_secret(self) -> bool:
        output = self._run(["secret", "list", "--repo", self.repository, "--json", "name"])
        return any(item["name"] == "API_IMPACT_REPORT_TOKEN" for item in json.loads(output))

    def configure(self, variables: dict[str, str], token: str) -> None:
        for name, value in variables.items():
            self._run(["variable", "set", name, "--repo", self.repository], value)
        self._run(["secret", "set", "API_IMPACT_REPORT_TOKEN", "--repo", self.repository], token)


def _spec_path(value: str) -> str:
    path = PurePosixPath(value)
    if (
        path.is_absolute() or ".." in path.parts or "\\" in value or path.suffix != ".json"
        or any(ord(char) < 32 for char in value)
    ):
        raise SetupError("The spec must be a repository-relative .json file.")
    return str(path)


def _setup_branch(github: GitHub, branch: str, base: str, files: dict[str, bytes]) -> None:
    reference = github.api(f"git/ref/heads/{quote(branch)}", missing=True)
    if reference is None:
        parent = github.api(f"git/commits/{base}")
        tree = github.api("git/trees", "POST", {
            "base_tree": parent["tree"]["sha"],
            "tree": [
                {"path": path, "mode": "100644", "type": "blob", "content": content.decode("utf-8")}
                for path, content in files.items()
            ],
        })
        commit = github.api("git/commits", "POST", {
            "message": "Install API Change Impact reporting",
            "tree": tree["sha"],
            "parents": [base],
        })
        github.api("git/refs", "POST", {"ref": f"refs/heads/{branch}", "sha": commit["sha"]})
        return

    sha = reference["object"]["sha"]
    changes = github.api(f"compare/{base}...{sha}")
    if not changes["files"] or any(entry["filename"] not in files for entry in changes["files"]):
        raise SetupError("The setup branch contains changes outside this installation.")
    if any(github.contents(path, sha) != content for path, content in files.items()):
        raise SetupError("The setup branch already contains different workflow files.")


def github_setup(args) -> None:
    credentials = _read_credentials(args.credentials)
    service = credentials["service_id"]
    spec_path = _spec_path(args.spec)
    github = GitHub(args.repo)
    repo = github.repository_info()
    default = repo["default_branch"]
    base = github.api(f"git/ref/heads/{quote(default)}")["object"]["sha"]
    spec = github.contents(spec_path, base)
    if spec is None or len(spec) > 1_000_000:
        raise SetupError("Commit the bundled OpenAPI JSON file to the default branch before setup.")
    try:
        document = json.loads(spec)
        if not isinstance(document, dict) or not isinstance(document.get("paths"), dict):
            raise ValueError
        if not re.fullmatch(r"3\.[01]\.\d+", document.get("openapi", "")):
            raise ValueError
    except (ValueError, TypeError):
        raise SetupError("The default branch spec must be a bundled OpenAPI 3.0 or 3.1 JSON document.") from None

    desired = {path: (KIT_ROOT / path).read_bytes().replace(b"\r\n", b"\n") for path in WORKFLOW_FILES}
    missing = {}
    for path, content in desired.items():
        existing = github.contents(path, base)
        if existing is None:
            missing[path] = content
        elif existing.replace(b"\r\n", b"\n") != content:
            raise SetupError(f"{path} already contains custom code. Review the kit files before replacing it.")

    expected = {
        "API_IMPACT_URL": credentials["impact_url"],
        "API_IMPACT_SERVICE_ID": service,
        "API_IMPACT_SPEC_PATH": spec_path,
    }
    variables = github.variables()
    for name, value in expected.items():
        if name in variables and variables[name] != value:
            raise SetupError(f"{name} already has a different value. The existing repository configuration was preserved.")
    if "API_IMPACT_SERVICE_ID" not in variables and github.has_report_secret():
        raise SetupError("The repository already has a report secret with no configured service. Review it before setup.")

    _impact(credentials["impact_url"], service, "impact-reports", credentials["report_token"], "POST",
            {"baseline": document, "candidate": document})

    if missing:
        branch = f"api-impact/setup-{service}"
        _setup_branch(github, branch, base, missing)
    github.configure(expected, credentials["report_token"])
    if not missing:
        print("The workflow is installed on the default branch. Open an API change PR when evidence has been collected.")
        return

    params = urlencode({"state": "open", "head": f"{repo['owner']['login']}:{branch}", "base": default})
    open_pulls = github.api(f"pulls?{params}")
    pull = open_pulls[0] if open_pulls else github.api("pulls", "POST", {
        "title": "Set up API Change Impact",
        "head": branch,
        "base": default,
        "draft": True,
        "body": f"Installs advisory impact reports for service {service} and spec {spec_path}.\n\n"
                "The report-only credential is stored in GitHub Actions secrets. "
                "After reviewing and merging this setup PR, open an API contract change PR to see its impact.",
    })
    print(f"GitHub is configured. Review and merge the setup PR to activate reports.\n{pull['html_url']}")


def main() -> int:
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(required=True)

    register = commands.add_parser("issue", help="Register a service and save its two scoped credentials")
    register.set_defaults(action=issue)
    register.add_argument("--service", required=True)
    register.add_argument("--impact-url", default=DEFAULT_ORIGIN)
    register.add_argument("--credentials", type=Path, required=True)

    disable = commands.add_parser("revoke", help="Revoke this service's registered credentials")
    disable.set_defaults(action=revoke)
    disable.add_argument("--service", required=True)
    disable.add_argument("--impact-url", default=DEFAULT_ORIGIN)

    github = commands.add_parser("github", help="Install the report credential and open a draft setup PR")
    github.set_defaults(action=github_setup)
    github.add_argument("--repo", required=True)
    github.add_argument("--spec", default="openapi.json")
    github.add_argument("--credentials", type=Path, required=True)

    args = cli.parse_args()
    try:
        args.action(args)
    except (SetupError, OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
