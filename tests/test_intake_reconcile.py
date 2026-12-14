#!/usr/bin/env python3
"""Run-record fixtures assert the failure REASON text of the offline comparator (Issue #82)."""

import json
import re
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
            "quarantined.json": ("quarantined", "run is quarantined (reconciliation_status QUARANTINED)"),
            "mismatch-flagged.json": ("mismatch_flagged", "reconciliation flagged a mismatch (status QUARANTINED)"),
            "pending-reconciling.json": ("pending", "run is not reconciled yet (status RECONCILING)"),
            "pending-landed.json": ("pending", "run is not reconciled yet (status LANDED_BRONZE)"),
            "no-evidence.json": ("unverified", "COMMITTED without verification evidence"),
            "over-delivery-within-tolerance.json": ("duplicate", "tolerance never forgives over-delivery"),
            "under-delivery-batch.json": ("missing", "flow_type batch"),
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
                self.assertEqual(doc["tolerance_applied"], [])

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
            "inconsistent-status.json": "status COMMITTED is inconsistent with reconciliation_status 'QUARANTINED'",
            "committed-without-reconciliation-status.json": "status COMMITTED is inconsistent with reconciliation_status None",
            "non-ascii-snapshot-id.json": "snapshot_id must be a decimal string",
            "non-ascii-timestamp.json": "recorded_at must be a UTC timestamp",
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

    def test_tolerance_forgives_only_cdc_under_delivery_and_is_loud(self):
        default, _ = self.verdicts("mismatch-missing.json")
        self.assertEqual(default.returncode, 1)
        loose, doc = self.verdicts("mismatch-missing.json", "--tolerance-percent", "5")
        self.assertEqual(doc["tolerance_percent"], 5.0)
        self.assertEqual(loose.returncode, 0, loose.stdout)
        self.assertEqual(len(doc["tolerance_applied"]), 1)
        self.assertTrue(doc["results"][0]["tolerance_applied"])
        self.assertIn("WARNING tolerance applied", loose.stderr)
        # Over-delivery is never forgiven; batch flows stay at 0.
        for name in ("over-delivery-within-tolerance.json", "under-delivery-batch.json"):
            result, doc = self.verdicts(name, "--tolerance-percent", "5")
            self.assertEqual(result.returncode, 1, name)
            self.assertEqual(doc["tolerance_applied"], [], name)

    def test_tolerance_argument_is_plain_decimal_and_capped(self):
        good = str(FIXTURES / "good.json")
        for value, reason in (("-1", "plain decimal"), ("x", "plain decimal"), ("1/2", "plain decimal"),
                              ("1_0", "plain decimal"), ("1e1", "plain decimal"), ("\u0661", "plain decimal"),
                              ("5.01", "exceeds the maximum 5.0"), ("100", "exceeds the maximum")):
            with self.subTest(value=value):
                result = run(good, "--tolerance-percent", value)
                self.assertEqual(result.returncode, 2)
                self.assertIn(reason, result.stderr)
        self.assertEqual(run(good, "--tolerance-percent", "0.5").returncode, 0)

    def test_every_status_pair_is_decided(self):
        """Only COMMITTED+COMMITTED with evidence and agreeing counts is matched."""
        good = json.loads((FIXTURES / "good.json").read_text())[0]
        sources = ir.source_ids(ROOT)
        matched = []
        for status in ir.STATUSES:
            for recon in (None,) + ir.RECONCILIATION_STATUSES:
                record = {k: v for k, v in good.items() if k != "reconciliation_status"}
                record["status"] = status
                if recon:
                    record["reconciliation_status"] = recon
                try:
                    ir.validate_record(record, 0, sources)
                except ValueError:
                    self.assertNotIn(recon, ir.LEGAL_RECONCILIATION[status])
                    continue
                self.assertIn(recon, ir.LEGAL_RECONCILIATION[status])
                result = ir.reconcile([("x", 0, record)])[0]
                if result["verdict"] == "matched":
                    matched.append((status, recon))
        self.assertEqual(matched, [("COMMITTED", "COMMITTED")])

    def test_non_ascii_digits_rejected_like_the_schema(self):
        schema = json.loads((ROOT / ir.SCHEMA).read_text())["properties"]
        arabic = "\u0667\u0660"
        self.assertIsNone(ir.DECIMAL.fullmatch(arabic))
        self.assertTrue(arabic.isdecimal())  # the str method the validator no longer uses
        self.assertIsNone(re.fullmatch(schema["snapshot_id"]["pattern"], arabic))
        self.assertIsNone(ir.TIMESTAMP.fullmatch("\u0662\u0660\u0662\u0666-01-01T01:05:00Z"))

    def test_negative_fixtures_are_wired_into_the_makefile(self):
        makefile = (ROOT / "Makefile").read_text()
        loops = [line for line in makefile.splitlines()
                 if "scripts/intake_reconcile.py" in line and "for f in" in line]
        self.assertEqual(len(loops), 2)
        wired = {}
        for line, code in zip(loops, (1, 2)):
            for stem in line.split("for f in ")[1].split(";")[0].split():
                wired[stem] = code
        for path in sorted(FIXTURES.glob("*.json")):
            if path.stem != "good":
                self.assertIn(path.stem, wired, f"{path.name} not run by make validate")
                self.assertEqual(run(str(path)).returncode, wired[path.stem], path.name)

    def test_schema_file_stays_in_sync_with_validator(self):
        schema = json.loads((ROOT / ir.SCHEMA).read_text())
        self.assertEqual(set(schema["required"]), set(ir.REQUIRED))
        self.assertEqual(set(schema["properties"]), set(ir.REQUIRED) | set(ir.OPTIONAL))
        self.assertFalse(schema["additionalProperties"])
        props = schema["properties"]
        self.assertEqual(tuple(props["status"]["enum"]), ir.STATUSES)
        self.assertEqual(tuple(props["flow_type"]["enum"]), ir.FLOW_TYPES)
        self.assertEqual(tuple(props["reconciliation_status"]["enum"]), ir.RECONCILIATION_STATUSES)
        patterns = {
            "run_id": ir.UUID4, "source_checksum": ir.SHA256, "platform_checksum": ir.SHA256,
            "target_dataset": ir.DATASET, "snapshot_id": ir.DECIMAL,
            "window_start": ir.TIMESTAMP, "window_end": ir.TIMESTAMP, "recorded_at": ir.TIMESTAMP,
        }
        for field, regex in patterns.items():
            self.assertEqual(props[field]["pattern"], "^" + regex.pattern + "$", field)
            self.assertTrue(regex.flags & re.ASCII, field)
        for field in ir.INT_FIELDS:
            self.assertEqual((props[field]["type"], props[field]["minimum"]), ("integer", 0), field)
        for field in set(ir.REQUIRED) | set(ir.OPTIONAL):
            spec = props[field]
            if "enum" in spec:
                continue
            self.assertIn(spec["type"], ("string", "integer"), field)
            if spec["type"] == "string":
                self.assertEqual("pattern" in spec or "minLength" in spec, True, field)
        for field in ("window_start", "window_end", "recorded_at"):
            self.assertEqual(props[field]["format"], "date-time", field)
        self.assertEqual(props["source_id"]["minLength"], 1)

    def test_script_never_reads_the_clock(self):
        text = SCRIPT.read_text()
        for needle in ("datetime.now", "datetime.utcnow", "time.time", "import time"):
            self.assertNotIn(needle, text)


if __name__ == "__main__":
    unittest.main()
