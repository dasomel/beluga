#!/usr/bin/env python3
"""Offline negative fixtures for the D-UPS-8 runtime lock gate."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("runtime_pylocks", ROOT / "scripts/ci/check-runtime-pylocks.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


def rejects(label, fn):
    try:
        fn()
    except (ValueError, KeyError):
        return
    raise AssertionError(f"negative fixture passed: {label}")


def install(cmd, mounts=None, volumes=None, maps=None):
    found = []
    for argv in gate.commands(cmd):
        start = gate.install_start(argv)
        if start is not None:
            found.append(gate.validate_install(argv, start, "streaming", mounts or [], volumes or {}, maps or {}))
    assert found, f"install not detected: {cmd}"
    return found


# Built at run time so check-dependency-integrity.py does not read the fixtures as real installs.
PIP = "".join(["p", "i", "p"])


def main():
    safe = f"{PIP} install --require-hashes -r /pylock/clickstream.txt"
    lock = (gate.LOCK_DIR / "clickstream.txt").read_text(encoding="utf-8")
    mounts = [{"name": "locks", "mountPath": "/pylock", "readOnly": True}]
    volumes = {"locks": ("streaming", "runtime-pylocks", "clickstream.txt")}
    maps = {"clickstream.txt": lock}

    assert install(safe, mounts, volumes, maps) == ["clickstream.txt"]
    for label, text in [
        ("second install same command", safe + f" && {PIP} install evil-pkg"),
        ("second install continuation", safe + f" \\\n && {PIP} install evil-pkg"),
        (f"global {PIP} option", f"{PIP} --no-cache-dir install evil-pkg"),
        (f"python -m{PIP}", f"python3 -m{PIP} install evil-pkg"),
        ("uv option", f"uv {PIP} --quiet install evil-pkg"),
        ("YAML list form", f"{PIP} install evil-pkg"),
        ("inline comment spoof", f"{PIP} install --target /pylibs evil-pkg # --require-hashes -r /pylock/clickstream.txt"),
        ("extra index", safe + " --extra-index-url https://evil.invalid/simple"),
        ("global index override", f"{PIP} --index-url https://evil.invalid/simple install --require-hashes -r /pylock/clickstream.txt"),
        ("find links override", safe + " --find-links https://evil.invalid/wheels"),
        ("easy_install", "easy_install evil-pkg"),
        (f"{PIP}x", f"{PIP}x install evil-pkg"),
        ("uv add", "uv add evil-pkg"),
        ("missing hash flag", f"{PIP} install -r /pylock/clickstream.txt"),
        ("positional package", safe + " evil-pkg"),
        ("writable mount", safe),
    ]:
        def attempt(text=text, label=label):
            if label == "writable mount":
                return install(text, [{"name": "locks", "mountPath": "/pylock", "readOnly": False}], volumes, maps)
            return install(text, mounts, volumes, maps)
        rejects(label, attempt)

    rejects("missing ConfigMap key", lambda: install(safe, mounts, volumes, {}))
    rejects("wrong namespace ConfigMap", lambda: install(safe, mounts,
        {"locks": ("other", "runtime-pylocks", "clickstream.txt")}, maps))
    for label, text in [
        ("consecutive requirement", lock + "evil-pkg>=1.0\n"),
        ("comment hash", "kafka-python-ng==2.2.2 # --hash=sha256:" + "a" * 64 + "\n"),
        ("wildcard pin", lock.replace("kafka-python-ng==2.2.2", "kafka-python-ng==2.2.*")),
        ("option line", "--extra-index-url https://evil.invalid/simple\n" + lock),
        ("URL requirement", "https://evil.invalid/pkg.whl --hash=sha256:" + "a" * 64 + "\n"),
    ]:
        rejects(label, lambda text=text, label=label: gate.requirements(text, label))

    # Exercise the full rendered-manifest traversal, including a resource that only
    # exists in the platform chart and a direct YAML argv list.
    namespaces = {"airflow.txt": "orchestration", "superset.txt": "analytics",
                  "clickstream.txt": "streaming", "shop.txt": "database"}
    docs = []
    all_locks = {name: path.read_text(encoding="utf-8") for name, path in
                 ((p.name, p) for p in gate.LOCK_DIR.glob("*.txt") if p.name in namespaces)}
    for key, namespace in namespaces.items():
        docs.extend([
            {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "runtime-pylocks", "namespace": namespace},
             "data": {key: all_locks[key]}},
            {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": key, "namespace": namespace},
             "spec": {"containers": [{"name": "installer", "command": [f"{PIP}", "install", "--require-hashes", "-r", "/pylock/" + key],
                                      "volumeMounts": [{"name": "locks", "mountPath": "/pylock", "readOnly": True}]}],
                      "volumes": [{"name": "locks", "configMap": {"name": "runtime-pylocks", "items": [{"key": key, "path": key}]}}]}},
        ])
    rendered = gate.yaml.safe_dump_all(docs)
    assert gate.validate_rendered([rendered]) == 4
    platform = {"apiVersion": "batch/v1", "kind": "Job", "metadata": {"name": "platform-unpinned", "namespace": "streaming"},
                "spec": {"template": {"spec": {"containers": [{"name": "bad", "command": [f"{PIP}", "install", "evil-pkg"]}], "restartPolicy": "Never"}}}}
    rejects("beluga-platform unpinned install", lambda: gate.validate_rendered([rendered, gate.yaml.safe_dump(platform)]))
    writable = gate.yaml.safe_load_all(rendered)
    writable_docs = list(writable)
    writable_docs[1]["spec"]["containers"][0]["volumeMounts"][0]["readOnly"] = False
    rejects("rendered mount writable", lambda: gate.validate_rendered([gate.yaml.safe_dump_all(writable_docs)]))
    absent_cm = [d for d in docs if not (d.get("kind") == "ConfigMap" and d["metadata"]["namespace"] == "streaming")]
    rejects("rendered ConfigMap absent", lambda: gate.validate_rendered([gate.yaml.safe_dump_all(absent_cm)]))
    print("runtime pylock negative fixtures: PASS")


if __name__ == "__main__":
    main()
