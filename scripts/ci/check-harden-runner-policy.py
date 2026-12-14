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

D-UPS-28 (#103) and D10 add build-input rules to the same per-job walk, because the egress
allow-lists decide what a job can download at run time:
  5. `runs-on` names an explicit runner label. No label may contain `latest` anywhere
     (`ubuntu-latest`, `macos-latest-xlarge`, `latest-foo`). A label in a GitHub-hosted family
     (starting with `ubuntu`, `macos` or `windows`, case-insensitive) must be the versioned form
     `ubuntu-NN.NN[-arm]`, `macos-NN[-suffix...]` or `windows-NN[NN][-suffix...]`; other names in
     those families (`ubuntu-slim`, `ubuntu`, `macos-large`) fail. When a literal `runs-on` list
     contains a literal `self-hosted` label, the family rule is skipped for every label of that
     list, matrix-resolved ones included (`[self-hosted, windows]`, `[self-hosted, "${{ matrix.os }}"]`);
     the `latest` rule still applies to them. Other custom labels are left alone. A
     `${{ matrix.<path> }}` expression is resolved against the job's literal `strategy.matrix`
     (axis values and `include` entries) and every value must pass; any other expression, a matrix
     built from an expression, or a path that resolves to nothing fails closed. Reusable-workflow jobs are skipped.
  6. every `actions/setup-node` step (matched case-insensitively) sets an explicit major `N` or an
     exact `N.N.N` `node-version`; `lts/*`, `latest`, `node`, `current`, `*`, `N.x`, `N.N`, ranges
     and expressions fail, as does a missing version. `node-version-file` passes only when the file
     exists in the repository and holds `N` or `N.N.N` (optional leading `v`); `package.json` and
     other files fail. `check-latest: true` fails (it downloads a newer Node than the toolcache).
  7. D10 (owner approval 2026-12-14, docs/upstream-artifact-verification.md section 5): the four
     block-mode Node jobs in EXACT_NODE_JOBS (`ci.yml` validate, `manager-ci.yml` audit and test,
     `release.yml` gate) must pin an exact `N.N.N`, not a major, and each must still have a setup-node
     step. Other jobs may keep a major. The workflow is matched by file stem (`release.yml` and
     `release.yaml` are the same workflow), and every listed job must exist: a missing workflow file,
     or a job renamed or moved to another file, fails closed.
  8. any job in `egress-policy: block` whose setup-node pins an exact `N.N.N` (directly or through
     `node-version-file`) must allow `release-assets.githubusercontent.com:443`: the hosted toolcache
     keeps only the newest patch of a major, and on a miss setup-node downloads the pinned version
     from `github.com/actions/node-versions/releases/download/...`, which redirects there. The
     manifest is read from `api.github.com`. `nodejs.org` is only setup-node's fallback when the
     manifest lookup or that download fails, so it is not required.
Rules 5-7 apply to every job, independent of the Harden-Runner baseline; rule 8 applies to every
job whose Harden-Runner step blocks (a baselined `audit` job does not need the host).
The hosted image behind a pinned label still updates weekly; the label pins the OS release, not
the image content.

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
EXPLICIT_NODE = re.compile(r"^[0-9]+(?:\.[0-9]+\.[0-9]+)?$")  # major `N` or exact `N.N.N`
EXACT_NODE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
NODE_DOWNLOAD_ENDPOINT = "release-assets.githubusercontent.com:443"
# D10: the block-mode Node jobs that must pin Node exactly (workflow file, job id). The file is
# matched by stem, so `.yml` and `.yaml` are the same workflow.
EXACT_NODE_JOBS = frozenset({("ci.yml", "validate"), ("manager-ci.yml", "audit"),
                             ("manager-ci.yml", "test"), ("release.yml", "gate")})
RUNNER_LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
HOSTED_FAMILY = re.compile(r"^(?:ubuntu|macos|windows)")
HOSTED_VERSIONED = re.compile(
    r"^(?:ubuntu-[0-9]{2}\.[0-9]{2}(?:-arm)?"
    r"|macos-[0-9]{2}(?:-[a-z0-9]+)*"
    r"|windows-(?:[0-9]{2}|[0-9]{4})(?:-[a-z0-9]+)*)$")
MATRIX_EXPR = re.compile(r"^\$\{\{\s*matrix((?:\.[A-Za-z0-9_-]+)+)\s*\}\}$")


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


def label_errors(where: str, label: object, self_hosted: bool = False) -> list[str]:
    if not isinstance(label, str) or not RUNNER_LABEL.match(label):
        return [f"{where}: runs-on label {label!r} is not an explicit runner label"]
    lower = label.lower()
    if "latest" in lower:
        return [f"{where}: runs-on label {label!r} floats; name the OS release (e.g. ubuntu-26.04)"]
    if not self_hosted and HOSTED_FAMILY.match(lower) and not HOSTED_VERSIONED.match(lower):
        return [f"{where}: runs-on label {label!r} floats; a GitHub-hosted label must name the OS release "
                f"(ubuntu-NN.NN[-arm], macos-NN[-...], windows-NNNN[-...])"]
    return []


def matrix_values(matrix: object, path: list[str]) -> list[object] | None:
    """Values of `matrix.<path>` from a literal strategy.matrix; None when it cannot be resolved."""
    if not isinstance(matrix, dict):
        return None
    head, rest = path[0], path[1:]
    candidates: list[object] = []
    if head in matrix and head not in ("include", "exclude"):
        axis = matrix[head]
        if not isinstance(axis, list):
            return None  # e.g. `${{ fromJSON(...) }}`: not statically resolvable
        candidates += axis
    include = matrix.get("include", [])
    if not isinstance(include, list):
        return None
    candidates += [entry[head] for entry in include if isinstance(entry, dict) and head in entry]
    values: list[object] = []
    for value in candidates:
        if rest:
            if not isinstance(value, dict) or rest[0] not in value:
                return None
            nested = matrix_values({rest[0]: [value[rest[0]]]}, rest)
            if nested is None:
                return None
            values += nested
        else:
            values.append(value)
    return values or None


def runner_errors(where: str, spec: dict) -> list[str]:
    raw = spec.get("runs-on")
    if raw is None:
        return [f"{where}: job has no runs-on"]
    labels = raw.get("labels") if isinstance(raw, dict) else raw
    if isinstance(raw, dict) and labels is None:
        return [f"{where}: runs-on mapping without labels cannot be checked; name an explicit label"]
    items = labels if isinstance(labels, list) else [labels]
    self_hosted = any(isinstance(i, str) and i.lower() == "self-hosted" for i in items)
    errors: list[str] = []
    for item in items:
        if isinstance(item, str) and "${{" in item:
            match = MATRIX_EXPR.match(item.strip())
            values = None
            if match:
                values = matrix_values((spec.get("strategy") or {}).get("matrix")
                                       if isinstance(spec.get("strategy"), dict) else None,
                                       match.group(1).lstrip(".").split("."))
            if values is None:
                errors.append(f"{where}: runs-on {item!r} cannot be resolved from a literal strategy.matrix")
                continue
            for value in values:
                errors += label_errors(where, value, self_hosted)
        else:
            errors += label_errors(where, item, self_hosted)
    return errors


def node_errors(where: str, steps: object, repo_root: Path) -> tuple[list[str], list[tuple[str, str]]]:
    """Return (errors, pins); pins are (step label, version text) of every explicit setup-node version."""
    errors: list[str] = []
    pins: list[tuple[str, str]] = []
    for i, step in enumerate(steps if isinstance(steps, list) else []):
        if not isinstance(step, dict) or not str(step.get("uses", "")).lower().startswith("actions/setup-node@"):
            continue
        at = f"{where} step #{i + 1} (actions/setup-node)"
        inputs = step.get("with") or {}
        if not isinstance(inputs, dict):
            errors.append(f"{at}: `with:` must be a mapping")
            continue
        if str(inputs.get("check-latest", "false")).lower() != "false":
            errors.append(f"{at}: check-latest must not be enabled (it downloads a newer Node than the toolcache)")
        version, version_file = inputs.get("node-version"), inputs.get("node-version-file")
        if version is not None and version_file is not None:
            errors.append(f"{at}: set node-version or node-version-file, not both")
        elif version is not None:
            # YAML reads `22` as int and `22.23` as float: accept an int major, never a float.
            text = str(version) if isinstance(version, int) and not isinstance(version, bool) else version
            if not isinstance(text, str) or not EXPLICIT_NODE.match(text.strip()):
                errors.append(f"{at}: node-version {version!r} is not an explicit major N or exact N.N.N version")
            else:
                pins.append((at, text.strip()))
        elif version_file is not None:
            target = (repo_root / str(version_file)).resolve()
            try:
                text = target.read_text(encoding="utf-8").strip() if target.is_relative_to(repo_root.resolve()) else ""
            except OSError:
                text = ""
            if not EXPLICIT_NODE.match(text.removeprefix("v")):
                errors.append(f"{at}: node-version-file {version_file!r} must be a repository file holding "
                              "one major N or exact N.N.N version")
            else:
                pins.append((at, text.removeprefix("v")))
        else:
            errors.append(f"{at}: node-version is required (without it the runner's PATH Node floats)")
    return errors, pins


def block_endpoints(spec: dict) -> set[str] | None:
    """allowed-endpoints of the job's first harden-runner step when it blocks egress, else None."""
    for step in spec.get("steps") or []:
        if isinstance(step, dict) and str(step.get("uses", "")).startswith("step-security/harden-runner@"):
            inputs = step.get("with")
            if isinstance(inputs, dict) and inputs.get("egress-policy") == "block":
                raw = inputs.get("allowed-endpoints")
                return set(raw.split()) if isinstance(raw, str) else set()
            return None
    return None


def workflow_stem(name: str) -> str:
    """`release.yml` and `release.yaml` name the same workflow for the D10 list."""
    return Path(name).stem


def exact_node_errors(workflow: str, job: str, spec: dict, pins: list[tuple[str, str]],
                      exact_node_jobs: frozenset[tuple[str, str]] = EXACT_NODE_JOBS) -> list[str]:
    """D10: exact pins in the listed jobs, and the download host wherever an exact pin meets block mode."""
    errors: list[str] = []
    if (workflow_stem(workflow), job) in {(workflow_stem(w), j) for w, j in exact_node_jobs}:
        if not pins and not any(isinstance(s, dict) and str(s.get("uses", "")).lower().startswith("actions/setup-node@")
                                for s in spec.get("steps") or []):
            errors.append(f"{workflow}/{job}: D10 job has no actions/setup-node step with an exact N.N.N node-version")
        for at, text in pins:
            if not EXACT_NODE.match(text):
                errors.append(f"{at}: node-version {text!r} must be an exact N.N.N in this job "
                              "(D10: the four block-mode Node jobs pin Node exactly)")
    endpoints = block_endpoints(spec)
    if endpoints is not None and NODE_DOWNLOAD_ENDPOINT not in endpoints:
        for at, text in pins:
            if EXACT_NODE.match(text):
                errors.append(f"{at}: exact node-version {text!r} in block mode needs {NODE_DOWNLOAD_ENDPOINT} in "
                              "allowed-endpoints (setup-node downloads it on a toolcache miss; D10)")
    return errors


def build_input_errors(workflow: str, job: str, spec: object, repo_root: Path,
                       exact_node_jobs: frozenset[tuple[str, str]] = EXACT_NODE_JOBS) -> list[str]:
    """D-UPS-28: runner label and setup-node version must be explicit."""
    if not isinstance(spec, dict) or ("uses" in spec and "steps" not in spec):
        return []
    where = f"{workflow}/{job}"
    found, pins = node_errors(where, spec.get("steps"), repo_root)
    return runner_errors(where, spec) + found + exact_node_errors(workflow, job, spec, pins, exact_node_jobs)


def d10_presence_errors(seen: set[tuple[str, str]], scanned: set[str],
                        exact_node_jobs: frozenset[tuple[str, str]]) -> list[str]:
    """D10 fails closed: every listed job must exist in a workflow file with the listed stem."""
    errors: list[str] = []
    seen_stems = {(workflow_stem(w), j) for w, j in seen}
    scanned_stems = {workflow_stem(name) for name in scanned}
    for workflow, job in sorted(exact_node_jobs):
        stem = workflow_stem(workflow)
        if stem not in scanned_stems:
            errors.append(f"{workflow}/{job}: D10 workflow file {stem}.yml (or {stem}.yaml) not found "
                          "(update EXACT_NODE_JOBS if it was renamed)")
        elif (stem, job) not in seen_stems:
            errors.append(f"{workflow}/{job}: D10 exact-Node job not found in {stem}.yml/{stem}.yaml "
                          "(update EXACT_NODE_JOBS if it was renamed or moved)")
    return errors


def evaluate(workflows_dir: Path, baseline_path: Path,
             exact_node_jobs: frozenset[tuple[str, str]] = EXACT_NODE_JOBS) -> tuple[list[str], int, int]:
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
            errors += build_input_errors(path.name, str(job), spec, workflows_dir.parents[1], exact_node_jobs)
            if exception_used:
                used.add(key)
            elif key in baseline and not found:
                # e.g. an entry for a reusable-workflow job that has no steps to exempt
                errors.append(f"{baseline_path.name}: stale entry {key[0]}/{key[1]} is not needed; delete it")
            jobs_checked += 1
    errors += d10_presence_errors(seen, {path.name for path in files}, exact_node_jobs)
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
          f"{jobs - exceptions} block egress with a host:port allow-list, {exceptions} baselined exception(s); "
          "runner labels and setup-node versions are explicit; the D10 Node jobs pin Node exactly")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
