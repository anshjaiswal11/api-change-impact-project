"""Repeatable, offline release checks and local validation microbenchmark."""

import argparse
from datetime import datetime, timedelta, timezone
import json
from statistics import median
from time import perf_counter_ns
from types import SimpleNamespace
from uuid import uuid4

import pytest

from impact.shadow import LocalReview, Rule, RuleSet


def benchmark(size: int):
    now = datetime.now(timezone.utc)
    rules = [
        Rule(change_id="a" * 64, source="json", field="/carrier", check="maxLength", before=30, after=5),
        Rule(change_id="b" * 64, source="json", field="/weight", check="minimum", before=0, after=10),
        Rule(change_id="c" * 64, source="header", field="/region", check="required"),
    ]
    review = LocalReview(
        RuleSet(
            bundle_id=uuid4(),
            service_id="local",
            environment="test",
            revision="a" * 40,
            baseline_digest="a" * 64,
            candidate_digest="b" * 64,
            method="POST",
            path_template="/orders",
            issued_at=now,
            expires_at=now + timedelta(minutes=10),
            rules=rules,
            sample_rate=1,
        )
    )
    request = SimpleNamespace(
        state=SimpleNamespace(api_impact_consumer_id="fixture"),
        scope={"headers": []},
        headers={},
        query_params={},
    )
    capture = SimpleNamespace(complete=True, capture=True, body=b'{"carrier":"abcdef","weight":7}')
    samples = []
    for _ in range(size):
        start = perf_counter_ns()
        review.record(request, capture, True, False)
        samples.append((perf_counter_ns() - start) / 1000)
    failed = sum(c.would_fail for c in review.pending.values())
    dropped = sum(c.dropped for c in review.pending.values())
    assert failed + dropped == size and failed > 0
    assert sum(sum(c.by_rule.values()) for c in review.pending.values()) == failed * 3
    print(
        json.dumps(
            dict(
                samples=size,
                median_us=median(samples),
                p95_us=sorted(samples)[int(size * 0.95)],
                dropped=dropped,
                unique_failures=failed,
                rule_failures=3 * failed,
            )
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=10000)
    args = parser.parse_args()
    if not 1 <= args.samples <= 1000000:
        parser.error("Use between 1 and 1,000,000 samples.")
    benchmark(args.samples)
    raise SystemExit(pytest.main(["-q", "tests/test_specferry.py", "tests/test_github_app.py"]))
