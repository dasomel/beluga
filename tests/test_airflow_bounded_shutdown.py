#!/usr/bin/env python3
"""D-AIRFLOW-EXIT-1: the Airflow start script's cleanup() must not wait unboundedly on children.

/clean-logs traps TERM but bash defers the trap until its foreground sleep returns (up to 15 min), so an
unbounded `wait` left the container alive and not Ready after the scheduler died. This runs the real
cleanup() from 07-airflow.yaml against such a child and requires the shell to exit within the bound.
"""
import os
import re
import subprocess
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = Path(os.environ.get("AIRFLOW_TEMPLATE", ROOT / "gitops/charts/beluga-data/templates/07-airflow.yaml"))


def cleanup_function() -> str:
    text = TEMPLATE.read_text(encoding="utf-8")
    match = re.search(r"^( *)cleanup\(\) \{\n(.*?)^\1\}\n", text, re.S | re.M)
    if not match:
        raise AssertionError("cleanup() not found in 07-airflow.yaml")
    indent = match.group(1)
    return "\n".join(line[len(indent):] if line.startswith(indent) else line
                     for line in match.group(0).splitlines())


class BoundedShutdownTest(unittest.TestCase):
    def run_script(self, child: str) -> float:
        script = (cleanup_function() + "\n"
                  "trap cleanup SIGTERM SIGINT EXIT\n"
                  f"{child} >/dev/null 2>&1 &\n"
                  "sleep 1\n"  # the scheduler exits; the start script then calls cleanup
                  "cleanup\n"
                  "exit 1\n")
        start = time.monotonic()
        # Output to /dev/null: an orphaned grandchild (the killed child's sleep) must not hold a pipe open.
        subprocess.run(["bash", "-c", script], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=90)
        return time.monotonic() - start

    def test_term_deferring_child_is_killed_within_the_bound(self):
        # Like /clean-logs: `trap exit TERM` with a long foreground sleep defers the exit.
        elapsed = self.run_script("bash -c 'trap exit TERM; while true; do sleep 300; done'")
        self.assertLess(elapsed, 40, "cleanup() must SIGKILL children that ignore TERM within ~20s")

    def test_prompt_children_exit_without_waiting_for_the_bound(self):
        elapsed = self.run_script("sleep 300")
        self.assertLess(elapsed, 10)


if __name__ == "__main__":
    unittest.main()
