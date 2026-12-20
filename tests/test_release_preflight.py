#!/usr/bin/env python3
"""Offline tests for scripts/release/preflight.py (Issue #39 T7). git, `make validate` and the drift
script are faked through the injectable runner; no cluster is contacted and nothing is executed."""
import contextlib
import importlib.util
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("release_preflight", ROOT / "scripts/release/preflight.py")
pf = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pf)

REV = "0123456789abcdef0123456789abcdef01234567"
STAMP = "20261220T000000Z"


class FakeRunner:
    """Answers git status/rev-parse, make validate and the drift script; records every call."""

    def __init__(self, status="", head=REV, validate_rc=0, drift_rc=0, report=None, write_report=True,
                 status_after_validate=None):
        self.status, self.head, self.validate_rc, self.drift_rc = status, head, validate_rc, drift_rc
        self.report = report
        self.write_report = write_report
        self.status_after_validate = status_after_validate
        self.validated = False
        self.calls = []

    def __call__(self, cmd, capture):
        self.calls.append((list(cmd), capture))
        if cmd[0] == "git" and "status" in cmd:
            out = self.status_after_validate if self.validated and self.status_after_validate is not None else self.status
            return subprocess.CompletedProcess(cmd, 0, out, "")
        if cmd[0] == "git" and "rev-parse" in cmd:
            return subprocess.CompletedProcess(cmd, 0, self.head + "\n", "")
        if cmd[0] == "make":
            self.validated = True
            return subprocess.CompletedProcess(cmd, self.validate_rc)
        if cmd[1].endswith("check-live-drift.py"):
            out = Path(cmd[cmd.index("--out") + 1])
            if self.write_report:
                report = self.report if self.report is not None else {
                    "expected_revision": cmd[cmd.index("--expect-revision") + 1], "untracked_checked": True,
                    "summary": {"expected": 0, "tolerated": 3, "unauthorized": 0}}
                out.write_text(json.dumps(report))
            return subprocess.CompletedProcess(cmd, self.drift_rc)
        raise AssertionError(f"unexpected command {cmd}")

    def ran(self, what):
        return [c for c, _ in self.calls if (what == "make" and c[0] == "make")
                or (what == "drift" and len(c) > 1 and c[1].endswith("check-live-drift.py"))]


class PreflightTests(unittest.TestCase):
    def go(self, rev=REV, **kw):
        runner = FakeRunner(**kw)
        out, err = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = pf.preflight(rev, d, runner, stamp=lambda: STAMP)
            self.evidence_dir = d
            files = sorted(p.name for p in Path(d).iterdir())
        return rc, runner, out.getvalue(), err.getvalue(), files

    def test_bad_sha_formats_exit_2_before_anything_runs(self):
        for bad in ("", REV[:12], REV[:39], REV + "0", REV.upper(), "main", "refs/heads/main", "origin/main",
                    "v1.0.0", "HEAD", " " + REV, REV + "\n", "g" * 40, "--skip-if-unreachable"):
            with self.subTest(bad=bad):
                rc, runner, _, err, _ = self.go(rev=bad)
                self.assertEqual(rc, 2)
                self.assertEqual(runner.calls, [])
                self.assertIn("40-hex", err)

    def test_dirty_tree_exit_2(self):
        for status in (" M Makefile\n", "?? scratch.txt\n"):
            with self.subTest(status=status):
                rc, runner, _, err, _ = self.go(status=status)
                self.assertEqual(rc, 2)
                self.assertIn("not clean", err)
                self.assertEqual(runner.ran("make"), [])
                self.assertEqual(runner.ran("drift"), [])
        status_cmd = next(c for c, _ in runner.calls if "status" in c)
        self.assertIn("--porcelain", status_cmd)
        self.assertIn("--untracked-files=all", status_cmd)

    def test_head_mismatch_exit_2(self):
        rc, runner, _, err, _ = self.go(head="f" * 40)
        self.assertEqual(rc, 2)
        self.assertIn("!= RELEASE_REV", err)
        self.assertEqual(runner.ran("make"), [])

    def test_validate_failure_exit_1_and_drift_not_run(self):
        rc, runner, _, err, files = self.go(validate_rc=2)
        self.assertEqual(rc, 1)
        self.assertIn("static gates failed", err)
        self.assertEqual(runner.ran("make"), [["make", "--no-print-directory", "validate"]])
        self.assertEqual(runner.ran("drift"), [])
        self.assertEqual(files, [])

    def test_tree_changed_by_validate_exit_2(self):
        rc, runner, _, err, _ = self.go(status_after_validate="?? generated.txt\n")
        self.assertEqual(rc, 2)
        self.assertIn("after make validate", err)
        self.assertEqual(runner.ran("drift"), [])

    def test_drift_exit_1_is_exit_1(self):
        rc, _, _, err, _ = self.go(drift_rc=1)
        self.assertEqual(rc, 1)
        self.assertIn("unauthorized drift", err)

    def test_drift_exit_2_is_exit_2(self):
        rc, _, _, err, _ = self.go(drift_rc=2, write_report=False)
        self.assertEqual(rc, 2)
        self.assertIn("unverifiable", err)
        self.assertIn("NOT passed", err)

    def test_drift_other_nonzero_is_exit_2(self):
        for code in (3, 127, -9):
            with self.subTest(code=code):
                rc, _, out, _, _ = self.go(drift_rc=code)
                self.assertEqual(rc, 2)
                self.assertNotIn("PREFLIGHT PASS", out)

    def test_untracked_not_checked_is_exit_2(self):
        for report in ({"expected_revision": REV, "untracked_checked": False, "summary": {"unauthorized": 0}},
                       {"expected_revision": REV, "summary": {"unauthorized": 0}},
                       {"expected_revision": REV, "untracked_checked": "true", "summary": {"unauthorized": 0}}):
            with self.subTest(report=report):
                rc, _, out, err, _ = self.go(report=report)
                self.assertEqual(rc, 2)
                self.assertIn("untracked_checked", err)
                self.assertNotIn("PREFLIGHT PASS", out)

    def test_report_inconsistencies_are_exit_2(self):
        for report in ({"expected_revision": "a" * 40, "untracked_checked": True, "summary": {"unauthorized": 0}},
                       {"expected_revision": REV, "untracked_checked": True, "summary": {"unauthorized": 1}},
                       ["not", "an", "object"]):
            with self.subTest(report=report):
                self.assertEqual(self.go(report=report)[0], 2)
        self.assertEqual(self.go(write_report=False)[0], 2)

    def test_success_prints_evidence_and_passes_exact_args(self):
        rc, runner, out, _, files = self.go()
        self.assertEqual(rc, 0)
        evidence = f"drift-{REV[:12]}-{STAMP}.json"
        self.assertEqual(files, [evidence])
        self.assertIn(f"PREFLIGHT PASS {REV}", out)
        self.assertIn(f"evidence: {Path(self.evidence_dir) / evidence}", out)
        drift = runner.ran("drift")
        self.assertEqual(len(drift), 1)
        args = drift[0][2:]
        self.assertEqual(args, ["--expect-revision", REV, "--out", str(Path(self.evidence_dir) / evidence)])
        self.assertNotIn("--skip-if-unreachable", drift[0])
        order = [c[0] if c[0] != pf.sys.executable else "drift" for c, _ in runner.calls]
        self.assertEqual(order.index("make") < order.index("drift"), True)
        # validate and drift inherit output; only git queries capture
        self.assertEqual({cap for c, cap in runner.calls if c[0] == "git"}, {True})
        self.assertEqual({cap for c, cap in runner.calls if c[0] != "git"}, {False})

    def test_relative_out_dir_is_repo_relative(self):
        runner = FakeRunner(write_report=False, drift_rc=2)
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            orig = pf.REPO_ROOT
            pf.REPO_ROOT = Path(d)
            try:
                pf.preflight(REV, "dist/preflight", runner, stamp=lambda: STAMP)
            finally:
                pf.REPO_ROOT = orig
            out = runner.ran("drift")[0]
            self.assertEqual(out[out.index("--out") + 1], str(Path(d) / "dist/preflight" / f"drift-{REV[:12]}-{STAMP}.json"))

    def test_default_out_dir_is_gitignored(self):
        self.assertEqual(pf.DEFAULT_OUT, "dist/preflight")
        r = subprocess.run(["git", "-C", str(ROOT), "check-ignore", "-q", "dist/preflight/x.json"])
        self.assertEqual(r.returncode, 0, "dist/preflight must be gitignored")


class CliTests(unittest.TestCase):
    def test_passthrough_arguments_are_rejected(self):
        for argv in (["--rev", REV, "--skip-if-unreachable"], ["--rev", REV, "--", "--skip-if-unreachable"],
                     ["--rev", REV, "extra"], ["--rev", REV, "--out", "x"], []):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()):
                runner = FakeRunner()
                with self.assertRaises(SystemExit) as cm:
                    pf.main(argv, runner)
                self.assertEqual(cm.exception.code, 2)
                self.assertEqual(runner.calls, [])

    def test_main_uses_default_out_dir_and_rev(self):
        runner = FakeRunner(validate_rc=1)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(pf.main(["--rev", REV, "--out-dir", ""], runner), 1)
            self.assertEqual(pf.main(["--rev", "main"], runner), 2)

    def test_makefile_target_passes_env_not_make_expansion(self):
        text = (ROOT / "Makefile").read_text(encoding="utf-8")
        self.assertIn('\tpython3 scripts/release/preflight.py --rev "$$RELEASE_REV" --out-dir "$$PREFLIGHT_OUT"\n', text)
        self.assertIn("release-preflight", text.splitlines()[2])
        self.assertIn("\tpython3 tests/test_release_preflight.py\n", text)


if __name__ == "__main__":
    unittest.main(verbosity=1)
