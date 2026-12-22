#!/usr/bin/env python3
"""Pin the privileged-activity logging controls that are already active (Issue #44).

Renders both charts for the Vagrant and Kakao profiles (the value files the ArgoCD Applications
use) and fails closed unless:

1. OPA (iam/opa) loads iam/opa-config through `--config-file`, and that config sets
   `decision_logs.console: true` (a YAML boolean, not a string).
2. The rendered keycloak-clients Job (#49 C2 reconcile, parsed with `ast`, not substring matches)
   still turns on `eventsEnabled` (with `eventsExpiration` 2592000) and `adminEventsEnabled` on the
   `beluga` realm when they are off, PUTs that patch, and never writes `adminEventsDetailsEnabled`
   (admin-event representations can carry credentials). No realm import JSON may enable it either.
   Anywhere in that script, no write may set `eventsEnabled`/`adminEventsEnabled` to False, and no
   OPA container arg may override `decision_logs` (`--set ...`).
   Limit: only the keycloak-clients script and the OPA Deployment are parsed. Another Job, a console
   change or a direct Admin API call could still turn events off; tests/51-audit-logging-live.sh
   checks the live realm row and a fresh OPA decision log line.

Known-absent controls are printed as INFO only, never a failure: enabling them later is an
improvement and an owner decision (docs/privileged-access-logging.md section 6):
k3s API audit (D2), PostgreSQL connection/statement logging and pgaudit (D3), Trino event
listener (D4, needs a log destination). A static render proves configuration only; the live
state is checked by tests/51-audit-logging-live.sh.
"""
from __future__ import annotations

import ast
import base64
import binascii
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
PLATFORM = ROOT / "gitops/charts/beluga-platform"
DATA = ROOT / "gitops/charts/beluga-data"
VALUES = ROOT / "gitops/values"
# Same value files as gitops/apps/*.yaml (Vagrant) and csp/kakao-cloud/gitops/apps/*.yaml (Kakao).
PROFILES = {
    "vagrant": ([VALUES / "sso.yaml"], [VALUES / "sso.yaml", VALUES / "shop-generator-lab.yaml"]),
    "kakao": ([PLATFORM / "values-kakao.yaml", VALUES / "sso.yaml", VALUES / "domain-kakao.yaml"],
              [VALUES / "sso.yaml", VALUES / "domain-kakao.yaml", VALUES / "profile-full.yaml"]),
}
OPA_CONFIG_DIR = "/etc/opa/config"
OPA_CONFIG_ARG = f"--config-file={OPA_CONFIG_DIR}/config.yaml"
EVENTS_EXPIRATION = 2592000  # 30 days, #49 C2
DETAILS_KEY = "adminEventsDetailsEnabled"
EVENT_FLAGS = ("eventsEnabled", "adminEventsEnabled")
PG_LOG_KEYS = ("log_connections", "log_disconnections", "log_statement")
K3S_AUDIT_FLAGS = ("audit-policy-file", "audit-log-path")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def helm():
    found = os.environ.get("HELM") or shutil.which("helm")
    if not found and Path("/opt/homebrew/bin/helm").exists():
        found = "/opt/homebrew/bin/helm"
    require(found, "helm not found (set HELM or put helm on PATH)")
    return found


def render(chart: Path, release: str, values) -> list[dict]:
    flags = [arg for path in values for arg in ("-f", str(path))]
    out = subprocess.run([helm(), "template", release, str(chart), *flags], capture_output=True, text=True,
                         check=True, env={**os.environ, "KUBECONFIG": os.devnull}).stdout
    return [d for d in yaml.safe_load_all(out) if isinstance(d, dict)]


def find_one(docs, kind, name, namespace):
    found = [d for d in docs if d.get("kind") == kind and (d.get("metadata") or {}).get("name") == name
             and (d.get("metadata") or {}).get("namespace") == namespace]
    require(len(found) == 1, f"{kind} {namespace}/{name}: expected exactly one rendered resource, found {len(found)}")
    return found[0]


def pod_spec(doc):
    return ((doc.get("spec") or {}).get("template") or {}).get("spec") or {}


def container(doc, name):
    found = [c for c in pod_spec(doc).get("containers") or [] if c.get("name") == name]
    require(len(found) == 1, f"{doc['kind']} {doc['metadata']['name']}: expected one container {name!r}")
    return found[0]


# ---- OPA decision logs ----

def check_opa(docs):
    config_map = find_one(docs, "ConfigMap", "opa-config", "iam")
    raw = (config_map.get("data") or {}).get("config.yaml")
    require(isinstance(raw, str), "opa-config: data.config.yaml missing")
    config = yaml.safe_load(raw)
    require(isinstance(config, dict), "opa-config: config.yaml is not a mapping")
    decision_logs = config.get("decision_logs")
    require(isinstance(decision_logs, dict), "opa-config: decision_logs missing")
    require(decision_logs.get("console") is True, "opa-config: decision_logs.console must be the boolean true")
    deployment = find_one(docs, "Deployment", "opa", "iam")
    opa = container(deployment, "opa")
    args = [str(a) for a in opa.get("args") or []]
    require(OPA_CONFIG_ARG in args, f"opa: args must contain {OPA_CONFIG_ARG}")
    # `--set decision_logs.console=false` (or `--set=...`, `--set-file`) would override the config file.
    require(not any("decision_logs" in a for a in args), "opa: args must not override decision_logs")
    mounts = [m.get("name") for m in opa.get("volumeMounts") or [] if m.get("mountPath") == OPA_CONFIG_DIR]
    require(len(mounts) == 1, f"opa: expected one volumeMount at {OPA_CONFIG_DIR}")
    volumes = [v for v in pod_spec(deployment).get("volumes") or [] if v.get("name") == mounts[0]]
    require(len(volumes) == 1 and (volumes[0].get("configMap") or {}).get("name") == "opa-config",
            f"opa: volume {mounts[0]!r} must be ConfigMap opa-config")


# ---- Keycloak events / admin events ----

def keycloak_script(docs) -> str:
    job = find_one(docs, "Job", "keycloak-clients", "iam")
    command = container(job, "keycloak-clients").get("command") or []
    require(len(command) == 3 and command[:2] == ["python3", "-c"] and isinstance(command[2], str),
            "keycloak-clients: command must be python3 -c <script>")
    return command[2]


def _const(node):
    return node.value if isinstance(node, ast.Constant) else ast.dump(node)


def _is_realm_flag_off(test, key):
    """`not realm_now.get("<key>")`"""
    return (isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not) and isinstance(test.operand, ast.Call)
            and isinstance(test.operand.func, ast.Attribute) and test.operand.func.attr == "get"
            and isinstance(test.operand.func.value, ast.Name) and test.operand.func.value.id == "realm_now"
            and len(test.operand.args) == 1 and _const(test.operand.args[0]) == key)


def _patch_writes(nodes):
    """(key, value) of every `audit_patch[k] = v` and `audit_patch.update({...})` among nodes (any depth)."""
    writes = []
    for node in nodes:
        for sub in ast.walk(node):
            if isinstance(sub, ast.Assign):
                for target in sub.targets:
                    if (isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name)
                            and target.value.id == "audit_patch"):
                        writes.append((_const(target.slice), _const(sub.value)))
            elif (isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute) and sub.func.attr == "update"
                  and isinstance(sub.func.value, ast.Name) and sub.func.value.id == "audit_patch"):
                require(len(sub.args) == 1 and isinstance(sub.args[0], ast.Dict) and not sub.keywords,
                        "keycloak-clients: audit_patch.update() must take one dict literal")
                writes += [(_const(k), _const(v)) for k, v in zip(sub.args[0].keys, sub.args[0].values)]
    return writes


def _disabling_writes(tree):
    """Writes anywhere in the script that set an event flag to False, whatever the target variable:
    `x["eventsEnabled"] = False`, `{"eventsEnabled": False}` and `f(eventsEnabled=False)`."""
    false = lambda node: isinstance(node, ast.Constant) and node.value is False
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and false(node.value):
            hits += [_const(t.slice) for t in node.targets if isinstance(t, ast.Subscript)]
        elif isinstance(node, ast.Dict):
            hits += [_const(k) for k, v in zip(node.keys, node.values) if k is not None and false(v)]
        elif isinstance(node, ast.Call):
            hits += [k.arg for k in node.keywords if false(k.value)]
    return sorted({h for h in hits if h in EVENT_FLAGS})


def check_keycloak(script: str):
    """Static limit: only this script is parsed. Another Job, a manual console change or the
    Keycloak API could still turn events off; tests/51-audit-logging-live.sh covers the live state."""
    tree = ast.parse(script)
    require(not any(isinstance(n, ast.Constant) and n.value == DETAILS_KEY for n in ast.walk(tree)),
            f"keycloak-clients: must never set {DETAILS_KEY} (admin-event representations can carry credentials)")
    disabled = _disabling_writes(tree)
    require(not disabled, f"keycloak-clients: script writes False to {disabled}")
    guards = {}
    for key in ("eventsEnabled", "adminEventsEnabled"):
        found = [n for n in ast.walk(tree) if isinstance(n, ast.If) and _is_realm_flag_off(n.test, key)]
        require(len(found) == 1, f"keycloak-clients: expected one `if not realm_now.get({key!r})` reconcile branch")
        guards[key] = dict(_patch_writes(found[0].body))
    require(guards["eventsEnabled"].get("eventsEnabled") is True,
            "keycloak-clients: events branch must set audit_patch['eventsEnabled'] = True")
    expiration = guards["eventsEnabled"].get("eventsExpiration")
    require(type(expiration) is int and expiration == EVENTS_EXPIRATION,
            f"keycloak-clients: events branch must set audit_patch['eventsExpiration'] = {EVENTS_EXPIRATION}")
    require(guards["adminEventsEnabled"].get("adminEventsEnabled") is True,
            "keycloak-clients: admin events branch must set audit_patch['adminEventsEnabled'] = True")
    # No other write may weaken the flags anywhere in the script.
    for key, value in _patch_writes([tree]):
        if key in ("eventsEnabled", "adminEventsEnabled"):
            require(value is True, f"keycloak-clients: audit_patch[{key!r}] written with a non-True value")
        if key == "eventsExpiration":
            require(type(value) is int and value == EVENTS_EXPIRATION,
                    "keycloak-clients: audit_patch['eventsExpiration'] written with another value")
    puts = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
            and n.func.id == "make_req" and any(k.arg == "data" and isinstance(k.value, ast.Name)
                                                and k.value.id == "audit_patch" for k in n.keywords)]
    require(len(puts) == 1 and any(k.arg == "method" and _const(k.value) == "PUT" for k in puts[0].keywords)
            and puts[0].args and isinstance(puts[0].args[0], ast.Name) and puts[0].args[0].id == "admin_realm_url",
            "keycloak-clients: audit_patch must be PUT once to admin_realm_url")
    realm = [n for n in ast.walk(tree) if isinstance(n, ast.Assign) and any(
        isinstance(t, ast.Name) and t.id == "REALM" for t in n.targets)]
    require(len(realm) == 1 and _const(realm[0].value) == "beluga", "keycloak-clients: REALM must be 'beluga'")


def _texts(doc):
    for value in (doc.get("stringData") or {}).values():
        yield value
    for value in (doc.get("data") or {}).values():
        if doc.get("kind") == "Secret":
            try:
                value = base64.b64decode(value).decode()
            except (binascii.Error, UnicodeDecodeError, ValueError):
                continue
        yield value


def check_realm_imports(docs):
    for doc in docs:
        if doc.get("kind") not in ("ConfigMap", "Secret"):
            continue
        for text in _texts(doc):
            if not isinstance(text, str) or DETAILS_KEY not in text:
                continue
            name = f"{doc['kind']} {doc['metadata'].get('namespace')}/{doc['metadata'].get('name')}"
            try:
                stack = [json.loads(text)]
            except json.JSONDecodeError:
                raise ValueError(f"{name}: mentions {DETAILS_KEY} outside a JSON realm document") from None
            while stack:
                node = stack.pop()
                if isinstance(node, dict):
                    require(node.get(DETAILS_KEY) in (None, False), f"{name}: realm import must not enable {DETAILS_KEY}")
                    stack.extend(node.values())
                elif isinstance(node, list):
                    stack.extend(node)


# ---- documented gaps (INFO only) ----

def gap_k3s_audit():
    hits = []
    for path in sorted((ROOT / "scripts/cluster").glob("*.sh")) + sorted((ROOT / "csp").rglob("*.sh")):
        for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if not line.lstrip().startswith("#") and any(flag in line for flag in K3S_AUDIT_FLAGS):
                hits.append(f"{path.relative_to(ROOT)}:{number}")
    return hits


def gap_postgres(docs):
    hits = []
    for doc in docs:
        if doc.get("kind") != "Cluster" or not str(doc.get("apiVersion", "")).startswith("postgresql.cnpg.io/"):
            continue
        params = ((doc.get("spec") or {}).get("postgresql") or {}).get("parameters") or {}
        keys = sorted(k for k in params if k in PG_LOG_KEYS or k.startswith("pgaudit."))
        if keys:
            hits.append(f"{doc['metadata'].get('namespace')}/{doc['metadata']['name']}: {', '.join(keys)}")
    return hits


def gap_trino_event_listener(docs):
    hits = []
    for doc in docs:
        if doc.get("kind") not in ("ConfigMap", "Secret"):
            continue
        keys = set((doc.get("data") or {})) | set((doc.get("stringData") or {}))
        texts = [t for t in _texts(doc) if isinstance(t, str)]
        if "event-listener.properties" in keys or any(
                line.strip().startswith("event-listener.config-files") for t in texts for line in t.splitlines()):
            hits.append(f"{doc['kind']} {doc['metadata'].get('namespace')}/{doc['metadata']['name']}")
    return hits


def report_gaps(data_docs, platform_docs):
    gaps = [
        ("k3s API audit (audit policy/log flags)", "D2", gap_k3s_audit()),
        ("PostgreSQL log_connections/log_disconnections/log_statement/pgaudit", "D3",
         gap_postgres(data_docs + platform_docs)),
        ("Trino event listener", "D4", gap_trino_event_listener(data_docs + platform_docs)),
    ]
    for label, decision, hits in gaps:
        if hits:
            print(f"INFO present: {label} ({'; '.join(hits)}); update docs/privileged-access-logging.md "
                  f"and pin it here (owner decision {decision})")
        else:
            print(f"INFO absent: {label}: documented gap, owner decision {decision} "
                  "(docs/privileged-access-logging.md section 6); not a failure")


def main() -> int:
    for profile, (platform_values, data_values) in PROFILES.items():
        platform = render(PLATFORM, "beluga-platform", platform_values)
        check_opa(platform)
        check_keycloak(keycloak_script(platform))
        check_realm_imports(platform)
        print(f"PASS {profile}: OPA decision_logs.console=true; Keycloak realm beluga reconciles events + admin "
              f"events on, eventsExpiration={EVENTS_EXPIRATION}, {DETAILS_KEY} never set")
        if profile == "vagrant":
            report_gaps(render(DATA, "beluga-data", data_values), platform)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, KeyError, TypeError, OSError, SyntaxError, yaml.YAMLError,
            subprocess.CalledProcessError) as exc:
        detail = f"{exc}\n{exc.stderr}" if isinstance(exc, subprocess.CalledProcessError) else str(exc)
        print(f"FAIL audit logging controls: {detail}", file=sys.stderr)
        raise SystemExit(1) from None
