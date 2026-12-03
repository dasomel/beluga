#!/usr/bin/env python3
"""D-CI-EGRESS-1 (#103): every CI job runs with blocking Harden-Runner egress (stdlib + PyYAML).

Acceptance criterion of #103: "a malicious/suspicious package or build script cannot use
unrestricted CI egress". For every job in .github/workflows/*.yml (and *.yaml) that has steps:
  1. the first step is step-security/harden-runner pinned to a 40-hex commit SHA;
  2. its `egress-policy` is `block`;
  3. its `allowed-endpoints` is a non-empty, duplicate-free list of explicit `host:port` entries.
     A host is a lower-case DNS name with at least two labels; no wildcard is allowed at all
     (multi-tenant suffixes such as `*.blob.core.windows.net` would admit attacker-owned accounts);
  4. the Harden-Runner step sets neither `if:` nor `continue-on-error:`, and the job has no
     job-level `container:` (block mode does not apply inside a job container).
Exceptions live in scripts/ci/harden-runner-baseline.yaml: `allow: audit` lets one job keep
`egress-policy: audit` (rule 1 still applies), `allow: missing` lets one job have no
Harden-Runner step. Each entry needs a reason; an entry that matches no job or is no longer
needed fails (stale), so the list only shrinks.
Jobs that call a reusable workflow (job-level `uses:`) have no steps and are skipped; a local
reusable workflow is checked as its own file.

Limits (static): the allow-lists are derived by reading each job's steps, scripts and
Dockerfiles, not from a StepSecurity baseline. This gate proves only the policy shape; whether
an endpoint is missing shows up as a blocked request in the job's own run.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

try:
    import yaml
except ImportError:
    print("error: PyYAML is required; install the pinned CI requirements (see requirements-ci.txt)", file=sys.stderr)
    sys.exit(2)

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"
BASELINE_PATH = Path(__file__).resolve().parent / "harden-runner-baseline.yaml"

HARDEN_RUNNER = re.compile(r"^step-security/harden-runner@([0-9a-f]{40})$")
LABEL = r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?"
ENDPOINT = re.compile(rf"^{LABEL}(?:\.{LABEL})+:([0-9]{{1,5}})$")
ALLOW_KINDS = ("audit", "missing")


def load_baseline(path: Path) -> dict[tuple[str, str], str]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("exceptions"), list):
        raise ValueError(f"{path.name}: top-level `exceptions:` list is required")
    result: dict[tuple[str, str], str] = {}
    for i, entry in enumerate(data["exceptions"]):
        if not isinstance(entry, dict):
            raise ValueError(f"{path.name}: exception #{i} must be a mapping")
        workflow, job, allow = entry.get("workflow"), entry.get("job"), entry.get("allow")
        reason = entry.get("reason")
        if not all(isinstance(v, str) and v.strip() for v in (workflow, job, allow, reason)):
            raise ValueError(f"{path.name}: exception #{i} needs non-empty workflow, job, allow and reason")
        if allow not in ALLOW_KINDS:
            raise ValueError(f"{path.name}: exception #{i} allow must be one of {ALLOW_KINDS}, got {allow!r}")
        key = (workflow, job)
        if key in result:
            raise ValueError(f"{path.name}: duplicate exception for {workflow}/{job}")
        result[key] = allow
    return result


def endpoint_errors(where: str, raw: object) -> list[str]:
    if not isinstance(raw, str) or not raw.split():
        return [f"{where}: egress-policy block needs a non-empty allowed-endpoints list"]
    errors, seen = [], set()
    for token in raw.split():
        match = ENDPOINT.match(token)
        if not match or not 1 <= int(match.group(1)) <= 65535:
            # No wildcards at all: suffixes such as *.blob.core.windows.net or *.githubusercontent.com
            # are multi-tenant, so a wildcard would let a build upload to an attacker-owned account.
            errors.append(f"{where}: allowed endpoint {token!r} is not an explicit lower-case host:port "
                          "(wildcards are not allowed)")
            continue
        if token in seen:
            errors.append(f"{where}: duplicate allowed endpoint {token!r}")
        seen.add(token)
    return errors


def job_errors(workflow: str, job: str, spec: object, allow: str | None) -> tuple[list[str], bool]:
    """Return (errors, exception_used) for one job."""
    where = f"{workflow}/{job}"
    if not isinstance(spec, dict):
        return [f"{where}: job must be a mapping"], False
    if "uses" in spec and "steps" not in spec:
        return [], False  # reusable workflow call: no steps of its own
    steps = spec.get("steps")
    if not isinstance(steps, list) or not steps:
        return [f"{where}: job has no steps list"], False
    hr_indexes = [i for i, s in enumerate(steps)
                  if isinstance(s, dict) and str(s.get("uses", "")).startswith("step-security/harden-runner@")]
    if not hr_indexes:
        if allow == "missing":
            return [], True
        return [f"{where}: no step-security/harden-runner step (add it as the first step in block mode)"], False
    errors: list[str] = []
    if allow == "missing":
        errors.append(f"{where}: baseline says `allow: missing` but the job has harden-runner (stale entry)")
    if hr_indexes[0] != 0:
        errors.append(f"{where}: harden-runner is step #{hr_indexes[0] + 1}; it must be the first step")
    if "container" in spec:
        errors.append(f"{where}: job-level `container:` is not supported (harden-runner cannot block egress there)")
    step = steps[hr_indexes[0]]
    for key in ("if", "continue-on-error"):
        if key in step:
            errors.append(f"{where}: harden-runner step must not set `{key}:` (it could switch enforcement off)")
    if not HARDEN_RUNNER.match(str(step.get("uses", ""))):
        errors.append(f"{where}: harden-runner must be pinned to a 40-hex commit SHA")
    inputs = step.get("with") or {}
    if not isinstance(inputs, dict):
        return errors + [f"{where}: harden-runner `with:` must be a mapping"], False
    policy = inputs.get("egress-policy")
    if policy == "block":
        if allow == "audit":
            errors.append(f"{where}: baseline says `allow: audit` but the job already blocks (stale entry)")
        errors += endpoint_errors(where, inputs.get("allowed-endpoints"))
        return errors, False
    if policy == "audit" and allow == "audit":
        return errors, True
    if policy == "audit":
        return errors + [f"{where}: egress-policy audit is not in {BASELINE_PATH.name}; use block "
                         "with allowed-endpoints or add a reviewed exception"], False
    return errors + [f"{where}: egress-policy must be `block` (got {policy!r})"], False


def evaluate(workflows_dir: Path, baseline_path: Path) -> tuple[list[str], int, int]:
    baseline = load_baseline(baseline_path)
    files = sorted([*workflows_dir.glob("*.yml"), *workflows_dir.glob("*.yaml")])
    if not files:
        return [f"no workflow files under {workflows_dir}"], 0, 0
    errors: list[str] = []
    seen: set[tuple[str, str]] = set()
    used: set[tuple[str, str]] = set()
    jobs_checked = 0
    for path in files:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        jobs = data.get("jobs") if isinstance(data, dict) else None
        if not isinstance(jobs, dict) or not jobs:
            errors.append(f"{path.name}: no jobs mapping")
            continue
        for job, spec in jobs.items():
            key = (path.name, str(job))
            seen.add(key)
            found, exception_used = job_errors(path.name, str(job), spec, baseline.get(key))
            errors += found
            if exception_used:
                used.add(key)
            elif key in baseline and not found:
                # e.g. an entry for a reusable-workflow job that has no steps to exempt
                errors.append(f"{baseline_path.name}: stale entry {key[0]}/{key[1]} is not needed; delete it")
            jobs_checked += 1
    for key in sorted(set(baseline) - seen):
        errors.append(f"{baseline_path.name}: stale entry {key[0]}/{key[1]} matches no job; delete it")
    return errors, jobs_checked, len(used)


def main() -> int:
    try:
        errors, jobs, exceptions = evaluate(WORKFLOWS_DIR, BASELINE_PATH)
    except (OSError, ValueError, yaml.YAMLError) as error:
        print(f"Harden-Runner policy FAIL: {error}", file=sys.stderr)
        return 1
    if errors:
        print("Harden-Runner policy FAIL:", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 1
    print(f"Harden-Runner policy OK: {jobs} jobs start with harden-runner; "
          f"{jobs - exceptions} block egress with a host:port allow-list, {exceptions} baselined exception(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
