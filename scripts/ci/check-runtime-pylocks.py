#!/usr/bin/env python3
"""Fail-closed rendered-manifest and lock contract for runtime Python installs."""
from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
LOCK_DIR = ROOT / "gitops/charts/beluga-data/files/pylock"
CHARTS = ("beluga-data", "beluga-platform")
POD_KINDS = {"Pod", "Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob"}
EXTRA_FLAGS = {"--no-cache-dir", "--no-deps", "--target"}
NAME = r"[A-Za-z0-9][A-Za-z0-9_.-]*"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def logical(text):
    return re.sub(r"\\\n", " ", text.replace("\\\r\n", " "))


def commands(text):
    # Split logical shell lines and operators while preserving quoted strings.
    result = []
    for line in logical(text).splitlines():
        lex = shlex.shlex(line, posix=True, punctuation_chars=";&|")
        lex.whitespace_split = True
        lex.commenters = "#"
        try:
            words = list(lex)
        except ValueError:
            if re.search(r"\b(?:pip(?:3(?:\.\d+)?)?|uv|pipx|easy_install)\b", line):
                raise
            continue
        current = []
        for word in words:
            if word and all(c in ";&|" for c in word):
                if current:
                    result.append(current)
                    current = []
            else:
                current.append(word)
        if current:
            result.append(current)
    return result


def pod_spec(doc):
    kind = doc.get("kind")
    if kind == "Pod":
        return doc.get("spec", {})
    if kind == "CronJob":
        return doc["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    if kind in POD_KINDS:
        return doc["spec"]["template"]["spec"]
    return None


def install_start(argv):
    if not argv:
        return None
    base = Path(argv[0]).name
    pip = re.fullmatch(r"pip(?:3(?:\.\d+)?)?", base)
    if pip:
        return argv.index("install", 1) if "install" in argv[1:] else None
    if re.fullmatch(r"python(?:3(?:\.\d+)?)?", base):
        for i, token in enumerate(argv[1:], 1):
            if token == "-m" and i + 1 < len(argv) and argv[i + 1] in {"pip", "pip3"}:
                return argv.index("install", i + 2) if "install" in argv[i + 2:] else None
            if re.fullmatch(r"-m(?:pip|pip3)", token):
                return argv.index("install", i + 1) if "install" in argv[i + 1:] else None
    if base == "uv":
        if len(argv) > 1 and argv[1] == "add":
            return 1
        if len(argv) > 2 and argv[1] == "pip":
            return argv.index("install", 2) if "install" in argv[2:] else None
    if base in {"easy_install", "pipx"} or re.fullmatch(r"pipx(?:\.\d+)?", base):
        return 1
    return None


def validate_install(argv, start, namespace, mounts, volume_map, cmdata):
    base = Path(argv[0]).name
    if base in {"easy_install", "pipx"} or base.startswith("pipx") or (base == "uv" and argv[1] == "add"):
        raise ValueError(f"unsupported Python installer: {' '.join(argv)}")
    if base == "uv":
        global_options = argv[2:start]
    elif base.startswith("python"):
        module = next(i for i, token in enumerate(argv) if token in {"-m", "-mpip", "-mpip3"})
        global_options = argv[module + 2:start] if argv[module] == "-m" else argv[module + 1:start]
    else:
        global_options = argv[1:start]
    require(all(option == "--no-cache-dir" for option in global_options),
            f"unapproved installer global option: {global_options}")
    args = argv[start + 1:]
    require(argv[start] == "install", "unsupported install form")
    hashed, refs, positional = False, [], []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--require-hashes":
            hashed = True
        elif a in {"-r", "--requirement"}:
            require(i + 1 < len(args), "missing requirement path")
            refs.append(args[i + 1]); i += 1
        elif a.startswith("--requirement="):
            refs.append(a.split("=", 1)[1])
        elif a in EXTRA_FLAGS:
            if a == "--target":
                require(i + 1 < len(args), "missing --target directory"); i += 1
            else:
                pass
        elif a.startswith("-"):
            raise ValueError(f"unapproved install option: {a}")
        else:
            positional.append(a)
        i += 1
    require(hashed and refs, "install requires --require-hashes and /pylock requirement")
    require(not positional, f"positional package arguments forbidden: {positional}")
    require(len(refs) == 1 and re.fullmatch(r"/pylock/[A-Za-z0-9_.-]+\.txt", refs[0]),
            "requirements must come only from -r /pylock/<name>.txt")
    key = refs[0].rsplit("/", 1)[1]
    require(key in cmdata, f"runtime-pylocks ConfigMap lacks key {key}")
    candidates = [m for m in mounts if m.get("mountPath") == "/pylock" and m.get("readOnly") is True]
    require(any(volume_map.get(m.get("name")) == (namespace, "runtime-pylocks", key)
                for m in candidates), "same container needs read-only /pylock mount backed by matching ConfigMap")
    require(cmdata[key] == (LOCK_DIR / key).read_text(encoding="utf-8"), f"ConfigMap data differs from lock {key}")
    return key


def requirements(text, label):
    active, count = [], 0
    for n, raw in enumerate(text.splitlines(), 1):
        if raw.lstrip().startswith("#"):
            if active:
                parse_requirement(" ".join(active), label, n); count += 1; active = []
            continue
        line = re.split(r"\s+#", raw, maxsplit=1)[0].strip()
        if not line:
            if active:
                parse_requirement(" ".join(active), label, n); count += 1; active = []
            continue
        if active:
            active.append(line.rstrip("\\").strip())
            if line.endswith("\\"):
                continue
            parse_requirement(" ".join(active), label, n); count += 1; active = []
        elif line.endswith("\\"):
            active = [line[:-1].strip()]
        else:
            parse_requirement(line, label, n); count += 1
    require(not active, f"{label}: unterminated continuation")
    require(count > 0, f"{label}: empty lock")


def parse_requirement(line, label, number):
    require(not line.startswith("-") and not re.match(r"(?:https?://|git\+|\.\.?/|/)", line, re.I),
            f"{label}:{number}: option/URL/path requirements forbidden")
    without_hashes = re.sub(r"(?:^|\s)--hash=sha256:[0-9a-fA-F]{64}(?=\s|$)", " ", line)
    body, sep, marker = without_hashes.partition(";")
    body = body.strip()
    require(re.fullmatch(NAME + r"==[A-Za-z0-9][A-Za-z0-9.!+_-]*", body),
            f"{label}:{number}: expected exact name==version")
    require(not sep or bool(marker.strip()), f"{label}:{number}: empty marker")
    hashes = re.findall(r"(?:^|\s)--hash=sha256:([0-9a-fA-F]{64})(?=\s|$)", line)
    require(hashes, f"{label}:{number}: missing SHA-256 hash")
    stripped = re.sub(r"(?:^|\s)--hash=sha256:[0-9a-fA-F]{64}(?=\s|$)", "", line)
    require(not stripped.partition(";")[0].strip().endswith("\\"), f"{label}:{number}: malformed continuation")


def render(chart, values):
    cmd = [os.environ.get("HELM_BIN", "helm"), "template", str(ROOT / "gitops/charts" / chart)]
    for value in values:
        cmd.extend(["-f", str(ROOT / value)])
    return subprocess.run(cmd, check=True, capture_output=True, text=True,
                          env={**os.environ, "KUBECONFIG": os.devnull}).stdout


def validate_rendered(streams):
    docs = []
    for stream in streams:
        docs.extend(d for d in yaml.safe_load_all(stream) if isinstance(d, dict))
    configmaps = {}
    for d in docs:
        if d.get("kind") == "ConfigMap" and d.get("metadata", {}).get("name") == "runtime-pylocks":
            ns = d["metadata"].get("namespace", "default")
            data = d.get("data", {})
            require(ns not in configmaps or configmaps[ns] == data,
                    f"runtime-pylocks ConfigMap differs between renders in {ns}")
            configmaps[ns] = data
    seen = set()
    for doc in docs:
        spec = pod_spec(doc)
        if spec is None:
            continue
        ns = doc.get("metadata", {}).get("namespace", "default")
        vols = {v["name"]: (ns, v.get("configMap", {}).get("name"), v.get("configMap", {}).get("items", []))
                for v in spec.get("volumes", [])}
        for container in spec.get("containers", []) + spec.get("initContainers", []):
            command = [str(x) for x in container.get("command", [])]
            args = [str(x) for x in container.get("args", [])]
            executable = Path(command[0]).name if command else ""
            direct = re.fullmatch(r"(?:pip(?:3(?:\.\d+)?)?|python(?:3(?:\.\d+)?)?|uv|pipx(?:\.\d+)?|easy_install)", executable)
            shell = executable in {"sh", "bash", "ash"} and len(command) >= 3 and command[1] == "-c"
            if direct:
                parsed_commands = [command + args]
            elif shell:
                parsed_commands = commands("\n".join(command[2:] + args))
            else:
                parsed_commands = commands("\n".join(command + args))
            parsed_commands = [argv[i:] for argv in parsed_commands for i in range(len(argv))
                               if install_start(argv[i:]) is not None]
            for argv in parsed_commands:
                start = install_start(argv)
                if start is None:
                    continue
                # identify matching ConfigMap keys through this pod's volumes
                maps = {}
                for _, (vns, cm, items) in vols.items():
                    if vns == ns and cm == "runtime-pylocks":
                        keys = {it.get("key") for it in items} if items else set(configmaps.get(ns, {}))
                        maps.update({k: configmaps.get(ns, {}).get(k) for k in keys})
                key = validate_install(argv, start, ns, container.get("volumeMounts", []),
                                       {name: (vns, cm, item.get("key") if item else None)
                                        for name, (vns, cm, items) in vols.items()
                                        for item in (items or [None])}, maps)
                seen.add(key)
    lock_files = {p.name for p in LOCK_DIR.glob("*.txt") if p.name not in {"airflow-constraints-3.11.constraints", "airflow-image.constraints"}}
    require(seen == lock_files, f"runtime lock references drift: seen={sorted(seen)}, files={sorted(lock_files)}")
    for ns, data in configmaps.items():
        for key, value in data.items():
            if key.endswith(".txt") and key in lock_files:
                require(value == (LOCK_DIR / key).read_text(encoding="utf-8"), f"{ns} ConfigMap {key} differs from repository")
    for path in LOCK_DIR.glob("*.txt"):
        if path.name in lock_files:
            requirements(path.read_text(encoding="utf-8"), path.name)
    return len(seen)


def main():
    try:
        profiles = [[], ["gitops/values/shop-generator-lab.yaml"], ["gitops/values/sso.yaml"],
                    ["gitops/values/profile-full.yaml", "gitops/values/sso.yaml"],
                    ["gitops/charts/beluga-platform/values-kakao.yaml", "gitops/values/sso.yaml", "gitops/values/domain-kakao.yaml"]]
        streams = [render(chart, values) for values in profiles for chart in CHARTS]
        count = validate_rendered(streams)
    except (OSError, subprocess.CalledProcessError, ValueError, KeyError, TypeError, yaml.YAMLError) as e:
        print(f"runtime pylock check: FAIL: {e}", file=sys.stderr); return 1
    print(f"runtime pylock check: PASS ({count} lock files; rendered charts)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
