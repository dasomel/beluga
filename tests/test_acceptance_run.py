#!/usr/bin/env python3
"""Offline tests for scripts/release/acceptance_run.py (Issue #23, criterion 5). git, kubectl config reads and the
test scripts are faked through injectable runners; no cluster is contacted and no tests/NN-*.sh is executed."""
import contextlib
import copy
import datetime as dt
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("acceptance_run", ROOT / "scripts/release/acceptance_run.py")
ar = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ar)

REV = "0123456789abcdef0123456789abcdef01234567"
NOW = dt.datetime(2026, 12, 20, 0, 0, 0, tzinfo=dt.timezone.utc)
CONTEXT, SERVER = "beluga", "https://192.168.77.10:6443"
BASE_ENV = {"KUBECONFIG": "/tmp/beluga-kubeconfig.yaml", "USER": "tester"}

CATEGORIES = {
    "functional": {"qa_category": "functional", "description": "d"},
    "security": {"qa_category": "security", "description": "d"},
    "data-quality": {"qa_category": "data-quality", "description": "d"},
    "performance": {"qa_category": "performance", "description": "d"},
    "operations": {"qa_category": "operations", "description": "d"},
    "recovery": {"qa_category": "operations", "description": "d"},
}


def entry(vid, category="functional", environment="live", critical=True, opt_in=None, run_all=True):
    e = {"id": vid, "category": category, "scope": "integration", "environment": environment,
         "requirement": "r", "pass_criterion": "exit 0", "evidence": "stdout", "release_critical": critical,
         "invoked_by": ["run-all.sh", "make test"] if run_all else ["manual"]}
    if opt_in is not None:
        e["opt_in"] = opt_in
    return e


def matrix():
    entries = [
        entry("make:release-preflight", "operations", run_all=False),
        entry("make:validate", "operations", "static", run_all=False),
        entry("tests/01-health.sh"),
        entry("tests/02-authz.sh", "security"),
        entry("tests/03-dbt.sh", "data-quality", "live-opt-in", False, "DBT_RUN_ID"),
        entry("tests/04-e2e.sh", "functional", "live-opt-in", False, "PIPELINE_E2E=1"),
        entry("tests/05-restore.sh", "recovery", "live-opt-in", False, "RESTORE_DRILL=1"),
        entry("tests/06-ops.sh", "operations"),
    ]
    order = ["tests/01-health.sh", "tests/02-authz.sh", "tests/03-dbt.sh", "tests/04-e2e.sh",
             "tests/05-restore.sh", "tests/06-ops.sh"]
    return {"categories": copy.deepcopy(CATEGORIES), "verifications": entries}, order


class FakeRunner:
    """git status/rev-parse and kubectl config reads, like tests/test_release_preflight.py."""

    def __init__(self, status="", head=REV, context=CONTEXT, server=SERVER, context_rc=0):
        self.status, self.head, self.context, self.server, self.context_rc = status, head, context, server, context_rc
        self.calls = []

    def __call__(self, cmd, capture):
        self.calls.append(list(cmd))
        if cmd[0] == "git" and "status" in cmd:
            return subprocess.CompletedProcess(cmd, 0, self.status, "")
        if cmd[0] == "git" and "rev-parse" in cmd:
            return subprocess.CompletedProcess(cmd, 0, self.head + "\n", "")
        if cmd[1:3] == ["config", "current-context"]:
            return subprocess.CompletedProcess(cmd, self.context_rc, self.context + "\n", "error: no context")
        if cmd[1:3] == ["config", "view"]:
            return subprocess.CompletedProcess(cmd, 0, self.server, "")
        raise AssertionError(f"unexpected command {cmd}")


class FakeExec:
    """Answers each test script with a scripted exit code (None = timeout) and log text; records calls."""

    def __init__(self, codes=None, logs=None):
        self.codes, self.logs = codes or {}, logs or {}
        self.calls = []

    def __call__(self, cmd, log_path, timeout, env):
        self.calls.append((list(cmd), timeout))
        log_path.write_text(self.logs.get(cmd[1], f"[OK] {cmd[1]}\n"))
        return self.codes.get(cmd[1], 0)

    def ran(self):
        return [c[0][1] for c in self.calls]


DEFAULT = object()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.out = self.dir / "out"

    def tearDown(self):
        self.tmp.cleanup()

    def go(self, rev=REV, env=None, runner=None, execs=None, loader=None, preflight_meta=DEFAULT, **kw):
        """preflight_meta defaults to a matching PASS meta file; pass None to leave it out."""
        self.runner = runner or FakeRunner()
        self.execs = execs or FakeExec()
        self.stdout, self.stderr = io.StringIO(), io.StringIO()
        kw.setdefault("out_dir", str(self.out))
        kw["preflight_meta"] = self.meta() if preflight_meta is DEFAULT else preflight_meta
        with contextlib.redirect_stdout(self.stdout), contextlib.redirect_stderr(self.stderr):
            return ar.acceptance(rev, run=self.runner, exec_test=self.execs, matrix_loader=loader or matrix,
                                 now=lambda: NOW, env=BASE_ENV if env is None else env, **kw)

    def results(self):
        return json.loads((self.out / "results.json").read_text())

    def qa_input(self):
        return json.loads((self.out / "qa-input.json").read_text())

    def by_id(self):
        return {e["id"]: e for e in self.results()["entries"]}

    def meta(self, **overrides):
        data = {"release_rev": REV, "context": CONTEXT, "server": SERVER, "result": "PASS", "preflight_exit": 0,
                "finished_utc": "2026-12-19T23:50:00Z", "drift_report": "dist/preflight/drift-0123456789ab.json"}
        data.update(overrides)
        path = self.dir / "drift.json.meta.json"
        path.write_text(json.dumps(data))
        return str(path)


class PreconditionTests(Base):
    def assert_nothing_ran(self):
        self.assertEqual(self.execs.calls, [])
        self.assertFalse((self.out / "results.json").exists())

    def test_bad_sha_formats_exit_2(self):
        for rev in ("", "main", REV[:12], REV.upper(), REV + "0", "g" * 40):
            with self.subTest(rev=rev):
                self.assertEqual(self.go(rev=rev), 2)
                self.assert_nothing_ran()

    def test_kubeconfig_unset_or_empty_exit_2(self):
        for env in ({}, {"KUBECONFIG": ""}, {"KUBECONFIG": "  "}):
            with self.subTest(env=env):
                self.assertEqual(self.go(env=env), 2)
                self.assert_nothing_ran()
                self.assertEqual(self.runner.calls, [])

    def test_dirty_tree_exit_2(self):
        for status in (" M Makefile\n", "?? scratch.txt\n"):
            with self.subTest(status=status):
                self.assertEqual(self.go(runner=FakeRunner(status=status)), 2)
                self.assert_nothing_ran()
                self.assertIn("not clean", self.stderr.getvalue())

    def test_head_mismatch_exit_2(self):
        self.assertEqual(self.go(runner=FakeRunner(head="f" * 40)), 2)
        self.assert_nothing_ran()

    def test_bad_timeout_exit_2(self):
        for timeout in (0, -5, 1.5, True):
            with self.subTest(timeout=timeout):
                self.assertEqual(self.go(timeout=timeout), 2)
                self.assert_nothing_ran()

    def test_unreadable_or_inconsistent_matrix_exit_2(self):
        def broken():
            raise ar.Unverifiable("cannot read the release verification matrix: boom")

        def extra_run_all():
            data, order = matrix()
            return data, order + ["tests/07-new.sh"]

        def no_qa_category():
            data, order = matrix()
            data["categories"]["functional"]["qa_category"] = "nope"
            return data, order

        def no_preflight_entry():
            data, order = matrix()
            data["verifications"] = [e for e in data["verifications"] if e["id"] != "make:release-preflight"]
            return data, order

        for loader in (broken, extra_run_all, no_qa_category, no_preflight_entry):
            with self.subTest(loader=loader.__name__):
                self.assertEqual(self.go(loader=loader), 2)
                self.assert_nothing_ran()

    def test_identity_unreadable_exit_2(self):
        self.assertEqual(self.go(runner=FakeRunner(context_rc=1)), 2)
        self.assert_nothing_ran()

    def test_non_empty_output_directory_exit_2(self):
        self.out.mkdir()
        (self.out / "old.log").write_text("x")
        self.assertEqual(self.go(), 2)
        self.assertEqual(self.execs.calls, [])

    def test_real_matrix_loads_and_matches_run_all(self):
        data, order = ar.default_matrix_loader()
        selected = ar.select_entries(data, order)
        self.assertEqual([e["id"] for e in selected], order)
        self.assertEqual(order[0], "tests/01-cluster-health.sh")
        flags = {e["id"]: e.get("opt_in") for e in selected if e["environment"] == "live-opt-in"}
        self.assertEqual(flags.get("tests/27-dbt-medallion.sh"), "DBT_RUN_ID")
        for e in selected:
            self.assertIn(e["qa_category"], ar.qa.REQUIRED_CATEGORIES)
        self.assertEqual(ar.matrix_entry(data, "make:release-preflight")["qa_category"], "operations")


class RunTests(Base):
    def test_all_pass_runs_in_order_with_bash_and_records_evidence(self):
        self.assertEqual(self.go(), 0)
        self.assertEqual(self.execs.ran(), ["tests/01-health.sh", "tests/02-authz.sh", "tests/06-ops.sh"])
        for cmd, timeout in self.execs.calls:
            self.assertEqual(cmd[0], "bash")
            self.assertEqual(timeout, ar.DEFAULT_TIMEOUT)
        r = self.results()
        self.assertTrue(r["complete"])
        self.assertTrue(r["tree_clean_after"])
        self.assertEqual((r["release_rev"], r["context"], r["server"]), (REV, CONTEXT, SERVER))
        self.assertEqual(r["kubeconfig"], BASE_ENV["KUBECONFIG"])
        self.assertEqual(r["owner"], "tester")
        self.assertEqual(r["environment"], f"kube-context {CONTEXT} ({SERVER})")
        e = self.by_id()["tests/01-health.sh"]
        self.assertEqual((e["result"], e["exit"], e["log"]), ("pass", 0, "logs/01-health.log"))
        self.assertEqual(e["started_utc"], "2026-12-20T00:00:00Z")
        self.assertEqual(e["duration_seconds"], 0.0)
        self.assertEqual(e["qa_category"], "functional")

    def test_run_continues_past_a_failure_and_critical_failure_exits_1(self):
        self.assertEqual(self.go(execs=FakeExec(codes={"tests/01-health.sh": 1})), 1)
        self.assertEqual(self.execs.ran(), ["tests/01-health.sh", "tests/02-authz.sh", "tests/06-ops.sh"])
        ids = self.by_id()
        self.assertEqual((ids["tests/01-health.sh"]["result"], ids["tests/01-health.sh"]["exit"]), ("fail", 1))
        self.assertEqual(ids["tests/02-authz.sh"]["result"], "pass")
        self.assertIn("ACCEPTANCE EXECUTION FAIL (exit 1)", self.stdout.getvalue())
        self.assertIn("FAIL tests/01-health.sh (release-critical)", self.stdout.getvalue())

    def test_timeout_counts_as_fail(self):
        self.assertEqual(self.go(execs=FakeExec(codes={"tests/02-authz.sh": None}), timeout=60), 1)
        e = self.by_id()["tests/02-authz.sh"]
        self.assertEqual((e["result"], e["exit"], e["timed_out"]), ("fail", None, True))
        self.assertIn("timed out after 60s", e["reason"])
        self.assertEqual(self.execs.calls[0][1], 60)
        self.assertEqual(self.results()["timeout_seconds"], 60)

    def test_opt_in_entries_not_run_when_flags_unset(self):
        env = dict(BASE_ENV, PIPELINE_E2E="yes", RESTORE_DRILL="", DBT_RUN_ID="")
        self.assertEqual(self.go(env=env), 0)
        ids = self.by_id()
        for vid in ("tests/03-dbt.sh", "tests/04-e2e.sh", "tests/05-restore.sh"):
            self.assertEqual((ids[vid]["result"], ids[vid]["reason"]), ("not-run", ar.NOT_RUN_OPT_IN))
            self.assertIsNone(ids[vid]["exit"])
            self.assertNotIn(vid, self.execs.ran())
        names = [c["name"] for c in self.qa_input()["checks"]]
        for vid in ("tests/03-dbt.sh", "tests/04-e2e.sh", "tests/05-restore.sh"):
            self.assertNotIn(vid, names)
        self.assertIn("make:release-preflight", names)
        self.assertIn("NOT-RUN tests/03-dbt.sh", self.stdout.getvalue())

    def test_opt_in_entries_run_when_flags_set_exactly(self):
        env = dict(BASE_ENV, DBT_RUN_ID="manual__2026-12-20", PIPELINE_E2E="1", RESTORE_DRILL="1")
        execs = FakeExec(codes={"tests/05-restore.sh": 3})
        self.assertEqual(self.go(env=env, execs=execs), 0, "a non-critical failure does not fail execution")
        self.assertEqual(self.execs.ran(), ["tests/01-health.sh", "tests/02-authz.sh", "tests/03-dbt.sh",
                                            "tests/04-e2e.sh", "tests/05-restore.sh", "tests/06-ops.sh"])
        checks = {c["name"]: c for c in self.qa_input()["checks"]}
        self.assertEqual(checks["tests/03-dbt.sh"]["category"], "data-quality")
        self.assertEqual(checks["tests/05-restore.sh"]["category"], "operations", "recovery maps via qa_category")
        self.assertEqual(checks["tests/05-restore.sh"]["result"], "fail")
        self.assertIn("Readiness: **NOT READY**", (self.out / "qa-report.md").read_text())

    def test_opt_in_flag_semantics(self):
        self.assertTrue(ar.opt_in_set("DBT_RUN_ID", {"DBT_RUN_ID": "x"}))
        self.assertFalse(ar.opt_in_set("DBT_RUN_ID", {"DBT_RUN_ID": ""}))
        self.assertFalse(ar.opt_in_set("DBT_RUN_ID", {}))
        self.assertTrue(ar.opt_in_set("PIPELINE_E2E=1", {"PIPELINE_E2E": "1"}))
        for value in ("true", "yes", "01", " 1", ""):
            self.assertFalse(ar.opt_in_set("PIPELINE_E2E=1", {"PIPELINE_E2E": value}), value)

    def test_skip_lines_are_information_only(self):
        logs = {"tests/01-health.sh": "\x1b[33m[WARN] SKIP: no TLS listener\x1b[0m\n",
                "tests/02-authz.sh": "SKIP_ARGOCD_SSO_LOGIN=1 not set\n"}
        self.assertEqual(self.go(execs=FakeExec(logs=logs)), 0)
        ids = self.by_id()
        self.assertTrue(ids["tests/01-health.sh"]["skip_seen"])
        self.assertEqual(ids["tests/01-health.sh"]["result"], "pass")
        self.assertFalse(ids["tests/02-authz.sh"]["skip_seen"])
        checks = {c["name"]: c for c in self.qa_input()["checks"]}
        self.assertTrue(checks["tests/01-health.sh"]["evidence"].endswith(
            " (SKIP lines present: verify the skip was allowed by the matrix pass criterion)"))
        self.assertEqual(checks["tests/01-health.sh"]["result"], "pass")
        self.assertNotIn("SKIP", checks["tests/02-authz.sh"]["evidence"])

    def test_evidence_carries_log_sha256(self):
        logs = {"tests/01-health.sh": "hello evidence\n"}
        self.go(execs=FakeExec(logs=logs))
        digest = hashlib.sha256(b"hello evidence\n").hexdigest()
        self.assertEqual(self.by_id()["tests/01-health.sh"]["log_sha256"], digest)
        check = {c["name"]: c for c in self.qa_input()["checks"]}["tests/01-health.sh"]
        self.assertEqual(check["evidence"], f"logs/01-health.log sha256:{digest}")
        self.assertEqual(hashlib.sha256((self.out / "logs/01-health.log").read_bytes()).hexdigest(), digest)

    def test_qa_input_is_valid_for_the_generator_and_not_ready_without_performance(self):
        self.go(owner="release-owner", environment="vagrant 4-node")
        data = self.qa_input()
        self.assertEqual(data["report"], {"name": f"acceptance-{REV[:12]}", "type": "release", "commit": REV,
                                          "report_date": "2026-12-20", "environment": "vagrant 4-node",
                                          "owner": "release-owner"})
        self.assertNotIn("findings", data)
        for check in data["checks"]:
            self.assertEqual(check["phase"], "release-acceptance")
            self.assertEqual(check["owner"], "release-owner")
            self.assertIn(check["result"], ("pass", "fail"))
            self.assertNotIn("approval", check)
        _, _, missing, ready = ar.qa.validate_input(copy.deepcopy(data))
        self.assertEqual(missing, ["data-quality", "performance"])
        self.assertFalse(ready)
        report = (self.out / "qa-report.md").read_text()
        self.assertEqual(report, ar.qa.render_report(copy.deepcopy(data)))
        self.assertIn("Missing categories: data-quality, performance", report)
        out = self.stdout.getvalue()
        self.assertIn("READINESS (generator verdict): NOT READY", out)
        self.assertIn("missing categories (no executed check): data-quality, performance", out)
        self.assertIn("ACCEPTANCE EXECUTION PASS (exit 0)", out)

    def test_tree_changed_during_run_is_recorded(self):
        class Dirtying(FakeRunner):
            def __call__(self, cmd, capture):
                if cmd[0] == "git" and "status" in cmd and sum("status" in c for c in self.calls) >= 1:
                    self.calls.append(list(cmd))
                    return subprocess.CompletedProcess(cmd, 0, "?? junk\n", "")
                return super().__call__(cmd, capture)

        self.assertEqual(self.go(runner=Dirtying()), 0)
        self.assertFalse(self.results()["tree_clean_after"])
        self.assertIn("tree changed during the run", self.stderr.getvalue())

    def test_default_output_directory_is_under_dist_acceptance(self):
        orig = ar.REPO_ROOT
        ar.REPO_ROOT = self.dir
        try:
            self.assertEqual(self.go(out_dir=None), 0)
        finally:
            ar.REPO_ROOT = orig
        self.assertTrue((self.dir / "dist/acceptance" / f"{REV[:12]}-20261220T000000Z" / "results.json").is_file())


class PreflightMetaTests(Base):
    def test_not_given_with_everything_else_passing_is_a_fail_check_and_exit_1(self):
        self.assertEqual(self.go(preflight_meta=None), 1)
        self.assertEqual(len(self.execs.calls), 3, "the tests still run")
        e = self.by_id()["make:release-preflight"]
        self.assertEqual((e["result"], e["reason"]), ("not-run", ar.NOT_RUN_PREFLIGHT))
        self.assertIsNone(self.results()["preflight_meta"])
        check = {c["name"]: c for c in self.qa_input()["checks"]}["make:release-preflight"]
        self.assertEqual((check["category"], check["result"]), ("operations", "fail"))
        self.assertIn("PREFLIGHT_META not supplied", check["evidence"])
        self.assertIn("release-critical entry not executed", check["evidence"])
        self.assertIn("Readiness: **NOT READY**", (self.out / "qa-report.md").read_text())
        out = self.stdout.getvalue()
        self.assertIn("NOT-RUN make:release-preflight (release-critical)", out)
        self.assertIn("ACCEPTANCE EXECUTION FAIL (exit 1): a release-critical entry failed or was not run", out)

    def test_pass_records_finished_utc_and_drift_report(self):
        path = self.meta()
        self.assertEqual(self.go(preflight_meta=path), 0)
        e = self.by_id()["make:release-preflight"]
        digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        self.assertEqual((e["result"], e["exit"], e["log"], e["log_sha256"]), ("pass", 0, path, digest))
        self.assertEqual(e["finished_utc"], "2026-12-19T23:50:00Z")
        meta = self.results()["preflight_meta"]
        self.assertEqual(meta["finished_utc"], "2026-12-19T23:50:00Z")
        self.assertEqual(meta["drift_report"], "dist/preflight/drift-0123456789ab.json")
        self.assertEqual((meta["path"], meta["sha256"], meta["result"]), (path, digest, "PASS"))
        check = {c["name"]: c for c in self.qa_input()["checks"]}["make:release-preflight"]
        self.assertEqual((check["category"], check["result"]), ("operations", "pass"))
        self.assertEqual(check["evidence"], f"{path} sha256:{digest} (preflight finished 2026-12-19T23:50:00Z, "
                                            "drift report dist/preflight/drift-0123456789ab.json)")

    def test_mismatches_fail_and_exit_1(self):
        for field, value in (("release_rev", "f" * 40), ("context", "other"), ("server", "https://x:6443"),
                             ("result", "FAIL")):
            with self.subTest(field=field):
                self.out = self.dir / f"out-{field}"
                self.assertEqual(self.go(preflight_meta=self.meta(**{field: value})), 1)
                e = self.by_id()["make:release-preflight"]
                self.assertEqual(e["result"], "fail")
                self.assertIn(field, e["reason"])
                self.assertEqual(len(self.execs.calls), 3, "the tests still run")

    def test_missing_or_unreadable_exit_2(self):
        bad = self.dir / "bad.json"
        bad.write_text("{not json")
        arr = self.dir / "arr.json"
        arr.write_text("[]")
        for path in (str(self.dir / "missing.json"), str(bad), str(arr)):
            with self.subTest(path=path):
                self.assertEqual(self.go(preflight_meta=path), 2)
                self.assertEqual(self.execs.calls, [])


class FromResultsBase(Base):
    def recorded(self, **kw):
        self.assertIn(self.go(**kw), (0, 1))
        return self.out / "results.json"

    def rerender(self, path, out_dir=None):
        self.stdout, self.stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(self.stdout), contextlib.redirect_stderr(self.stderr):
            return ar.from_results(str(path), str(out_dir) if out_dir else None, matrix_loader=matrix)

    def write_mutated(self, mutate):
        path = self.recorded()
        data = json.loads(path.read_text())
        mutate(data)
        path.write_text(json.dumps(data))
        return path


class FromResultsTests(FromResultsBase):
    def test_round_trip_is_identical(self):
        path = self.recorded(execs=FakeExec(codes={"tests/02-authz.sh": 2}, logs={"tests/01-health.sh": "SKIP x\n"}))
        qa_input = (self.out / "qa-input.json").read_text()
        report = (self.out / "qa-report.md").read_text()
        other = self.dir / "rerender"
        self.assertEqual(self.rerender(path, other), 1)
        self.assertEqual((other / "qa-input.json").read_text(), qa_input)
        self.assertEqual((other / "qa-report.md").read_text(), report)
        self.assertEqual(self.rerender(path), 1)

    def test_round_trip_without_preflight_meta_keeps_the_fail_check(self):
        path = self.recorded(preflight_meta=None)
        report = (self.out / "qa-report.md").read_text()
        other = self.dir / "rerender"
        self.assertEqual(self.rerender(path, other), 1)
        self.assertEqual((other / "qa-report.md").read_text(), report)
        self.assertIn("PREFLIGHT_META not supplied", report)

    def test_malformed_inputs_exit_2(self):
        def entry_of(d, vid):
            return next(e for e in d["entries"] if e["id"] == vid)

        cases = {
            "unknown key": lambda d: d.update(extra=1),
            "missing key": lambda d: d.pop("owner"),
            "incomplete": lambda d: d.update(complete=False),
            "bad schema": lambda d: d.update(schema="v0"),
            "bad rev": lambda d: d.update(release_rev="main"),
            "empty entries": lambda d: d.update(entries=[]),
            "bad result": lambda d: entry_of(d, "tests/01-health.sh").update(result="skipped"),
            "pass with nonzero exit": lambda d: entry_of(d, "tests/01-health.sh").update(exit=1),
            "fail with zero exit": lambda d: entry_of(d, "tests/01-health.sh").update(result="fail"),
            "bad qa category": lambda d: entry_of(d, "tests/01-health.sh").update(qa_category="recovery"),
            "bad sha": lambda d: entry_of(d, "tests/01-health.sh").update(log_sha256="abc"),
            "tampered sha": lambda d: entry_of(d, "tests/01-health.sh").update(log_sha256="0" * 64),
            "not-run with exit": lambda d: entry_of(d, "tests/03-dbt.sh").update(exit=0),
            "duplicate id": lambda d: d["entries"].append(copy.deepcopy(d["entries"][-1])),
            "bool exit": lambda d: entry_of(d, "tests/01-health.sh").update(exit=False),
            # L2: consistency with the stored preflight meta and with the matrix
            "meta context differs": lambda d: d["preflight_meta"].update(context="other"),
            "meta rev differs": lambda d: d["preflight_meta"].update(release_rev="f" * 40),
            "meta result differs": lambda d: d["preflight_meta"].update(result="FAIL"),
            "meta missing": lambda d: d.update(preflight_meta=None),
            "meta extra field": lambda d: d["preflight_meta"].update(extra=1),
            "meta path differs": lambda d: d["preflight_meta"].update(path="/elsewhere.json"),
            "release_critical flipped": lambda d: entry_of(d, "tests/01-health.sh").update(release_critical=False),
            "category differs": lambda d: entry_of(d, "tests/02-authz.sh").update(category="functional"),
            "entry dropped": lambda d: d.update(entries=[e for e in d["entries"] if e["id"] != "tests/06-ops.sh"]),
            "entries reordered": lambda d: d["entries"].insert(1, d["entries"].pop(2)),
            "preflight entry dropped": lambda d: d.update(
                entries=[e for e in d["entries"] if e["id"] != "make:release-preflight"]),
            "live entry not-run": lambda d: entry_of(d, "tests/06-ops.sh").update(
                result="not-run", reason=ar.NOT_RUN_OPT_IN, exit=None, started_utc=None, finished_utc=None,
                duration_seconds=None, log=None, log_sha256=None),
        }
        for name, mutate in cases.items():
            with self.subTest(case=name):
                self.out = self.dir / name.replace(" ", "-")
                path = self.write_mutated(mutate)
                (self.out / "qa-input.json").unlink()
                self.assertEqual(self.rerender(path), 2)
                self.assertFalse((self.out / "qa-input.json").exists())
                self.assertIn("ACCEPTANCE UNVERIFIABLE (exit 2)", self.stderr.getvalue())

    def test_unreadable_or_missing_log_exit_2(self):
        path = self.recorded()
        (self.out / "logs/01-health.log").write_text("changed after the run\n")
        self.assertEqual(self.rerender(path), 2)
        self.assertIn("sha256", self.stderr.getvalue())
        (self.out / "logs/01-health.log").unlink()
        self.assertEqual(self.rerender(path), 2)
        for raw in ("{not json", "[]"):
            path.write_text(raw)
            self.assertEqual(self.rerender(path), 2)
        self.assertEqual(self.rerender(self.dir / "nope.json"), 2)

    def test_unknown_schema_is_rejected_clearly(self):
        for schema in ("beluga-acceptance-results/v3", "beluga-acceptance-results/v0", 2):
            with self.subTest(schema=schema):
                self.out = self.dir / f"schema-{schema}".replace("/", "-")
                path = self.write_mutated(lambda d: d.update(schema=schema))
                self.assertEqual(self.rerender(path), 2)
                self.assertIn(f"unknown schema {schema!r}", self.stderr.getvalue())

    def test_from_results_rejects_run_options(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
            ar.main(["--from-results", "x.json", "--owner", "me"])
        self.assertEqual(cm.exception.code, 2)


class PreflightMetaFileTests(FromResultsBase):
    """--from-results re-checks the preflight against the meta file itself (schema v2, review Low 1/3)."""

    def drift_report(self, text="drift report\n"):
        report = self.dir / "drift-report.json"
        report.write_text(text)
        return str(report)

    def recorded_with_drift(self):
        report = self.drift_report()
        path = self.recorded(preflight_meta=self.meta(drift_report=report))
        return path, Path(report)

    def check(self):
        return {c["name"]: c for c in json.loads((self.out / "qa-input.json").read_text())["checks"]}[
            "make:release-preflight"]

    def test_v2_records_meta_and_drift_report_hashes_and_round_trips(self):
        path, report = self.recorded_with_drift()
        r = json.loads(path.read_text())
        self.assertEqual(r["schema"], "beluga-acceptance-results/v2")
        meta = r["preflight_meta"]
        self.assertEqual(meta["sha256"], hashlib.sha256(Path(meta["path"]).read_bytes()).hexdigest())
        self.assertEqual(meta["drift_report_sha256"], hashlib.sha256(report.read_bytes()).hexdigest())
        qa_input = (self.out / "qa-input.json").read_text()
        other = self.dir / "rerender"
        self.assertEqual(self.rerender(path, other), 0)
        self.assertEqual((other / "qa-input.json").read_text(), qa_input, "verified from the file: no note")
        self.assertIn("preflight meta and drift report verified from", self.stdout.getvalue())
        self.assertNotIn("stored fields only", self.stdout.getvalue())

    def test_drift_report_hash_absent_when_the_file_is_missing(self):
        path = self.recorded()  # the default meta names a drift report that does not exist
        self.assertIsNone(json.loads(path.read_text())["preflight_meta"]["drift_report_sha256"])
        self.assertEqual(self.rerender(path), 0)
        self.assertIn("no drift report sha256 recorded", self.stdout.getvalue())

    def test_meta_file_tampered_fails_closed(self):
        path = self.recorded()
        meta_path = Path(json.loads(path.read_text())["preflight_meta"]["path"])
        meta_path.write_text(meta_path.read_text() + " ")
        self.assertEqual(self.rerender(path), 2)
        self.assertIn("the meta file changed after the run", self.stderr.getvalue())

    def test_drift_report_tampered_fails_closed(self):
        path, report = self.recorded_with_drift()
        report.write_text("edited\n")
        self.assertEqual(self.rerender(path), 2)
        err = self.stderr.getvalue()
        self.assertIn("drift report", err)
        self.assertIn("sha256 mismatch", err)
        self.assertNotIn(hashlib.sha256(b"edited\n").hexdigest(), err, "no hash of the file now at the path")

    def test_drift_report_recorded_but_missing_is_marked(self):
        path, report = self.recorded_with_drift()
        report.unlink()
        other = self.dir / "rerender"
        self.assertEqual(self.rerender(path, other), 0)
        self.assertIn(ar.DRIFT_MISSING_NOTE, self.stdout.getvalue())
        evidence = json.loads((other / "qa-input.json").read_text())["checks"][0]["evidence"]
        self.assertTrue(evidence.endswith(" [drift report not available, not re-checked]"), evidence)
        self.assertNotIn("stored fields only", evidence)
        self.assertIn(ar.DRIFT_MISSING_NOTE, (other / "qa-report.md").read_text())

    def point_meta_at(self, path, target):
        data = json.loads(path.read_text())
        data["preflight_meta"]["path"] = str(target)
        next(e for e in data["entries"] if e["id"] == "make:release-preflight")["log"] = str(target)
        path.write_text(json.dumps(data))

    def test_meta_path_that_is_a_directory_fails_closed(self):
        path = self.recorded()
        target = self.dir / "a-directory"
        target.mkdir()
        self.point_meta_at(path, target)
        self.assertEqual(self.rerender(path), 2)
        self.assertIn("not a regular file", self.stderr.getvalue())
        self.assertNotIn("stored fields only", self.stdout.getvalue())

    def rerender_in_subprocess(self, path):
        """--from-results in a child with a timeout, so a read that blocks fails the test instead of hanging it."""
        code = ("import importlib.util, sys\n"
                f"spec = importlib.util.spec_from_file_location('t', {str(Path(__file__).resolve())!r})\n"
                "t = importlib.util.module_from_spec(spec); spec.loader.exec_module(t)\n"
                f"sys.exit(t.ar.from_results({str(path)!r}, matrix_loader=t.matrix))\n")
        return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs os.mkfifo")
    def test_fifo_paths_fail_closed_without_hanging(self):
        def meta_fifo(path):
            fifo = self.dir / "meta.fifo"
            os.mkfifo(fifo)
            self.point_meta_at(path, fifo)

        def drift_fifo(path):
            report = Path(json.loads(path.read_text())["preflight_meta"]["drift_report"])
            report.unlink()
            os.mkfifo(report)

        def log_fifo(path):
            log = path.parent / "logs/01-health.log"
            log.unlink()
            os.mkfifo(log)

        for name, swap in (("meta", meta_fifo), ("drift", drift_fifo), ("log", log_fifo)):
            with self.subTest(fifo=name):
                self.dir = Path(tempfile.mkdtemp(dir=self.tmp.name))
                self.out = self.dir / "out"
                path, _ = self.recorded_with_drift()
                swap(path)
                proc = self.rerender_in_subprocess(path)
                self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
                self.assertIn("not a regular file", proc.stderr)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs os.mkfifo")
    def test_preflight_meta_fifo_in_run_mode_exits_2(self):
        fifo = self.dir / "meta.fifo"
        os.mkfifo(fifo)
        self.assertEqual(self.go(preflight_meta=str(fifo)), 2)
        self.assertIn("not a regular file", self.stderr.getvalue())
        self.assertEqual(self.execs.calls, [])

    def rewrite_consistently(self, path, **meta_overrides):
        """Swap in a meta file with a bad verdict, and edit results.json so every stored field (hash, result,
        reason, preflight_meta) still agrees with itself: only the file can show the bad verdict."""
        data = json.loads(path.read_text())
        stored = data["preflight_meta"]
        meta_path = Path(stored["path"])
        meta = json.loads(meta_path.read_text())
        meta.update(meta_overrides)
        meta_path.write_text(json.dumps(meta))
        stored["sha256"] = hashlib.sha256(meta_path.read_bytes()).hexdigest()
        pf = next(e for e in data["entries"] if e["id"] == "make:release-preflight")
        pf["log_sha256"] = stored["sha256"]
        path.write_text(json.dumps(data))

    def test_meta_file_with_a_bad_verdict_fails_closed(self):
        for field, value in (("release_rev", "f" * 40), ("result", "FAIL"), ("server", "https://x:6443")):
            with self.subTest(field=field):
                self.out = self.dir / f"bad-{field}"
                path = self.recorded()
                self.rewrite_consistently(path, **{field: value})
                self.assertEqual(self.rerender(path), 2)
                self.assertIn(f"preflight_meta.{field}", self.stderr.getvalue())

    def test_verdict_rederived_from_the_file_not_the_stored_fields(self):
        path = self.recorded()
        # the file says FAIL; results.json is edited so its stored fields claim a PASS recorded from that file
        self.rewrite_consistently(path, result="FAIL")
        data = json.loads(path.read_text())
        orig = ar.META_COPIED
        ar.META_COPIED = tuple(k for k in orig if k != "result")  # isolate the verdict re-derivation
        try:
            self.assertEqual(self.rerender(path), 2)
        finally:
            ar.META_COPIED = orig
        self.assertEqual(data["preflight_meta"]["result"], "PASS")
        self.assertIn("re-derived from the meta file", self.stderr.getvalue())

    def test_meta_file_missing_is_marked_stored_fields_only(self):
        path = self.recorded()
        Path(json.loads(path.read_text())["preflight_meta"]["path"]).unlink()
        other = self.dir / "rerender"
        self.assertEqual(self.rerender(path, other), 0)
        self.assertIn(ar.STORED_ONLY_NOTE, self.stdout.getvalue())
        check = self.check()
        self.assertEqual(check["result"], "pass")
        self.assertIn("preflight verified from stored fields only (meta file not available)",
                      json.loads((other / "qa-input.json").read_text())["checks"][0]["evidence"])
        self.assertIn("stored fields only", (other / "qa-report.md").read_text())

    def test_meta_file_missing_still_checks_the_stored_fields(self):
        path = self.write_mutated(lambda d: d["preflight_meta"].update(context="other"))
        Path(json.loads(path.read_text())["preflight_meta"]["path"]).unlink()
        self.assertEqual(self.rerender(path), 2)

    def as_v1(self, path):
        data = json.loads(path.read_text())
        data["schema"] = "beluga-acceptance-results/v1"
        del data["preflight_meta"]["drift_report_sha256"]
        path.write_text(json.dumps(data))

    def test_v1_results_are_accepted_and_marked_when_the_meta_file_is_gone(self):
        path = self.recorded()
        self.as_v1(path)
        Path(json.loads(path.read_text())["preflight_meta"]["path"]).unlink()
        other = self.dir / "rerender"
        self.assertEqual(self.rerender(path, other), 0)
        out = self.stdout.getvalue()
        self.assertIn("schema beluga-acceptance-results/v1", out)
        self.assertIn(ar.STORED_ONLY_NOTE, json.loads((other / "qa-input.json").read_text())["checks"][0]["evidence"])

    def test_v1_results_with_the_meta_file_present_are_verified_from_it(self):
        path = self.recorded()
        qa_input = (self.out / "qa-input.json").read_text()
        self.as_v1(path)
        other = self.dir / "rerender"
        self.assertEqual(self.rerender(path, other), 0)
        self.assertEqual((other / "qa-input.json").read_text(), qa_input)
        self.assertIn("no drift report sha256 recorded", self.stdout.getvalue())

    def test_v1_needs_v1_fields_and_v2_needs_v2_fields(self):
        path = self.write_mutated(lambda d: d.update(schema="beluga-acceptance-results/v1"))
        self.assertEqual(self.rerender(path), 2, "v1 with the v2-only drift_report_sha256 field")
        self.out = self.dir / "v2-without"
        path = self.write_mutated(lambda d: d["preflight_meta"].pop("drift_report_sha256"))
        self.assertEqual(self.rerender(path), 2, "v2 without drift_report_sha256")
        self.out = self.dir / "bad-drift-sha"
        path = self.write_mutated(lambda d: d["preflight_meta"].update(drift_report_sha256="abc"))
        self.assertEqual(self.rerender(path), 2)


class DefaultExecutorTests(unittest.TestCase):
    """The real executor on throwaway `bash -c` commands (no tests/NN-*.sh)."""

    def test_exit_code_and_combined_output(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "x.log"
            code = ar.default_exec_test(["bash", "-c", "echo out; echo err >&2; exit 3"], log, 30, {"PATH": "/usr/bin:/bin"})
            self.assertEqual(code, 3)
            self.assertEqual(sorted(log.read_text().split()), ["err", "out"])

    def test_timeout_kills_the_process_group_and_returns_none(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "x.log"
            code = ar.default_exec_test(["bash", "-c", "echo started; sleep 30 & wait"], log, 1, {"PATH": "/usr/bin:/bin"})
            self.assertIsNone(code)
            text = log.read_text()
            self.assertIn("started", text)
            self.assertIn("killed after timeout 1s", text)

    @staticmethod
    def wait_dead(pid, seconds=5.0):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            except PermissionError:
                return False
            time.sleep(0.05)
        return False

    def test_leftover_grandchild_is_killed_after_a_normal_exit(self):
        with tempfile.TemporaryDirectory() as d:
            log, pidfile = Path(d) / "x.log", Path(d) / "pid"
            code = ar.default_exec_test(["bash", "-c", f'sleep 60 & echo $! > "{pidfile}"; echo done; exit 0'],
                                        log, 30, {"PATH": "/usr/bin:/bin"})
            self.assertEqual(code, 0)
            pid = int(pidfile.read_text())
            self.assertTrue(self.wait_dead(pid), f"grandchild {pid} still alive")
            text = log.read_text()
            self.assertTrue(text.startswith("done\n"), text)
            self.assertIn("killed processes left in the test's process group", text)

    def test_timeout_sigkills_the_group_even_after_the_leader_exited(self):
        orig = ar.KILL_GRACE
        ar.KILL_GRACE = 1
        try:
            with tempfile.TemporaryDirectory() as d:
                log, pidfile = Path(d) / "x.log", Path(d) / "pid"
                # the grandchild ignores SIGTERM; the leader dies on SIGTERM, so only the group SIGKILL ends it
                script = f'(trap "" TERM; exec sleep 60) & echo $! > "{pidfile}"; echo started; wait'
                code = ar.default_exec_test(["bash", "-c", script], log, 1, {"PATH": "/usr/bin:/bin"})
                self.assertIsNone(code)
                pid = int(pidfile.read_text())
                self.assertTrue(self.wait_dead(pid), f"TERM-ignoring grandchild {pid} still alive")
                text = log.read_text()
                self.assertTrue(text.startswith("started\n"), text)
                self.assertIn("killed after timeout 1s (SIGKILL sent to the process group)", text)
        finally:
            ar.KILL_GRACE = orig

    def test_missing_interpreter_is_a_failure_not_a_crash(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "x.log"
            self.assertEqual(ar.default_exec_test(["/nonexistent/bash"], log, 5, {}), 127)
            self.assertIn("cannot start", log.read_text())


class CliAndRepoTests(unittest.TestCase):
    def test_rev_and_from_results_are_exclusive_and_one_is_required(self):
        for argv in ([], ["--rev", REV, "--from-results", "x"], ["--rev", REV, "--skip"]):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as cm:
                    ar.main(argv, run=FakeRunner(), exec_test=FakeExec())
                self.assertEqual(cm.exception.code, 2)

    def test_help_says_omitting_preflight_meta_always_exits_1(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as cm:
            ar.main(["--help"])
        self.assertEqual(cm.exception.code, 0)
        text = " ".join(out.getvalue().split())
        self.assertIn("Without --preflight-meta (PREFLIGHT_META) the exit is always 1", text)
        self.assertIn("omitting it always gives exit 1", text)
        self.assertIn("Omitting PREFLIGHT_META always ends in exit 1", ar.__doc__)
        makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
        help_line = next(line for line in makefile.splitlines() if "make acceptance-report" in line and "@echo" in line)
        self.assertIn("PREFLIGHT_META", help_line, "make help line for acceptance-report")
        self.assertIn("exit 1", help_line)
        for doc in ("docs/quality-assurance-en.md", "docs/release-verification-matrix.md"):
            self.assertIn("always exits 1", (ROOT / doc).read_text(encoding="utf-8"), doc)
        for doc in ("docs/quality-assurance-ko.md", "docs/release-verification-matrix-ko.md"):
            self.assertIn("항상 exit 1", (ROOT / doc).read_text(encoding="utf-8"), doc)

    def test_bad_timeout_string_exit_2(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(ar.main(["--rev", REV, "--timeout", "10m"], run=FakeRunner(), exec_test=FakeExec()), 2)

    def test_makefile_recipe_reads_variables_from_the_environment(self):
        text = (ROOT / "Makefile").read_text(encoding="utf-8")
        recipe = ('\tpython3 scripts/release/acceptance_run.py --rev "$$RELEASE_REV" --out-dir "$$ACCEPTANCE_OUT" '
                  '--owner "$$ACCEPTANCE_OWNER" --environment "$$ACCEPTANCE_ENV" --preflight-meta "$$PREFLIGHT_META" '
                  '--timeout "$$ACCEPTANCE_TIMEOUT"\n')
        self.assertIn("\nacceptance-report:\n" + recipe, text)
        for var in ("RELEASE_REV", "ACCEPTANCE_OUT", "ACCEPTANCE_OWNER", "ACCEPTANCE_ENV", "PREFLIGHT_META",
                    "ACCEPTANCE_TIMEOUT"):
            self.assertNotIn(f"$({var})", text)
            self.assertNotIn(f"${{{var}}}", text)
        self.assertIn("acceptance-report", text.splitlines()[2], ".PHONY")
        self.assertIn("make acceptance-report", text)
        self.assertIn("\tpython3 tests/test_acceptance_run.py\n", text)

    def test_dist_acceptance_is_gitignored(self):
        self.assertEqual(ar.DEFAULT_OUT, "dist/acceptance")
        r = subprocess.run(["git", "-C", str(ROOT), "check-ignore", "-q", "dist/acceptance/x/results.json"])
        self.assertEqual(r.returncode, 0, "dist/acceptance must be gitignored")


if __name__ == "__main__":
    unittest.main(verbosity=1)
