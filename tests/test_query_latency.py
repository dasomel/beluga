#!/usr/bin/env python3
"""Offline tests for scripts/ops/query_latency_live.py (tests/56). No cluster access."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ops"))
import query_latency_live as latency  # noqa: E402

CONFIG = {"warmup": 2, "samples": 20, "min_samples": 10, "budget_seconds": 45, "query_timeout_seconds": 15,
          "limits_ms": {name: {"median": 1000, "p95": 2000} for name in latency.QUERIES}}


class Lab:
    """Fake clock plus query runner: each query takes `ms`, warm-ups take `warmup_ms`."""

    def __init__(self, ms=100, warmup_ms=None, slow=None, fail=None, rows=5):
        self.now, self.ms, self.warmup_ms = 0.0, ms, warmup_ms
        self.slow, self.fail, self.rows = slow or {}, fail or {}, rows
        self.seen = {}

    def clock(self):
        return self.now

    def run(self, sql):
        if sql.startswith("SELECT count(*) FROM "):
            return [[self.rows]]
        name = next(key for key, value in latency.QUERIES.items() if value == sql)
        call = self.seen[name] = self.seen.get(name, 0) + 1
        ms = self.slow.get(name, self.ms)
        if self.warmup_ms is not None and call <= CONFIG["warmup"]:
            ms = self.warmup_ms
        self.now += ms / 1000
        if call == self.fail.get(name):
            raise latency.QueryFailed("PERMISSION_DENIED")
        return [[1]]

    def judge(self, config=CONFIG):
        return latency.judge(latency.measure(self.run, config, self.clock), config)


class StatisticsTest(unittest.TestCase):
    def test_nearest_rank_p95_and_median(self):
        self.assertEqual(latency.p95(range(1, 21)), 19)
        self.assertEqual(latency.p95([7]), 7)
        code, report = latency.judge(
            {name: {"ms": [40, 10, 30, 20] * 3, "error": None} for name in latency.QUERIES}, CONFIG)
        self.assertEqual(code, 0)
        entry = report["trivial"]
        self.assertEqual((entry["count"], entry["median_ms"], entry["p95_ms"], entry["max_ms"]), (12, 25, 40, 40))


class JudgeTest(unittest.TestCase):
    def test_within_limits_passes_and_warmup_is_excluded(self):
        code, report = Lab(warmup_ms=1500).judge()
        self.assertEqual(code, 0)
        self.assertEqual({e["count"] for e in report.values()}, {20})
        self.assertEqual({e["max_ms"] for e in report.values()}, {100})

    def test_median_breach(self):
        code, report = Lab(slow={"orders_aggregate": 1200}).judge()
        self.assertEqual(code, 1)
        self.assertEqual(report["orders_aggregate"]["over"], ["median"])
        self.assertEqual(report["trivial"]["status"], "pass")

    def test_p95_breach_with_a_good_median(self):
        samples = {name: {"ms": [100] * 20, "error": None} for name in latency.QUERIES}
        samples["trivial"]["ms"][-2:] = [3000, 3000]
        code, report = latency.judge(samples, CONFIG)
        self.assertEqual((code, report["trivial"]["over"]), (1, ["p95"]))

    def test_one_outlier_is_reported_but_does_not_fail(self):
        samples = {name: {"ms": [100] * 19 + [9000], "error": None} for name in latency.QUERIES}
        code, report = latency.judge(samples, CONFIG)
        self.assertEqual((code, report["trivial"]["max_ms"]), (0, 9000))

    def test_failed_query_fails_even_in_warmup_and_others_are_still_measured(self):
        for call in (1, 7):
            code, report = Lab(fail={"orders_point": call}).judge()
            self.assertEqual(code, 1)
            self.assertEqual(report["orders_point"]["error"], "PERMISSION_DENIED")
            self.assertEqual(report["gold_daily_revenue"]["status"], "pass")

    def test_too_few_samples_cannot_measure(self):
        code, report = Lab(ms=900, warmup_ms=8000).judge()  # warm-up eats the budget
        self.assertEqual(code, 2)
        self.assertTrue(all(e["count"] < 10 and e["status"] == "too-few-samples" for e in report.values()))

    def test_gross_regression_that_exhausts_the_budget_is_a_failure(self):
        code, report = Lab(ms=5000).judge()
        self.assertEqual(code, 1)
        self.assertEqual(report["trivial"]["status"], "over-limit")


class MainTest(unittest.TestCase):
    def run_main(self, lab=None, config=CONFIG, connector=None):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "thresholds.json"
            path.write_text(config if isinstance(config, str) else json.dumps(config))
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = latency.main({}, connector or (lambda env, timeout: lab.run), path)
        return code, out.getvalue(), err.getvalue()

    def test_report_is_json_with_row_counts(self):
        code, out, _ = self.run_main(Lab(ms=0))
        self.assertEqual(code, 0)
        report = json.loads(out)
        self.assertEqual(report["rows"]["iceberg.lake.orders"], 5)
        self.assertEqual(set(report["queries"]), set(latency.QUERIES))

    def test_empty_table_cannot_measure(self):
        self.assertEqual(self.run_main(Lab(rows=0))[0], 2)

    def test_failed_login_cannot_measure(self):
        def connector(env, timeout):
            raise latency.CannotMeasure("cannot read the secrets or log in (HTTPError)")

        self.assertEqual(self.run_main(connector=connector)[0], 2)

    def test_failed_row_count_query_fails(self):
        def run(sql):
            raise latency.QueryFailed("TABLE_NOT_FOUND")

        self.assertEqual(self.run_main(connector=lambda env, timeout: run)[0], 1)

    def test_unusable_thresholds_cannot_measure(self):
        missing = {**CONFIG, "limits_ms": {"trivial": {"median": 1, "p95": 1}}}
        for bad in ("not json", missing, {**CONFIG, "min_samples": 21}, {**CONFIG, "samples": 0}):
            self.assertEqual(self.run_main(Lab(), config=bad)[0], 2, bad)

    def test_committed_thresholds_are_usable(self):
        config = latency.load_thresholds()
        for name, limits in config["limits_ms"].items():
            self.assertLessEqual(limits["median"], limits["p95"], name)


if __name__ == "__main__":
    unittest.main()
