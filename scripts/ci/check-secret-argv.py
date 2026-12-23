#!/usr/bin/env python3
"""Reject secret-valued variables in process arguments (Issue #3).

Scans the rendered workloads (command, args, exec hooks and probes), rendered ConfigMap shell
scripts and the repository shell scripts for these shapes:

  ldap* -w <variable>, slappasswd -s <variable>, curl -u/--user <variable>,
  -H/--header with a credential header or a secret-named variable, curl -d/--data*/-F with a
  secret-named variable, sed s-command built from a secret-named variable,
  --password-style flags with any variable, kubectl --from-literal of a secret, env NAME=$VAR,
  and Kubernetes $(SECRET_NAME) substitution in a command or args.

It is a line-based pattern check, not a shell parser. It does NOT see:
  - a secret held in a variable whose name does not say so (for -H, -d, sed, env);
  - flags built in a variable or array ("${ARGS[@]}"), eval, xargs or wrapper functions that
    add the flag themselves;
  - tools not listed above (psql URIs, redis-cli -a, openssl -passin, jq --arg, ...);
  - Python, JavaScript or other code that spawns a process with a secret argument;
  - what an image's own entrypoint or third-party chart does at runtime;
  - a secret written literally (check-identity-bootstrap-ropc.py covers some of those).
Findings name the rule and line only; the offending text is never printed.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
CHARTS = ROOT / "gitops" / "charts"
SSO = str(ROOT / "gitops" / "values" / "sso.yaml")
KAKAO = str(ROOT / "gitops" / "values" / "domain-kakao.yaml")
OPTIONAL = "trino.workerEnabled=true,openmetadata.enabled=true,shopGenerator.enabled=true"
COMBOS = [
    ("beluga-platform", []),
    ("beluga-platform", ["-f", SSO, "-f", KAKAO]),
    ("beluga-data", []),
    ("beluga-data", ["-f", SSO, "-f", KAKAO, "--set", OPTIONAL]),
    ("beluga-data", ["--set", "lakekeeper.openfga.enabled=false"]),
]
SCRIPT_GLOBS = ("scripts/**/*.sh", "tests/*.sh", "csp/**/*.sh", "images/**/*.sh", "gitops/charts/*/files/**/*.sh")

SECRET_PARTS = ("pass", "password", "pw", "secret", "token", "key", "apikey", "cred", "credential")
NON_SECRET_NAMES = {"IDEM_KEY"}  # HTTP idempotency key: a request id, not a credential
VAR = re.compile(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)")
K8S_REF = re.compile(r"\$\(([A-Z_][A-Z0-9_]*)\)")
VALUE = r"""(?:"((?:\\.|[^"\\])*)"|'([^']*)'|([^\s"']+))"""
# A quoted or bare word that contains an expansion.
EXPANDS = r"""(?:"[^"]*\$|'[^']*\$|[^\s"']*\$)"""

LDAP_TOOL = re.compile(r"\bldap(?:add|modify|search|passwd|whoami|delete|compare|modrdn|exop)\b")
LDAP_W = re.compile(rf"(?<=\s)-[A-Za-z]*w[\s=]*{EXPANDS}")
SLAPPASSWD_S = re.compile(rf"\bslappasswd\b[^|;]*?\s-s[\s=]*{EXPANDS}")
CURL_USER = re.compile(rf"(?<=\s)(?:-[A-Za-z]*u\s*|--user(?:\s+|=)){EXPANDS}")
HEADER = re.compile(rf"(?<=\s)(?:-H|--header)(?:\s+|=)?{VALUE}")
CREDENTIAL_HEADER = re.compile(
    r"^\s*(?:authorization|proxy-authorization|cookie|x-api-key|api-?key|x-auth-token|x-vault-token|private-token)\s*:",
    re.IGNORECASE,
)
CURL_DATA = re.compile(
    rf"(?<=\s)(?:-d|-F|--data(?:-raw|-binary|-urlencode|-ascii)?|--form(?:-string)?|--json)(?:\s+|=)?{VALUE}"
)
SED_SCRIPT = re.compile(r"""(?:"s[|/#,]([^"]*)"|'s[|/#,]([^']*)')""")
SECRET_FLAG = re.compile(
    rf"(?<=\s)--(?:password|admin-password|client-secret|token|secret-key|bind-password)(?:\s+|=){EXPANDS}"
)
FROM_LITERAL = re.compile(r"""--from-literal(?:\s+|=)["']?([\w.-]+)=(["']?\S*\$\S*)""")
ENV_ASSIGN = re.compile(r"""\benv\s+(?:\S+\s+)*?([A-Za-z_][A-Za-z0-9_]*)=["']?\$""")


def is_secret(name: str) -> bool:
    parts = name.lower().split("_")
    if name in NON_SECRET_NAMES or parts[-1] in ("file", "dir", "path", "url"):
        return False
    return "auth_header" in name.lower() or any(
        part in SECRET_PARTS or part.endswith(("password", "secret", "token")) for part in parts
    )


def has_secret(text: str) -> bool:
    return any(is_secret(match.group(1)) for match in VAR.finditer(text))


def logical_lines(script: str):
    """(first line number, text) with backslash continuations joined and comment lines dropped."""
    buffer, start = "", 0
    for number, line in enumerate(script.splitlines(), 1):
        if not buffer:
            if line.lstrip().startswith("#"):
                continue
            start = number
        if line.endswith("\\"):
            buffer += line[:-1] + " "
            continue
        yield start, " " + buffer + line
        buffer = ""
    if buffer:
        yield start, " " + buffer


def _value(match: re.Match) -> str:
    return next((group for group in match.groups() if group is not None), "")


def line_rules(line: str):
    if LDAP_TOOL.search(line) and LDAP_W.search(line):
        yield "ldap -w with a variable (use -y <file>)"
    if SLAPPASSWD_S.search(line):
        yield "slappasswd -s with a variable (use -T <file>)"
    curl = "curl" in line
    if curl and CURL_USER.search(line):
        yield "curl -u/--user with a variable (pass a header on stdin)"
    for match in HEADER.finditer(line):
        value = _value(match)
        if not value.startswith("@") and "$" in value and (CREDENTIAL_HEADER.match(value) or has_secret(value)):
            yield "credential header in argv (use -H @- or -H @file)"
    if curl:
        for match in CURL_DATA.finditer(line):
            value = _value(match)
            if not re.match(r"[\w.-]*@", value) and has_secret(value):
                yield "secret in curl request data argument (use name@file or @-)"
    if re.search(r"\bsed\b", line) and any(has_secret(_value(m)) for m in SED_SCRIPT.finditer(line)):
        yield "secret in a sed expression argument (feed the script with -f -)"
    if SECRET_FLAG.search(line):
        yield "secret flag with a variable"
    for match in FROM_LITERAL.finditer(line):
        if is_secret(match.group(1).replace("-", "_").replace(".", "_")) or has_secret(match.group(2)):
            yield "kubectl --from-literal of a secret (use --from-file=<key>=<(printf ...))"
    for match in ENV_ASSIGN.finditer(line):
        if is_secret(match.group(1)):
            yield "env NAME=$VALUE puts a secret in argv"


def scan_shell(script: str) -> list[str]:
    return [f"line {number}: {rule}" for number, line in logical_lines(script) for rule in line_rules(line)]


def _words(value: Any) -> list[str]:
    if value is None:
        return []
    return [str(item) for item in value] if isinstance(value, list) else [str(value)]


def scan_resource(resource: dict[str, Any]) -> list[str]:
    kind = resource.get("kind")
    meta = resource.get("metadata") or {}
    ident = f"{kind}/{meta.get('namespace', 'default')}/{meta.get('name')}"
    if kind == "ConfigMap":
        return [
            f"{ident} {key} {finding}"
            for key, text in (resource.get("data") or {}).items()
            if key.endswith(".sh") or str(text).startswith("#!")
            for finding in scan_shell(str(text))
        ]
    spec = resource.get("spec") or {}
    if kind == "Pod":
        pod = spec
    elif kind == "CronJob":
        pod = spec.get("jobTemplate", {}).get("spec", {}).get("template", {}).get("spec") or {}
    else:
        pod = (spec.get("template") or {}).get("spec") if isinstance(spec.get("template"), dict) else None
        pod = pod or {}
    found = []
    for container in (pod.get("containers") or []) + (pod.get("initContainers") or []):
        argv = [_words(container.get("command")) + _words(container.get("args"))]
        hooks = list((container.get("lifecycle") or {}).values())
        hooks += [container.get(p) for p in ("livenessProbe", "readinessProbe", "startupProbe")]
        argv += [_words(((hook or {}).get("exec") or {}).get("command")) for hook in hooks]
        for words in argv:
            text = " ".join(words)
            findings = scan_shell(text)
            if any(is_secret(m.group(1)) for m in K8S_REF.finditer(text)):
                findings.append("Kubernetes $(SECRET) substitution in command/args")
            found += [f"{ident} container {container.get('name')}: {finding}" for finding in findings]
    return found


def render(chart: str, args: list[str]) -> list[dict[str, Any]]:
    result = subprocess.run(
        ["helm", "template", str(CHARTS / chart), *args],
        capture_output=True, text=True, check=True, env={**os.environ, "KUBECONFIG": os.devnull},
    )
    return [doc for doc in yaml.safe_load_all(result.stdout) if isinstance(doc, dict)]


def main() -> int:
    findings: set[str] = set()
    scripts = sorted({path for pattern in SCRIPT_GLOBS for path in ROOT.glob(pattern)})
    try:
        for path in scripts:
            findings.update(f"{path.relative_to(ROOT)} {f}" for f in scan_shell(path.read_text(encoding="utf-8")))
        for chart, args in COMBOS:
            resources = render(chart, args)
            if not resources:
                raise ValueError(f"{chart}: rendered no resources")
            for resource in resources:
                findings.update(scan_resource(resource))
    except subprocess.CalledProcessError as exc:
        print(f"FAIL: helm template exited {exc.returncode}\n{exc.stderr}", file=sys.stderr)
        return 1
    except (OSError, UnicodeError, ValueError, yaml.YAMLError) as exc:
        print(f"FAIL: secret argv check: {exc}", file=sys.stderr)
        return 1
    if findings:
        for finding in sorted(findings):
            print(f"FAIL: {finding}", file=sys.stderr)
        return 1
    print(f"OK: no secret-valued argument found ({len(scripts)} scripts, {len(COMBOS)} renders; see limits in the docstring).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
