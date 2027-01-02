"""Workspace authorization and signed GitHub App PR events. No persisted OAuth or installation tokens."""
import hashlib
import hmac
import json
import logging
import os
import secrets
from time import time
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import Field, ValidationError
from starlette.concurrency import run_in_threadpool

from .business_models import BusinessRequest
from .connections import Connection, RepositorySource, fetch_contract, save_settings
from .contract_diff import DiffUnavailable, InvalidSpec
from .github_client import AppCredentials
from .historical_reports import create_report
from .intelligence import AnalysisLimit
from .models import OpaqueId, ReportAnalysisRequest
from .workspaces import _consume


COOKIE = "__Host-impact-github"
TTL = 600
LOG = logging.getLogger(__name__)


class Setup(RepositorySource):
    test: bool = Field(default=False, strict=True)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def comment(report, test: bool, business=None, snapshot=None, origin="") -> str:
    risks = [f for f in report.findings if f.change.breaking]
    exposed = sum(f.change.schema_location == "response" and f.coverage.consumers_with_field_exposure > 0 for f in risks)
    sent = sum(bool(f.field_evidence and f.field_evidence.observed_in_request) for f in risks)
    counts = report.review_counts
    details = ""
    if counts:
        details += (f"| Distinct request senders | {counts.request_senders} |\n"
                    f"| Distinct response recipients | {counts.response_recipients} |\n"
                    f"| Distinct consumers with confirmed dependencies | {counts.confirmed_consumers} |\n"
                    f"| Risky changes with incomplete capture | {counts.evidence_gaps} |\n")
    review = f"**{report.analysis_status.title()} analysis** · {len(report.analysis_gaps)} coverage warnings.\n\n"
    if business:
        review += f"Mapped accounts for review · {business.summary.accounts_by_exposure['observed']} observed, " \
                  f"{business.summary.accounts_by_exposure['confirmed']} confirmed.\n\n"
        validations = [v for v in [(snapshot or {}).get("validation"),
                                   *(snapshot or {}).get("other_validations", [])] if v]
        if len(validations)>1:
            review += "Rule sets can overlap. Do not sum these samples.\n\n"
        for validation in validations:
            c = validation["counts"]
            bundle = validation["bundle"]
            review += f"Approved local checks · {bundle['method']} · set {bundle['bundle_id'][:8]} · "
            if c["baseline_valid"]:
                review += (f"{c['would_fail']} of {c['baseline_valid']} baseline-valid requests would fail "
                           f"({validation['failure_percent']}%). {validation['mapped_partners']} mapped partners sent failures. ")
            else:
                review += "No baseline-valid samples. Impact remains unknown. "
            review += f"{validation['unevaluated']} unevaluated, {c['preexisting']} pre-existing failures.\n\n"
            review += (f"Skipped bodies {c['skipped_body']} · sampled out {c['sampled_out']} · "
                       f"dropped {c['dropped']} · missing identity {c['missing_identity']}.\n\n")
        if validations:
            review += "A passing sample cannot clear a partner. Check coverage per integration before release.\n\n"
        else:
            review += "No matching local validation sample for this revision.\n\n"
        review += f"[Private release report (sign in)]({origin}/#review={business.report_id})\n\n"
    confirmed = sum(f.coverage.consumers_with_confirmed_dependencies > 0 for f in risks)
    baseline = report.baseline_git_sha[:12] if report.baseline_git_sha else "deployed API"
    label = "\n**Verification with controlled test traffic.**\n" if test else ""
    return (
        "<!-- impact-github-app-v1 -->\n### API impact · advisory\n" + label +
        f"\nComparing {baseline} with PR head {report.candidate_git_sha[:12]}.\n\n"
        f"| 14-day evidence snapshot | Count |\n|---|---:|\n"
        f"| Contract changes | {report.finding_count} |\n"
        f"| Breaking or potentially breaking | {len(risks)} |\n"
        f"| Of these, changes with observed request senders | {sent} |\n"
        f"| Of these, changes with response recipients | {exposed} |\n"
        f"| Of these, changes with confirmed dependencies | {confirmed} |\n"
        f"| Consumers observed across the service | {report.observed_consumers_in_window} |\n{details}\n{review}"
        "Exposure alone does not prove dependency. Missing observations cannot establish safety.\n\n"
        f"Impact report {report.report_id} · {report.analyzed_at.isoformat()}"
    )


def analyze(repo, config, service, evidence, diff, *, merged=False, original=None):
    head, base = repo.revision(config.pull, merged=merged)
    if original and original.baseline_git_sha:
        baseline_sha = original.baseline_git_sha
    else:
        baseline_sha = base
    candidate = repo.contract(config.spec_path, head)
    if config.api:
        baseline = fetch_contract(config.api)
    elif baseline_sha:
        baseline = repo.contract(config.spec_path, baseline_sha)
    else:
        raise HTTPException(422, "Enter a deployed API URL or an open PR number to compare with its base.")
    try:
        if original:
            from .contract_diff import _serialize_spec
            if digest(_serialize_spec(baseline)) != original.baseline_digest:
                raise HTTPException(409, "Original baseline changed. Supply the original bundled document.")
        request = ReportAnalysisRequest(baseline=baseline, candidate=candidate, field_level=True,
                                        environment="production", candidate_git_sha=head,
                                        baseline_git_sha=None if config.api else baseline_sha)
        report = create_report(service, request, evidence, diff)
    except (AnalysisLimit, ValidationError, InvalidSpec, RecursionError, ValueError):
        raise HTTPException(422, "Check both bundled OpenAPI documents and the evidence window.") from None
    except DiffUnavailable:
        raise HTTPException(503, "Contract analysis unavailable. Retry shortly.") from None
    return report, (head, base)


def add_github_routes(app, router, store, admin, diff):
    credentials = AppCredentials.load()
    routes = APIRouter(prefix="/github", tags=["GitHub App"], dependencies=[Depends(admin)])
    public = APIRouter(prefix="/v3/github", include_in_schema=False)
    db = store.evidence
    sql = store._execute

    def enabled():
        if not credentials:
            raise HTTPException(503, "GitHub App is not configured.")
        return credentials

    def session(conn, tenant):
        row = sql(conn, "SELECT choices FROM github_sessions WHERE tenant_id=? AND expires>?",
                  (tenant, int(time()))).fetchone()
        return json.loads(row[0]) if row and row[0] else []

    def link(conn, tenant):
        return sql(conn, """SELECT installation_id,repository_id,repository,link_id,settings
            FROM github_links WHERE tenant_id=?""", (tenant,)).fetchone()

    @routes.get("")
    def status(tenant_id: OpaqueId):
        if not credentials:
            return {"enabled": False}
        with db._connection() as conn:
            current = link(conn, tenant_id)
            result = dict(enabled=True, slug=credentials.slug, repositories=[c["repository"] for c in session(conn, tenant_id)])
            if current:
                result["config"] = json.loads(current[4])
                result["jobs"] = [dict(pull=r[0], state=r[1], report_id=r[2], comment_id=r[3],
                                       business_report_id=r[4], merge_state=r[5], merge_review_id=r[6]) for r in sql(
                    conn, """SELECT pull_number,state,report_id,comment_id,review_id,merge_state,merge_review_id
                          FROM github_jobs WHERE link_id=? ORDER BY updated DESC LIMIT 5""", (current[3],)).fetchall()]
            return result

    @routes.post("/start")
    def start(tenant_id: OpaqueId, response: Response, existing: bool = False):
        gh = enabled()
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        with store._write(tenant_id) as conn:
            if not sql(conn, "SELECT 1 FROM console_workspaces WHERE tenant_id=?", (tenant_id,)).fetchone():
                raise HTTPException(403, "A console workspace is required.")
            sql(conn, "DELETE FROM github_sessions WHERE tenant_id=? OR expires<=?", (tenant_id, int(time())))
            sql(conn, """INSERT INTO github_sessions(tenant_id,state_hash,browser_hash,expires,installation_id)
                         VALUES (?,?,?,?,?)""", (tenant_id, digest(state), digest(verifier), int(time())+TTL,
                                                  0 if existing else None))
        response.set_cookie(COOKIE, verifier, httponly=True, secure=True, samesite="lax", max_age=TTL)
        return {"url": gh.authorize(state, verifier) if existing else
                f"https://github.com/apps/{gh.slug}/installations/new?state={state}"}

    def validate(conn, request, state):
        verifier = request.cookies.get(COOKIE, "")
        row = sql(conn, """SELECT tenant_id,installation_id FROM github_sessions
            WHERE state_hash=? AND browser_hash=? AND expires>?""",
                  (digest(state), digest(verifier), int(time()))).fetchone()
        if not row or not verifier:
            raise HTTPException(400, "Session expired. Return to Impact and choose Use existing installation.")
        return row[0], row[1], verifier

    @public.get("/installed")
    def installed(request: Request, state: str = "", installation_id: int = 0):
        gh = enabled()
        if not state or not 0 < installation_id < 2**63:
            return HTMLResponse("Return to the Impact dashboard and choose Use existing installation.")
        fresh = secrets.token_urlsafe(32)
        with db._connection() as conn:
            tenant, previous, browser = validate(conn, request, state)
            if previous is not None or not sql(conn, """UPDATE github_sessions SET state_hash=?,installation_id=?
                    WHERE tenant_id=? AND state_hash=?""", (digest(fresh), installation_id, tenant, digest(state))).rowcount:
                raise HTTPException(400, "Invalid installation state.")
        return RedirectResponse(gh.authorize(fresh, browser), headers={"Referrer-Policy": "no-referrer"})

    @public.get("/callback")
    def callback(request: Request, state: str = "", code: str = ""):
        gh = enabled()
        with db._connection() as conn:
            tenant, installation, browser = validate(conn, request, state)
            if not code or installation is None or not sql(conn, """UPDATE github_sessions SET state_hash=NULL
                    WHERE tenant_id=? AND state_hash=?""", (tenant, digest(state))).rowcount:
                raise HTTPException(400, "GitHub authorization canceled or already used.")
        choices = gh.choices(code, browser, installation)
        with store._write(tenant) as conn:
            if not sql(conn, """UPDATE github_sessions SET choices=?,expires=?
                    WHERE tenant_id=? AND browser_hash=?""",
                    (json.dumps(choices), int(time())+TTL, tenant, digest(browser))).rowcount:
                raise HTTPException(409, "Authorization superseded. Connect again.")
        text = ("GitHub connected. Close this tab and select a repository in Impact." if choices else
                "No eligible repositories. Install the app on a repository you administer and reconnect.")
        response = HTMLResponse(f'<title>Impact</title><main style="font:20px system-ui;margin:10%"><h1>Impact</h1>{text}</main>',
                                headers={"Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY"})
        response.delete_cookie(COOKIE, secure=True, httponly=True)
        return response

    @routes.delete("")
    def disable(tenant_id: OpaqueId):
        with store._write(tenant_id) as conn:
            sql(conn, "DELETE FROM github_links WHERE tenant_id=?", (tenant_id,))
            sql(conn, "DELETE FROM github_sessions WHERE tenant_id=?", (tenant_id,))
            store._audit(conn, tenant_id, "admin", "github_disabled", tenant_id)
        return {"disabled": True}

    @routes.post("/connect")
    def connect(tenant_id: OpaqueId, data: Setup):
        gh = enabled()
        with db._connection() as conn:
            current = link(conn, tenant_id)
            if current:
                if data.repository != current[2]:
                    raise HTTPException(409, "Disable the previous connection first.")
                pair = current[:2]
            else:
                choice = next((c for c in session(conn, tenant_id) if c["repository"] == data.repository), None)
                if not choice:
                    raise HTTPException(403, "Authorize this repository through GitHub first.")
                pair = (choice["installation_id"], choice["repository_id"])
            service = sql(conn, "SELECT service_id FROM console_workspaces WHERE tenant_id=?", (tenant_id,)).fetchone()[0]
        repo = gh.repository(*pair, data.repository)
        report, _ = analyze(repo, data, service, db, diff)
        business, _ = store.assess(tenant_id, BusinessRequest(service_id=service, technical_report_id=report.report_id),
                                   source="github", pull=data.pull)
        settings = Connection(**data.model_dump(exclude={"test"}), report_id=report.report_id)
        with store._write(tenant_id) as conn:
            if current != link(conn, tenant_id) or (not current and choice not in session(conn, tenant_id)):
                raise HTTPException(409, "Connection changed. Refresh the dashboard.")
            if not current:
                inserted = sql(conn, """INSERT INTO github_links VALUES (?,?,?,?,?,?)
                    ON CONFLICT (repository_id) DO NOTHING""",
                    (tenant_id, *pair, data.repository, str(uuid4()), data.model_dump_json()))
                if not inserted.rowcount:
                    raise HTTPException(409, "Repository already connected to a workspace.")
            else:
                sql(conn, "UPDATE github_links SET settings=? WHERE tenant_id=?", (data.model_dump_json(), tenant_id))
            sql(conn, "DELETE FROM github_sessions WHERE tenant_id=?", (tenant_id,))
            save_settings(store, conn, tenant_id, settings)
        return {"connection": settings, "report": report, "business_report_id": business.report_id}

    def process(tenant, service, current, pull, job_id, lease):
        installation, rid, name, key, settings = current
        where = " WHERE link_id=? AND pull_number=? AND job_id=?"
        args = (key, pull, job_id)
        try:
            _consume(db, [("github:" + tenant, 86400, 120), ("github_burst:" + tenant, 60, 20)])
            repo = enabled().repository(installation, rid, name)
            config = Setup.model_validate_json(settings).model_copy(update={"pull": pull})
            report, revision = analyze(repo, config, service, db, diff)
            business, snapshot = store.assess(tenant, BusinessRequest(service_id=service, technical_report_id=report.report_id),
                                              source="github", pull=pull)
            if revision != repo.revision(pull):
                raise HTTPException(409, "Stale revision.")
            # Fence the job before making remote calls. No network I/O under the write lock.
            with store._write(tenant) as conn:
                row = sql(conn, "SELECT comment_id FROM github_jobs" + where, args).fetchone()
                if not row:
                    return
                if current != link(conn, tenant):
                    sql(conn, "UPDATE github_jobs SET state='superseded'" + where, args)
                    return
                if not sql(conn,"SELECT 1 FROM github_outbox WHERE job_id=? AND lease=? AND available>?",
                           (job_id,lease,int(time()))).fetchone():
                    return
            cid = row[0] or repo.advisory(pull,enabled().id)
            if revision != repo.revision(pull):
                raise HTTPException(409,"Stale revision.")
            cid = repo.publish(pull, cid, comment(report, config.test, business, snapshot, enabled().origin))
            with store._write(tenant) as conn:
                if current != link(conn,tenant):
                    return
                sql(conn, """UPDATE github_jobs SET state='published',updated=?,report_id=?,comment_id=?,review_id=?""" + where,
                    (int(time()), str(report.report_id), cid, str(business.report_id), *args))
            return True
        except Exception as exc:
            LOG.warning("GitHub analysis failed (%s)", type(exc).__name__)
            with store._write(tenant) as conn:
                sql(conn, "UPDATE github_jobs SET state='failed',updated=?" + where, (int(time()), *args))

    def merged_review(tenant, service, current, pull, delivery, previous):
        where = " WHERE link_id=? AND pull_number=? AND merge_delivery=?"
        params = (current[3], pull, delivery)
        try:
            _consume(db, [("github:" + tenant, 86400, 120), ("github_burst:" + tenant, 60, 20)])
            repo = enabled().repository(*current[:3])
            config = Setup.model_validate_json(current[4]).model_copy(update={"pull": pull})
            original = db.get_report(service, previous)
            report, revision = analyze(repo, config, service, db, diff, merged=True, original=original)
            if repo.revision(pull, merged=True) != revision:
                raise HTTPException(409, "Merge revision changed.")
            business, _ = store.assess(tenant, BusinessRequest(service_id=service, technical_report_id=report.report_id),
                                       source="merged", pull=pull)
            with store._write(tenant) as conn:
                if link(conn, tenant) != current:
                    raise HTTPException(409, "Connection changed.")
                sql(conn, "UPDATE github_jobs SET merge_state='saved',merge_review_id=?" + where,
                    (str(business.report_id), *params))
            return True
        except Exception as exc:
            LOG.warning("Merged review failed (%s)", type(exc).__name__)
            with store._write(tenant) as conn:
                sql(conn, "UPDATE github_jobs SET merge_state='failed'" + where, params)

    def run_job(delivery):
        stamp, lease = int(time()), str(uuid4())
        with db._connection() as conn:
            task = sql(conn, """SELECT tenant_id,link_id,pull_number,job_id,merged,attempts
                    FROM github_outbox WHERE delivery=?""", (delivery,)).fetchone()
        if not task:
            return
        tenant, key, pull, job, merged, attempts = task
        with store._write(tenant) as conn:
            if sql(conn, """SELECT 1 FROM github_outbox WHERE link_id=? AND pull_number=?
                    AND state='running' AND available>?""", (key,pull,stamp)).fetchone():
                return
            claim = sql(conn, """UPDATE github_outbox SET state='running',lease=?,available=?,attempts=attempts+1
                WHERE delivery=? AND attempts=? AND available<=? AND state IN ('queued','running')""",
                (lease,stamp+180,delivery,attempts,stamp))
            if not claim.rowcount:
                return
            current = link(conn, tenant)
            row = sql(conn, """SELECT job_id,report_id,merge_delivery,state,merge_state FROM github_jobs
                        WHERE link_id=? AND pull_number=?""", (key,pull)).fetchone()
            if not current or current[3]!=key or not row or (row[2] if merged else row[0])!=job:
                sql(conn,"UPDATE github_outbox SET state='superseded' WHERE delivery=?", (delivery,))
                return
            if (row[4]=="saved" if merged else row[3]=="published"):
                sql(conn,"UPDATE github_outbox SET state='done' WHERE delivery=?", (delivery,))
                return
            if attempts>=4:
                sql(conn,"UPDATE github_outbox SET state='failed' WHERE delivery=?", (delivery,))
                return
            service = sql(conn,"SELECT service_id FROM console_workspaces WHERE tenant_id=?", (tenant,)).fetchone()[0]
        if merged:
            success = merged_review(tenant,service,current,pull,job,row[1])
        else:
            success = process(tenant,service,current,pull,job,lease)
        with store._write(tenant) as conn:
            state = "done" if success else "failed" if attempts>=3 else "queued"
            sql(conn,"UPDATE github_outbox SET state=?,available=?,lease=NULL WHERE delivery=? AND lease=?",
                (state,int(time())+30*2**attempts,delivery,lease))

    def drain_jobs():
        with db._connection() as conn:
            pending = sql(conn,"""SELECT delivery FROM github_outbox WHERE available<=?
                AND state IN ('queued','running') ORDER BY available LIMIT 25""",(int(time()),)).fetchall()
        for (delivery,) in pending:
            run_job(delivery)
        return len(pending)

    app.state.drain_github = drain_jobs

    def enqueue(conn, tenant, key, pull, delivery, job, merged, tasks):
        stamp = int(time())
        sql(conn,"""INSERT INTO github_outbox VALUES (?,?,?,?,?,?,'queued',0,?,NULL,?)""",
            (delivery,tenant,key,pull,job,int(merged),stamp,stamp))
        if os.getenv("SPECFERRY_EXTERNAL_WORKER") != "1":
            tasks.add_task(run_job,delivery)

    def queue(tenant, pull, delivery, tasks, expected=None, *, merged=False):
        with store._write(tenant) as conn:
            current = link(conn, tenant)
            if not current or (expected and current[:3] != expected):
                return {"ignored": True}
            delivery = digest(current[3] + ":" + delivery)
            if sql(conn,"SELECT 1 FROM github_outbox WHERE delivery=?", (delivery,)).fetchone():
                return {"duplicate": True}
            if merged:
                prior = sql(conn, """SELECT report_id,merge_state,merge_delivery FROM github_jobs
                    WHERE link_id=? AND pull_number=? AND state='published'""", (current[3], pull)).fetchone()
                if not prior:
                    return {"ignored": True}
                if prior[2] == delivery and prior[1] != "failed":
                    return {"duplicate": True}
                sql(conn, """UPDATE github_jobs SET merge_state='processing',merge_delivery=?,merge_review_id=NULL
                    WHERE link_id=? AND pull_number=?""", (delivery, current[3], pull))
                enqueue(conn,tenant,current[3],pull,delivery,delivery,True,tasks)
                return {"queued": True}
            job = str(uuid4())
            now = int(time())
            result = sql(conn, """INSERT INTO github_jobs(link_id,pull_number,delivery,job_id,state,updated)
                VALUES (?,?,?,?,'processing',?)
                ON CONFLICT(link_id,pull_number) DO UPDATE SET delivery=excluded.delivery,
                    job_id=excluded.job_id,state='processing',updated=excluded.updated,report_id=NULL,review_id=NULL
                WHERE github_jobs.delivery<>excluded.delivery OR github_jobs.state='failed'
                    OR (github_jobs.state='processing' AND github_jobs.updated<?)""",
                (current[3], pull, delivery, job, now, now-180))
            if not result.rowcount:
                return {"duplicate": True}
            enqueue(conn,tenant,current[3],pull,delivery,job,False,tasks)
        return {"queued": True}

    @routes.post("/pulls/{pull}", status_code=202)
    def retry(tenant_id: OpaqueId, pull: int, tasks: BackgroundTasks):
        enabled()
        if not 0 < pull <= 2147483647:
            raise HTTPException(422, "Invalid pull request number.")
        return queue(tenant_id, pull, str(uuid4()), tasks)

    def dispatch(event, payload, delivery, tasks):
        installation = (payload.get("installation") or {}).get("id")
        if type(installation) is not int or not 0 < installation < 2**63:
            return {"ignored": True}
        action = payload.get("action")
        if (event == "installation" and action in ("deleted", "suspend")) or (
                event == "installation_repositories" and action == "removed"):
            with db._connection() as conn:
                if event == "installation":
                    sql(conn, "DELETE FROM github_links WHERE installation_id=?", (installation,))
                else:
                    for item in payload.get("repositories_removed", []):
                        sql(conn, "DELETE FROM github_links WHERE installation_id=? AND repository_id=?",
                            (installation, item["id"]))
                sql(conn, "DELETE FROM github_sessions WHERE installation_id=? OR installation_id=0", (installation,))
            return {"revoked": True}
        merged = action == "closed" and (payload.get("pull_request") or {}).get("merged") is True
        if event != "pull_request" or not (merged or action in ("opened", "reopened", "synchronize", "ready_for_review")):
            return {"ignored": True}
        repository = payload.get("repository") or {}
        rid, name = repository.get("id"), repository.get("full_name")
        pull = payload.get("number")
        head = ((payload.get("pull_request") or {}).get("head") or {}).get("repo") or {}
        if not (type(rid) is int and rid == head.get("id") and type(pull) is int and 0 < pull <= 2147483647):
            return {"ignored": True}
        with db._connection() as conn:
            row = sql(conn, "SELECT tenant_id FROM github_links WHERE repository_id=? AND installation_id=?",
                      (rid, installation)).fetchone()
        return queue(row[0], pull, delivery, tasks, (installation, rid, name), merged=merged) if row else {"ignored": True}

    @public.post("/webhook", status_code=202)
    async def webhook(request: Request, tasks: BackgroundTasks):
        body = await request.body()
        expected = "sha256=" + hmac.digest(enabled().webhook_secret.encode(), body, "sha256").hex()
        if not hmac.compare_digest(request.headers.get("x-hub-signature-256", "").encode(), expected.encode()):
            raise HTTPException(401, "Invalid webhook signature.")
        try:
            payload = json.loads(body)
            if not isinstance(payload, dict):
                raise ValueError
        except (ValueError, RecursionError):
            raise HTTPException(400, "Invalid event.") from None
        return await run_in_threadpool(dispatch, request.headers.get("x-github-event"), payload, digest(body.decode()), tasks)

    app.include_router(public)
    router.include_router(routes)
