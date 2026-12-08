#!/usr/bin/env python3
"""Issue #45 static gate: provisioning configures time sync to the approved sources (stdlib + PyYAML).

The single source of truth is configs/time-sync/policy.yaml (normative text: docs/time-synchronization.md).
For every managed environment this gate fails closed when:
  - the policy is malformed (unknown schema/daemon, no approved `server`/`pool` directive, a directive that
    disables its own source such as `noselect`/`offline`, thresholds that are not increasing);
  - the environment's .sources file does not carry exactly the approved directives;
  - scripts/cluster/01-node-prep.sh does not accept exactly the managed environments, lets an unknown one
    continue (its `*)` branch must exit non-zero), drops the chrony.conf `sourcedir` guard or its failing exit,
    can exit/return before the time block with a zero or unspecified status, does not install the environment's
    .sources file to the policy path, or does not enable chrony and fail when it is inactive;
  - any shell script or template under scripts/ or csp/ (plus Vagrantfile and Makefile) runs 01-node-prep.sh
    without BELUGA_TIME_ENV=<managed environment>, or is a caller that policy.yaml does not list for that
    environment; a listed caller that runs none also fails. Backslash continuations are joined first;
  - a cloud-init supporting VM does not install chrony, write the approved directives to the policy path or
    enable chrony;
  - any provisioning file disables, masks, stops or removes chrony, turns NTP off with timedatectl, removes or
    purges a package or disables/masks/stops a unit named by a shell variable, or removes/purges anything within
    three lines of a chrony mention;
  - the gross-failure threshold differs from tests/32-node-clock-sanity.sh's default or the colima guard.
D-TIME-3 (cost): the shell checks are line/regex based, like the other static gates. A refactor that keeps
the behavior but changes the wording fails here and must update this gate in the same change. The variable
rules reject some harmless indirection on purpose (escape hatch: name the unit/package literally). It proves
the repository wiring only, never that a node is synchronized (that is tests/32 and a live `chronyc tracking`).
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

try:
    import yaml
except ImportError:
    print("error: PyYAML is required; install requirements-ci.txt with --require-hashes", file=sys.stderr)
    sys.exit(2)

ROOT = Path(__file__).resolve().parents[2]
POLICY = "configs/time-sync/policy.yaml"
NODE_PREP = "scripts/cluster/01-node-prep.sh"
CLOCK_TEST = "tests/32-node-clock-sanity.sh"
COLIMA_GUARD = "scripts/colima/beluga-clock-guard.sh"
THRESHOLD_ORDER = ("steady_state_offset", "tracing", "audit_correlation", "security_correlation",
                   "sla_measurement", "gross_failure")
# Files that provision nodes or supporting VMs; none of them may switch time sync off.
PROVISIONING_GLOBS = ("Vagrantfile", "scripts/up.sh", "scripts/cluster/*.sh", "scripts/common/*.sh",
                      "csp/kakao-cloud/scripts/*.sh", "csp/kakao-cloud/terraform/**/*.tftpl")
# Where callers of 01-node-prep.sh are discovered (in addition to the policy's node_prep_callers).
CALLER_GLOBS = ("Vagrantfile", "Makefile", "scripts/**/*.sh", "csp/**/*.sh", "csp/**/*.tftpl")
PKG_REMOVAL = r"\b(?:apt|apt-get|aptitude|dpkg|snap)\b[^\n#]*(?:\b(?:remove|purge|autoremove)\b|(?<!\S)(?:-r|-P|--remove|--purge)\b)"
UNIT_OFF = r"\bsystemctl\b[^\n#]*\b(?:disable|mask|stop|kill)\b"
DISABLE_PATTERNS = (
    (re.compile(UNIT_OFF + r"[^\n#]*\bchrony(?:d)?\b"), "stops/disables chrony"),
    (re.compile(UNIT_OFF + r"[^\n#]*\$"), "stops/disables a unit named by a variable"),
    (re.compile(PKG_REMOVAL + r"[^\n#]*\bchrony\b"), "removes chrony"),
    (re.compile(PKG_REMOVAL + r"[^\n#]*\$"), "removes a package named by a variable"),
    (re.compile(r"\btimedatectl\b[^\n#]*\bset-ntp\b[^\n#]*(?:\b(?:false|no|0|off)\b|\$)"), "turns NTP off"),
)
NEAR_CHRONY = re.compile(r"\b(?:remove|purge|autoremove)\b")
NEAR_LINES = 3
MESSAGE_LINE = re.compile(r"^\s*(?:echo|printf|log_\w+)\b")
FAIL_EXIT = r"exit\s+[1-9][0-9]*\b"
SOURCE_DIRECTIVE = re.compile(r"(server|pool)\s+\S+(?:\s+\S+)*")
DISABLING_OPTIONS = {"noselect", "offline"}


def directives(text: str) -> list[str]:
    """Non-comment, whitespace-normalized lines of a chrony sources file."""
    out = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            out.append(" ".join(line.split()))
    return out


def code_lines(text: str) -> list[tuple[int, str]]:
    """Logical non-comment lines: backslash continuations are joined and numbered by their first line."""
    out: list[tuple[int, str]] = []
    pending: tuple[int, str] | None = None
    for n, line in enumerate(text.splitlines(), 1):
        if pending is None and line.lstrip().startswith("#"):
            continue
        if pending is not None:
            pending = (pending[0], pending[1] + " " + line.strip())
        else:
            pending = (n, line)
        if pending[1].endswith("\\"):
            pending = (pending[0], pending[1][:-1].rstrip())
            continue
        out.append(pending)
        pending = None
    if pending is not None:
        out.append(pending)
    return out


def read(root: Path, rel: str, errors: list[str]) -> str | None:
    path = root / rel
    if not path.is_file():
        errors.append(f"{rel}: missing")
        return None
    return path.read_text(encoding="utf-8")


def check_policy(policy: object, errors: list[str]) -> dict:
    if not isinstance(policy, dict):
        errors.append(f"{POLICY}: not a mapping")
        return {}
    if policy.get("schema") != "beluga-time-sync/v1":
        errors.append(f"{POLICY}: schema must be beluga-time-sync/v1")
    if policy.get("daemon") != "chrony":
        errors.append(f"{POLICY}: daemon must be chrony (the only daemon this gate verifies)")
    if policy.get("installed_path") != "/etc/chrony/sources.d/beluga.sources":
        errors.append(f"{POLICY}: installed_path must be /etc/chrony/sources.d/beluga.sources")
    envs = policy.get("environments")
    if not isinstance(envs, dict) or not envs:
        errors.append(f"{POLICY}: environments missing")
        return {}
    managed = {}
    for name, env in envs.items():
        if not isinstance(env, dict) or not isinstance(env.get("managed"), bool):
            errors.append(f"{POLICY}: {name}: managed must be true or false")
            continue
        if not env["managed"]:
            if not str(env.get("reason") or "").strip():
                errors.append(f"{POLICY}: {name}: an unmanaged environment needs a reason")
            continue
        approved = env.get("approved")
        if not isinstance(approved, list) or not approved:
            errors.append(f"{POLICY}: {name}: no approved time source (time sync would be omitted)")
            continue
        for item in approved:
            text = " ".join(str(item).split())
            if not SOURCE_DIRECTIVE.fullmatch(text):
                errors.append(f"{POLICY}: {name}: '{item}' is not a chrony server/pool directive")
            elif DISABLING_OPTIONS & set(text.split()[2:]):
                errors.append(f"{POLICY}: {name}: '{item}' disables its own source")
        if not env.get("sources_file"):
            errors.append(f"{POLICY}: {name}: sources_file missing")
        if not env.get("node_prep_callers"):
            errors.append(f"{POLICY}: {name}: node_prep_callers missing")
        managed[name] = env
    if not managed:
        errors.append(f"{POLICY}: no managed environment")
    thresholds = policy.get("thresholds_seconds")
    if not isinstance(thresholds, dict) or set(thresholds) != set(THRESHOLD_ORDER):
        errors.append(f"{POLICY}: thresholds_seconds must define exactly {', '.join(THRESHOLD_ORDER)}")
    else:
        values = [thresholds[key] for key in THRESHOLD_ORDER]
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 for v in values):
            errors.append(f"{POLICY}: thresholds_seconds must be positive numbers")
        elif any(a > b for a, b in zip(values, values[1:])):
            errors.append(f"{POLICY}: thresholds_seconds must not decrease in the order {', '.join(THRESHOLD_ORDER)}")
    return managed


def check_sources_file(root: Path, name: str, env: dict, errors: list[str]) -> None:
    rel = env.get("sources_file")
    if not rel:
        return
    if rel != f"configs/time-sync/{name}.sources":
        errors.append(f"{POLICY}: {name}: sources_file must be configs/time-sync/{name}.sources "
                      "(01-node-prep.sh derives the path from BELUGA_TIME_ENV)")
    text = read(root, rel, errors)
    if text is None:
        return
    found = directives(text)
    approved = [" ".join(str(item).split()) for item in env.get("approved") or []]
    if sorted(found) != sorted(approved):
        errors.append(f"{rel}: directives {found} differ from the approved {approved}")


def check_node_prep(root: Path, managed: dict, installed: str, errors: list[str]) -> None:
    text = read(root, NODE_PREP, errors)
    if text is None:
        return
    lines = code_lines(text)
    code = "\n".join(line for _, line in lines)
    case = re.search(r'case\s+"\$\{TIME_ENV\}"\s+in\s*\n\s*([A-Za-z0-9_|-]+)\)', code)
    accepted = set(case.group(1).split("|")) if case else set()
    if accepted != set(managed):
        errors.append(f"{NODE_PREP}: accepted BELUGA_TIME_ENV values {sorted(accepted)} differ from the "
                      f"managed environments {sorted(managed)}")
    # (a) the catch-all branch of that case must end provisioning with a non-zero status.
    default = re.search(r'case\s+"\$\{TIME_ENV\}"\s+in\b.*?\n\s*\*\)\s*\n(.*?)\n\s*;;\s*\n\s*esac', code, re.S)
    if not default or not re.search(r"^\s*" + FAIL_EXIT, default.group(1), re.M):
        errors.append(f"{NODE_PREP}: an unknown BELUGA_TIME_ENV does not exit non-zero (the `*)` branch must fail closed)")
    start = next((n for n, line in lines if re.match(r'TIME_ENV="\$\{BELUGA_TIME_ENV', line)), None)
    if start is None or not re.search(r'^TIME_ENV="\$\{BELUGA_TIME_ENV:-\}"', code, re.M):
        errors.append(f"{NODE_PREP}: TIME_ENV must come from BELUGA_TIME_ENV without a default")
    else:
        # (c) nothing before the time block may leave the script successfully (or with an unknown status).
        for n, line in lines:
            if n >= start:
                break
            for match in re.finditer(r"\b(exit|return|exec)\b(\s+[^\s;|&)]+)?", line):
                if MESSAGE_LINE.match(line) or re.fullmatch(FAIL_EXIT, match.group(0).strip()):
                    continue
                errors.append(f"{NODE_PREP}:{n}: `{match.group(0).strip()}` before the time block can skip time sync")
    if not re.search(r'^TIME_SOURCES_FILE="\$\{SCRIPT_DIR\}/\.\./\.\./configs/time-sync/\$\{TIME_ENV\}\.sources"', code, re.M):
        errors.append(f"{NODE_PREP}: does not read configs/time-sync/${{TIME_ENV}}.sources")
    if not re.search(r'install\b[^\n]*"\$\{TIME_SOURCES_FILE\}"\s+' + re.escape(installed) + r"\s*$", code, re.M):
        errors.append(f"{NODE_PREP}: does not install the sources file to {installed}")
    if not re.search(r"systemctl\s+enable\s+--now\s+chrony\b", code):
        errors.append(f"{NODE_PREP}: does not enable chrony")
    if not re.search(r"if\s+!\s*systemctl\s+is-active\s+--quiet\s+chrony;\s*then\n(?:[^\n]*\n){0,2}?\s*" + FAIL_EXIT, code):
        errors.append(f"{NODE_PREP}: does not fail when chrony is inactive")
    # (b) the guard itself: a negated grep/test of chrony.conf for sourcedir, followed by a failing exit.
    if not re.search(r"if\s+!\s*(?:grep|test|\[)\b[^\n]*sourcedir[^\n]*/etc/chrony/chrony\.conf[^\n]*;\s*then\n"
                     r"(?:[^\n]*\n){0,2}?\s*" + FAIL_EXIT, code):
        errors.append(f"{NODE_PREP}: does not fail when /etc/chrony/chrony.conf lacks `sourcedir /etc/chrony/sources.d`")


def node_prep_calls(text: str) -> list[tuple[int, str]]:
    return [(n, line) for n, line in code_lines(text)
            if "01-node-prep.sh" in line and not MESSAGE_LINE.match(line)]


def check_callers(root: Path, managed: dict, errors: list[str]) -> None:
    listed: dict[str, str] = {}
    for name, env in managed.items():
        for rel in env.get("node_prep_callers") or []:
            listed[rel] = name
            text = read(root, rel, errors)
            if text is not None and not node_prep_calls(text):
                errors.append(f"{rel}: runs no 01-node-prep.sh (time sync for {name} would be omitted)")
    # (d) discover every caller by scanning, so an unlisted script cannot skip BELUGA_TIME_ENV.
    seen: set[Path] = set()
    for pattern in CALLER_GLOBS:
        for path in sorted(root.glob(pattern)):
            rel = path.relative_to(root).as_posix()
            if path in seen or not path.is_file() or rel == NODE_PREP:
                continue
            seen.add(path)
            for n, line in node_prep_calls(path.read_text(encoding="utf-8")):
                passed = re.findall(r"\bBELUGA_TIME_ENV=([A-Za-z0-9_-]+)", line)
                expected = listed.get(rel)
                if expected is None:
                    errors.append(f"{rel}:{n}: runs 01-node-prep.sh but is not a node_prep_caller in {POLICY}"
                                  f" (BELUGA_TIME_ENV found: {passed or 'none'})")
                elif passed != [expected]:
                    errors.append(f"{rel}:{n}: 01-node-prep.sh must get BELUGA_TIME_ENV={expected}, "
                                  f"found {passed or 'none'}")


def check_cloud_init(root: Path, managed: dict, installed: str, errors: list[str]) -> None:
    for name, env in managed.items():
        approved = sorted(" ".join(str(item).split()) for item in env.get("approved") or [])
        for rel in env.get("cloud_init") or []:
            text = read(root, rel, errors)
            if text is None:
                continue
            # Terraform template directives (%{ if }...) are not YAML; ${...} only appears inside scalars.
            body = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("%{"))
            try:
                doc = yaml.safe_load(body)
            except yaml.YAMLError as error:
                errors.append(f"{rel}: not parseable as cloud-config: {error}")
                continue
            if not isinstance(doc, dict):
                errors.append(f"{rel}: not a cloud-config mapping")
                continue
            if "chrony" not in (doc.get("packages") or []):
                errors.append(f"{rel}: packages does not install chrony")
            files = [f for f in doc.get("write_files") or [] if isinstance(f, dict) and f.get("path") == installed]
            if len(files) != 1:
                errors.append(f"{rel}: must write {installed} exactly once")
            elif sorted(directives(str(files[0].get("content") or ""))) != approved:
                errors.append(f"{rel}: {installed} differs from the approved {name} directives {approved}")
            runcmd = [" ".join(map(str, c)) if isinstance(c, list) else str(c) for c in doc.get("runcmd") or []]
            if not any(re.search(r"systemctl\s+enable\s+--now\s+chrony\b", c) for c in runcmd):
                errors.append(f"{rel}: runcmd does not enable chrony")


def check_no_disable(root: Path, errors: list[str]) -> None:
    seen: set[Path] = set()
    for pattern in PROVISIONING_GLOBS:
        for path in sorted(root.glob(pattern)):
            if path in seen or not path.is_file():
                continue
            seen.add(path)
            rel = path.relative_to(root).as_posix()
            text = path.read_text(encoding="utf-8")
            for n, line in code_lines(text):
                for regex, what in DISABLE_PATTERNS:
                    if regex.search(line):
                        errors.append(f"{rel}:{n}: {what}: {line.strip()}")
            # (e) remove/purge close to a chrony mention, even when the package name is indirect.
            physical = [(n, line) for n, line in enumerate(text.splitlines(), 1)
                        if not line.lstrip().startswith("#")]
            chrony_at = [n for n, line in physical if re.search(r"\bchrony", line)]
            for n, line in physical:
                if NEAR_CHRONY.search(line) and not MESSAGE_LINE.match(line) and \
                        any(abs(n - c) <= NEAR_LINES for c in chrony_at):
                    errors.append(f"{rel}:{n}: remove/purge within {NEAR_LINES} lines of chrony: {line.strip()}")


def check_thresholds(root: Path, policy: dict, errors: list[str]) -> None:
    gross = (policy.get("thresholds_seconds") or {}).get("gross_failure") if isinstance(policy, dict) else None
    if gross is None:
        return
    text = read(root, CLOCK_TEST, errors)
    if text is not None:
        match = re.search(r"NODE_CLOCK_MAX_SKEW_SECONDS',\s*'(\d+)'", text)
        if not match or int(match.group(1)) != gross:
            errors.append(f"{CLOCK_TEST}: default NODE_CLOCK_MAX_SKEW_SECONDS must equal gross_failure ({gross})")
    text = read(root, COLIMA_GUARD, errors)
    if text is not None:
        match = re.search(r'\[ "\$d" -le (\d+) \]', text)
        if not match or int(match.group(1)) != gross:
            errors.append(f"{COLIMA_GUARD}: skew limit must equal gross_failure ({gross})")


def check(root: Path) -> list[str]:
    errors: list[str] = []
    text = read(root, POLICY, errors)
    if text is None:
        return errors
    try:
        policy = yaml.safe_load(text)
    except yaml.YAMLError as error:
        return [f"{POLICY}: invalid YAML: {error}"]
    managed = check_policy(policy, errors)
    installed = policy.get("installed_path", "") if isinstance(policy, dict) else ""
    for name, env in managed.items():
        check_sources_file(root, name, env, errors)
    if managed:
        check_node_prep(root, managed, installed, errors)
        check_callers(root, managed, errors)
        check_cloud_init(root, managed, installed, errors)
    check_no_disable(root, errors)
    check_thresholds(root, policy, errors)
    return errors


def main(argv: list[str]) -> int:
    root = Path(argv[1]).resolve() if len(argv) > 1 else ROOT
    errors = check(root)
    if errors:
        for error in errors:
            print(f"FAIL: time sync: {error}", file=sys.stderr)
        return 1
    print("PASS: time sync provisioning matches configs/time-sync/policy.yaml "
          "(sources, node prep, callers, cloud-init, no disable, gross threshold)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
