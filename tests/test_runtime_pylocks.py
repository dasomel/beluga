#!/usr/bin/env python3
"""Offline regression fixtures for the D-UPS-8 runtime lock gate."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("runtime_pylocks", ROOT / "scripts/ci/check-runtime-pylocks.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)
PIP = "".join(["p", "i", "p"])
UV = "".join(["u", "v"])
NO_CACHE = "".join(["--no-cache", "-dir"])


def rejects(label, fn):
    try:
        fn()
    except (ValueError, KeyError, TypeError):
        return
    raise AssertionError(f"negative fixture passed: {label}")


def manifest(command, args=None, name="probe", container="probe", namespace="streaming", kind="Pod", mounts=None, items=None, data=None, key="clickstream.txt"):
    lock = (gate.LOCK_DIR / key).read_text(encoding="utf-8")
    return [
        {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "runtime-pylocks", "namespace": namespace},
         "data": data if data is not None else {key: lock}},
        {"apiVersion": "v1", "kind": kind, "metadata": {"name": name, "namespace": namespace},
         "spec": {"containers": [{"name": container, "command": command, **({"args": args} if args is not None else {}),
                                    "volumeMounts": mounts if mounts is not None else [{"name": "locks", "mountPath": "/pylock", "readOnly": True}]}],
                  "volumes": [{"name": "locks", "configMap": {"name": "runtime-pylocks", "items": items if items is not None else [{"key": key, "path": key}]}}]}}
    ]


def rendered(docs):
    return gate.yaml.safe_dump_all(docs)


def main():
    safe = " ".join([PIP, "install", NO_CACHE, "--require-hashes", "--target", "/pylibs", "-r", "/pylock/clickstream.txt"])
    # Real chart identities are allowed only with their canonical installer invocation.
    chart_cases = [
        ("airflow.txt", "orchestration", "airflow-webserver", "airflow", gate.ALLOWLIST[("beluga-data", "Deployment", "airflow-webserver", "airflow")][0]),
        ("superset.txt", "analytics", "superset", "install-authlib", gate.ALLOWLIST[("beluga-data", "Deployment", "superset", "install-authlib")][0]),
        ("clickstream.txt", "streaming", "clickstream-gen", "producer", safe),
        ("shop.txt", "database", "shop-gen", "producer", gate.ALLOWLIST[("beluga-data", "Deployment", "shop-gen", "producer")][0]),
    ]
    chart_docs = []
    for key, namespace, name, container, invocation in chart_cases:
        cm, pod = manifest(["/bin/sh", "-c", invocation], name=name, container=container, namespace=namespace, kind="Deployment", key=key)
        pod["apiVersion"] = "apps/v1"
        chart_docs.extend([cm, pod])
    assert gate.validate_rendered([rendered(chart_docs)]) == 4
    # Also verify the real rendered chart manifests as the positive integration fixture.
    actual = [gate.render("beluga-data", ["gitops/values/shop-generator-lab.yaml"]), gate.render("beluga-platform", [])]
    assert gate.validate_rendered(actual) == 4
    cases = [
        ("env wrapper", ["/usr/bin/env", PIP, "install", "evil-pkg"], None),
        ("args only", [], [PIP, "install", "evil-pkg"]),
        ("backslash newline split", ["sh", "-c", "p\\" + "\n" + "ip install evil-pkg"], None),
        ("subshell", ["sh", "-c", "(" + PIP + " install evil-pkg)"], None),
        ("command substitution", ["sh", "-c", "echo $(" + PIP + " install evil-pkg)"], None),
        ("backticks", ["sh", "-c", "echo `" + PIP + " install evil-pkg`"], None),
        ("nested sh c", ["sh", "-c", "sh -c '" + PIP + " install evil-pkg'"], None),
        ("sh ec", ["sh", "-ec", PIP + " install evil-pkg"], None),
        ("env sh c", ["/usr/bin/env", "sh", "-c", PIP + " install evil-pkg"], None),
        ("sh e c", ["sh", "-e", "-c", PIP + " install evil-pkg"], None),
        ("uv global options", [UV, "--no-cache", "add", "evil-pkg"], None),
        ("uv pip sync", [UV, PIP, "sync", "/tmp/evil.txt"], None),
        ("uv tool install", [UV, "tool", "install", "evil-pkg"], None),
        ("uvx", [UV + "x", "evil-pkg"], None),
        ("uv run with", [UV, "run", "--with", "evil-pkg", "python", "x.py"], None),
        ("python pip main", ["python3", "-m", PIP + ".__main__", "install", "evil-pkg"], None),
        ("python combined module", ["python3", "-um" + PIP, "install", "evil-pkg"], None),
    ]
    for label, command, args in cases:
        rejects(label, lambda command=command, args=args: gate.validate_rendered([rendered(manifest(command, args))]))

    bad = manifest(["/bin/sh", "-c", safe], name="clickstream-gen", container="producer")
    bad[1]["spec"]["volumes"][0]["configMap"]["items"] = [{"key": "evil.cfg", "path": "clickstream.txt"}, {"key": "clickstream.txt", "path": "ignored.txt"}]
    rejects("items path remap", lambda: gate.validate_rendered([rendered(bad)]))
    bad = manifest(["/bin/sh", "-c", safe], name="clickstream-gen", container="producer", data={"clickstream.txt": (gate.LOCK_DIR / "clickstream.txt").read_text(), "evil.cfg": "bad"})
    rejects("extra ConfigMap key", lambda: gate.validate_rendered([rendered(bad)]))
    bad = manifest(["/bin/sh", "-c", safe], name="clickstream-gen", container="producer", mounts=[{"name": "locks", "mountPath": "/pylock", "readOnly": True, "subPath": "x"}])
    rejects("subPath", lambda: gate.validate_rendered([rendered(bad)]))
    bad = manifest(["/bin/sh", "-c", safe], name="clickstream-gen", container="producer", mounts=[{"name": "locks", "mountPath": "/pylock", "readOnly": True}, {"name": "shadow", "mountPath": "/pylock/clickstream.txt"}])
    rejects("shadowing mount", lambda: gate.validate_rendered([rendered(bad)]))
    # Recursive pod-spec discovery catches operator CRDs.
    crd = {"apiVersion": "flink.apache.org/v1beta1", "kind": "FlinkDeployment", "metadata": {"name": "flink", "namespace": "streaming"},
           "spec": {"jobManager": {"podTemplate": {"spec": {"containers": [{"name": "bad", "command": [PIP, "install", "evil"]}]}}}}}
    docs = manifest(["sleep", "1"])
    rejects("FlinkDeployment nested podTemplate", lambda: gate.validate_rendered([rendered(docs + [crd])]))
    rejects("marker option", lambda: gate.requirements("evil==1.0 ; sys_platform == \"linux\" --global-option=--evil --hash=sha256:" + "a"*64 + "\n", "fixture"))
    for label, text in [
        ("missing hash", "evil==1.0\n"),
        ("wildcard pin", "evil==1.* --hash=sha256:" + "a"*64 + "\n"),
        ("URL requirement", "https://evil.invalid/a.whl --hash=sha256:" + "a"*64 + "\n"),
    ]:
        rejects(label, lambda text=text: gate.requirements(text, label))
    print("runtime pylock regression fixtures: PASS")


if __name__ == "__main__":
    main()
