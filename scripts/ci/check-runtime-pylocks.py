#!/usr/bin/env python3
"""Fail-closed rendered-manifest and lock contract for runtime Python installs."""
from __future__ import annotations

import os
import posixpath
import re
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
LOCK_DIR = ROOT / "gitops/charts/beluga-data/files/pylock"
CHARTS = ("beluga-data", "beluga-platform")
NAME = r"[A-Za-z0-9][A-Za-z0-9_.-]*"
# Installer names as whole words (so "pipefail"/"pipeline" are not installers), plus the
# "-m pip" / "-mpip" / "-umpip" module forms and "setup.py install". Obfuscation by
# backslash-newline or quotes is handled by the normalized variants in normalized_commands().
INSTALL_TOKENS = re.compile(
    r"(?<![A-Za-z0-9_])(?:pip[0-9.]*|pipx|uvx?|easy_install|ensurepip)(?![A-Za-z0-9_])"
    r"|-[A-Za-z]*m\s*(?:pip|pipx|uvx?|ensurepip|easy_install)|setup\.py\b[^;&|]*\binstall\b", re.I)
# An allowlisted install line must stand alone as a shell command: preceded by start/whitespace/;&|( and
# followed by end, ;, &&, ||, | or ), so trailing options, packages or path suffixes fail. A redirection does
# not end a shell command (arguments after `>/dev/null` still reach the installer), so it is not a boundary.
LEFT = r"(?:^|(?<=[\s;&|(]))"
RIGHT = r"(?=\s*(?:$|;|&&|\|\||\||\)))"
CONTAINER_GROUPS = ("containers", "initContainers", "ephemeralContainers")
PIP = "".join(["p", "i", "p"])
UV = "".join(["u", "v"])
NO_CACHE = "".join(["--no-cache", "-dir"])


def install_line(*tokens):
    return " ".join(tokens)

# (chart, kind, resource name, container name): exact permitted installer invocation(s).
ALLOWLIST = {
    # D-NP-ORCH-2 (#125): Airflow installs offline (--no-index); the image already carries the lock.
    ("beluga-data", "Deployment", "airflow-webserver", "airflow"):
        (install_line(PIP, "install", "--no-index", NO_CACHE, "--require-hashes", "-r", "/pylock/airflow.txt"),),
    ("beluga-data", "Deployment", "superset", "install-authlib"):
        (install_line(UV, PIP, "install", "--require-hashes", "--no-deps", "--requirement", "/pylock/superset.txt", "--target", "/pylibs"),),
    ("beluga-data", "Deployment", "clickstream-gen", "producer"):
        (install_line(PIP, "install", NO_CACHE, "--require-hashes", "--target", "/pylibs", "-r", "/pylock/clickstream.txt"),),
    ("beluga-data", "Deployment", "shop-gen", "producer"):
        (install_line(PIP, "install", NO_CACHE, "--require-hashes", "--no-deps", "--target", "/pylibs", "-r", "/pylock/shop.txt"),),
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def pod_specs(value):
    """Recursively find every mapping which describes a pod spec."""
    if isinstance(value, dict):
        if any(isinstance(value.get(group), list) for group in CONTAINER_GROUPS):
            yield value
        for child in value.values():
            yield from pod_specs(child)
    elif isinstance(value, list):
        for child in value:
            yield from pod_specs(child)


def container_commands(container):
    """command/args plus pod-start hooks and exec probes: every argv the kubelet runs in the container."""
    parts = [str(v) for key in ("command", "args") for v in container.get(key) or []]
    for hook in ("postStart", "preStop"):
        parts += [str(v) for v in (((container.get("lifecycle") or {}).get(hook) or {}).get("exec") or {}).get("command") or []]
    for probe in ("startupProbe", "readinessProbe", "livenessProbe"):
        parts += [str(v) for v in ((container.get(probe) or {}).get("exec") or {}).get("command") or []]
    return parts


def normalized_commands(container):
    raw = "\n".join(container_commands(container))
    continued = re.sub(r"\\\r?\n", "", raw)
    forms = (raw, continued, re.sub(r"['\"`()$\\]", "", raw), re.sub(r"['\"`()$\\]", "", continued))
    return tuple(re.sub(r"\s+", " ", form).strip() for form in forms)


def relevant(text):
    return bool(INSTALL_TOKENS.search(text))


def mount_path(mount):
    return posixpath.normpath("/" + str(mount.get("mountPath", "")).lstrip("/"))


def validate_mounts(container, spec, lock_key):
    mounts = container.get("volumeMounts", [])
    exact = [m for m in mounts if mount_path(m) == "/pylock"]
    require(len(exact) == 1 and exact[0].get("readOnly") is True
            and "subPath" not in exact[0] and "subPathExpr" not in exact[0],
            "allowlisted container needs exactly one read-only /pylock mount without subPath/subPathExpr")
    require(not any(mount_path(m).startswith("/pylock/") for m in mounts),
            "shadowing /pylock child volumeMount forbidden")
    volume_name = exact[0].get("name")
    volumes = [v for v in spec.get("volumes", []) if v.get("name") == volume_name]
    require(len(volumes) == 1, "allowlisted /pylock volume is missing or ambiguous")
    source = volumes[0].get("configMap", {})
    require(source.get("name") == "runtime-pylocks", "allowlisted /pylock volume must use runtime-pylocks")
    items = source.get("items", [])
    if items:
        require(all(it.get("path") == it.get("key") and it.get("key") == lock_key for it in items),
                "ConfigMap items must map a lock key to the same path")
    return volume_name


def requirements(text, label):
    active, count = [], 0
    for number, raw in enumerate(text.splitlines(), 1):
        if raw.lstrip().startswith("#"):
            if active:
                parse_requirement(" ".join(active), label, number); count += 1; active = []
            continue
        line = re.split(r"\s+#", raw, maxsplit=1)[0].strip()
        if not line:
            if active:
                parse_requirement(" ".join(active), label, number); count += 1; active = []
            continue
        if active:
            active.append(line.rstrip("\\").strip())
            if line.endswith("\\"):
                continue
            parse_requirement(" ".join(active), label, number); count += 1; active = []
        elif line.endswith("\\"):
            active = [line[:-1].strip()]
        else:
            parse_requirement(line, label, number); count += 1
    require(not active, f"{label}: unterminated continuation")
    require(count > 0, f"{label}: empty lock")


def parse_requirement(line, label, number):
    require(not line.startswith("-") and not re.match(r"(?:https?://|git\+|\.\.?/|/)", line, re.I),
            f"{label}:{number}: option/URL/path requirements forbidden")
    option_tokens = re.findall(r"(?<!\S)-[^\s;]*", line)
    require(all(re.fullmatch(r"--hash=sha256:[0-9a-fA-F]{64}", token) for token in option_tokens),
            f"{label}:{number}: unsupported pip option token")
    without_hashes = re.sub(r"(?:^|\s)--hash=sha256:[0-9a-fA-F]{64}(?=\s|$)", " ", line)
    body, sep, marker = without_hashes.partition(";")
    require(re.fullmatch(NAME + r"==[A-Za-z0-9][A-Za-z0-9.!+_-]*", body.strip()),
            f"{label}:{number}: expected exact name==version")
    require(not sep or bool(marker.strip()), f"{label}:{number}: empty marker")
    require(re.findall(r"(?:^|\s)--hash=sha256:([0-9a-fA-F]{64})(?=\s|$)", line),
            f"{label}:{number}: missing SHA-256 hash")


def render(chart, values):
    cmd = [os.environ.get("HELM_BIN", "helm"), "template", str(ROOT / "gitops/charts" / chart)]
    for value in values:
        cmd.extend(["-f", str(ROOT / value)])
    return subprocess.run(cmd, check=True, capture_output=True, text=True,
                          env={**os.environ, "KUBECONFIG": os.devnull}).stdout


def validate_profile(streams):
    """Validate one value profile: streams is a list of (chart, rendered YAML). Returns the lock keys used."""
    docs = [(chart, d) for chart, stream in streams for d in yaml.safe_load_all(stream) if isinstance(d, dict)]
    configmaps = {}
    for _chart, doc in docs:
        if doc.get("kind") == "ConfigMap" and doc.get("metadata", {}).get("name") == "runtime-pylocks":
            ns = doc["metadata"].get("namespace", "default")
            data = doc.get("data", {})
            require(not doc.get("binaryData"), f"{ns} runtime-pylocks must not carry binaryData")
            require(ns not in configmaps or configmaps[ns] == data, f"runtime-pylocks differs in {ns}")
            configmaps[ns] = data
    locks = {p.name for p in LOCK_DIR.glob("*.txt")}
    for namespace, data in configmaps.items():
        require(set(data) <= locks, f"{namespace} runtime-pylocks has non-lock keys")
        for key, value in data.items():
            require(value == (LOCK_DIR / key).read_text(encoding="utf-8"),
                    f"{namespace} ConfigMap {key} differs from repository")
            requirements(value, key)
    matched = set()
    for chart, doc in docs:
        metadata = doc.get("metadata", {})
        namespace = metadata.get("namespace", "default")
        for spec in pod_specs(doc):
            for group in CONTAINER_GROUPS:
                for container in spec.get(group) or []:
                    forms = normalized_commands(container)
                    if not any(relevant(form) for form in forms):
                        continue
                    key = (chart, doc.get("kind"), metadata.get("name"), container.get("name"))
                    allowed = ALLOWLIST.get(key)
                    require(bool(allowed), f"unallowlisted runtime installer in {key}")
                    for form in forms:
                        residual = form
                        for command in allowed:
                            pattern = LEFT + re.escape(command) + RIGHT
                            require(len(re.findall(pattern, residual)) == 1,
                                    f"{key} must contain the canonical install line exactly once as its own command: {command}")
                            residual = re.sub(pattern, " ", residual, count=1)
                        require(not relevant(residual), f"extra installer mention in {key}")
                    lock_key = re.search(r"/pylock/([A-Za-z0-9_.-]+\.txt)", " ".join(allowed)).group(1)
                    require(lock_key in configmaps.get(namespace, {}), f"{namespace} ConfigMap lacks {lock_key}")
                    volume_name = validate_mounts(container, spec, lock_key)
                    source = next(v["configMap"] for v in spec.get("volumes", []) if v.get("name") == volume_name)
                    for item in source.get("items", []):
                        require(item.get("key") in locks, "ConfigMap item key is not a lock file")
                    matched.add(lock_key)
    return matched


def validate_profiles(profiles):
    """Each profile is validated on its own (no ConfigMap borrowing across profiles); together they must use every lock."""
    matched = set()
    for streams in profiles:
        matched |= validate_profile(streams)
    locks = {p.name for p in LOCK_DIR.glob("*.txt")}
    require(matched == locks, f"runtime lock references drift: seen={sorted(matched)}, files={sorted(locks)}")
    return len(matched)


def main():
    try:
        profiles = [[], ["gitops/values/shop-generator-lab.yaml"], ["gitops/values/sso.yaml"],
                    ["gitops/values/profile-full.yaml", "gitops/values/sso.yaml"],
                    ["gitops/charts/beluga-platform/values-kakao.yaml", "gitops/values/sso.yaml", "gitops/values/domain-kakao.yaml"]]
        count = validate_profiles([[(chart, render(chart, values)) for chart in CHARTS] for values in profiles])
    except (OSError, subprocess.CalledProcessError, ValueError, KeyError, TypeError, yaml.YAMLError) as error:
        print(f"runtime pylock check: FAIL: {error}", file=sys.stderr); return 1
    print(f"runtime pylock check: PASS ({count} lock files; rendered charts)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
