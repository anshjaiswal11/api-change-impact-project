"""Compile only reviewed operations and aggregate immutable, value-free measurements."""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from pydantic import Field, ValidationError
from fastapi import Depends

from .business_store import BusinessConflict, BusinessLimit, BusinessNotFound, BusinessStore
from .models import ContentDigest, Method, OpaqueId, Route, StrictModel, utc_timestamp
from .shadow import Batch, Bucket, Counts, Rule, RuleSet, evaluate


class Approval(StrictModel):
    service_id: OpaqueId
    report_id: UUID
    method: Method
    path_template: Route
    approved_change_ids: list[ContentDigest] = Field(min_length=1, max_length=16)
    expires_in_minutes: int = Field(default=60, strict=True, ge=1, le=10080)
    sample_rate: float = Field(default=0.05, strict=True, gt=0, le=1, allow_inf_nan=False)


def compile_rule(change) -> Rule:
    if not change.breaking or change.schema_location != "request" or not change.field_path:
        raise BusinessLimit("Select a tightened request rule.")
    meta = change.metadata
    source, check, limits = "json", "required", {}
    if change.change_type == "parameter_required":
        source = meta["in"]
    elif change.media_type != "application/json" or meta.get("array_item_depth"):
        raise BusinessLimit("Only JSON object fields are supported.")
    elif change.change_type in ("max_length_changed", "minimum_changed"):
        check = meta["keyword"]
        limits = dict(before=meta["before"], after=meta["after"])
    elif change.change_type != "required_changed" or not meta.get("required_after"):
        raise BusinessLimit("Select a required field, maximum length or minimum finding.")
    try:
        return Rule(change_id=change.change_id, source=source, field=change.field_path, check=check, **limits)
    except ValidationError:
        raise BusinessLimit("Field or bound is outside the local evaluator allowlist.") from None


def fixtures(rule: Rule) -> dict:
    """Use only synthetic boundary cases. Validate each example against both projected rules."""
    good, bad = "example", None
    if rule.check == "maxLength":
        if rule.after > 1024:
            return {"unsupported": "Fixture length exceeds the generation budget."}
        good, bad = "a" * rule.after, "a" * (rule.after + 1)
    elif rule.check == "minimum":
        good = rule.after
        bad = max(rule.before, good - 1) if rule.before is not None else good - 1
    cases = {}
    for name, value in (("passing", good), ("failing", bad), ("corrected", good)):
        sample = {"json": {}, "header": {}, "query": {}}
        parts = [part.replace("~1", "/").replace("~0", "~") for part in rule.field[1:].split("/")]
        node = sample[rule.source]
        for key in parts[:-1]:
            node = node.setdefault(key, {})
        if value is not None:
            node[parts[-1]] = value
        result = evaluate([rule], sample["json"], sample["header"], sample["query"])
        if result.baseline_valid != 1 or result.would_fail != int(name == "failing"):
            return {"unsupported": "No verified boundary example."}
        cases[name] = sample
    return cases


def approve(store, tenant, data: Approval) -> RuleSet:
    technical, _, _ = store.assessment_inputs(tenant, data.service_id, data.report_id)
    if not technical.candidate_git_sha or not technical.environment or technical.environment == "legacy":
        raise BusinessLimit("Supply an environment and immutable candidate SHA in the analysis.")
    changes = {
        f.change.change_id: f.change
        for f in technical.findings
        if (f.change.method, f.change.path_template) == (data.method, data.path_template)
    }
    ids = data.approved_change_ids
    if len(set(ids)) != len(ids) or set(ids) - changes.keys():
        raise BusinessLimit("Select unique changes from the specified report and operation.")
    now = datetime.now(timezone.utc)
    bundle = RuleSet(
        bundle_id=uuid4(),
        service_id=data.service_id,
        environment=technical.environment,
        revision=technical.candidate_git_sha,
        method=data.method,
        path_template=data.path_template,
        baseline_digest=technical.baseline_digest,
        candidate_digest=technical.candidate_digest,
        issued_at=now,
        expires_at=now + timedelta(minutes=data.expires_in_minutes),
        sample_rate=data.sample_rate,
        rules=[compile_rule(changes[k]) for k in ids],
    )
    with store._write(tenant) as conn:
        store._execute(
            conn,
            "INSERT INTO review_rules VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                str(bundle.bundle_id),
                tenant,
                data.service_id,
                bundle.environment,
                bundle.revision,
                bundle.baseline_digest,
                bundle.candidate_digest,
                str(data.report_id),
                utc_timestamp(now),
                bundle.model_dump_json(),
            ),
        )
        store._audit(conn, tenant, "admin", "validation_approved", str(bundle.bundle_id), ids)
    return bundle


def ingest_counts(store, service: str, batch: Batch) -> int:
    now = datetime.now(timezone.utc)
    inserted = 0
    bundles = {}
    with store._connection() as conn:
        store._lock_service_write(conn, service)
        for event in batch.events:
            bid = str(event.bundle_id)
            if bid not in bundles:
                row = store._execute(
                    conn, "SELECT rules_json FROM review_rules WHERE service_id=? AND bundle_id=?", (service, bid)
                ).fetchone()
                if not row:
                    raise BusinessNotFound
                bundles[bid] = RuleSet.model_validate_json(row[0])
            bundle = bundles[bid]
            key = (service, str(event.event_id))
            previous = store._execute(
                conn, "SELECT counts_json FROM review_counts WHERE service_id=? AND event_id=?", key
            ).fetchone()
            if previous:
                if Bucket.model_validate_json(previous[0]) != event:
                    raise BusinessConflict("Validation event ID conflict.")
                continue
            if not (
                bundle.issued_at.replace(second=0, microsecond=0) <= event.minute < bundle.expires_at
                and event.minute <= now
                and now <= bundle.expires_at + timedelta(minutes=5)
            ):
                raise BusinessLimit("Measurements outside the approved interval.")
            if set(event.counts.by_rule) - {r.change_id for r in bundle.rules}:
                raise BusinessLimit("Unapproved rules.")
            store._execute(
                conn,
                "INSERT INTO review_counts VALUES (?,?,?,?,?)",
                (*key, bid, utc_timestamp(event.minute), event.model_dump_json()),
            )
            inserted += 1
    return inserted


def aggregate(store, conn, bundle: RuleSet, owners: dict) -> dict:
    total = Counts()
    consumers = defaultdict(Counts)
    days = defaultdict(Counts)
    spans = {}
    last = None
    rows = store.evidence._stream(
        conn,
        """SELECT counts_json FROM review_counts
        WHERE bundle_id=? AND service_id=? ORDER BY minute LIMIT 100001""",
        (str(bundle.bundle_id), bundle.service_id),
    )
    for i, (raw,) in enumerate(rows):
        if i >= 100000:
            raise BusinessLimit("Split the review into smaller sampling windows.")
        event = Bucket.model_validate_json(raw)
        last = event.minute
        total.add(event.counts)
        days[event.minute.date().isoformat()].add(event.counts)
        if event.consumer_id:
            if event.consumer_id not in consumers and len(consumers) >= 2500:
                raise BusinessLimit("Too many consumers in this review.")
            consumers[event.consumer_id].add(event.counts)
            if event.counts.baseline_valid:
                spans.setdefault(event.consumer_id, [event.minute, event.minute])[1] = event.minute
    failed = {k for k, c in consumers.items() if c.would_fail}
    return dict(
        bundle=bundle.model_dump(mode="json"),
        counts=total.model_dump(),
        last_measurement=utc_timestamp(last) if last else None,
        measured_minutes={k: int((b-a).total_seconds() // 60) for k, (a,b) in spans.items()},
        last_evaluated={k: utc_timestamp(b) for k, (_, b) in spans.items()},
        daily={day: c.model_dump() for day, c in days.items()},
        consumers={k: c.model_dump() for k, c in consumers.items()},
        affected_consumers=len(failed),
        mapped_partners=len({owners[k] for k in failed if k in owners}),
        unmapped_consumers=len(failed - owners.keys()),
        failure_percent=round(100 * total.would_fail / total.baseline_valid, 2) if total.baseline_valid else None,
        unevaluated=total.total() - total.baseline_valid - total.preexisting,
    )


def revision_snapshots(store, conn, report) -> list[dict]:
    tech = report.technical_report
    if not tech.candidate_git_sha:
        return []
    rows = store._execute(
        conn,
        """SELECT rules_json FROM review_rules WHERE tenant_id=? AND service_id=?
        AND environment=? AND revision=? AND baseline_digest=? AND candidate_digest=?
        ORDER BY issued_at DESC, bundle_id DESC LIMIT 33""",
        (
            report.tenant_id,
            report.service_id,
            report.environment,
            tech.candidate_git_sha,
            tech.baseline_digest,
            tech.candidate_digest,
        ),
    ).fetchall()
    if len(rows) > 32:
        raise BusinessLimit("Too many matching rule sets for one snapshot. Review individual bundle IDs.")
    owners = {m.consumer_id: item.account.customer_id for item in report.customers for m in item.mappings}
    return [aggregate(store, conn, RuleSet.model_validate_json(row[0]), owners) for row in rows]


def add_validation_routes(app, router, store: BusinessStore, admin, role, ingestion):
    @router.post("/validation/rules", status_code=201, dependencies=[Depends(admin)])
    def issue(tenant_id: OpaqueId, data: Approval) -> RuleSet:
        return approve(store, tenant_id, data)

    @router.get("/validation/rules/{bundle_id}", dependencies=[Depends(role)])
    def results(tenant_id: OpaqueId, bundle_id: UUID):
        with store.evidence._connection() as conn:
            store.evidence._begin_read_snapshot(conn)
            row = store._execute(
                conn,
                "SELECT rules_json FROM review_rules WHERE tenant_id=? AND bundle_id=?",
                (tenant_id, str(bundle_id)),
            ).fetchone()
            if not row:
                raise BusinessNotFound
            bundle = RuleSet.model_validate_json(row[0])
            owners = dict(
                store._execute(
                    conn,
                    """SELECT consumer_id,customer_id FROM business_consumer_mappings
                WHERE tenant_id=? AND service_id=? AND environment=? LIMIT 10001""",
                    (tenant_id, bundle.service_id, bundle.environment),
                )
            )
            if len(owners) > 10000:
                raise BusinessLimit("Too many mappings for this review.")
            return {
                **aggregate(store, conn, bundle, owners),
                "fixtures": {r.change_id: fixtures(r) for r in bundle.rules},
            }

    @app.get("/v2/services/{service_id}/validation-rules/{bundle_id}", dependencies=[Depends(ingestion)])
    def download(service_id: OpaqueId, bundle_id: UUID) -> RuleSet:
        with store.evidence._connection() as conn:
            row = store._execute(
                conn,
                "SELECT rules_json FROM review_rules WHERE service_id=? AND bundle_id=?",
                (service_id, str(bundle_id)),
            ).fetchone()
        if not row:
            raise BusinessNotFound
        bundle = RuleSet.model_validate_json(row[0])
        if bundle.expires_at <= datetime.now(timezone.utc):
            raise BusinessConflict("The rule set expired.")
        return bundle

    @app.post("/v2/services/{service_id}/validation-counts", dependencies=[Depends(ingestion)])
    def counts(service_id: OpaqueId, data: Batch):
        return {"inserted": ingest_counts(store.evidence, service_id, data)}
