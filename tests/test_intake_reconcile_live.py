#!/usr/bin/env python3
"""Offline decision tests for scripts/ops/intake_reconcile_live.py (Issue #82); no cluster access."""

import hashlib
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts/common"), str(ROOT / "scripts/ops")]
import intake_reconcile_live as live  # noqa: E402

SNAPSHOT = {"snapshot-id": 42, "summary": {"total-records": "130", "total-equality-deletes": "30",
                                           "operation": "overwrite"}}


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        self.now += 1  # every read costs a second
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def sequence(values):
    """A fake reader returning the next value per call and repeating the last one."""
    items = list(values)

    def read(*_args):
        return items.pop(0) if len(items) > 1 else items[0]
    return read


def evaluate(source, lake, snapshot=lambda _budget: SNAPSHOT, **kwargs):
    clock = Clock()
    kwargs.setdefault("deadline_seconds", 120)
    status, attempt, summary = live.run(source, lake, snapshot, clock=clock, sleep=clock.sleep,
                                        poll_seconds=5, **kwargs)
    verdict, doc = live.report(status, attempt, summary, 1_800_000_000.0)
    return verdict, doc


KEYS = [str(k) for k in range(1, 101)]


class LiveReconcileTests(unittest.TestCase):
    def test_match_is_committed_with_checksums_and_diagnostic(self):
        verdict, doc = evaluate(sequence([KEYS]), sequence([list(range(100, 0, -1))]))
        self.assertEqual(verdict, "matched")
        record = doc["record"]
        self.assertEqual((record["status"], record["reconciliation_status"], record["flow_type"]),
                         ("COMMITTED", "COMMITTED", "cdc"))
        self.assertEqual((record["expected_count"], record["received_count"]), (100, 100))
        self.assertEqual(record["source_checksum"], record["platform_checksum"])
        self.assertEqual(doc["diagnostic"]["total_records_minus_rows"], 30)
        self.assertEqual(doc["diagnostic"]["snapshot_id"], "42")
        self.assertNotIn("snapshot_id", record)  # diagnostic only, never judged

    def test_missing_key_persisting_past_settle_is_a_mismatch(self):
        # The comparator ranks checksum_mismatch above missing; the reasons still name both.
        verdict, doc = evaluate(sequence([KEYS]), sequence([KEYS[1:]]))
        self.assertEqual(verdict, "checksum_mismatch")
        self.assertEqual(doc["record"]["status"], "COMMITTED")
        self.assertEqual(doc["summary"]["persistent_missing"], [1])
        self.assertIn("received 99 < expected 100", " ".join(doc["reasons"]))

    def test_extra_key_is_duplicate(self):
        verdict, doc = evaluate(sequence([KEYS]), sequence([KEYS + ["101"]]))
        self.assertEqual(verdict, "duplicate")
        self.assertEqual(doc["summary"]["persistent_extra"], [101])

    def test_duplicated_lake_row_is_duplicate(self):
        verdict, doc = evaluate(sequence([KEYS]), sequence([KEYS + ["7"]]))
        self.assertEqual(verdict, "duplicate")
        self.assertEqual(doc["summary"]["persistent_extra"], [7])

    def test_swapped_key_same_count_is_checksum_mismatch(self):
        verdict, _ = evaluate(sequence([KEYS]), sequence([KEYS[1:] + ["500"]]))
        self.assertEqual(verdict, "checksum_mismatch")

    def test_moving_source_is_pending_not_mismatch(self):
        counter = iter(range(10_000))

        def moving(_budget):
            n = next(counter)
            return KEYS + [str(1000 + n)]
        verdict, doc = evaluate(moving, sequence([KEYS]))
        self.assertEqual(verdict, "pending")
        self.assertEqual(doc["record"]["status"], "RECONCILING")
        self.assertNotIn("reconciliation_status", doc["record"])

    def test_difference_younger_than_settle_is_pending(self):
        verdict, _ = evaluate(sequence([KEYS]), sequence([KEYS[1:]]), deadline_seconds=20)
        self.assertEqual(verdict, "pending")

    def test_lake_equal_to_recent_source_state_matches_with_lag(self):
        newer = KEYS[1:] + ["101"]
        verdict, doc = evaluate(sequence([KEYS, newer]), sequence([KEYS]))
        self.assertEqual(verdict, "matched")
        self.assertEqual(doc["record"]["expected_count"], 100)
        self.assertGreater(doc["summary"]["lag_seconds"], 0)

    def test_source_state_older_than_settle_does_not_match(self):
        newer = KEYS[1:] + ["101"]
        # The lake stays at the old state; it must not match once that state is stale.
        verdict, _ = evaluate(sequence([KEYS, newer]), sequence([["999"], KEYS]),
                              settle_seconds=1)
        self.assertNotEqual(verdict, "matched")

    def test_empty_side_fails_closed(self):
        for source, lake in (([], KEYS), (KEYS, [])):
            with self.subTest(source=len(source), lake=len(lake)):
                with self.assertRaisesRegex(live.CannotJudge, "no keys"):
                    evaluate(sequence([source]), sequence([lake]))

    def test_cap_exceeded_fails_closed(self):
        with self.assertRaisesRegex(live.CannotJudge, "more than 50 keys"):
            evaluate(sequence([KEYS]), sequence([KEYS]), cap=50)

    def test_non_integer_key_is_a_failed_read_not_a_verdict(self):
        with self.assertRaisesRegex(live.CannotJudge, "no successful read"):
            evaluate(sequence([["1", "x"]]), sequence([KEYS]), deadline_seconds=10)

    def test_checksum_is_order_independent_sha256(self):
        self.assertEqual(live.checksum([3, 1, 2]), live.checksum([1, 2, 3]))
        self.assertEqual(live.checksum([1, 2]), hashlib.sha256(b"1\n2\n").hexdigest())
        self.assertNotEqual(live.checksum([1, 2]), live.checksum([1, 2, 2]))

    def test_snapshot_failure_is_diagnostic_only(self):
        def broken(_budget):
            raise ValueError("catalog reader unavailable")
        pins = []

        def lake(snapshot_id, _budget):
            pins.append(snapshot_id)
            return KEYS
        verdict, doc = evaluate(sequence([KEYS]), lake, snapshot=broken)
        self.assertEqual(verdict, "matched")
        self.assertFalse(doc["diagnostic"]["available"])
        # The unpinned fallback is visible in the summary, with the reason.
        self.assertEqual(pins, [None])
        self.assertIs(doc["summary"]["pinned"], False)
        self.assertIn("catalog reader unavailable", doc["summary"]["unpinned_reason"])

    def test_pinned_read_uses_the_catalog_snapshot(self):
        pins = []

        def lake(snapshot_id, _budget):
            pins.append(snapshot_id)
            return KEYS
        _, doc = evaluate(sequence([KEYS]), lake)
        self.assertEqual(pins, [42])
        self.assertIs(doc["summary"]["pinned"], True)
        self.assertNotIn("unpinned_reason", doc["summary"])

    def test_deadline_is_checked_before_every_sub_call(self):
        clock = Clock()
        start = clock.now + 1  # run() reads the clock once for its own start
        calls = []

        def slow(name, seconds, value):
            def read(*args):
                budget = args[-1]
                calls.append((name, clock.now - start, budget))
                self.assertGreater(budget, 0)
                self.assertLessEqual(clock.now - start + budget, 100 + 1e-9)
                clock.now += min(seconds, budget)  # a transport never outlives its clamp
                return value
            return read
        status, _, summary = live.run(slow("source", 10, KEYS), slow("lake", 70, KEYS[1:]),
                                      slow("snapshot", 1, SNAPSHOT), clock=clock,
                                      sleep=clock.sleep, deadline_seconds=100, poll_seconds=5)
        # No sub-call starts after the deadline and the run ends within it (plus clock ticks).
        self.assertTrue(all(at < 100 for _, at, _ in calls))
        self.assertLessEqual(clock.now - start, 100 + 2)
        self.assertEqual(status, "RECONCILING")  # pending semantics unchanged
        self.assertEqual(summary["reason"], "did not settle before the deadline")

    def test_checkpoint_constant_matches_flink_sql(self):
        sql = (ROOT / "gitops/charts/beluga-data/files/flink-sql/cdc_orders.sql").read_text(
            encoding="utf-8")
        found = re.findall(r"^SET 'execution\.checkpointing\.interval' = '(\d+)s';", sql, re.M)
        self.assertEqual(found, [str(live.CHECKPOINT_SECONDS)])

    def test_record_is_rejected_by_contract_fails_closed(self):
        original = live.SOURCE_ID
        live.SOURCE_ID = "not-registered"
        try:
            with self.assertRaisesRegex(live.CannotJudge, "rejected by the contract"):
                evaluate(sequence([KEYS]), sequence([KEYS]))
        finally:
            live.SOURCE_ID = original


if __name__ == "__main__":
    unittest.main()
