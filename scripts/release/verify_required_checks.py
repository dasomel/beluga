#!/usr/bin/env python3
"""Fail unless the SAST workflow run for the release commit succeeded (Issue #100).

Usage: verify_required_checks.py <RUNS.jsonl> <JOBS.jsonl> <commit-sha> [--identity-out <FILE>]

RUNS.jsonl: workflow runs (`gh api --paginate .../actions/runs?head_sha=<sha> --jq
'.workflow_runs[]'`); JOBS.jsonl: their jobs (`.../actions/runs/<id>/jobs --jq '.jobs[]'`).
A run counts only if it is `.github/workflows/sast.yml`, event `push`, branch `main`
and head_sha equals the release commit — matching by workflow identity rather than a
check name any app could publish. The newest such run (highest id) must be completed,
and each required job in it must have conclusion `success`; skipped, neutral,
cancelled, pending, absent or unparsable input all block the release (fail closed).

#31: with `--identity-out`, a PASS also writes the identity of that verified run (run_id,
run_attempt, head_sha, workflow) as JSON. release.yml downloads the run's Trivy reports by this
run id, so the reports bundled as release evidence come from exactly the run this gate verified;
`select_run` is the single selection used for both. Nothing is written on FAIL.
"""
import json
import sys

WORKFLOW_PATH = ".github/workflows/sast.yml"
REQUIRED_JOBS = ("trivy-config", "trivy-secrets")


def parse_stream(text: str) -> list:
    """Concatenated/line-delimited JSON values (multi-page gh output); lists are flattened."""
    decoder, idx, out, text = json.JSONDecoder(), 0, [], text.strip()
    while idx < len(text):
        obj, idx = decoder.raw_decode(text, idx)
        out.extend(obj if isinstance(obj, list) else [obj])
        while idx < len(text) and text[idx].isspace():
            idx += 1
    return out


def select_run(runs: list, sha: str):
    """The newest (highest id) sast.yml push run on main for `sha`, or None. Not yet checked for success."""
    candidates = [r for r in runs
                  if str(r["path"]).split("@")[0] == WORKFLOW_PATH and r["event"] == "push"
                  and r["head_branch"] == "main" and r["head_sha"] == sha]
    return max(candidates, key=lambda r: r["id"]) if candidates else None


def run_identity(run: dict) -> dict:
    """Identity of a selected run, as bundled in the release evidence (`sast-identity.json`)."""
    for key in ("id", "run_attempt"):
        if type(run.get(key)) is not int or run[key] < 1:
            raise ValueError(f"run {key} is not a positive integer: {run.get(key)!r}")
    return {"run_id": run["id"], "run_attempt": run["run_attempt"], "head_sha": run["head_sha"],
            "workflow": WORKFLOW_PATH}


def evaluate_selected(runs_text: str, jobs_text: str, sha: str, required=REQUIRED_JOBS) -> tuple[list[str], dict | None]:
    """(errors, identity of the verified run); the identity is None unless errors is empty."""
    try:
        runs, jobs = parse_stream(runs_text), parse_stream(jobs_text)
        run = select_run(runs, sha)
        if run is None:
            return [f"no {WORKFLOW_PATH} push run on main for commit {sha}"], None
        if run["status"] != "completed" or run["conclusion"] != "success":
            return [f"{WORKFLOW_PATH} run {run['id']}: status={run['status']} conclusion={run['conclusion']}"], None
        mine = {}
        for job in jobs:
            if job["run_id"] == run["id"]:
                mine[job["name"]] = job
        errors = []
        for name in required:
            job = mine.get(name)
            if job is None:
                errors.append(f"required job not found in run {run['id']}: {name}")
            elif job["conclusion"] != "success":
                errors.append(f"required job {name}: status={job['status']} conclusion={job['conclusion']}")
        if errors:
            return errors, None
        return [], run_identity(run)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        return [f"unparsable runs/jobs input: {exc!r}"], None


def evaluate(runs_text: str, jobs_text: str, sha: str, required=REQUIRED_JOBS) -> list[str]:
    return evaluate_selected(runs_text, jobs_text, sha, required)[0]


def main(argv: list[str]) -> int:
    identity_out = None
    if len(argv) == 6 and argv[4] == "--identity-out":
        argv, identity_out = argv[:4], argv[5]
    if len(argv) != 4:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        runs_text = open(argv[1], encoding="utf-8").read()
        jobs_text = open(argv[2], encoding="utf-8").read()
    except OSError as exc:
        print(f"release check gate FAIL: {exc}", file=sys.stderr)
        return 1
    errors, identity = evaluate_selected(runs_text, jobs_text, argv[3])
    if not errors and identity_out is not None:
        try:
            with open(identity_out, "x", encoding="utf-8") as handle:
                handle.write(json.dumps(identity, sort_keys=True, indent=2) + "\n")
        except OSError as exc:
            errors = [f"cannot write the run identity: {exc}"]
    for err in errors:
        print(f"release check gate FAIL: {err}", file=sys.stderr)
    if not errors:
        print(f"release check gate PASS ({', '.join(REQUIRED_JOBS)}; {WORKFLOW_PATH} run {identity['run_id']} "
              f"attempt {identity['run_attempt']})")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
