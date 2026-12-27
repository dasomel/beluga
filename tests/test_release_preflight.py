#!/usr/bin/env python3
"""Offline tests for scripts/release/preflight.py (Issue #39 T7). git, kubectl config reads, `make validate`
and the drift script are faked through the injectable runner; no cluster is contacted and nothing is executed."""
import contextlib
import datetime as dt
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
NOW = dt.datetime(2026, 12, 20, 0, 0, 0, tzinfo=dt.timezone.utc)
STAMP = "20261220T000000Z"
ENV = {"KUBECONFIG": "/tmp/beluga-kubeconfig.yaml"}
CONTEXT, SERVER = "beluga", "https://192.168.77.10:6443"


def drift_report(rev=REV, untracked=True, unauthorized=0):
    return {"expected_revision": rev, "untracked_checked": untracked,
            "summary": {"expected": 0, "tolerated": 3, "unauthorized": unauthorized}}


class FakeRunner:
    """Answers git status/rev-parse, kubectl config reads, make validate and the drift script; records calls."""

    def __init__(self, status="", head=REV, validate_rc=0, drift_rc=0, report=None, write_report=True,
                 status_after_validate=None, cert_rc=0, context=CONTEXT, server=SERVER, context_rc=0, server_rc=0, raw=None):
        self.status, self.head, self.validate_rc, self.drift_rc = status, head, validate_rc, drift_rc
        self.report, self.write_report, self.raw = report, write_report, raw
        self.status_after_validate = status_after_validate
        self.cert_rc = cert_rc
        self.context, self.server, self.context_rc, self.server_rc = context, server, context_rc, server_rc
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
        if cmd[1:3] == ["config", "current-context"]:
            return subprocess.CompletedProcess(cmd, self.context_rc, self.context + "\n", "error: no context")
        if cmd[1:3] == ["config", "view"]:
            return subprocess.CompletedProcess(cmd, self.server_rc, self.server, "error: bad config")
        if cmd[1].endswith("certificate_check.py"):
            return subprocess.CompletedProcess(cmd, self.cert_rc)
        if cmd[1].endswith("check-live-drift.py"):
            out = Path(cmd[cmd.index("--out") + 1])
            if self.raw is not None:
                out.write_text(self.raw)
            elif self.write_report:
                report = self.report if self.report is not None else drift_report(cmd[cmd.index("--expect-revision") + 1])
                out.write_text(json.dumps(report))
            return subprocess.CompletedProcess(cmd, self.drift_rc)
        raise AssertionError(f"unexpected command {cmd}")

    def ran(self, what):
        out = []
        for c, _ in self.calls:
            if what == "make" and c[0] == "make":
                out.append(c)
            elif what == "drift" and len(c) > 1 and c[1].endswith("check-live-drift.py"):
                out.append(c)
            elif what == "kubectl" and len(c) > 1 and c[1] == "config":
                out.append(c)
        return out


class PreflightTests(unittest.TestCase):
    def go(self, rev=REV, env=None, **kw):
        runner = FakeRunner(**kw)
        out, err = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = pf.preflight(rev, d, runner, now=lambda: NOW, env=ENV if env is None else env)
            self.evidence_dir = d
            files = sorted(p.name for p in Path(d).iterdir())
            self.meta = None
            metas = [p for p in Path(d).iterdir() if p.name.endswith(".meta.json")]
            if metas:
                self.meta = json.loads(metas[0].read_text())
        return rc, runner, out.getvalue(), err.getvalue(), files

    def test_bad_sha_formats_exit_2_before_anything_runs(self):
        for bad in ("", REV[:12], REV[:39], REV + "0", REV.upper(), "main", "refs/heads/main", "origin/main",
                    "v1.0.0", "HEAD", " " + REV, REV + "\n", "g" * 40, "--skip-if-unreachable"):
            with self.subTest(bad=bad):
                rc, runner, _, err, _ = self.go(rev=bad)
                self.assertEqual(rc, 2)
                self.assertEqual(runner.calls, [])
                self.assertIn("40-hex", err)

    def test_kubeconfig_unset_or_empty_exit_2_before_anything_runs(self):
        for env in ({}, {"KUBECONFIG": ""}, {"KUBECONFIG": "  "}):
            with self.subTest(env=env):
                rc, runner, _, err, files = self.go(env=env)
                self.assertEqual(rc, 2)
                self.assertIn("KUBECONFIG is unset or empty", err)
                self.assertEqual(runner.calls, [])
                self.assertEqual(files, [])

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

    def test_identity_unreadable_exit_2_and_drift_not_run(self):
        for kw in ({"context_rc": 1}, {"server_rc": 1}, {"context": ""}, {"server": ""}):
            with self.subTest(kw=kw):
                rc, runner, _, err, files = self.go(**kw)
                self.assertEqual(rc, 2)
                self.assertIn("cannot read the cluster identity", err)
                self.assertEqual(runner.ran("drift"), [])
                self.assertEqual(files, [])

    def test_identity_reads_are_local_config_reads_and_honour_kubectl_env(self):
        rc, runner, *_ = self.go(env={**ENV, "KUBECTL": "/opt/kubectl-1.36"})
        self.assertEqual(rc, 0)
        self.assertEqual(runner.ran("kubectl"), [
            ["/opt/kubectl-1.36", "config", "current-context"],
            ["/opt/kubectl-1.36", "config", "view", "--minify", "-o", "jsonpath={.clusters[0].cluster.server}"]])
        rc, runner, *_ = self.go()
        self.assertEqual({c[0] for c in runner.ran("kubectl")}, {"kubectl"})
        names = [c[0] if c[0] != pf.sys.executable else "drift" for c, _ in runner.calls]
        self.assertLess(max(i for i, c in enumerate(runner.calls) if c[0][1:2] == ["config"]), names.index("drift"))

    def test_drift_exit_1_with_report_is_exit_1(self):
        rc, _, _, err, _ = self.go(drift_rc=1, report=drift_report(unauthorized=2))
        self.assertEqual(rc, 1)
        self.assertIn("unauthorized drift: 2 finding(s)", err)
        self.assertEqual((self.meta["drift_exit"], self.meta["preflight_exit"], self.meta["result"]), (1, 1, "FAIL"))

    def test_drift_exit_1_without_readable_report_is_exit_2(self):
        for kw in ({"write_report": False}, {"raw": "not json"}, {"raw": "[1, 2]"}):
            with self.subTest(kw=kw):
                rc, _, _, err, _ = self.go(drift_rc=1, **kw)
                self.assertEqual(rc, 2)
                self.assertIn("drift script failed without a readable report (not a drift verdict)", err)

    def test_drift_exit_1_with_zero_unauthorized_is_exit_2(self):
        for report in (drift_report(unauthorized=0), {"expected_revision": REV, "summary": {}},
                       drift_report(unauthorized=True)):
            with self.subTest(report=report):
                rc, _, _, err, _ = self.go(drift_rc=1, report=report)
                self.assertEqual(rc, 2)
                self.assertIn("not a drift verdict", err)

    def test_drift_exit_2_is_exit_2(self):
        rc, _, _, err, _ = self.go(drift_rc=2, write_report=False)
        self.assertEqual(rc, 2)
        self.assertIn("unverifiable", err)
        self.assertIn("NOT passed", err)
        self.assertEqual((self.meta["drift_exit"], self.meta["result"]), (2, "FAIL"))

    def test_drift_other_nonzero_is_exit_2(self):
        for code in (3, 127, -9):
            with self.subTest(code=code):
                rc, _, out, _, _ = self.go(drift_rc=code)
                self.assertEqual(rc, 2)
                self.assertNotIn("PREFLIGHT PASS", out)

    def test_untracked_not_checked_is_exit_2(self):
        for report in (drift_report(untracked=False), {"expected_revision": REV, "summary": {"unauthorized": 0}},
                       drift_report(untracked="true")):
            with self.subTest(report=report):
                rc, _, out, err, _ = self.go(report=report)
                self.assertEqual(rc, 2)
                self.assertIn("untracked_checked", err)
                self.assertNotIn("PREFLIGHT PASS", out)

    def test_report_inconsistencies_are_exit_2(self):
        for report in (drift_report(rev="a" * 40), drift_report(unauthorized=1), drift_report(unauthorized=False),
                       drift_report(unauthorized=None), ["not", "an", "object"]):
            with self.subTest(report=report):
                self.assertEqual(self.go(report=report)[0], 2)
        self.assertEqual(self.go(write_report=False)[0], 2)

    def test_certificate_finding_exit_1_and_unverifiable_exit_2(self):
        for cert_rc, expected in ((1, 1), (2, 2), (127, 2), (-9, 2)):
            with self.subTest(cert_rc=cert_rc):
                rc, _, out, _, _ = self.go(cert_rc=cert_rc)
                self.assertEqual(rc, expected)
                self.assertNotIn("PREFLIGHT PASS", out)
                self.assertEqual((self.meta["certificate_check_exit"], self.meta["result"]), (cert_rc, "FAIL"))

    def test_success_prints_evidence_meta_and_passes_exact_args(self):
        rc, runner, out, _, files = self.go()
        self.assertEqual(rc, 0)
        evidence = f"drift-{REV[:12]}-{STAMP}.json"
        self.assertEqual(files, [evidence, evidence + ".meta.json"])
        self.assertIn(f"PREFLIGHT PASS {REV}", out)
        self.assertIn(f"evidence: {Path(self.evidence_dir) / evidence}", out)
        self.assertIn(f"meta: {Path(self.evidence_dir) / evidence}.meta.json", out)
        self.assertEqual(self.meta, {
            "release_rev": REV, "kubeconfig": ENV["KUBECONFIG"], "context": CONTEXT, "server": SERVER,
            "started_utc": "2026-12-20T00:00:00Z", "drift_started_utc": "2026-12-20T00:00:00Z",
            "finished_utc": "2026-12-20T00:00:00Z", "validate": "passed", "drift_exit": 0,
            "drift_report": str(Path(self.evidence_dir) / evidence), "preflight_exit": 0, "result": "PASS",
            "certificate_check_exit": 0,
            "message": "no unauthorized drift; certificates and CA trust passed"})
        self.assertIn(f'"server": "{SERVER}"', out)  # the meta is printed too
        drift = runner.ran("drift")
        self.assertEqual(len(drift), 1)
        self.assertEqual(drift[0][2:], ["--expect-revision", REV, "--out", str(Path(self.evidence_dir) / evidence)])
        self.assertNotIn("--skip-if-unreachable", drift[0])
        order = [c[0] if c[0] != pf.sys.executable else "drift" for c, _ in runner.calls]
        self.assertLess(order.index("make"), order.index("drift"))
        # validate and drift inherit output; git and kubectl config queries capture
        self.assertEqual({cap for c, cap in runner.calls if c[0] in ("git", "kubectl")}, {True})
        self.assertEqual({cap for c, cap in runner.calls if c[0] not in ("git", "kubectl")}, {False})

    def test_relative_out_dir_is_repo_relative(self):
        runner = FakeRunner(write_report=False, drift_rc=2)
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            orig = pf.REPO_ROOT
            pf.REPO_ROOT = Path(d)
            try:
                pf.preflight(REV, "dist/preflight", runner, now=lambda: NOW, env=ENV)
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
            orig = pf.os.environ.get("KUBECONFIG")
            pf.os.environ["KUBECONFIG"] = ENV["KUBECONFIG"]
            try:
                self.assertEqual(pf.main(["--rev", REV, "--out-dir", ""], runner), 1)
                self.assertEqual(pf.main(["--rev", "main"], runner), 2)
            finally:
                if orig is None:
                    del pf.os.environ["KUBECONFIG"]
                else:
                    pf.os.environ["KUBECONFIG"] = orig

    def test_help_text_names_deployed_and_release_sha(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            pf.main(["--help"])
        text = " ".join(out.getvalue().split())
        self.assertIn("before promotion the currently deployed/synced SHA", text)
        self.assertIn("after promotion (once ArgoCD has synced) the release SHA", text)
        self.assertIn("BEFORE promotion: run it on a clean checkout of the currently deployed/synced SHA", pf.__doc__)

    def test_makefile_target_passes_env_not_make_expansion(self):
        text = (ROOT / "Makefile").read_text(encoding="utf-8")
        self.assertIn('\tpython3 scripts/release/preflight.py --rev "$$RELEASE_REV" --out-dir "$$PREFLIGHT_OUT"\n', text)
        self.assertIn("release-preflight", text.splitlines()[2])
        self.assertIn("\tpython3 tests/test_release_preflight.py\n", text)


if __name__ == "__main__":
    unittest.main(verbosity=1)
