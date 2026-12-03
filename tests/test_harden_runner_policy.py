#!/usr/bin/env python3
"""Regression tests for scripts/ci/check-harden-runner-policy.py (D-CI-EGRESS-1, #103).

Fixtures are tiny temp workflow directories plus a baseline. Negative cases: audit without a
baseline entry, missing/empty allowed-endpoints, any wildcard, a conditional harden-runner step, a container job, malformed
endpoints, harden-runner not first, no harden-runner, unpinned action, stale and malformed
baseline entries. The real repository must pass.
"""
import importlib.util
import tempfile
import textwrap
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ci" / "check-harden-runner-policy.py"
spec = importlib.util.spec_from_file_location("check_harden_runner_policy", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

SHA = "1d88384fd173af6ecb012dfd0264a306b711241a"
CHECKOUT = "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1\n"


def hr(policy="block", endpoints="api.github.com:443\n            github.com:443", ref=SHA):
    text = (f"      - name: Harden Runner\n"
            f"        uses: step-security/harden-runner@{ref}\n"
            f"        with:\n"
            f"          egress-policy: {policy}\n")
    if endpoints is not None:
        text += f"          allowed-endpoints: >\n            {endpoints}\n"
    return text


def workflow(*steps, job="build"):
    return ("name: t\non: [push]\njobs:\n"
            f"  {job}:\n    runs-on: ubuntu-latest\n    steps:\n" + "".join(steps))


class Case:
    def __init__(self, workflows, baseline="exceptions: []\n"):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.dir = root / "workflows"
        self.dir.mkdir()
        for name, text in workflows.items():
            (self.dir / name).write_text(text, encoding="utf-8")
        self.baseline = root / "baseline.yaml"
        self.baseline.write_text(textwrap.dedent(baseline), encoding="utf-8")

    def run(self):
        try:
            return mod.evaluate(self.dir, self.baseline)[0]
        finally:
            self.tmp.cleanup()


AUDIT_BASELINE = """\
exceptions:
  - workflow: w.yml
    job: build
    allow: audit
    reason: tag-only
"""


class HardenRunnerPolicyTest(unittest.TestCase):
    def assert_fails(self, errors, needle):
        self.assertTrue(any(needle in e for e in errors), f"expected {needle!r} in {errors}")

    def test_repository_passes(self):
        errors, jobs, _ = mod.evaluate(mod.WORKFLOWS_DIR, mod.BASELINE_PATH)
        self.assertEqual(errors, [])
        self.assertGreater(jobs, 20)

    def test_block_with_endpoints_passes(self):
        self.assertEqual(Case({"w.yml": workflow(hr(), CHECKOUT)}).run(), [])

    def test_any_wildcard_fails(self):
        for token in ("*.blob.core.windows.net:443", "*.githubusercontent.com:443"):
            with self.subTest(token=token):
                wf = workflow(hr(endpoints=token), CHECKOUT)
                self.assert_fails(Case({"w.yml": wf}).run(), "wildcards are not allowed")

    def test_conditional_harden_runner_fails(self):
        for line in ("if: false", "continue-on-error: true"):
            with self.subTest(line=line):
                wf = workflow(hr().replace("uses: step-security", f"{line}\n        uses: step-security", 1), CHECKOUT)
                self.assert_fails(Case({"w.yml": wf}).run(), "must not set")

    def test_container_job_fails(self):
        wf = workflow(hr(), CHECKOUT).replace("    runs-on:", "    container: python:3.12\n    runs-on:", 1)
        self.assert_fails(Case({"w.yml": wf}).run(), "container")

    def test_audit_without_baseline_fails(self):
        self.assert_fails(Case({"w.yml": workflow(hr("audit", None), CHECKOUT)}).run(), "egress-policy audit is not in")

    def test_audit_with_baseline_passes(self):
        self.assertEqual(Case({"w.yml": workflow(hr("audit", None), CHECKOUT)}, AUDIT_BASELINE).run(), [])

    def test_missing_allowed_endpoints_fails(self):
        self.assert_fails(Case({"w.yml": workflow(hr(endpoints=None), CHECKOUT)}).run(), "non-empty allowed-endpoints")

    def test_empty_allowed_endpoints_fails(self):
        wf = workflow(hr(endpoints=None).replace("egress-policy: block\n", "egress-policy: block\n          allowed-endpoints: ''\n"))
        self.assert_fails(Case({"w.yml": wf}).run(), "non-empty allowed-endpoints")

    def test_wildcard_only_fails(self):
        for token in ("'*:443'", "'*'", "'*.com:443'"):
            with self.subTest(token=token):
                wf = workflow(hr(endpoints=None).replace(
                    "egress-policy: block\n", f"egress-policy: block\n          allowed-endpoints: {token}\n"))
                errors = Case({"w.yml": wf}).run()
                self.assertTrue(errors, token)

    def test_malformed_endpoints_fail(self):
        for token in ("github.com", "GitHub.com:443", "github.com:0", "github.com:70000", "localhost:443",
                      "https://github.com:443", "github.com:443,api.github.com:443"):
            with self.subTest(token=token):
                self.assert_fails(Case({"w.yml": workflow(hr(endpoints=token))}).run(), "allowed endpoint")

    def test_duplicate_endpoint_fails(self):
        wf = workflow(hr(endpoints="github.com:443\n            github.com:443"))
        self.assert_fails(Case({"w.yml": wf}).run(), "duplicate allowed endpoint")

    def test_not_first_step_fails(self):
        self.assert_fails(Case({"w.yml": workflow(CHECKOUT, hr())}).run(), "must be the first step")

    def test_missing_harden_runner_fails(self):
        self.assert_fails(Case({"w.yml": workflow(CHECKOUT)}).run(), "no step-security/harden-runner step")

    def test_missing_harden_runner_baselined_passes(self):
        baseline = AUDIT_BASELINE.replace("allow: audit", "allow: missing")
        self.assertEqual(Case({"w.yml": workflow(CHECKOUT)}, baseline).run(), [])

    def test_unpinned_action_fails(self):
        self.assert_fails(Case({"w.yml": workflow(hr(ref="v2"))}).run(), "pinned to a 40-hex")

    def test_unknown_policy_fails(self):
        self.assert_fails(Case({"w.yml": workflow(hr("allow"))}).run(), "must be `block`")

    def test_stale_audit_entry_fails(self):
        self.assert_fails(Case({"w.yml": workflow(hr())}, AUDIT_BASELINE).run(), "already blocks (stale entry)")

    def test_stale_missing_entry_fails(self):
        baseline = AUDIT_BASELINE.replace("allow: audit", "allow: missing")
        self.assert_fails(Case({"w.yml": workflow(hr())}, baseline).run(), "stale entry")

    def test_entry_for_unknown_job_fails(self):
        self.assert_fails(Case({"x.yml": workflow(hr())}, AUDIT_BASELINE).run(), "matches no job")

    def test_entry_for_reusable_workflow_job_is_stale(self):
        wf = "name: t\non: [push]\njobs:\n  build:\n    uses: ./.github/workflows/other.yml\n"
        self.assert_fails(Case({"w.yml": wf}, AUDIT_BASELINE).run(), "is not needed")

    def test_reusable_workflow_job_skipped(self):
        wf = "name: t\non: [push]\njobs:\n  call:\n    uses: ./.github/workflows/other.yml\n"
        self.assertEqual(Case({"w.yml": wf}).run(), [])

    def test_baseline_without_reason_rejected(self):
        baseline = AUDIT_BASELINE.replace("    reason: tag-only\n", "")
        with self.assertRaises(ValueError):
            Case({"w.yml": workflow(hr())}, baseline).run()

    def test_baseline_bad_kind_rejected(self):
        with self.assertRaises(ValueError):
            Case({"w.yml": workflow(hr())}, AUDIT_BASELINE.replace("allow: audit", "allow: anything")).run()

    def test_baseline_duplicate_rejected(self):
        dup = AUDIT_BASELINE + AUDIT_BASELINE.split("\n", 1)[1]
        with self.assertRaises(ValueError):
            Case({"w.yml": workflow(hr())}, dup).run()


if __name__ == "__main__":
    unittest.main(verbosity=1)
