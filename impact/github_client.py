"""Server-only GitHub App credentials, user authorization and repository-scoped operations."""
import base64
from dataclasses import dataclass
import hashlib
import json
import os
import re
from time import time
from urllib.parse import quote, urlencode

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from fastapi import HTTPException
import httpx2

from .connections import MAX_BYTES


def _encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


def _request(path: str, token: str = "", *, method="GET", data=None) -> dict:
    oauth = path == "/login/oauth/access_token"
    origin = "https://github.com" if oauth else "https://api.github.com"
    headers = {"Accept": "application/json" if oauth else "application/vnd.github+json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        with httpx2.Client(timeout=8, follow_redirects=False, trust_env=False) as client:
            result = client.request(method, origin + path, headers=headers, json=data)
            if result.status_code == 404:
                raise HTTPException(422, "GitHub could not find the repository, open PR or JSON path. Check app access.")
            if result.is_success:
                content = result.json()
                if isinstance(content, list) and "/comments?" in path and method=="GET":
                    return content
                if isinstance(content, dict) and "error" not in content:
                    return content
    except (ValueError, httpx2.HTTPError):
        pass
    raise HTTPException(502, "GitHub request failed. Check app permissions and try again.")


@dataclass(frozen=True, repr=False)
class AppCredentials:
    id: int
    slug: str
    origin: str
    client_id: str
    client_secret: str
    webhook_secret: str
    pem: str

    @classmethod
    def load(cls):
        raw = os.getenv("IMPACT_GITHUB_APP")
        if not raw:
            return None
        return cls(**json.loads(base64.b64decode(raw)))

    @property
    def callback(self):
        return self.origin + "/v3/github/callback"

    def authorize(self, state: str, browser: str) -> str:
        return "https://github.com/login/oauth/authorize?" + urlencode(dict(
            client_id=self.client_id, redirect_uri=self.callback, state=state, code_challenge_method="S256",
            code_challenge=_encode(hashlib.sha256(browser.encode()).digest())))

    def choices(self, code: str, verifier: str, installation: int) -> list[dict]:
        response = _request("/login/oauth/access_token", method="POST", data=dict(
            client_id=self.client_id, client_secret=self.client_secret, redirect_uri=self.callback,
            code=code, code_verifier=verifier))
        token = response.get("access_token")
        if not token:
            raise HTTPException(403, "GitHub authorization expired. Connect again.")
        user = _request("/user", token)
        installs = _request("/user/installations?per_page=100", token)["installations"]
        choices = []
        for entry in installs:
            if (entry["app_id"] != self.id or entry.get("suspended_at")
                    or (installation and installation != entry["id"])):
                continue
            iid = entry["id"]
            for page in range(1, 6):
                repos = _request(f"/user/installations/{iid}/repositories?per_page=100&page={page}", token)
                for repo in repos["repositories"]:
                    if repo.get("archived") or repo.get("disabled"):
                        continue
                    if repo["owner"]["id"] == user["id"] or repo.get("permissions", {}).get("admin") is True:
                        choices.append(dict(repository=repo["full_name"], repository_id=repo["id"], installation_id=iid))
                if len(repos["repositories"]) < 100:
                    break
        return choices

    def jwt(self) -> str:
        now = int(time())
        header = _encode(b'{"alg":"RS256","typ":"JWT"}')
        claims = _encode(json.dumps({"iss": self.client_id, "iat": now-60, "exp": now+480}).encode())
        message = header + "." + claims
        key = serialization.load_pem_private_key(self.pem.encode(), password=None)
        signature = key.sign(message.encode(), padding.PKCS1v15(), hashes.SHA256())
        return message + "." + _encode(signature)

    def repository(self, installation_id: int, repository_id: int, repository: str):
        result = _request(f"/app/installations/{installation_id}/access_tokens", self.jwt(), method="POST",
                          data={"repository_ids": [repository_id],
                                "permissions": {"contents": "read", "pull_requests": "write"}})
        return Repository(repository, repository_id, result["token"])


@dataclass(frozen=True, repr=False)
class Repository:
    name: str
    id: int
    token: str

    def request(self, path: str, **kwargs) -> dict:
        return _request("/repos/" + self.name + path, self.token, **kwargs)

    def revision(self, pull: int | None, *, merged: bool = False) -> tuple[str, str | None]:
        if pull is None:
            branch = self.request("")["default_branch"]
            head, base = self.request("/commits/" + quote(branch, safe=""))["sha"], None
        else:
            pr = self.request(f"/pulls/{pull}")
            valid = pr["state"] == "closed" and pr.get("merged") is True if merged else pr["state"] == "open"
            if not valid or any((pr[k].get("repo") or {}).get("id") != self.id for k in ("base", "head")):
                raise HTTPException(409, "Verify the pull request state and repository.")
            head = pr.get("merge_commit_sha") or "" if merged else pr["head"]["sha"]
            base = pr["base"]["sha"]
        if not re.fullmatch("[a-f0-9]{40}", head) or (pull and not re.fullmatch("[a-f0-9]{40}", base)):
            raise HTTPException(502, "Invalid GitHub commit.")
        return head, base

    def contract(self, path: str, sha: str) -> dict:
        file = self.request(f"/contents/{path}?ref={sha}")
        try:
            if file.get("type") != "file" or file.get("encoding") != "base64" or file["size"] > MAX_BYTES:
                raise ValueError
            raw = base64.b64decode(file["content"])
            spec = json.loads(raw)
            if len(raw) > MAX_BYTES or not isinstance(spec, dict):
                raise ValueError
            return spec
        except (KeyError, ValueError, RecursionError):
            raise HTTPException(422, "Choose a bundled OpenAPI JSON file up to 1 MB.") from None

    def advisory(self, pull: int, app_id: int):
        # Recover a successful POST whose response was lost. Never edit a user's comment.
        for page in range(1,11):
            rows = self.request(f"/issues/{pull}/comments?per_page=100&page={page}")
            for row in rows:
                if ((row.get("performed_via_github_app") or {}).get("id") == app_id
                        and (row.get("body") or "").startswith("<!-- impact-github-app-v1 -->")):
                    return row["id"]
            if len(rows) < 100:
                return None
        raise HTTPException(409,"Comment reconciliation exceeded the scan limit.")

    def publish(self, pull: int, comment_id: int | None, body: str) -> int:
        path = f"/issues/comments/{comment_id}" if comment_id else f"/issues/{pull}/comments"
        return self.request(path, method="PATCH" if comment_id else "POST", data={"body": body})["id"]
