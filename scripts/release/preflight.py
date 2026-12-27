#!/usr/bin/env python3
"""Release preflight (Issue #39, T7): static gates, live drift against a named commit and certificates, fail closed.

  make release-preflight RELEASE_REV=<40-hex sha> [PREFLIGHT_OUT=<dir>]     (KUBECONFIG must be set)

RELEASE_REV is the commit the cluster must be synced at, and the tree validated is exactly that commit. The
Applications track `targetRevision: HEAD`, so the cluster cannot be at the release SHA before promotion, and a
synced revision other than RELEASE_REV is an unauthorized `sync` finding. Therefore:
  - BEFORE promotion: run it on a clean checkout of the currently deployed/synced SHA (proves the cluster matches
    Git as it stands now, so the promotion does not start from, or hide, existing drift);
  - AFTER promotion, once ArgoCD has synced: run it on the release SHA (proves the release landed without drift).

Steps (each printed; the first failure stops the run):
  1. RELEASE_REV is a full 40-hex lowercase SHA (no prefix, no ref name)            else exit 2
  2. KUBECONFIG is set and non-empty (the shared ~/.kube/config context changes)    else exit 2
  3. the working tree is clean (untracked files included) and HEAD == RELEASE_REV   else exit 2
     (the static gates and the chart render of the drift check must run on exactly this tree)
  4. `make validate`                                                                non-zero: exit 1
     (the tree is re-checked afterwards: validate must not have changed it)
  5. cluster identity, local kubeconfig reads only (`kubectl config current-context`,
     `kubectl config view --minify` server; $KUBECTL honoured like the drift script)  unreadable: exit 2
  6. scripts/ops/check-live-drift.py --expect-revision RELEASE_REV --out <evidence>
     exit 1 with a readable report showing unauthorized > 0 -> exit 1 (unauthorized drift); exit 1 without
     one, exit 2 or anything else -> exit 2 (not a drift verdict / unverifiable).
     `--skip-if-unreachable` is never passed and the wrapper accepts no passthrough arguments.
  7. the report must say untracked_checked: true, name RELEASE_REV, unauthorized 0  else exit 2
  8. scripts/release/certificate_check.py (Issue #47, kubectl get only): certificates Ready and outside the
     expiry window, CA trust present and current                                   exit 1 -> 1, other -> 2
  PREFLIGHT PASS <sha> + the evidence path; exit 0.
Once the drift step has run, a sidecar `<evidence>.meta.json` (release_rev, kubeconfig, context, server, UTC
timestamps, validate result, drift and certificate check exit codes, preflight result) is written next to the report and printed.

Exit 0 = pass, 1 = static gates failed, unauthorized drift or a certificate/CA trust finding, 2 = input/tree/kubeconfig/cluster/revision unverifiable
(preflight NOT passed). Through `make` any failure is make's exit 2; the script's own code is printed in the
`PREFLIGHT FAIL (exit N)` line and in make's `Error N`. The drift and certificate checks are read-only (kubectl get only).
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
CERT_SCRIPT = REPO_ROOT / "scripts" / "release" / "certificate_check.py"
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


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def iso(t: dt.datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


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
        return f"HEAD {head.stdout.strip()} != RELEASE_REV {rev}: check out RELEASE_REV first"
    return None


def cluster_identity(run: Runner, kubectl: str) -> tuple[str, str] | str:
    """(context, server) from local kubeconfig reads (no API call); a string is the reason it failed."""
    ctx = run([kubectl, "config", "current-context"], True)
    server = run([kubectl, "config", "view", "--minify", "-o", "jsonpath={.clusters[0].cluster.server}"], True)
    for what, res in (("kubectl config current-context", ctx), ("kubectl config view --minify", server)):
        if res.returncode != 0 or not (res.stdout or "").strip():
            return f"{what} failed or empty: {(res.stderr or '').strip() or res.returncode}"
    return ctx.stdout.strip(), server.stdout.strip()


def read_report(evidence: Path) -> dict | None:
    try:
        report = json.loads(evidence.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return report if isinstance(report, dict) else None


def unauthorized_count(report: dict) -> object:
    summary = report.get("summary")
    return summary.get("unauthorized") if isinstance(summary, dict) else None


def preflight(rev: str, out_dir: str, run: Runner = default_runner, now: Callable[[], dt.datetime] = utc_now,
              env: dict | None = None) -> int:
    env = os.environ if env is None else env
    started = now()
    step(f"1/8 RELEASE_REV format: {rev!r}")
    if not SHA_RE.fullmatch(rev or ""):
        return fail(EXIT_UNVERIFIABLE, "RELEASE_REV must be a full 40-hex lowercase commit SHA (no prefix, no ref name)")

    step("2/8 KUBECONFIG set")
    kubeconfig = env.get("KUBECONFIG") or ""
    if not kubeconfig.strip():
        return fail(EXIT_UNVERIFIABLE, "KUBECONFIG is unset or empty: the shared ~/.kube/config current-context changes "
                                       "often (AGENTS.md); point KUBECONFIG at an isolated copy of the target cluster")

    step("3/8 working tree clean and HEAD == RELEASE_REV")
    problem = tree_problem(rev, run)
    if problem:
        return fail(EXIT_UNVERIFIABLE, problem)

    step("4/8 make validate (static gates on exactly this tree)")
    if run(["make", "--no-print-directory", "validate"], False).returncode != 0:
        return fail(EXIT_FAIL, "static gates failed (make validate); drift check not run")
    problem = tree_problem(rev, run)
    if problem:
        return fail(EXIT_UNVERIFIABLE, f"after make validate: {problem}")

    step(f"5/8 cluster identity (local kubeconfig reads, KUBECONFIG={kubeconfig})")
    identity = cluster_identity(run, env.get("KUBECTL") or "kubectl")
    if isinstance(identity, str):
        return fail(EXIT_UNVERIFIABLE, f"cannot read the cluster identity: {identity}")
    context, server = identity
    print(f"preflight: context={context} server={server}", flush=True)

    out = Path(out_dir)
    if not out.is_absolute():
        out = REPO_ROOT / out
    try:
        out.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return fail(EXIT_UNVERIFIABLE, f"cannot create evidence directory {out}: {exc}")
    drift_started = now()
    evidence = out / f"drift-{rev[:12]}-{drift_started.strftime('%Y%m%dT%H%M%SZ')}.json"
    meta_path = Path(f"{evidence}.meta.json")
    step(f"6/8 live drift check against {rev}")
    drift = run([sys.executable, str(DRIFT_SCRIPT), "--expect-revision", rev, "--out", str(evidence)], False)

    certificates_exit: int | None = None

    def finish(code: int, msg: str) -> int:
        meta = {"release_rev": rev, "kubeconfig": kubeconfig, "context": context, "server": server,
                "started_utc": iso(started), "drift_started_utc": iso(drift_started), "finished_utc": iso(now()),
                "validate": "passed", "drift_exit": drift.returncode, "drift_report": str(evidence),
                "certificate_check_exit": certificates_exit,
                "preflight_exit": code, "result": "PASS" if code == EXIT_PASS else "FAIL", "message": msg}
        text = json.dumps(meta, indent=2, sort_keys=True) + "\n"
        try:
            meta_path.write_text(text, encoding="utf-8")
        except OSError as exc:
            return fail(EXIT_UNVERIFIABLE, f"cannot write {meta_path}: {exc}")
        print(f"preflight: meta {meta_path}\n{text}", end="", flush=True)
        if code != EXIT_PASS:
            return fail(code, msg)
        print(f"PREFLIGHT PASS {rev}")
        print(f"evidence: {evidence}")
        print(f"meta: {meta_path}")
        return EXIT_PASS

    if drift.returncode not in (0, 1):
        if drift.returncode == 2:
            return finish(EXIT_UNVERIFIABLE, "cluster/revision unverifiable (drift check exit 2) - preflight NOT passed")
        return finish(EXIT_UNVERIFIABLE, f"drift check exited {drift.returncode} - preflight NOT passed")
    report = read_report(evidence)
    if drift.returncode == 1:
        if report is None:
            return finish(EXIT_UNVERIFIABLE, "drift script failed without a readable report (not a drift verdict)")
        count = unauthorized_count(report)
        if not isinstance(count, int) or isinstance(count, bool) or count <= 0:
            return finish(EXIT_UNVERIFIABLE, f"drift exited 1 but the report shows unauthorized={count!r} "
                                             "(not a drift verdict) - preflight NOT passed")
        return finish(EXIT_FAIL, f"unauthorized drift: {count} finding(s) (evidence: {evidence})")

    step(f"7/8 evidence report {evidence}")
    if report is None:
        return finish(EXIT_UNVERIFIABLE, "cannot read the drift evidence report - preflight NOT passed")
    if report.get("untracked_checked") is not True:
        return finish(EXIT_UNVERIFIABLE, "drift report does not say untracked_checked: true - preflight NOT passed")
    if report.get("expected_revision") != rev:
        return finish(EXIT_UNVERIFIABLE, f"drift report expected_revision {report.get('expected_revision')!r} != {rev}")
    count = unauthorized_count(report)
    if type(count) is not int or count != 0:
        return finish(EXIT_UNVERIFIABLE, "drift exited 0 but the report does not show unauthorized=0 - preflight NOT passed")

    step("8/8 certificates and CA trust (read-only)")
    certificates_exit = run([sys.executable, str(CERT_SCRIPT)], False).returncode
    if certificates_exit == 1:
        return finish(EXIT_FAIL, "certificate or CA trust finding (see the FAIL lines; docs/certificate-lifecycle.md 3.3)")
    if certificates_exit != 0:
        return finish(EXIT_UNVERIFIABLE, f"certificate check exited {certificates_exit} - preflight NOT passed")
    return finish(EXIT_PASS, "no unauthorized drift; certificates and CA trust passed")


def main(argv: list[str] | None = None, run: Runner = default_runner) -> int:
    ap = argparse.ArgumentParser(description="Release preflight: make validate, live drift check against --rev (Issue #39 T7) and certificates (#47). "
                                             "Before promotion pass the deployed SHA, after promotion the release SHA; "
                                             "KUBECONFIG must be set",
                                 allow_abbrev=False)
    ap.add_argument("--rev", required=True,
                    help="full 40-hex lowercase SHA the cluster must be synced at: before promotion the currently "
                         "deployed/synced SHA, after promotion (once ArgoCD has synced) the release SHA")
    ap.add_argument("--out-dir", default=DEFAULT_OUT, help=f"evidence directory (default {DEFAULT_OUT}, repo-relative)")
    args = ap.parse_args(argv)  # unknown/passthrough arguments (e.g. --skip-if-unreachable) exit 2 here
    return preflight(args.rev, args.out_dir or DEFAULT_OUT, run)


if __name__ == "__main__":
    sys.exit(main())
