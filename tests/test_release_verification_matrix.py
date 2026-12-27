#!/usr/bin/env python3
"""Fail-closed regression tests for scripts/ci/check-release-verification-matrix.py (Issue #23)."""
import copy
import importlib.util
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "release_matrix", ROOT / "scripts/ci/check-release-verification-matrix.py"
)
gate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gate)

RUN_ALL = '#!/usr/bin/env bash\nbash "${SCRIPT_DIR}/01-live.sh"\nbash "${SCRIPT_DIR}/02-static.sh"\n'
MAKEFILE = (
    "test:\n\tbash tests/run-all.sh\n\n"
    "validate:\n\t@echo \"Checking tests/01-live.sh is not run here...\"\n"
    "\tbash tests/02-static.sh\n\t$(MAKE) --no-print-directory dryrun\n\n"
    "dryrun:\n\ttrue\n\nlint:\n\ttrue\n\npreflight:\n\ttrue\n\ncionly:\n\ttrue\n"
)
WORKFLOW = ("jobs:\n  v:\n    steps:\n      - run: make validate\n      - run: make lint\n"
            "      - name: ci only\n        run: |\n          set -e\n          make cionly\n")
RELEASE = "jobs:\n  gate:\n    steps:\n      - run: make validate\n"
QA = 'REQUIRED_CATEGORIES = {"functional", "security"}\n'


def entry(vid, **overrides):
    base = {
        "id": vid, "category": "functional", "scope": "integration", "environment": "live",
        "requirement": "r", "pass_criterion": "exit 0", "evidence": "stdout",
        "release_critical": True, "invoked_by": ["manual"],
    }
    base.update(overrides)
    return base


MATRIX = {
    "categories": {
        "functional": {"qa_category": "functional", "description": "f"},
        "security": {"qa_category": "security", "description": "s"},
        "recovery": {"qa_category": "functional", "description": "r"},
    },
    "gaps": [{"category": "recovery", "reason": "no restore test"}],
    "verifications": [
        entry("tests/01-live.sh", invoked_by=["run-all.sh", "make test"]),
        entry("tests/02-static.sh", category="security", scope="render", environment="static",
              invoked_by=["run-all.sh", "make test", "make validate", "CI"]),
        entry("make:validate", scope="static", environment="static", invoked_by=["CI", "manual"]),
        entry("make:dryrun", scope="static", environment="static", invoked_by=["make validate", "CI"]),
        entry("make:preflight", release_critical=False, invoked_by=["manual"]),
        entry("make:cionly", scope="static", environment="static", release_critical=False,
              invoked_by=["CI"]),
    ],
}


class ReleaseVerificationMatrixTests(unittest.TestCase):
    def build(self, matrix=None, run_all=RUN_ALL, makefile=MAKEFILE, extra_tests=(), docs=None,
              workflow=WORKFLOW):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for rel in ("tests", "scripts", ".github/workflows", "docs"):
            (root / rel).mkdir(parents=True)
        for name in ("01-live.sh", "02-static.sh", *extra_tests):
            (root / "tests" / name).touch()
        (root / "tests/run-all.sh").write_text(run_all, encoding="utf-8")
        (root / "Makefile").write_text(makefile, encoding="utf-8")
        (root / ".github/workflows/ci.yml").write_text(workflow, encoding="utf-8")
        (root / ".github/workflows/release.yml").write_text(RELEASE, encoding="utf-8")
        (root / gate.QA_REPORT).write_text(QA, encoding="utf-8")
        data = copy.deepcopy(MATRIX) if matrix is None else matrix
        (root / gate.MATRIX).write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
        for lang, rel in gate.DOCS.items():
            if docs is not None:
                table = docs
            else:
                try:
                    table = gate.render(data, lang)
                except (KeyError, TypeError):  # invalid fixtures are rejected before docs are compared
                    table = ""
            (root / rel).write_text(f"# doc\n\n{gate.BEGIN}\n{table}{gate.END}\n", encoding="utf-8")
        return root

    def rejects(self, root, text, docs=False):
        with self.assertRaises(gate.MatrixError) as ctx:
            gate.check(root, docs=docs)
        self.assertTrue(any(text in e for e in ctx.exception.errors),
                        f"expected {text!r} in {ctx.exception.errors}")

    def mutate(self, fn):
        data = copy.deepcopy(MATRIX)
        fn(data)
        return data

    def find(self, data, vid):
        return next(e for e in data["verifications"] if e["id"] == vid)

    # --- baseline and real repository -------------------------------------------------------
    def test_valid_fixture_passes_with_docs(self):
        gate.check(self.build(), docs=True)

    def test_committed_matrix_and_docs_pass(self):
        data = gate.check(ROOT, docs=True)
        self.assertGreaterEqual(len(data["verifications"]), 48)

    def test_render_is_deterministic_and_localized(self):
        self.assertEqual(gate.render(MATRIX, "en"), gate.render(copy.deepcopy(MATRIX), "en"))
        self.assertIn("| ID | Scope |", gate.render(MATRIX, "en"))
        self.assertIn("| ID | 범위 |", gate.render(MATRIX, "ko"))

    def test_render_escapes_pipes(self):
        data = self.mutate(lambda d: self.find(d, "make:preflight").update(requirement="a | b"))
        self.assertIn("a \\| b", gate.render(data))

    # --- completeness -----------------------------------------------------------------------
    def test_numbered_script_missing(self):
        self.rejects(self.build(extra_tests=("03-new.sh",),
                                run_all=RUN_ALL + 'bash "${SCRIPT_DIR}/03-new.sh"\n'),
                     "tests/03-new.sh: numbered test missing")

    def test_duplicate_entry(self):
        data = self.mutate(lambda d: d["verifications"].append(entry("make:preflight")))
        self.rejects(self.build(data), "make:preflight: duplicate entry")

    def test_nonexistent_script(self):
        data = self.mutate(lambda d: d["verifications"].append(entry("tests/09-gone.sh")))
        self.rejects(self.build(data), "tests/09-gone.sh: referenced file does not exist")

    def test_path_escape_rejected(self):
        data = self.mutate(lambda d: d["verifications"].append(entry("../outside.sh")))
        self.rejects(self.build(data), "../outside.sh: referenced file does not exist or is unsafe")

    def test_unknown_make_target(self):
        data = self.mutate(lambda d: d["verifications"].append(entry("make:nope")))
        self.rejects(self.build(data), "make:nope: Make target does not exist")

    # --- fields and enums -------------------------------------------------------------------
    def test_missing_field(self):
        data = self.mutate(lambda d: self.find(d, "make:preflight").pop("evidence"))
        self.rejects(self.build(data), "make:preflight: missing field evidence")

    def test_unknown_field(self):
        data = self.mutate(lambda d: self.find(d, "make:preflight").update(owner="x"))
        self.rejects(self.build(data), "make:preflight: unknown field owner")

    def test_scope_enum(self):
        data = self.mutate(lambda d: self.find(d, "make:preflight").update(scope="smoke"))
        self.rejects(self.build(data), "make:preflight: scope 'smoke'")

    def test_environment_enum(self):
        data = self.mutate(lambda d: self.find(d, "make:preflight").update(environment="cloud"))
        self.rejects(self.build(data), "make:preflight: environment 'cloud'")

    def test_opt_in_required_for_live_opt_in(self):
        data = self.mutate(lambda d: self.find(d, "make:preflight").update(environment="live-opt-in"))
        self.rejects(self.build(data), "make:preflight: live-opt-in requires opt_in")

    def test_opt_in_rejected_without_live_opt_in(self):
        data = self.mutate(lambda d: self.find(d, "make:preflight").update(opt_in="FLAG=1"))
        self.rejects(self.build(data), "make:preflight: opt_in is only allowed")

    def test_live_opt_in_with_flag_passes(self):
        data = self.mutate(lambda d: self.find(d, "make:preflight").update(
            environment="live-opt-in", opt_in="FLAG=1"))
        gate.check(self.build(data), docs=True)

    def test_release_critical_must_be_bool(self):
        data = self.mutate(lambda d: self.find(d, "make:preflight").update(release_critical="yes"))
        self.rejects(self.build(data), "make:preflight: release_critical must be true or false")

    def test_invoked_by_enum(self):
        data = self.mutate(lambda d: self.find(d, "make:preflight").update(invoked_by=["nightly"]))
        self.rejects(self.build(data), "make:preflight: invoked_by 'nightly'")

    def test_empty_text_field(self):
        data = self.mutate(lambda d: self.find(d, "make:preflight").update(requirement=" "))
        self.rejects(self.build(data), "make:preflight: requirement must be a non-empty string")

    def test_unknown_top_level_key(self):
        data = self.mutate(lambda d: d.update(results=[]))
        self.rejects(self.build(data), "unknown top-level key: results")

    # --- invoked_by truthfulness ------------------------------------------------------------
    def test_run_all_claim_without_invocation(self):
        run_all = '#!/usr/bin/env bash\nbash "${SCRIPT_DIR}/02-static.sh"\n'
        self.rejects(self.build(run_all=run_all), "tests/01-live.sh: invoked_by claims 'run-all.sh'")

    def test_run_all_omitted_while_invoked(self):
        data = self.mutate(lambda d: self.find(d, "tests/01-live.sh").update(invoked_by=["make test"]))
        self.rejects(self.build(data), "tests/01-live.sh: invoked_by omits 'run-all.sh'")

    def test_commented_run_all_line_does_not_count(self):
        run_all = '# bash "${SCRIPT_DIR}/01-live.sh"\nbash "${SCRIPT_DIR}/02-static.sh"\n'
        self.rejects(self.build(run_all=run_all), "tests/01-live.sh: invoked_by claims 'run-all.sh'")

    def test_unsupported_run_all_invocation(self):
        run_all = RUN_ALL + 'bash "${SCRIPT_DIR}/$name"\n'
        with self.assertRaises(ValueError) as ctx:
            gate.check(self.build(run_all=run_all), docs=False)
        self.assertIn("unsupported test invocation", str(ctx.exception))

    def test_make_test_must_follow_run_all(self):
        data = self.mutate(lambda d: self.find(d, "tests/01-live.sh").update(invoked_by=["run-all.sh"]))
        self.rejects(self.build(data), "tests/01-live.sh: invoked_by omits 'make test'")

    def test_make_validate_claim_must_be_true(self):
        # the validate recipe only names tests/01-live.sh inside echo text, which does not count
        data = self.mutate(lambda d: self.find(d, "tests/01-live.sh").update(
            invoked_by=["run-all.sh", "make test", "make validate", "CI"]))
        self.rejects(self.build(data), "tests/01-live.sh: invoked_by claims 'make validate'")

    def test_make_validate_omitted(self):
        data = self.mutate(lambda d: self.find(d, "make:dryrun").update(invoked_by=["CI"]))
        self.rejects(self.build(data), "make:dryrun: invoked_by omits 'make validate'")

    def test_ci_claim_must_be_true(self):
        data = self.mutate(lambda d: self.find(d, "make:preflight").update(invoked_by=["CI"]))
        self.rejects(self.build(data), "make:preflight: invoked_by claims 'CI'")

    def test_ci_omitted_for_workflow_target(self):
        data = self.mutate(lambda d: self.find(d, "make:validate").update(invoked_by=["manual"]))
        self.rejects(self.build(data), "make:validate: invoked_by omits 'CI'")

    def test_parallel_runner_is_followed_into_the_recipe_it_runs(self):
        gate = importlib.util.module_from_spec(spec := importlib.util.spec_from_file_location(
            "matrix_gate", ROOT / "scripts/ci/check-release-verification-matrix.py"))
        spec.loader.exec_module(gate)
        makefile = ("validate:\n\tpython3 tests/a.py\nvalidate-parallel:\n"
                    "\t@python3 scripts/ci/run-validate-parallel.py $(MAKE) --no-print-directory validate\n")
        paths, reached = gate.closure(makefile, ["validate-parallel"])
        self.assertEqual((paths, reached), ({"tests/a.py", "scripts/ci/run-validate-parallel.py"}, {"validate"}))

    def test_run_all_claim_on_make_target(self):
        data = self.mutate(lambda d: self.find(d, "make:preflight").update(invoked_by=["run-all.sh"]))
        self.rejects(self.build(data), "make:preflight: invoked_by claims 'run-all.sh'")

    # --- invoked_by counts only real execution (M2) ------------------------------------------
    def claim_validate_for_live(self, makefile):
        data = self.mutate(lambda d: self.find(d, "tests/01-live.sh").update(
            invoked_by=["run-all.sh", "make test", "make validate", "CI"]))
        return self.build(data, makefile=makefile)

    def validate_line(self, line):
        return MAKEFILE.replace("\tbash tests/02-static.sh\n", f"\tbash tests/02-static.sh\n\t{line}\n")

    def test_validate_echo_line_does_not_count(self):
        self.rejects(self.claim_validate_for_live(self.validate_line("echo bash tests/01-live.sh")),
                     "tests/01-live.sh: invoked_by claims 'make validate'")

    def test_validate_printf_line_does_not_count(self):
        self.rejects(self.claim_validate_for_live(self.validate_line("@printf '%s' x && bash tests/01-live.sh")),
                     "tests/01-live.sh: invoked_by claims 'make validate'")

    def test_validate_dash_prefixed_line_does_not_count(self):
        self.rejects(self.claim_validate_for_live(self.validate_line("-bash tests/01-live.sh")),
                     "tests/01-live.sh: invoked_by claims 'make validate'")

    def test_validate_or_true_line_does_not_count(self):
        self.rejects(self.claim_validate_for_live(self.validate_line("bash tests/01-live.sh || true")),
                     "tests/01-live.sh: invoked_by claims 'make validate'")

    def test_validate_comment_line_does_not_count(self):
        self.rejects(self.claim_validate_for_live(self.validate_line("# bash tests/01-live.sh")),
                     "tests/01-live.sh: invoked_by claims 'make validate'")

    def test_validate_mere_argument_does_not_count(self):
        self.rejects(self.claim_validate_for_live(self.validate_line("python3 other.py tests/01-live.sh")),
                     "tests/01-live.sh: invoked_by claims 'make validate'")

    def test_validate_py_compile_does_not_count(self):
        self.rejects(self.claim_validate_for_live(self.validate_line("python3 -m py_compile tests/01-live.sh")),
                     "tests/01-live.sh: invoked_by claims 'make validate'")

    def test_validate_real_execution_counts(self):
        for line in ("bash tests/01-live.sh", "@python3 -m unittest tests/01-live.sh",
                     "cd . && bash tests/01-live.sh > /dev/null"):
            with self.subTest(line=line):
                gate.check(self.claim_validate_for_live(self.validate_line(line)), docs=False)

    def claim_ci_for_preflight(self, workflow):
        data = self.mutate(lambda d: self.find(d, "make:preflight").update(invoked_by=["CI", "manual"]))
        return self.build(data, workflow=workflow)

    def test_ci_paths_filter_does_not_count(self):
        workflow = "on:\n  push:\n    paths: ['make preflight']\n" + WORKFLOW
        self.rejects(self.claim_ci_for_preflight(workflow), "make:preflight: invoked_by claims 'CI'")

    def test_ci_step_name_does_not_count(self):
        workflow = WORKFLOW + "      - name: make preflight\n        run: make lint\n"
        self.rejects(self.claim_ci_for_preflight(workflow), "make:preflight: invoked_by claims 'CI'")

    def test_ci_run_comment_does_not_count(self):
        workflow = WORKFLOW + "      - run: |\n          # make preflight\n          make lint  # make preflight\n"
        self.rejects(self.claim_ci_for_preflight(workflow), "make:preflight: invoked_by claims 'CI'")

    def test_ci_echo_in_run_does_not_count(self):
        workflow = WORKFLOW + "      - run: echo make preflight\n"
        self.rejects(self.claim_ci_for_preflight(workflow), "make:preflight: invoked_by claims 'CI'")

    def test_ci_yaml_comment_does_not_count(self):
        workflow = "# make preflight\n" + WORKFLOW
        self.rejects(self.claim_ci_for_preflight(workflow), "make:preflight: invoked_by claims 'CI'")

    def test_ci_run_execution_counts(self):
        workflow = WORKFLOW + "      - run: |\n          set -e\n          make -C . preflight\n"
        gate.check(self.claim_ci_for_preflight(workflow), docs=False)

    def test_ci_path_executed_through_workflow_make_target(self):
        makefile = MAKEFILE.replace("cionly:\n\ttrue\n", "cionly:\n\tbash tests/01-live.sh\n")
        self.rejects(self.build(makefile=makefile), "tests/01-live.sh: invoked_by omits 'CI'")

    # --- release_critical has one definition (M1) --------------------------------------------
    def test_live_opt_in_cannot_be_release_critical(self):
        data = self.mutate(lambda d: self.find(d, "tests/01-live.sh").update(
            environment="live-opt-in", opt_in="FLAG=1"))
        self.rejects(self.build(data), "tests/01-live.sh: release_critical must be false for a live-opt-in")

    def test_ci_only_target_is_not_release_critical(self):
        data = self.mutate(lambda d: self.find(d, "make:cionly").update(release_critical=True))
        self.rejects(self.build(data), "make:cionly: release_critical must be false")

    def test_release_workflow_target_is_release_critical(self):
        data = self.mutate(lambda d: self.find(d, "make:validate").update(release_critical=False))
        self.rejects(self.build(data), "make:validate: release_critical must be true")

    def test_sub_make_of_release_target_is_release_critical(self):
        data = self.mutate(lambda d: self.find(d, "make:dryrun").update(release_critical=False))
        self.rejects(self.build(data), "make:dryrun: release_critical must be true")

    def test_run_all_live_test_is_release_critical(self):
        data = self.mutate(lambda d: self.find(d, "tests/01-live.sh").update(release_critical=False))
        self.rejects(self.build(data), "tests/01-live.sh: release_critical must be true")

    def test_documented_release_step_is_release_critical(self):
        makefile = MAKEFILE + "\nrelease-preflight:\n\ttrue\n"
        data = self.mutate(lambda d: d["verifications"].append(
            entry("make:release-preflight", release_critical=False)))
        self.rejects(self.build(data, makefile=makefile), "make:release-preflight: release_critical must be true")

    # --- Make target parsing (L6) ------------------------------------------------------------
    def test_phony_only_target_rejected(self):
        makefile = ".PHONY: ghost\n" + MAKEFILE
        data = self.mutate(lambda d: d["verifications"].append(entry("make:ghost", release_critical=False)))
        self.rejects(self.build(data, makefile=makefile), "make:ghost: Make target does not exist")

    def test_assignment_is_not_a_target(self):
        for assignment in ("ghost ::= v", "ghost := v", "ghost:=v", "ghost ?= v"):
            with self.subTest(assignment=assignment):
                makefile = f"{assignment}\n" + MAKEFILE
                data = self.mutate(lambda d: d["verifications"].append(entry("make:ghost", release_critical=False)))
                self.rejects(self.build(data, makefile=makefile), "make:ghost: Make target does not exist")

    def test_double_colon_rule_is_a_target(self):
        self.assertEqual(gate.targets_of("ghost:: dep\n\ttrue\nx ::= 1\n"), {"ghost"})

    # --- categories and gaps ----------------------------------------------------------------
    def test_unknown_category(self):
        data = self.mutate(lambda d: self.find(d, "make:preflight").update(category="speed"))
        self.rejects(self.build(data), "make:preflight: unknown category 'speed'")

    def test_category_without_entry_or_gap(self):
        data = self.mutate(lambda d: d.update(gaps=[]))
        self.rejects(self.build(data), "category recovery: has neither a verification entry nor a gaps record")

    def test_gap_category_with_entries(self):
        data = self.mutate(lambda d: d["gaps"].append({"category": "security", "reason": "x"}))
        self.rejects(self.build(data), "gaps security: category also has verification entries")

    def test_gap_unknown_category(self):
        data = self.mutate(lambda d: d["gaps"].append({"category": "speed", "reason": "x"}))
        self.rejects(self.build(data), "gaps[1]: unknown category 'speed'")

    def test_gap_needs_reason(self):
        data = self.mutate(lambda d: d["gaps"][0].update(reason=""))
        self.rejects(self.build(data), "gaps recovery: reason missing or empty")

    def test_qa_category_missing(self):
        data = self.mutate(lambda d: d["categories"].pop("security"))
        self.rejects(self.build(data), "QA report category missing from categories: security")

    def test_qa_category_mapping_invalid(self):
        data = self.mutate(lambda d: d["categories"]["recovery"].update(qa_category="recovery"))
        self.rejects(self.build(data), "category recovery: qa_category 'recovery'")

    # --- generated docs ---------------------------------------------------------------------
    def test_stale_doc_table(self):
        self.rejects(self.build(docs="| stale |\n"), "generated matrix is stale", docs=True)

    def test_missing_markers(self):
        root = self.build()
        (root / gate.DOCS["ko"]).write_text("# doc without markers\n", encoding="utf-8")
        self.rejects(root, "needs exactly one", docs=True)

    def test_english_table_in_korean_doc_is_stale(self):
        root = self.build()
        (root / gate.DOCS["ko"]).write_text(
            f"{gate.BEGIN}\n{gate.render(MATRIX, 'en')}{gate.END}\n", encoding="utf-8")
        self.rejects(root, f"{gate.DOCS['ko']}: generated matrix is stale", docs=True)


if __name__ == "__main__":
    unittest.main()
