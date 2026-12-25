#!/usr/bin/env python3
"""scripts/ci/run-validate-parallel.py runs exactly the `validate` recipe and never hides a failure."""
import contextlib
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("run_validate_parallel", ROOT / "scripts/ci/run-validate-parallel.py")
runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runner)
MAKE = ["make", "--no-print-directory", "validate"]


class RunValidateParallelTests(unittest.TestCase):
    def recipe(self, body: str) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "Makefile").write_text(body, encoding="utf-8")
            commands = runner.recipe_commands(MAKE, Path(tmp))
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ["Makefile"], "recording ran a command")
            return commands

    def run_all(self, commands: list[str], jobs: int = 2) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = runner.run_all(commands, jobs)
        return code, out.getvalue()

    def test_every_line_of_the_real_recipe_is_recorded(self):
        text = (ROOT / "Makefile").read_text(encoding="utf-8").split("\nvalidate:\n", 1)[1]
        lines: list[str] = []
        for line in text.split("\n"):
            if not line.startswith("\t"):
                break
            if lines and lines[-1].endswith("\\"):
                lines[-1] += "\n" + line
            else:
                lines.append(line[1:].lstrip("@"))
        expected = [line for line in lines if not runner.HEADING.fullmatch(line.strip())]
        commands = runner.recipe_commands(MAKE)
        self.assertEqual(len(commands), len(expected))
        self.assertGreaterEqual(len(commands), runner.MIN_COMMANDS)

    def test_lines_are_expanded_and_not_executed(self):
        commands = self.recipe('X = 1\nvalidate:\n\t@echo "Checking..."\n\t@for f in a b; do touch $$f$(X); done\n'
                               "\t$(MAKE) sub\n\ttouch c\nsub:\n\ttouch d\n")
        self.assertEqual(commands[0], "for f in a b; do touch $f1; done")
        self.assertTrue(commands[1].endswith("make sub"), commands)
        self.assertEqual(commands[2:], ["touch c"])

    def test_heading_with_a_command_is_kept(self):
        self.assertEqual(len(self.recipe('validate:\n\t@echo "x" && false\n\t@echo "$$(false)"\n')), 2)

    def test_one_failure_fails_the_run_and_the_rest_still_run(self):
        code, out = self.run_all(["echo first", "echo broken; exit 3", "echo last"])
        self.assertEqual(code, 1)
        for needle in ("first", "last", "FAILED (3)", "2/3 commands passed", "FAILED: echo broken; exit 3"):
            self.assertIn(needle, out)

    def test_all_passing(self):
        code, out = self.run_all(["true"] * 5, jobs=3)
        self.assertEqual((code, "5/5 commands passed" in out), (0, True))

    def test_short_recording_and_bad_job_count_fail_closed(self):
        with contextlib.redirect_stdout(io.StringIO()):
            with mock.patch.object(runner, "recipe_commands", return_value=["true"] * 3):
                self.assertEqual(runner.main([]), 1)
            with mock.patch.object(runner, "recipe_commands", return_value=["true"] * runner.MIN_COMMANDS):
                for value in ("0", "-1", "many"):
                    with mock.patch.dict(os.environ, {"VALIDATE_JOBS": value}):
                        self.assertEqual(runner.main([]), 1, value)


    def test_leaked_record_variable_fails_instead_of_skipping_the_checks(self):
        for leaked in ("", "/dev/null"):
            done = subprocess.run([sys.executable, str(ROOT / "scripts/ci/run-validate-parallel.py"), *MAKE], text=True,
                                  capture_output=True, env={**os.environ, runner.RECORD_ENV: leaked}, timeout=60)
            self.assertEqual(done.returncode, 1, done.stdout)
            self.assertIn("fail closed", done.stdout)


if __name__ == "__main__":
    unittest.main()
