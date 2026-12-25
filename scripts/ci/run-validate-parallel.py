#!/usr/bin/env python3
"""Run every `make validate` command, several at a time: run-validate-parallel.py <make command> (default: make validate).

The `validate` recipe in the Makefile stays the only list of checks. This runner asks make for it: `make validate`
is run once with SHELL set to this file, so make hands over each fully expanded recipe line, which is recorded and
not executed. The recorded lines are then run with /bin/sh, up to VALIDATE_JOBS at once (default: CPU count, max 4).

Differences from `make validate`: every command runs even after a failure, and all failures are listed at the end.
Fails closed: an empty or short recording, or a command without a result, is an error.
The checks must not depend on each other's order or on files another check writes. The recipe must not use $(shell ...)
or target-specific exports: neither reaches the recorded commands.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RECORD_ENV = "BELUGA_VALIDATE_RECORD"
# A recording well below the real recipe (180 commands) means the capture broke, not that the checks went away.
MIN_COMMANDS = 170
# Started first so that one long check does not run alone at the end. Affects order only.
SLOW_FIRST = ("test_build_override_lock", "test_bootstrap_image_lock", "test_image_lock_followups",
              "test_trino_mask_e2e", "test_image_digest_lock", "tests/14-",
              "test_data_standards_lineage_edges", "test_release_evidence", "test_helm_override_lock",
              "check-pin-enforcement", "test_airflow_bounded_shutdown", "test_live_drift", "test_runtime_pylocks")
HEADING = re.compile(r'echo "[^"`$]*"')


def record(argv: list[str]) -> int:
    """Act as make's SHELL: append the command to the record file and run nothing."""
    with open(os.environ[RECORD_ENV], "a", encoding="utf-8") as handle:
        handle.write(argv[-1] + "\0")
    return 0


def recipe_commands(make: list[str], root: Path = ROOT) -> list[str]:
    """The expanded recipe lines the make command would run, without the lines that only print a heading."""
    with tempfile.TemporaryDirectory(prefix="beluga-validate-") as tmp:
        log = Path(tmp) / "commands"
        log.touch()
        env = {k: v for k, v in os.environ.items() if k not in ("MAKEFLAGS", "MFLAGS", "MAKELEVEL")}
        subprocess.run([*make, f"SHELL={Path(__file__).resolve()}"], cwd=root, env={**env, RECORD_ENV: str(log)}, check=True, stdout=subprocess.DEVNULL)
        lines = [c for c in log.read_text(encoding="utf-8").split("\0") if c]
    return [c for c in lines if not HEADING.fullmatch(c.strip())]


def run_one(command: str, root: Path = ROOT) -> tuple[int, float, str]:
    start = time.monotonic()
    done = subprocess.run(["/bin/sh", "-c", command], cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, errors="replace")
    return done.returncode, time.monotonic() - start, done.stdout


def run_all(commands: list[str], jobs: int, root: Path = ROOT) -> int:
    order = sorted(range(len(commands)),
                   key=lambda i: next((n for n, s in enumerate(SLOW_FIRST) if s in commands[i]), len(SLOW_FIRST)))
    results: dict[int, tuple[int, float]] = {}
    start = time.monotonic()
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = {pool.submit(run_one, commands[i], root): i for i in order}
        for future in as_completed(futures):
            i = futures[future]
            code, seconds, output = future.result()
            results[i] = (code, seconds)
            print(f"\n=== [{len(results)}/{len(commands)}] {'ok' if code == 0 else f'FAILED ({code})'} "
                  f"{seconds:.1f}s: {commands[i]}\n{output.rstrip()}", flush=True)
    failed = [i for i in range(len(commands)) if results.get(i, (1, 0.0))[0] != 0]
    slowest = sorted(results, key=lambda i: -results[i][1])[:5]
    print(f"\nvalidate: {len(commands) - len(failed)}/{len(commands)} commands passed in "
          f"{time.monotonic() - start:.0f}s with {jobs} job(s); slowest: "
          + ", ".join(f"{results[i][1]:.0f}s {commands[i].split(chr(10))[0][:70]}" for i in slowest))
    for i in failed:
        print(f"FAILED: {commands[i]}")
    return 1 if failed else 0


def main(argv: list[str]) -> int:
    if RECORD_ENV in os.environ:
        print(f"FAIL: {RECORD_ENV} is set outside a recording; the checks would not run (fail closed)")
        return 1
    commands = recipe_commands(argv or ["make", "--no-print-directory", "validate"])
    if len(commands) < MIN_COMMANDS:
        print(f"FAIL: only {len(commands)} validate command(s) recorded, expected at least {MIN_COMMANDS} — the recipe "
              "was not captured (fail closed)")
        return 1
    raw = os.environ.get("VALIDATE_JOBS", "")
    if raw and not (raw.isdigit() and int(raw) > 0):
        print(f"FAIL: VALIDATE_JOBS must be a positive integer, got {raw!r}")
        return 1
    return run_all(commands, int(raw) if raw else min(4, os.cpu_count() or 1))


if __name__ == "__main__":
    # make calls its SHELL as `<shell> -c <command>`; anything else is a normal run
    sys.exit(record(sys.argv[1:]) if os.environ.get(RECORD_ENV) and sys.argv[1:2] == ["-c"] else main(sys.argv[1:]))
