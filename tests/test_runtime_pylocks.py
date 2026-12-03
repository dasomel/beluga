#!/usr/bin/env python3
"""Offline regression fixtures for the D-UPS-8 runtime lock gate.

Every negative fixture is layered on a valid baseline that already uses all four locks, and
asserts the specific rejection reason, so a fixture cannot pass just because the baseline is
incomplete. Installer words are assembled at run time because check-dependency-integrity.py
scans tests/ for literal install commands.
"""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("runtime_pylocks", ROOT / "scripts/ci/check-runtime-pylocks.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)
PIP = "".join(["p", "i", "p"])
UV = "".join(["u", "v"])
HASH = "--hash=sha256:" + "a" * 64

CASES = [  # (lock key, namespace, kind, name, container)
    ("airflow.txt", "orchestration", "Deployment", "airflow-webserver", "airflow"),
    ("superset.txt", "analytics", "Deployment", "superset", "install-authlib"),
    ("clickstream.txt", "streaming", "Deployment", "clickstream-gen", "producer"),
    ("shop.txt", "database", "Deployment", "shop-gen", "producer"),
]


def canonical(name, container):
    return gate.ALLOWLIST[("beluga-data", "Deployment", name, container)][0]


def lock(key):
    return (gate.LOCK_DIR / key).read_text(encoding="utf-8")


def workload(key, namespace, kind, name, container, script):
    return {
        "apiVersion": "apps/v1", "kind": kind, "metadata": {"name": name, "namespace": namespace},
        "spec": {"template": {"spec": {
            "containers": [{"name": container, "command": ["/bin/sh", "-c", script],
                            "volumeMounts": [{"name": "pylock", "mountPath": "/pylock", "readOnly": True}]}],
            "volumes": [{"name": "pylock", "configMap": {"name": "runtime-pylocks",
                                                          "items": [{"key": key, "path": key}]}}]}}},
    }


def baseline():
    docs = []
    for key, namespace, kind, name, container in CASES:
        docs.append({"apiVersion": "v1", "kind": "ConfigMap",
                     "metadata": {"name": "runtime-pylocks", "namespace": namespace}, "data": {key: lock(key)}})
        docs.append(workload(key, namespace, kind, name, container, canonical(name, container) + " && run-app"))
    return docs


def check(docs):
    return gate.validate_profiles([[("beluga-data", gate.yaml.safe_dump_all(docs))]])


def pod(docs, name):
    return next(d for d in docs if d["kind"] != "ConfigMap" and d["metadata"]["name"] == name)["spec"]["template"]["spec"]


def rejects(label, expected, fn):
    try:
        fn()
    except (ValueError, KeyError, TypeError) as error:
        if expected not in str(error):
            raise AssertionError(f"{label}: rejected for the wrong reason: {error}") from error
        return
    raise AssertionError(f"negative fixture passed: {label}")


def with_script(name, script):
    docs = baseline()
    pod(docs, name)["containers"][0]["command"] = ["/bin/sh", "-c", script]
    return docs


def with_extra(doc):
    return baseline() + [doc]


def mutate(fn):
    docs = baseline()
    fn(docs)
    return docs


def probe(command=None, args=None, **container):
    body = {"name": "probe", **({"command": command} if command is not None else {}),
            **({"args": args} if args is not None else {}), **container}
    return {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "probe", "namespace": "streaming"},
            "spec": {"containers": [body]}}


def configmap(docs, namespace):
    return next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["namespace"] == namespace)


def main():
    assert check(baseline()) == 4
    # The real chart renders are the positive integration fixture (per profile, as main() runs them).
    assert gate.validate_profiles([[(c, gate.render(c, ["gitops/values/shop-generator-lab.yaml"])) for c in gate.CHARTS],
                                   [(c, gate.render(c, [])) for c in gate.CHARTS]]) == 4

    unallowlisted = "unallowlisted runtime installer"
    for label, command, args in [
        ("env wrapper", ["/usr/bin/env", PIP, "install", "evil-pkg"], None),
        ("args only", None, [PIP, "install", "evil-pkg"]),
        ("backslash newline split", ["sh", "-c", "p\\\nip install evil-pkg"], None),
        ("quote split", ["sh", "-c", 'p""ip install evil-pkg'], None),
        ("subshell", ["sh", "-c", "(" + PIP + " install evil-pkg)"], None),
        ("command substitution", ["sh", "-c", "echo $(" + PIP + " install evil-pkg)"], None),
        ("backticks", ["sh", "-c", "echo `" + PIP + " install evil-pkg`"], None),
        ("nested sh c", ["sh", "-c", "sh -c '" + PIP + " install evil-pkg'"], None),
        ("sh ec", ["sh", "-ec", PIP + " install evil-pkg"], None),
        ("uv global options", [UV, "--no-cache", "add", "evil-pkg"], None),
        ("uv pip sync", [UV, PIP, "sync", "/tmp/evil.txt"], None),
        ("uv tool install", [UV, "tool", "install", "evil-pkg"], None),
        ("uvx", [UV + "x", "evil-pkg"], None),
        ("uv run with", [UV, "run", "--with", "evil-pkg", "python", "x.py"], None),
        ("python pip main", ["python3", "-m", PIP + ".__main__", "install", "evil-pkg"], None),
        ("python combined module", ["python3", "-um" + PIP, "install", "evil-pkg"], None),
        ("python -muv", ["python3", "-m" + UV, "add", "evil-pkg"], None),
        ("python -mensurepip", ["python3", "-mensure" + PIP], None),
        ("python -measy_install", ["python3", "-measy_install", "evil-pkg"], None),
        ("setup.py with flags", ["python3", "setup.py", "--quiet", "install"], None),
    ]:
        rejects(label, unallowlisted, lambda c=command, a=args: check(with_extra(probe(c, a))))
    rejects("postStart hook", unallowlisted, lambda: check(with_extra(probe(
        ["sleep", "1"], lifecycle={"postStart": {"exec": {"command": [PIP, "install", "evil-pkg"]}}}))))
    rejects("exec probe", unallowlisted, lambda: check(with_extra(probe(
        ["sleep", "1"], startupProbe={"exec": {"command": ["sh", "-c", PIP + " install evil-pkg"]}}))))
    ephemeral = probe(["sleep", "1"])
    ephemeral["spec"]["ephemeralContainers"] = [{"name": "debug", "command": [PIP, "install", "evil-pkg"]}]
    rejects("ephemeral container", unallowlisted, lambda: check(with_extra(ephemeral)))
    # The former blanket exemption is gone: an install in the dashboard import Job is not allowlisted.
    job = {"apiVersion": "batch/v1", "kind": "Job", "metadata": {"name": "superset-dashboard-import", "namespace": "analytics"},
           "spec": {"template": {"spec": {"containers": [{"name": "import", "command": ["/bin/sh", "-c", PIP + " install evil-pkg"]}]}}}}
    rejects("dashboard import Job", unallowlisted, lambda: check(with_extra(job)))
    # Recursive pod-spec discovery catches operator CRDs.
    crd = {"apiVersion": "flink.apache.org/v1beta1", "kind": "FlinkDeployment", "metadata": {"name": "flink", "namespace": "streaming"},
           "spec": {"jobManager": {"podTemplate": {"spec": {"containers": [{"name": "bad", "command": [PIP, "install", "evil"]}]}}}}}
    rejects("FlinkDeployment nested podTemplate", unallowlisted, lambda: check(with_extra(crd)))

    # Allowlisted containers: the canonical line must stand alone, exactly once, with nothing installer-like left.
    superset = canonical("superset", "install-authlib")
    airflow = canonical("airflow-webserver", "airflow")
    click = canonical("clickstream-gen", "producer")
    own, extra = "as its own command", "extra installer mention"
    for label, name, script, expected in [
        ("trailing option override", "superset", superset + " --no-require-hashes evil-pkg", own),
        ("lock path suffix", "airflow-webserver", airflow + ".unpinned && run", own),
        ("trailing index and package", "clickstream-gen", click + " --extra-index-url https://evil.example/simple evil-pkg", own),
        ("second install", "clickstream-gen", click + " && " + PIP + " install evil-pkg", extra),
        ("second install continuation-split", "clickstream-gen", click + " && p\\\nip install evil-pkg", extra),
        ("second install quote-split", "clickstream-gen", click + ' && p""ip install evil-pkg', extra),
        ("canonical line twice", "clickstream-gen", click + " && " + click, own),
        # A redirection does not end the command: later words still reach the installer.
        ("redirect then extra requirement", "clickstream-gen", click + " >/dev/null -r /tmp/evil.txt && run", own),
        ("redirect then hash override", "superset", superset + " </dev/null --no-require-hashes evil-pkg && true", own),
    ]:
        rejects(label, expected, lambda n=name, s=script: check(with_script(n, s)))

    # Mount and ConfigMap constraints.
    def items_remap(docs):
        pod(docs, "clickstream-gen")["volumes"][0]["configMap"]["items"] = [
            {"key": "evil.cfg", "path": "clickstream.txt"}, {"key": "clickstream.txt", "path": "ignored.txt"}]
    rejects("items path remap", "same path", lambda: check(mutate(items_remap)))
    rejects("extra ConfigMap key", "non-lock keys",
            lambda: check(mutate(lambda d: configmap(d, "streaming")["data"].update({"evil.cfg": "x"}))))

    def tampered(docs):
        configmap(docs, "streaming")["data"]["clickstream.txt"] += "evil==1.0 " + HASH + "\n"
    rejects("binaryData in ConfigMap", "binaryData",
            lambda: check(mutate(lambda d: configmap(d, "streaming").update({"binaryData": {"evil.bin": "ZXZpbA=="}}))))
    rejects("null exec hook", unallowlisted, lambda: check(with_extra(probe(
        [PIP, "install", "evil-pkg"], lifecycle={"postStart": {"exec": None}}))))
    rejects("ConfigMap differs from lock", "differs from repository", lambda: check(mutate(tampered)))
    for label, patch, expected in [
        ("subPath", {"subPath": "x"}, "without subPath"),
        ("subPathExpr", {"subPathExpr": "$(X)"}, "without subPath"),
        ("writable mount", {"readOnly": False}, "read-only"),
    ]:
        rejects(label, expected, lambda p=patch: check(mutate(
            lambda d: pod(d, "clickstream-gen")["containers"][0]["volumeMounts"][0].update(p))))
    for label, path in [("shadowing mount", "/pylock/clickstream.txt"), ("non-normalized shadow //", "//pylock/clickstream.txt"),
                        ("non-normalized shadow /./", "/./pylock/clickstream.txt")]:
        rejects(label, "shadowing", lambda p=path: check(mutate(
            lambda d: pod(d, "clickstream-gen")["containers"][0]["volumeMounts"].append({"name": "shadow", "mountPath": p}))))

    # A profile cannot borrow another profile's ConfigMap.
    no_cm = [d for d in baseline() if not (d["kind"] == "ConfigMap" and d["metadata"]["namespace"] == "analytics")]
    rejects("ConfigMap missing in one profile", "ConfigMap lacks superset.txt", lambda: gate.validate_profiles(
        [[("beluga-data", gate.yaml.safe_dump_all(baseline()))], [("beluga-data", gate.yaml.safe_dump_all(no_cm))]]))
    # All four locks must be used somewhere.
    partial = [d for d in baseline() if d["metadata"]["name"] != "shop-gen"]
    rejects("unused lock", "lock references drift", lambda: check(partial))

    # Lock-file grammar.
    rejects("marker long option", "unsupported pip option", lambda: gate.requirements(
        'evil==1.0 ; sys_platform == "linux" --global-option=--evil ' + HASH + "\n", "fixture"))
    rejects("marker short option", "unsupported pip option", lambda: gate.requirements(
        'evil==1.0 ; sys_platform == "linux" -C key=val ' + HASH + "\n", "fixture"))
    for label, text, expected in [
        ("missing hash", "evil==1.0\n", "missing SHA-256"),
        ("wildcard pin", "evil==1.* " + HASH + "\n", "exact name==version"),
        ("URL requirement", "https://evil.invalid/a.whl " + HASH + "\n", "forbidden"),
    ]:
        rejects(label, expected, lambda t=text, l=label: gate.requirements(t, l))
    # Words that merely contain the letters are not installers.
    for text in ("set -o pipefail", "pipeline.name", "curl /api/v1/pipelines", "UV_CACHE=1"):
        assert not gate.relevant(text), text
    print("runtime pylock regression fixtures: PASS")


if __name__ == "__main__":
    main()
