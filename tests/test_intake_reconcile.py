#!/usr/bin/env python3
"""Run-record fixtures assert the failure REASON text of the offline comparator (Issue #82)."""

import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/intake_reconcile.py"
FIXTURES = ROOT / "tests/fixtures/intake-run-records"
sys.path.insert(0, str(ROOT / "scripts"))
import intake_reconcile as ir  # noqa: E402


def run(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *args],
                          capture_output=True, text=True, check=False)


class IntakeReconcileTests(unittest.TestCase):
    def verdicts(self, name, *extra):
        result = run(str(FIXTURES / name), *extra)
        return result, (json.loads(result.stdout) if result.stdout else None)

    def test_good_matches_and_is_deterministic(self):
        first, doc = self.verdicts("good.json")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual({r["verdict"] for r in doc["results"]}, {"matched"})
        self.assertEqual(doc["tolerance_percent"], 0.0)
        self.assertEqual(first.stdout, run(str(FIXTURES / "good.json")).stdout)

    def test_reconciliation_failures_report_reason(self):
        cases = {
            "mismatch-missing.json": ("missing", "received 95 < expected 100"),
            "duplicate-transfer.json": ("duplicate", "received 105 > expected 100"),
            "partial-transfer.json": ("partial", "run did not land in Bronze (status EXTRACTING)"),
            "checksum-mismatch.json": ("checksum_mismatch", "source checksum differs from platform checksum"),
            "snapshot-mismatch.json": ("snapshot_mismatch", "added-records 99 != received_count 100"),
            "duplicate-run-id.json": ("duplicate", "appears 2 times"),
            "replay-different-counts.json": ("duplicate", "replay of run_id"),
        }
        for name, (verdict, reason) in cases.items():
            with self.subTest(name=name):
                result, doc = self.verdicts(name)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertTrue(any(r["verdict"] == verdict and
                                    any(reason in text for text in r["reasons"])
                                    for r in doc["results"]), result.stdout)
                self.assertTrue(all(r["verdict"] != "matched" for r in doc["results"]
                                    if r["run_id"].startswith(("00000004", "00000008", "00000009"))))

    def test_replay_with_different_counts_names_both_counts(self):
        _, doc = self.verdicts("replay-different-counts.json")
        text = " ".join(reason for r in doc["results"] for reason in r["reasons"])
        self.assertIn("(100, 100)", text)
        self.assertIn("(100, 90)", text)

    def test_malformed_records_fail_closed(self):
        cases = {
            "unknown-source.json": "unknown source_id 'no-such-source'; registered: shop-cdc",
            "bad-uuid.json": "run_id is not a lowercase UUIDv4: 'not-a-uuid'",
            "bad-window.json": "window_start must be before window_end",
        }
        for name, reason in cases.items():
            with self.subTest(name=name):
                result = run(str(FIXTURES / name))
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertEqual(result.stdout, "")
                self.assertIn(reason, result.stderr)

    def test_other_malformed_inputs(self):
        good = json.loads((FIXTURES / "good.json").read_text())[0]
        sources = ir.source_ids(ROOT)
        mutations = {
            "extra field": ({"surprise": 1}, "unsupported fields: surprise"),
            "bool count": ({"expected_count": True}, "expected_count must be a non-negative integer"),
            "negative count": ({"received_count": -1}, "received_count must be a non-negative integer"),
            "bad status": ({"status": "DONE"}, "invalid status 'DONE'"),
            "bad flow": ({"flow_type": "edge"}, "invalid flow_type 'edge'"),
            "naive time": ({"recorded_at": "2026-01-01T01:05:00"}, "recorded_at must be a UTC timestamp"),
            "lone checksum": ({"platform_checksum": None}, "must be given together"),
            "lone snapshot": ({"snapshot_total_records": None}, "must be given together"),
        }
        for label, (change, reason) in mutations.items():
            with self.subTest(label=label):
                record = dict(good)
                for key, value in change.items():
                    if value is None:
                        record.pop(key)
                    else:
                        record[key] = value
                with self.assertRaises(ValueError) as caught:
                    ir.validate_record(record, 0, sources)
                self.assertIn(reason, str(caught.exception))

    def test_unparsable_and_empty_files_fail_closed(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            for name, body, reason in (("bad.json", "{", "cannot read run records"),
                                       ("empty.json", "[]", "non-empty list"),
                                       ("dup.json", '[{"a":1,"a":2}]', "duplicate JSON key")):
                path = Path(directory) / name
                path.write_text(body)
                with self.subTest(name=name):
                    result = run(str(path))
                    self.assertEqual(result.returncode, 2)
                    self.assertIn(reason, result.stderr)

    def test_tolerance_is_configurable_but_defaults_to_zero(self):
        default, _ = self.verdicts("mismatch-missing.json")
        self.assertEqual(default.returncode, 1)
        loose, doc = self.verdicts("mismatch-missing.json", "--tolerance-percent", "5")
        self.assertEqual(doc["tolerance_percent"], 5.0)
        # Count variance is within 5%, so only the (exact) snapshot checks could still fail.
        self.assertEqual(loose.returncode, 0, loose.stdout)
        self.assertEqual(run(str(FIXTURES / "good.json"), "--tolerance-percent", "-1").returncode, 2)
        self.assertEqual(run(str(FIXTURES / "good.json"), "--tolerance-percent", "x").returncode, 2)

    def test_schema_file_stays_in_sync_with_validator(self):
        schema = json.loads((ROOT / ir.SCHEMA).read_text())
        self.assertEqual(set(schema["required"]), set(ir.REQUIRED))
        self.assertEqual(set(schema["properties"]), set(ir.REQUIRED) | set(ir.OPTIONAL))
        self.assertFalse(schema["additionalProperties"])
        props = schema["properties"]
        self.assertEqual(tuple(props["status"]["enum"]), ir.STATUSES)
        self.assertEqual(tuple(props["flow_type"]["enum"]), ir.FLOW_TYPES)
        self.assertEqual(tuple(props["reconciliation_status"]["enum"]), ir.RECONCILIATION_STATUSES)
        self.assertEqual(props["run_id"]["pattern"], "^" + ir.UUID4.pattern + "$")
        self.assertEqual(props["source_checksum"]["pattern"], "^" + ir.SHA256.pattern + "$")
        self.assertEqual(props["target_dataset"]["pattern"].replace("\\\\", "\\"),
                         "^" + ir.DATASET.pattern + "$")

    def test_script_never_reads_the_clock(self):
        text = SCRIPT.read_text()
        for needle in ("datetime.now", "datetime.utcnow", "time.time", "import time"):
            self.assertNotIn(needle, text)


if __name__ == "__main__":
    unittest.main()
