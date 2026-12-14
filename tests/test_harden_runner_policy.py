#!/usr/bin/env python3
"""Regression tests for scripts/ci/check-harden-runner-policy.py (D-CI-EGRESS-1, #103).

Fixtures are tiny temp workflow directories plus a baseline. Negative cases: audit without a
baseline entry, missing/empty allowed-endpoints, any wildcard, a conditional harden-runner step, a container job, malformed
endpoints, harden-runner not first, no harden-runner, unpinned action, stale and malformed
baseline entries. D-UPS-28: floating runner labels (`*-latest`, any `latest`, unversioned
hosted labels such as `ubuntu-slim`, also through a matrix),
unresolvable runs-on expressions, and non-exact setup-node versions (`22`, `22.x`, `lts/*`,
`check-latest`, other `node-version-file` contents) fail; explicit labels, a Node major `N` and an
exact `N.N.N` pass. D10: the four EXACT_NODE_JOBS fail with a major and pass with an exact pin; an
exact pin in a block-mode job fails without `release-assets.githubusercontent.com:443` (also via
`node-version-file`) and passes with it or in a baselined audit job; a D10 job that is missing or has
no setup-node fails. D10 matching fails closed: the workflow is matched by file stem (a `.yaml`
rename is still checked), a deleted workflow file and a job moved to another file fail, also when the
real workflows are copied and `release.yml` is renamed with a major pin.
Fixtures pass an explicit D10 list (empty by default) so unrelated cases need not carry the four jobs;
the gate itself always uses EXACT_NODE_JOBS.
The real repository must pass.
"""
import importlib.util
import shutil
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
NODE_HOSTS = "api.github.com:443\n            github.com:443\n            release-assets.githubusercontent.com:443"


def hr(policy="block", endpoints="api.github.com:443\n            github.com:443", ref=SHA):
    text = (f"      - name: Harden Runner\n"
            f"        uses: step-security/harden-runner@{ref}\n"
            f"        with:\n"
            f"          egress-policy: {policy}\n")
    if endpoints is not None:
        text += f"          allowed-endpoints: >\n            {endpoints}\n"
    return text


def workflow(*steps, job="build", runs_on="ubuntu-26.04", extra=""):
    return ("name: t\non: [push]\njobs:\n"
            f"  {job}:\n    runs-on: {runs_on}\n{extra}    steps:\n" + "".join(steps))


def setup_node(**inputs):
    text = "      - uses: actions/setup-node@949feb2413d6458794dcd2491c4babbbce0c15c1\n"
    if inputs:
        text += "        with:\n" + "".join(f"          {k.replace('_', '-')}: {v}\n" for k, v in inputs.items())
    return text


MATRIX = ("    strategy:\n      matrix:\n        platform:\n"
          "          - arch: amd64\n            runner: {amd}\n"
          "          - arch: arm64\n            runner: ubuntu-24.04-arm\n")


class Case:
    def __init__(self, workflows, baseline="exceptions: []\n", d10=frozenset()):
        self.d10 = frozenset(d10)
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.dir = root / ".github" / "workflows"  # evaluate() reads repo files from dir.parents[1]
        self.dir.mkdir(parents=True)
        for name, text in workflows.items():
            (self.dir / name).write_text(text, encoding="utf-8")
        self.baseline = root / "baseline.yaml"
        self.baseline.write_text(textwrap.dedent(baseline), encoding="utf-8")

    def run(self):
        try:
            return mod.evaluate(self.dir, self.baseline, self.d10)[0]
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

    # D-UPS-28: runner labels
    def test_latest_runner_fails(self):
        for label in ("ubuntu-latest", "macos-latest", "windows-latest", "macos-latest-xlarge", "latest",
                      "Ubuntu-Latest", "[ubuntu-latest]",
                      "{group: g, labels: ubuntu-latest}"):
            with self.subTest(label=label):
                self.assert_fails(Case({"w.yml": workflow(hr(), runs_on=label)}).run(), "floats")

    def test_unversioned_hosted_runner_fails(self):
        for label in ("ubuntu-slim", "ubuntu", "Ubuntu-Slim", "ubuntu-26", "ubuntu-26.04-slim", "macos",
                      "macos-large", "windows", "windows-server", "latest-foo", "foo-latest-bar",
                      "[ubuntu-slim]", "[self-hosted, linux-latest]", "{group: g, labels: ubuntu-slim}"):
            with self.subTest(label=label):
                self.assert_fails(Case({"w.yml": workflow(hr(), runs_on=label)}).run(), "floats")

    def test_matrix_unversioned_hosted_runner_fails(self):
        bad = workflow(hr(), runs_on="${{ matrix.platform.runner }}", extra=MATRIX.format(amd="ubuntu-slim"))
        self.assert_fails(Case({"w.yml": bad}).run(), "floats")

    def test_exact_runner_passes(self):
        for label in ("ubuntu-26.04", "ubuntu-24.04-arm", "Ubuntu-26.04", "macos-15", "macos-15-xlarge",
                      "windows-2025", "windows-11-arm", "[self-hosted, linux]", "[self-hosted, windows]",
                      "[self-hosted, macOS, ARM64]", "my-custom-runner", "{group: g, labels: ubuntu-26.04}"):
            with self.subTest(label=label):
                self.assertEqual(Case({"w.yml": workflow(hr(), runs_on=label)}).run(), [])

    def test_matrix_runner_resolved(self):
        ok = workflow(hr(), runs_on="${{ matrix.platform.runner }}", extra=MATRIX.format(amd="ubuntu-26.04"))
        self.assertEqual(Case({"w.yml": ok}).run(), [])
        bad = workflow(hr(), runs_on="${{ matrix.platform.runner }}", extra=MATRIX.format(amd="ubuntu-latest"))
        self.assert_fails(Case({"w.yml": bad}).run(), "floats")

    def test_matrix_include_and_axis_resolved(self):
        extra = ("    strategy:\n      matrix:\n        os: [ubuntu-26.04]\n"
                 "        include:\n          - os: ubuntu-latest\n")
        wf = workflow(hr(), runs_on="${{ matrix.os }}", extra=extra)
        self.assert_fails(Case({"w.yml": wf}).run(), "floats")

    def test_matrix_label_in_self_hosted_list_skips_family_rule(self):
        """#662 review follow-up: a matrix-resolved label in a `self-hosted` list gets the same family exemption
        as a literal one, but a label containing `latest` still fails."""
        extra = "    strategy:\n      matrix:\n        os: [{os}]\n"
        for os_label in ("windows", "linux", "macOS"):
            with self.subTest(os=os_label):
                ok = workflow(hr(), runs_on='[self-hosted, "${{ matrix.os }}"]', extra=extra.format(os=os_label))
                self.assertEqual(Case({"w.yml": ok}).run(), [])
        for os_label in ("ubuntu-latest", "linux-latest"):
            with self.subTest(os=os_label):
                bad = workflow(hr(), runs_on='[self-hosted, "${{ matrix.os }}"]', extra=extra.format(os=os_label))
                self.assert_fails(Case({"w.yml": bad}).run(), "floats")
        # Without `self-hosted` in the list, the same matrix value still has to be a versioned hosted label.
        bare = workflow(hr(), runs_on='[linux, "${{ matrix.os }}"]', extra=extra.format(os="windows"))
        self.assert_fails(Case({"w.yml": bare}).run(), "floats")

    def test_unresolvable_runner_expression_fails(self):
        cases = [
            ("${{ inputs.runner }}", ""),
            ("${{ matrix.os }}", ""),
            ("${{ matrix.os }}", "    strategy:\n      matrix:\n        os: ${{ fromJSON(vars.OS) }}\n"),
            ("${{ matrix.platform.missing }}", MATRIX.format(amd="ubuntu-26.04")),
        ]
        for runs_on, extra in cases:
            with self.subTest(runs_on=runs_on, extra=extra):
                wf = workflow(hr(), runs_on=f"'{runs_on}'", extra=extra)
                self.assert_fails(Case({"w.yml": wf}).run(), "cannot be resolved")

    def test_missing_runs_on_fails(self):
        wf = workflow(hr()).replace("    runs-on: ubuntu-26.04\n", "")
        self.assert_fails(Case({"w.yml": wf}).run(), "no runs-on")

    def test_runner_rule_applies_to_baselined_job(self):
        baseline = AUDIT_BASELINE.replace("allow: audit", "allow: missing")
        wf = workflow(CHECKOUT, runs_on="ubuntu-latest")
        self.assert_fails(Case({"w.yml": wf}, baseline).run(), "floats")

    # D-UPS-28: setup-node versions
    def test_explicit_node_version_passes(self):
        for version in ("'22'", "22", "'22.23.5'", "22.23.5", "'24.15.0'"):
            with self.subTest(version=version):
                wf = workflow(hr(endpoints=NODE_HOSTS), setup_node(node_version=version))
                self.assertEqual(Case({"w.yml": wf}).run(), [])

    # D10: exact pins and the setup-node download host
    def test_exact_node_in_block_mode_needs_download_host(self):
        for version in ("'22.23.5'", "22.23.5"):
            with self.subTest(version=version):
                self.assert_fails(Case({"w.yml": workflow(hr(), setup_node(node_version=version))}).run(),
                                  "needs release-assets.githubusercontent.com:443")

    def test_major_node_in_block_mode_needs_no_download_host(self):
        self.assertEqual(Case({"w.yml": workflow(hr(), setup_node(node_version="'22'"))}).run(), [])

    def test_exact_node_in_baselined_audit_job_needs_no_download_host(self):
        wf = workflow(hr(policy="audit", endpoints=None), setup_node(node_version="'22.23.5'"))
        self.assertEqual(Case({"w.yml": wf}, AUDIT_BASELINE).run(), [])

    def test_exact_node_version_file_needs_download_host(self):
        for endpoints, ok in ((None, False), (NODE_HOSTS, True)):
            with self.subTest(endpoints=endpoints):
                hr_step = hr() if endpoints is None else hr(endpoints=endpoints)
                case = Case({"w.yml": workflow(hr_step, setup_node(node_version_file=".nvmrc"))})
                (case.dir.parents[1] / ".nvmrc").write_text("v22.23.5\n", encoding="utf-8")
                errors = case.run()
                if ok:
                    self.assertEqual(errors, [])
                else:
                    self.assert_fails(errors, "needs release-assets.githubusercontent.com:443")

    def test_d10_jobs_must_pin_exactly(self):
        for workflow_name, job in sorted(mod.EXACT_NODE_JOBS):
            with self.subTest(job=f"{workflow_name}/{job}"):
                d10 = {(workflow_name, job)}
                major = workflow(hr(endpoints=NODE_HOSTS), setup_node(node_version="'22'"), job=job)
                self.assert_fails(Case({workflow_name: major}, d10=d10).run(), "must be an exact N.N.N in this job")
                exact = workflow(hr(endpoints=NODE_HOSTS), setup_node(node_version="'22.23.5'"), job=job)
                self.assertEqual(Case({workflow_name: exact}, d10=d10).run(), [])
                no_host = workflow(hr(), setup_node(node_version="'22.23.5'"), job=job)
                self.assert_fails(Case({workflow_name: no_host}, d10=d10).run(), "needs release-assets")

    def test_d10_job_without_setup_node_fails(self):
        wf = workflow(hr(endpoints=NODE_HOSTS), CHECKOUT, job="validate")
        self.assert_fails(Case({"ci.yml": wf}, d10={("ci.yml", "validate")}).run(),
                          "D10 job has no actions/setup-node step")

    def test_d10_job_missing_from_scanned_workflow_fails(self):
        wf = workflow(hr(endpoints=NODE_HOSTS), setup_node(node_version="'22.23.5'"), job="renamed")
        self.assert_fails(Case({"release.yml": wf}, d10={("release.yml", "gate")}).run(),
                          "release.yml/gate: D10 exact-Node job not found")

    def test_d10_workflow_renamed_to_yaml_is_still_checked(self):
        d10 = {("release.yml", "gate")}
        major = workflow(hr(endpoints=NODE_HOSTS), setup_node(node_version="'22'"), job="gate")
        self.assert_fails(Case({"release.yaml": major}, d10=d10).run(), "must be an exact N.N.N in this job")
        exact = workflow(hr(endpoints=NODE_HOSTS), setup_node(node_version="'22.23.5'"), job="gate")
        self.assertEqual(Case({"release.yaml": exact}, d10=d10).run(), [])

    def test_d10_workflow_file_deleted_fails(self):
        wf = workflow(hr(endpoints=NODE_HOSTS), setup_node(node_version="'22.23.5'"), job="gate")
        self.assert_fails(Case({"other.yml": wf}, d10={("release.yml", "gate")}).run(),
                          "release.yml/gate: D10 workflow file release.yml (or release.yaml) not found")

    def test_d10_job_moved_to_another_workflow_fails(self):
        moved = workflow(hr(endpoints=NODE_HOSTS), setup_node(node_version="'22'"), job="gate")
        rest = workflow(hr(endpoints=NODE_HOSTS), CHECKOUT, job="publish")
        self.assert_fails(Case({"release.yml": rest, "other.yml": moved}, d10={("release.yml", "gate")}).run(),
                          "release.yml/gate: D10 exact-Node job not found in release.yml/release.yaml")

    def test_repository_copy_with_renamed_release_workflow_fails(self):
        # the review finding: rename release.yml to release.yaml and revert its pin to a major
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copytree(mod.WORKFLOWS_DIR, root / ".github" / "workflows")
            wf_dir = root / ".github" / "workflows"
            text = (wf_dir / "release.yml").read_text(encoding="utf-8")
            self.assertIn("node-version: '22.23.5'", text)
            (wf_dir / "release.yaml").write_text(text.replace("node-version: '22.23.5'", "node-version: '22'"),
                                                 encoding="utf-8")
            (wf_dir / "release.yml").unlink()
            errors = mod.evaluate(wf_dir, mod.BASELINE_PATH)[0]  # default list = EXACT_NODE_JOBS
            self.assert_fails(errors, "release.yaml/gate step")
            self.assert_fails(errors, "must be an exact N.N.N in this job")
            (wf_dir / "release.yaml").unlink()
            self.assert_fails(mod.evaluate(wf_dir, mod.BASELINE_PATH)[0],
                              "D10 workflow file release.yml (or release.yaml) not found")

    def test_other_jobs_may_keep_a_major(self):
        d10 = {("ci.yml", "validate")}
        listed = workflow(hr(endpoints=NODE_HOSTS), setup_node(node_version="'22.23.5'"), job="validate")
        other = workflow(hr(), setup_node(node_version="'22'"), job="validate")
        self.assertEqual(Case({"ci.yml": listed, "other.yml": other}, d10=d10).run(), [])

    def test_repository_d10_jobs_pin_exactly_with_download_host(self):
        import yaml
        for workflow_name, job in sorted(mod.EXACT_NODE_JOBS):
            with self.subTest(job=f"{workflow_name}/{job}"):
                spec = yaml.safe_load((mod.WORKFLOWS_DIR / workflow_name).read_text(encoding="utf-8"))["jobs"][job]
                self.assertIn(mod.NODE_DOWNLOAD_ENDPOINT, mod.block_endpoints(spec))
                versions = [str(s["with"]["node-version"]) for s in spec["steps"]
                            if str(s.get("uses", "")).startswith("actions/setup-node@")]
                self.assertTrue(versions)
                self.assertTrue(all(mod.EXACT_NODE.match(v) for v in versions), versions)

    def test_floating_node_version_fails(self):
        for version in ("22.23", "'22.23'", "'22.x'", "'lts/*'", "'lts/jod'", "node", "latest", "current",
                        "'*'", "'^22.23.5'", "'~22'", "'>=22'", "'22 || 24'", "'v22'", "'v22.23.5'",
                        "'${{ matrix.node }}'", "''", "true"):
            with self.subTest(version=version):
                self.assert_fails(Case({"w.yml": workflow(hr(), setup_node(node_version=version))}).run(),
                                  "not an explicit major N or exact N.N.N")

    def test_missing_node_version_fails(self):
        self.assert_fails(Case({"w.yml": workflow(hr(), setup_node())}).run(), "node-version is required")
        self.assert_fails(Case({"w.yml": workflow(hr(), setup_node(cache="npm"))}).run(), "node-version is required")

    def test_check_latest_fails(self):
        wf = workflow(hr(), setup_node(node_version="'22'", check_latest="true"))
        self.assert_fails(Case({"w.yml": wf}).run(), "check-latest")

    def test_setup_node_match_is_case_insensitive(self):
        step = setup_node(node_version="'lts/*'").replace("actions/setup-node@", "Actions/Setup-Node@")
        self.assert_fails(Case({"w.yml": workflow(hr(), step)}).run(), "not an explicit major N")

    def test_both_version_inputs_fail(self):
        wf = workflow(hr(), setup_node(node_version="'22.23.5'", node_version_file=".nvmrc"))
        self.assert_fails(Case({"w.yml": wf}).run(), "not both")

    def test_node_version_file(self):
        for content, ok in (("22.23.5\n", True), ("v22.23.5\n", True), ("22\n", True), ("22.x\n", False),
                            ("lts/*\n", False),
                            ('{"engines": {"node": "22.23.5"}}', False), (None, False)):
            with self.subTest(content=content):
                case = Case({"w.yml": workflow(hr(endpoints=NODE_HOSTS), setup_node(node_version_file=".nvmrc"))})
                if content is not None:
                    (case.dir.parents[1] / ".nvmrc").write_text(content, encoding="utf-8")
                errors = case.run()
                if ok:
                    self.assertEqual(errors, [])
                else:
                    self.assert_fails(errors, "node-version-file")

    def test_node_version_file_outside_repo_fails(self):
        wf = workflow(hr(), setup_node(node_version_file="../../../etc/hostname"))
        self.assert_fails(Case({"w.yml": wf}).run(), "node-version-file")

    def test_floating_label_and_node_both_reported(self):
        wf = workflow(hr(), setup_node(node_version="'lts/*'"), runs_on="ubuntu-latest")
        errors = Case({"w.yml": wf}).run()
        self.assert_fails(errors, "floats")
        self.assert_fails(errors, "not an explicit major N or exact N.N.N")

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
