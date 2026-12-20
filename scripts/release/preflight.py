#!/usr/bin/env python3
"""Release preflight (Issue #39, T7): static gates + live drift against the release commit, fail closed.

  make release-preflight RELEASE_REV=<40-hex sha> [PREFLIGHT_OUT=<dir>]

Steps (each printed; the first failure stops the run):
  1. RELEASE_REV is a full 40-hex lowercase SHA (no prefix, no ref name)            else exit 2
  2. the working tree is clean (untracked files included) and HEAD == RELEASE_REV   else exit 2
     (the static gates and the chart render of the drift check must run on exactly the release tree)
  3. `make validate`                                                                non-zero: exit 1
     (the tree is re-checked afterwards: validate must not have changed it)
  4. scripts/ops/check-live-drift.py --expect-revision RELEASE_REV --out <evidence>
     drift exit 1 -> exit 1 (unauthorized drift); exit 2 or anything else -> exit 2 (unverifiable)
     `--skip-if-unreachable` is never passed and the wrapper accepts no passthrough arguments.
  5. the evidence report must say untracked_checked: true and name RELEASE_REV      else exit 2
  6. PREFLIGHT PASS <sha> + the evidence path                                       exit 0

Exit 0 = pass, 1 = static gates failed or unauthorized drift, 2 = input/tree/cluster/revision unverifiable
(preflight NOT passed). Through `make` any failure is make's exit 2; the script's own code is printed in the
`PREFLIGHT FAIL (exit N)` line and in make's `Error N`. The drift check reads the cluster selected by KUBECONFIG (read-only, kubectl get only).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Callable

REPO_ROOT = Path(__file__).resolve().parents[2]
DRIFT_SCRIPT = REPO_ROOT / "scripts" / "ops" / "check-live-drift.py"
DEFAULT_OUT = "dist/preflight"
SHA_RE = re.compile(r"[0-9a-f]{40}")
EXIT_PASS, EXIT_FAIL, EXIT_UNVERIFIABLE = 0, 1, 2

# runner(cmd, capture) -> CompletedProcess. capture=True: text stdout/stderr captured (git queries);
# capture=False: output inherited (make validate, drift check). Injectable for tests.
Runner = Callable[[list[str], bool], subprocess.CompletedProcess]


def default_runner(cmd: list[str], capture: bool) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, cwd=REPO_ROOT, text=True, capture_output=capture)
    except OSError as exc:
        return subprocess.CompletedProcess(cmd, 127, "", f"{cmd[0]}: {exc}")


def utc_stamp() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def step(msg: str) -> None:
    print(f"preflight: {msg}", flush=True)


def fail(code: int, msg: str) -> int:
    print(f"PREFLIGHT FAIL (exit {code}): {msg}", file=sys.stderr, flush=True)
    return code


def tree_problem(rev: str, run: Runner) -> str | None:
    """None when the working tree is clean and HEAD == rev; otherwise why not."""
    status = run(["git", "-C", str(REPO_ROOT), "status", "--porcelain", "--untracked-files=all"], True)
    if status.returncode != 0:
        return f"git status failed: {(status.stderr or '').strip() or status.returncode}"
    lines = [line for line in status.stdout.splitlines() if line.strip()]
    if lines:
        shown = "\n".join(f"    {line}" for line in lines[:20])
        more = f"\n    ... {len(lines) - 20} more" if len(lines) > 20 else ""
        return f"working tree is not clean (untracked files included):\n{shown}{more}"
    head = run(["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"], True)
    if head.returncode != 0:
        return f"git rev-parse HEAD failed: {(head.stderr or '').strip() or head.returncode}"
    if head.stdout.strip() != rev:
        return f"HEAD {head.stdout.strip()} != RELEASE_REV {rev}: check out the release commit first"
    return None


def preflight(rev: str, out_dir: str, run: Runner = default_runner, stamp: Callable[[], str] = utc_stamp) -> int:
    step(f"1/6 RELEASE_REV format: {rev!r}")
    if not SHA_RE.fullmatch(rev or ""):
        return fail(EXIT_UNVERIFIABLE, "RELEASE_REV must be a full 40-hex lowercase commit SHA (no prefix, no ref name)")

    step("2/6 working tree clean and HEAD == RELEASE_REV")
    problem = tree_problem(rev, run)
    if problem:
        return fail(EXIT_UNVERIFIABLE, problem)

    step("3/6 make validate (static gates on the release tree)")
    if run(["make", "--no-print-directory", "validate"], False).returncode != 0:
        return fail(EXIT_FAIL, "static gates failed (make validate); drift check not run")
    problem = tree_problem(rev, run)
    if problem:
        return fail(EXIT_UNVERIFIABLE, f"after make validate: {problem}")

    out = Path(out_dir)
    if not out.is_absolute():
        out = REPO_ROOT / out
    try:
        out.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return fail(EXIT_UNVERIFIABLE, f"cannot create evidence directory {out}: {exc}")
    evidence = out / f"drift-{rev[:12]}-{stamp()}.json"
    step(f"4/6 live drift check against {rev} (KUBECONFIG={os.environ.get('KUBECONFIG', '<unset>')})")
    drift = run([sys.executable, str(DRIFT_SCRIPT), "--expect-revision", rev, "--out", str(evidence)], False)
    if drift.returncode == 1:
        return fail(EXIT_FAIL, f"unauthorized drift (evidence: {evidence})")
    if drift.returncode == 2:
        return fail(EXIT_UNVERIFIABLE, "cluster/revision unverifiable (drift check exit 2) - preflight NOT passed")
    if drift.returncode != 0:
        return fail(EXIT_UNVERIFIABLE, f"drift check exited {drift.returncode} - preflight NOT passed")

    step(f"5/6 evidence report {evidence}")
    try:
        report = json.loads(evidence.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return fail(EXIT_UNVERIFIABLE, f"cannot read the drift evidence report: {exc}")
    if not isinstance(report, dict) or report.get("untracked_checked") is not True:
        return fail(EXIT_UNVERIFIABLE, "drift report does not say untracked_checked: true - preflight NOT passed")
    if report.get("expected_revision") != rev:
        return fail(EXIT_UNVERIFIABLE, f"drift report expected_revision {report.get('expected_revision')!r} != {rev}")
    summary = report.get("summary")
    if not isinstance(summary, dict) or summary.get("unauthorized") != 0:
        return fail(EXIT_UNVERIFIABLE, "drift exited 0 but the report does not show unauthorized=0 - preflight NOT passed")

    step("6/6 done")
    print(f"PREFLIGHT PASS {rev}")
    print(f"evidence: {evidence}")
    return EXIT_PASS


def main(argv: list[str] | None = None, run: Runner = default_runner) -> int:
    ap = argparse.ArgumentParser(description="Release preflight: make validate + live drift check (Issue #39 T7)",
                                 allow_abbrev=False)
    ap.add_argument("--rev", required=True, help="release commit: full 40-hex lowercase SHA")
    ap.add_argument("--out-dir", default=DEFAULT_OUT, help=f"evidence directory (default {DEFAULT_OUT}, repo-relative)")
    args = ap.parse_args(argv)  # unknown/passthrough arguments (e.g. --skip-if-unreachable) exit 2 here
    return preflight(args.rev, args.out_dir or DEFAULT_OUT, run)


if __name__ == "__main__":
    sys.exit(main())
