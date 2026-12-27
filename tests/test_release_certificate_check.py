#!/usr/bin/env python3
"""#47: offline tests for scripts/release/certificate_check.py. kubectl and the CA trust check are faked
(the latter is covered by tests/test_ca_trust_freshness.py); no cluster is contacted."""
import contextlib
import datetime as dt
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/release"))
import certificate_check as cc  # noqa: E402

NOW = dt.datetime(2026, 12, 20, tzinfo=dt.timezone.utc)
WINDOW = 7 * 24 * 3600


def certificate(name, not_after=NOW + dt.timedelta(days=60), ready="True"):
    namespace, short = name.split("/")
    return {"metadata": {"namespace": namespace, "name": short},
            "status": {"conditions": [{"type": "Ready", "status": ready}],
                       "notAfter": not_after.strftime("%Y-%m-%dT%H:%M:%SZ")}}


def healthy():
    return [certificate(name) for name in cc.REQUIRED]


class CertificateCheckTests(unittest.TestCase):
    def go(self, items=None, trust_rc=0, **kw):
        out = io.StringIO()
        kw.setdefault("certificates", lambda: healthy() if items is None else items)
        with contextlib.redirect_stdout(out):
            rc = cc.main(trust=lambda: trust_rc, now=NOW, **kw)
        return rc, out.getvalue()

    def bad(self, item, message):
        rc, out = self.go(healthy() + [item])
        self.assertEqual(rc, 1, out)
        self.assertIn(f"FAIL Certificate x/y: {message}", out)

    def test_healthy_passes_and_window_edge(self):
        self.assertEqual(self.go()[0], 0)
        self.assertEqual(self.go(healthy() + [certificate("x/y", NOW + dt.timedelta(seconds=WINDOW))])[0], 0)

    def test_expired_expiring_and_not_ready_fail(self):
        self.bad(certificate("x/y", NOW), "expired")
        self.bad(certificate("x/y", NOW + dt.timedelta(seconds=WINDOW - 1)), "expires at")
        self.bad(certificate("x/y", ready="False"), "not Ready")
        self.bad(certificate("x/y", ready="Unknown"), "not Ready")

    def test_unreadable_status_fails(self):
        self.bad({"metadata": {"namespace": "x", "name": "y"}}, "not Ready (Ready=absent)")
        item = certificate("x/y")
        for value in (None, "", "soon"):
            item["status"]["notAfter"] = value
            self.bad(item, "notAfter missing or unreadable")

    def test_each_required_certificate_must_exist(self):
        for name in cc.REQUIRED:
            rc, out = self.go([c for c in healthy() if f'{c["metadata"]["namespace"]}/{c["metadata"]["name"]}' != name])
            self.assertEqual(rc, 1, out)
            self.assertIn(f"FAIL Certificate {name}: missing", out)

    def test_ca_trust_finding_fails_and_is_the_tests_52_check(self):
        self.assertEqual(self.go(trust_rc=1)[0], 1)
        self.assertIs(cc.main.__defaults__[1], cc.ca_trust_freshness.main)

    def test_any_nonzero_ca_check_result_is_a_failure(self):
        for trust_rc in (2, 127, -9):
            self.assertEqual(self.go(trust_rc=trust_rc)[0], 1)

    def test_window_comes_from_the_rules_file(self):
        with tempfile.TemporaryDirectory() as directory:
            rules = Path(directory) / "certificates.yml"
            rules.write_text(cc.RULES.read_text().replace(f"- time() < {WINDOW}", f"- time() < {90 * 24 * 3600}"))
            rc, out = self.go(rules=rules)  # healthy() has 60 days left
            self.assertEqual(rc, 1, out)
            self.assertIn(f"within {90 * 24 * 3600}s", out)

    def test_default_clock_is_the_real_time(self):
        real = dt.datetime.now(dt.timezone.utc)
        for offset, expected in ((dt.timedelta(days=60), 0), (dt.timedelta(minutes=-5), 1)):
            items = [certificate(name, real + offset) for name in cc.REQUIRED]
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cc.main(certificates=lambda: items, trust=lambda: 0), expected)

    def test_kubectl_failures_are_unverifiable(self):
        with tempfile.TemporaryDirectory() as directory:
            stub = Path(directory) / "kubectl"
            healthy_then_fail = f"echo '{json.dumps({'items': healthy()})}'; exit 1"
            for body in ("exit 1", healthy_then_fail, "echo not-json", "echo '{}'", "echo '{\"items\": []}'"):
                stub.write_text(f"#!/bin/sh\n{body}\n")
                stub.chmod(0o755)
                with self.subTest(body=body), mock.patch.dict(os.environ, {"KUBECTL": str(stub)}):
                    rc, out = self.go(certificates=cc.live_certificates)
                    self.assertEqual(rc, 2, out)
                    self.assertIn("FAIL certificates unverifiable", out)

    def test_threshold_is_the_alert_rule_and_a_missing_rule_is_unverifiable(self):
        self.assertEqual(cc.expiry_window(), WINDOW)
        with tempfile.TemporaryDirectory() as directory:
            empty = Path(directory) / "certificates.yml"
            empty.write_text("groups: []\n")
            self.assertEqual(self.go(rules=empty)[0], 2)
            self.assertEqual(self.go(rules=empty.parent / "absent.yml")[0], 2)


if __name__ == "__main__":
    unittest.main()
