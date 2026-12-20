"""Bounded, data-only validation inside the API process. Also packaged in the collector kit."""

import json
import math
import re
from datetime import datetime, timezone
from time import perf_counter_ns
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import Field, TypeAdapter, model_validator

from .models import (
    ContentDigest,
    Environment,
    GitSHA,
    IsoTimestamp,
    JsonPointer,
    Method,
    OpaqueId,
    Route,
    StrictModel,
    approve_pointer,
)

Limit = Annotated[int, Field(strict=True)] | Annotated[float, Field(strict=True, allow_inf_nan=False)]
Count = Annotated[int, Field(strict=True, ge=0, le=10_000_000)]
MAX_BODY = 65536
_identity = TypeAdapter(OpaqueId)


class Rule(StrictModel):
    change_id: ContentDigest
    source: Literal["header", "query", "json"]
    field: JsonPointer
    check: Literal["required", "maxLength", "minimum"]
    before: Limit | None = None
    after: Limit | None = None

    @model_validator(mode="after")
    def supported(self):
        approve_pointer(self.field)
        if "*" in self.field or self.field.count("/") > 12 or "//" in self.field:
            raise ValueError("Only bounded object properties are supported.")
        if self.source != "json" and (
            self.check != "required" or not re.fullmatch(r"/[A-Za-z0-9_.-]{1,100}", self.field)
        ):
            raise ValueError("Only parameter presence is supported.")
        if self.check == "required":
            if self.before is not None or self.after is not None:
                raise ValueError("Presence rules do not take values.")
        elif self.after is None:
            raise ValueError("Missing candidate bound.")
        elif self.check == "maxLength":
            if any(x is not None and (type(x) is not int or x < 0) for x in (self.before, self.after)):
                raise ValueError("Expected a nonnegative integer length.")
            if self.before is not None and self.after >= self.before:
                raise ValueError("Expected a shorter limit.")
        elif self.before is not None and self.after <= self.before:
            raise ValueError("Expected a higher minimum.")
        return self


class RuleSet(StrictModel):
    version: Literal[1] = 1
    bundle_id: UUID
    service_id: OpaqueId
    environment: Environment
    revision: GitSHA
    baseline_digest: ContentDigest
    candidate_digest: ContentDigest
    method: Method
    path_template: Route
    issued_at: IsoTimestamp
    expires_at: IsoTimestamp
    rules: list[Rule] = Field(min_length=1, max_length=16)
    sample_rate: float = Field(strict=True, gt=0, le=1, allow_inf_nan=False)

    @model_validator(mode="after")
    def validate_scope(self):
        if self.environment == "legacy":
            raise ValueError("Choose an explicit interaction environment.")
        if not 0 < (self.expires_at - self.issued_at).total_seconds() <= 7 * 86400:
            raise ValueError("Invalid evaluation window.")
        if len({rule.change_id for rule in self.rules}) != len(self.rules):
            raise ValueError("Duplicate checks.")
        return self


class Counts(StrictModel):
    baseline_valid: Count = 0
    would_fail: Count = 0
    preexisting: Count = 0
    unsupported: Count = 0
    missing_identity: Count = 0
    skipped_body: Count = 0
    dropped: Count = 0
    sampled_out: Count = 0
    evaluation_us: Annotated[int, Field(strict=True, ge=0, le=10**13)] = 0
    by_rule: dict[ContentDigest, Count] = Field(default_factory=dict, max_length=16)

    def add(self, other: "Counts") -> None:
        for key in type(self).model_fields:
            if key != "by_rule":
                setattr(self, key, getattr(self, key) + getattr(other, key))
        for key, count in other.by_rule.items():
            self.by_rule[key] = self.by_rule.get(key, 0) + count

    def total(self) -> int:
        return sum(
            getattr(self, k)
            for k in type(self).model_fields
            if k not in ("would_fail", "by_rule", "evaluation_us")
        )


class Bucket(StrictModel):
    event_id: UUID = Field(default_factory=uuid4)
    bundle_id: UUID
    minute: IsoTimestamp
    consumer_id: OpaqueId | None
    counts: Counts

    @model_validator(mode="after")
    def consistent(self):
        c = self.counts
        if self.minute.second or self.minute.microsecond or not 0 < c.total() <= 10_000_000:
            raise ValueError("Invalid minute or sample count.")
        if (
            c.would_fail > c.baseline_valid
            or sum(c.by_rule.values()) < c.would_fail
            or any(n < 1 or n > c.would_fail for n in c.by_rule.values())
        ):
            raise ValueError("Inconsistent overlap counts.")
        if (
            not self.consumer_id
            and c.total() != c.dropped + c.sampled_out + c.missing_identity
            or self.consumer_id
            and c.missing_identity
        ):
            raise ValueError("Invalid anonymous counts.")
        return self


class Batch(StrictModel):
    events: list[Bucket] = Field(min_length=1, max_length=100)


def evaluate(rules: list[Rule], document: dict, headers, query) -> Counts:
    """Denominator requires passing ALL reviewed baseline rules. Count each failure once."""
    failed = {}
    for rule in rules:
        if rule.source != "json":
            present = rule.field[1:] in (headers if rule.source == "header" else query)
            if not present:
                failed[rule.change_id] = 1
            continue
        node = document
        parts = rule.field[1:].split("/")
        for index, segment in enumerate(parts):
            name = segment.replace("~1", "/").replace("~0", "~")
            if not isinstance(node, dict):
                return Counts(unsupported=1)
            if name not in node:
                if index == len(parts) - 1 and rule.check == "required":
                    failed[rule.change_id] = 1
                break
            node = node[name]
        else:
            if rule.check == "required":
                continue
            if rule.check == "maxLength":
                if not isinstance(node, str):
                    return Counts(unsupported=1)
                if rule.before is not None and len(node) > rule.before:
                    return Counts(preexisting=1)
                violation = len(node) > rule.after
            else:
                if type(node) not in (float, int) or not math.isfinite(node):
                    return Counts(unsupported=1)
                if rule.before is not None and node < rule.before:
                    return Counts(preexisting=1)
                violation = node < rule.after
            if violation:
                failed[rule.change_id] = 1
    return Counts(baseline_valid=1, would_fail=int(bool(failed)), by_rule=failed)


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Ambiguous JSON")
    return data


class LocalReview:
    def __init__(self, bundle: RuleSet):
        self.bundle = bundle
        self.needs_body = any(r.source == "json" for r in bundle.rules)
        self.pending = {}
        self.deadline_ns = 2_000_000

    def active(self, method, path):
        b = self.bundle
        return (method, path) == (b.method, b.path_template) and b.issued_at <= datetime.now(
            timezone.utc
        ) < b.expires_at

    def _measure(self, request, capture):
        if len(request.scope.get("query_string", b"")) > 8192 or len(request.scope["headers"]) > 128:
            return Counts(unsupported=1)
        obj = {}
        if self.needs_body:
            if not capture or not capture.complete or not capture.capture or len(capture.body) > MAX_BODY:
                return Counts(skipped_body=1)
            obj = json.loads(capture.body, object_pairs_hook=_unique)
        return evaluate(self.bundle.rules, obj, request.headers, request.query_params)

    def record(self, request, capture, sampled: bool, busy: bool):
        start = perf_counter_ns()
        now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        identity = None
        if busy or len(self.pending) >= 256:
            count = Counts(dropped=1)
        elif not sampled:
            count = Counts(sampled_out=1)
        else:
            try:
                identity = _identity.validate_python(getattr(request.state, "api_impact_consumer_id", None))
                count = self._measure(request, capture)
            except (ValueError, RecursionError, OverflowError, UnicodeError):
                count = Counts(unsupported=1) if identity else Counts(missing_identity=1)
        elapsed = perf_counter_ns() - start
        if elapsed > self.deadline_ns:
            count = Counts(dropped=1)
        count.evaluation_us = elapsed // 1000
        if len(self.pending) >= 257 and (now, identity) not in self.pending:
            return False
        self.pending.setdefault((now, identity), Counts()).add(count)
        return True

    def drain(self, queue) -> int:
        dropped = 0
        while self.pending:
            (minute, consumer), count = self.pending.popitem()
            if queue.full() or count.total() > 10_000_000:
                dropped += count.total()
                continue
            queue.put_nowait(
                Bucket(bundle_id=self.bundle.bundle_id, minute=minute, consumer_id=consumer, counts=count)
            )
        return dropped
