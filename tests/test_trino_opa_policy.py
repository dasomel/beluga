#!/usr/bin/env python3
"""D-PII-2 (issue #8): evaluate Trino OPA policies with the OPA version the chart deploys.

Runs `opa test` in the chart's own OPA image (read from beluga-platform/templates/opa.yaml) on:
1. the deployed `trino.rego` + tests/opa/trino_deployed_test.rego: PII table denied to analysts,
   undeclared tables denied to everyone, internal/derived tables readable, no mask emitted;
2. the compiler's golden `trino.rego` + tests/opa/trino_golden_mask_test.rego: the compiled
   column mask and row filter apply to analysts and not to `allowUnmasked` engineers.

Needs Docker. Outside CI a missing Docker skips with a notice; with CI=true it fails closed.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OPA_TEMPLATE = ROOT / "gitops/charts/beluga-platform/templates/opa.yaml"
SUITES = {
    "deployed": (ROOT / "gitops/charts/beluga-platform/files/opa/trino.rego", ROOT / "tests/opa/trino_deployed_test.rego"),
    "golden": (ROOT / "manager/packages/policy-compiler/tests/golden/trino.rego", ROOT / "tests/opa/trino_golden_mask_test.rego"),
}


def opa_image() -> str:
    images = set(re.findall(r"image:\s*\"?(openpolicyagent/opa:[^\s\"]+)", OPA_TEMPLATE.read_text(encoding="utf-8")))
    if len(images) != 1:
        raise AssertionError(f"expected exactly one OPA image in {OPA_TEMPLATE}, found {sorted(images)}")
    return images.pop()


def docker_available() -> bool:
    if not shutil.which("docker"):
        return False
    return subprocess.run(["docker", "info"], capture_output=True).returncode == 0


def run_suite(policy: Path, test: Path) -> subprocess.CompletedProcess:
    # Copy the two files into a created container instead of bind-mounting: some local Docker
    # setups (Colima, Docker Desktop) cannot share every host path. One suite per container so
    # the deployed and golden policies can both use `package trino`.
    with tempfile.TemporaryDirectory(prefix="beluga-opa-") as tmp:
        work = Path(tmp) / "work"
        work.mkdir()
        shutil.copyfile(policy, work / "trino.rego")
        shutil.copyfile(test, work / test.name)
        cid = subprocess.run(
            ["docker", "create", "--network", "none", opa_image(), "test", "-v", "/work"],
            capture_output=True, text=True, check=True, timeout=120,
        ).stdout.strip()
        try:
            subprocess.run(["docker", "cp", f"{work}", f"{cid}:/work"], capture_output=True, check=True, timeout=120)
            return subprocess.run(["docker", "start", "-a", cid], capture_output=True, text=True, timeout=300)
        finally:
            subprocess.run(["docker", "rm", "-f", cid], capture_output=True, timeout=120)


class TrinoOpaPolicyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not docker_available():
            if os.environ.get("CI") == "true":
                raise AssertionError("Docker is required for the OPA policy tests in CI")
            raise unittest.SkipTest("Docker not available; OPA policy tests skipped (CI runs them)")

    def check(self, name):
        policy, test = SUITES[name]
        result = run_suite(policy, test)
        self.assertEqual(result.returncode, 0, f"opa test ({name}) failed:\n{result.stdout}\n{result.stderr}")
        expected = len(re.findall(r"^test_\w+ if", test.read_text(encoding="utf-8"), re.M))
        passed = len(re.findall(r": PASS \(", result.stdout))
        self.assertEqual(passed, expected, f"opa test ({name}) passed {passed}/{expected}:\n{result.stdout}")

    def test_deployed_policy_keeps_pii_denied_and_new_tables_default_denied(self):
        self.check("deployed")

    def test_compiled_mask_and_row_filter_apply_to_analysts_only(self):
        self.check("golden")


if __name__ == "__main__":
    sys.exit(0 if unittest.main(exit=False).result.wasSuccessful() else 1)
