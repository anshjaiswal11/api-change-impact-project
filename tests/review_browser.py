"""Run against a disposable local database only. Requires Playwright Chromium."""
from pathlib import Path
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen

from playwright.sync_api import sync_playwright, expect


def check(host):
    with sync_playwright() as driver:
        browser = driver.chromium.launch()
        page = browser.new_page(viewport={"width":1366,"height":900})
        errors = []
        page.on("pageerror",lambda exc:errors.append(str(exc)))
        page.set_default_timeout(10000)
        try:
            page.goto(host)
            page.get_by_role("link",name="Try a shipping API change").first.click()
            expect(page.get_by_text("3 of 5 requests would fail",exact=False)).to_be_visible()
            page.get_by_role("button",name="Limit 10").click()
            expect(page.get_by_text("0 of 5 requests would fail",exact=False)).to_be_visible()
            for width in (390,768,1366):
                page.set_viewport_size({"width":width,"height":860})
                for path in ("/","/app#shipping"):
                    page.goto(host+path)
                    page.wait_for_load_state("networkidle")
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (width,path)
            page.goto(host)
            page.goto(host+"/app#signup")
            handle = "review-"+secrets.token_hex(5)
            page.fill("#handle",handle)
            page.fill("#password",secrets.token_urlsafe(24))
            page.check("#demo")
            page.click("#enter")
            expect(page.locator('[data-page="Overview"].on')).to_be_visible(timeout=30000)
            page.reload()
            expect(page.locator('[data-page="Overview"].on')).to_be_visible()
            expect(page.get_by_text("Capture batches remaining",exact=False)).to_be_visible()
            page.route("**/runtime/dashboard?*",lambda route:route.fulfill(status=422,json={"detail":"Too many events."}))
            page.select_option("#window","24h")
            expect(page.get_by_text("Metrics unavailable")).to_be_visible()
            expect(page.get_by_text("Last successful dashboard",exact=False)).to_be_visible()
            page.click('[data-page="Customers"]')
            expect(page.locator("#directory").get_by_text("Atlas Supply",exact=True)).to_be_visible()
            page.click('[data-page="Incidents"]')
            expect(page.locator('[data-page="Incidents"].on')).to_be_visible()
            page.click('[data-page="Overview"]')
            expect(page.get_by_text("Metrics unavailable")).to_be_visible()
            page.unroute("**/runtime/dashboard?*")
            page.get_by_role("button",name="Try 1h",exact=True).click()
            expect(page.get_by_text("Metrics unavailable")).to_have_count(0)
            page.click('[data-page="Contracts"]')
            page.click('[data-cmd="compare"]')
            page.click('[data-cmd="review:jump"]')
            expect(page.get_by_text("Manual files have no verified commit",exact=False)).to_be_visible()
            page.click('[data-cmd="review:decide"]')
            page.fill('input[name="owner"]','reviewer')
            page.fill('input[name="evidence_reference"]','test-case')
            page.click('#submit')
            expect(page.locator("#detail").get_by_text("test-case")).to_be_visible()
            page.click('[data-page="Workspace"]')
            page.click('[data-cmd="invite"]')
            page.fill('#fields input[name="member"]','reviewer')
            page.click('#submit')
            code=page.locator('#panelBody pre').inner_text()
            page.click('#panelClose')
            member=browser.new_page()
            member.goto(host+'/app#login')
            member.fill('#handle',handle)
            member.click('#teamEntry summary')
            member.fill('#member','reviewer')
            member.fill('#invitation',code)
            member.fill('#password',secrets.token_urlsafe(24))
            member.click('#enter')
            expect(member.locator('[data-page="Overview"].on')).to_be_visible()
            member.click('[data-page="Workspace"]')
            expect(member.get_by_text('Signed in as reviewer',exact=False)).to_be_visible()
            assert not errors, errors
            print("Shipping demo, responsive layouts, workspace signup, restore, quota and dashboard recovery passed.")
        except Exception:
            print("Browser errors",errors)
            raise
        finally:
            browser.close()


if __name__=="__main__":
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port = sock.getsockname()[1]
    with tempfile.TemporaryDirectory() as directory:
        env = {k:v for k,v in os.environ.items() if not k.startswith(("API_IMPACT_","SPECFERRY_","GITHUB_","VERCEL","POSTGRES","DATABASE_URL"))}
        env.update(API_IMPACT_DB=str(Path(directory)/"review.sqlite3"),API_IMPACT_TOKEN=secrets.token_hex(32),API_IMPACT_SELF_SERVICE="1")
        host = f"http://127.0.0.1:{port}"
        process = subprocess.Popen([os.getenv("REVIEW_PYTHON",sys.executable),"-m","uvicorn","app:app","--host","127.0.0.1",
                                    "--port",str(port),"--no-access-log"],env=env,cwd=Path(__file__).resolve().parents[1])
        try:
            for _ in range(100):
                try:
                    with urlopen(host+"/readyz",timeout=1) as response:
                        if response.status==200:
                            break
                except OSError:
                    time.sleep(0.1)
            else:
                raise RuntimeError("The local server did not become ready.")
            check(host)
        finally:
            process.terminate()
            process.wait(timeout=15)
