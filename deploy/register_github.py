"""One-time GitHub App registration for the linked Vercel console project."""
import argparse
import base64
import html
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import re
import secrets
import shutil
import subprocess
from time import monotonic
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen


def register(project: str, origin: str, owner: str, port: int) -> None:
    if not re.fullmatch(r"https://[a-z0-9.-]+", origin):
        raise ValueError("Use the canonical HTTPS dashboard origin.")
    if json.loads(Path(".vercel/project.json").read_text())["projectName"] != project:
        raise ValueError("Link the intended console project first.")
    local = f"http://127.0.0.1:{port}"
    state = secrets.token_urlsafe(32)
    target = "/v3/github"
    manifest = {
        "name": "Impact PR " + secrets.token_hex(3),
        "url": origin, "redirect_url": local + "/complete",
        "callback_urls": [origin + target + "/callback"],
        "setup_url": origin + target + "/installed", "setup_on_update": True,
        "hook_attributes": {"url": origin + target + "/webhook", "active": True},
        "public": True, "request_oauth_on_install": False,
        "default_events": ["pull_request"],
        "default_permissions": {"contents": "read", "pull_requests": "write"},
    }
    done = False

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def respond(self, message, status=200):
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            self.wfile.write(('<meta name="viewport" content="width=device-width">'
                '<main style="font:18px/1.6 system-ui;max-width:620px;margin:8% auto">'
                '<h1>Impact &middot; GitHub App</h1>' + message + '</main>').encode())

        def do_GET(self):
            nonlocal done
            if self.headers.get("Host") != f"127.0.0.1:{port}":
                return self.respond("Invalid host", 400)
            if self.path == "/":
                return self.respond(f"""<p>Register a public GitHub App on the personal account <b>{html.escape(owner)}</b>
                    for {origin}. Installations can read repository contents and write pull request comments.
                    No repository access is granted here.</p>
                    <p>GitHub returns the app keys directly to this local helper. They go into a sensitive production
                    variable on the Vercel project <b>{html.escape(project)}</b>.</p>
                    <form action="https://github.com/settings/apps/new?state={state}" method="post">
                    <input type="hidden" name="manifest" value="{html.escape(json.dumps(manifest))}">
                    <button style="font:inherit;padding:10px 18px">Continue to GitHub</button></form>""")
            url = urlsplit(self.path)
            params = parse_qs(url.query)
            code = params.get("code", [""])[0]
            if url.path != "/complete" or params.get("state") != [state] or not re.fullmatch("[A-Za-z0-9_-]{8,200}", code):
                return self.respond("Invalid registration callback", 400)
            try:
                req = Request(f"https://api.github.com/app-manifests/{code}/conversions", method="POST",
                              headers={"Accept": "application/vnd.github+json"})
                with urlopen(req, timeout=15) as reply:
                    app = json.load(reply)
                if app["owner"]["login"].lower() != owner.lower() or app["html_url"] != "https://github.com/apps/" + app["slug"]:
                    raise ValueError("Unexpected GitHub account")
                settings = {k: app[k] for k in ("id", "slug", "client_id", "client_secret", "pem", "webhook_secret")}
                if not all(settings.values()):
                    raise ValueError("Missing credentials")
                settings["origin"] = origin
                encoded = base64.b64encode(json.dumps(settings).encode())
                print("Registered GitHub App", app["slug"], flush=True)
                for _ in range(3):
                    result = subprocess.run([shutil.which("vercel.cmd") or shutil.which("vercel"), "env", "add",
                                             "IMPACT_GITHUB_APP", "production", "--sensitive", "--yes"],
                                            input=encoded, capture_output=True, timeout=60)
                    if result.returncode == 0:
                        break
                else:
                    raise RuntimeError("Check linked project and environment variable")
            except Exception as exc:
                print("Registration did not finish:", type(exc).__name__, flush=True)
                return self.respond("Could not finish registration. Check the account and Vercel project.", 502)
            done = True
            self.respond("Registration complete. You can close this tab and return to the dashboard after deployment.")

    with HTTPServer(("127.0.0.1", port), Handler) as server:
        server.timeout = 5
        deadline = monotonic() + 3600
        print("Open", local, "to register the app.", flush=True)
        while not done and monotonic() < deadline:
            server.handle_request()
        if not done:
            raise SystemExit("Registration expired.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--owner", required=True)
    parser.add_argument("--port", type=int, default=8791)
    register(**vars(parser.parse_args()))
