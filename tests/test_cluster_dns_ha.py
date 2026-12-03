#!/usr/bin/env python3
"""D-DNS-HA-1 / D-CP-SOFT-1 offline and fake-kubectl coverage."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIVE = ROOT / "scripts/cluster/apply-coredns-ha.sh"
TEST = ROOT / "tests/37-cluster-dns-ha.sh"
STRIP = {"KUBECONFIG", "COREDNS_REPLICAS", "CONTROL_PLANE_PREFER_NO_SCHEDULE", "COREDNS_HA_ENABLE", "BELUGA_SRC"}


def base_env(path, **extra):
    env = {k: v for k, v in os.environ.items() if k not in STRIP and not k.startswith("FAKE_")}
    env.update(PATH=path, **extra)
    return env


def fake_kubectl(tmp):
    bindir = Path(tmp) / "bin"
    bindir.mkdir(exist_ok=True)
    script = bindir / "kubectl"
    script.write_text(f"#!{sys.executable}\n" + r'''import json, os, sys
a=sys.argv[1:]
with open(os.environ["CALL_LOG"], "a") as f: f.write(" ".join(a)+"\n")
if a[:2] == ["--kubeconfig", a[1] if len(a) > 1 else ""]: a=a[2:]
if a[:3] == ["config", "view", "--minify"]:
    print("fake-config" if "--flatten" in a else os.environ.get("FAKE_SERVER", "https://192.168.77.10:6443")); raise SystemExit
if a[:2] == ["get", "nodes"] and "jsonpath=" in " ".join(a):
    if "-l" in a: print("master-1" if os.environ.get("FAKE_MASTERS", "1") == "1" else ""); raise SystemExit
    print("".join("|True\n" for _ in range(int(os.environ.get("FAKE_READY", "2"))))); raise SystemExit
if "-o" in a and "json" in a:
    nulls=os.environ.get("FAKE_NULL", "")
    if a[0:2] == ["get", "nodes"]:
        items=[]
        for i in range(int(os.environ.get("FAKE_NODES", "2"))):
            taints=[{"key":"node-role.kubernetes.io/control-plane","effect":"PreferNoSchedule"}] if i==0 else []
            if "missing-taint" in os.environ.get("FAKE_NULL", ""): taints=[]
            is_master=i==0 and os.environ.get("FAKE_MASTERS", "1") == "1"
            item={"metadata":{"name":f"node-{i}","labels":{"node-role.kubernetes.io/control-plane":"true"} if is_master else {}},"spec":{"unschedulable":False,"taints":taints if is_master else []},"status":{"conditions":[{"type":"Ready","status":"True"}]}}
            if "taints" in nulls: item["spec"]["taints"]=None
            items.append(item)
        print(json.dumps({"items":items})); raise SystemExit
    if "deployment" in a:
        replicas=None if "replicas" in nulls else int(os.environ.get("FAKE_REPLICAS", "2"))
        print(json.dumps({"spec":{"replicas":replicas}})); raise SystemExit
    if "endpointslices" in a:
        eps=None if "endpoints" in nulls else [{"nodeName":f"node-{i}","conditions":{"ready":True}} for i in range(int(os.environ.get("FAKE_ENDPOINTS", "2")))]
        print(json.dumps({"items":[{"endpoints":eps}]})); raise SystemExit
raise SystemExit(0)
''')
    script.chmod(0o755)
    return bindir


class ClusterDnsHaTest(unittest.TestCase):
    def env(self, tmp, **extra):
        log = Path(tmp) / "calls"
        bindir = fake_kubectl(tmp)
        kubeconfig = Path(tmp) / "kubeconfig"
        kubeconfig.write_text("fake")
        defaults = {"CALL_LOG": str(log), "KUBECONFIG": str(kubeconfig), "FAKE_REPLICAS": "2"}
        defaults.update(extra)
        env = base_env(f"{bindir}:/usr/bin:/bin", **defaults)
        return env, log

    def run_live(self, env):
        return subprocess.run(["bash", str(LIVE)], env=env, text=True, capture_output=True)

    def run_test37(self, env):
        return subprocess.run(["bash", str(TEST)], env=env, text=True, capture_output=True)

    def test_missing_kubeconfig_uses_failing_stub(self):
        with tempfile.TemporaryDirectory() as tmp:
            bindir = Path(tmp) / "bin"
            bindir.mkdir()
            kubectl = bindir / "kubectl"
            kubectl.write_text("#!/bin/sh\nexit 91\n")
            kubectl.chmod(0o755)
            result = subprocess.run(["bash", str(LIVE)], env=base_env(f"{bindir}:/usr/bin:/bin"), text=True, capture_output=True)
            self.assertEqual(result.returncode, 2)

    def test_replica_override_cap_and_idempotency(self):
        for ready, wanted in ((3, 3), (1, 1)):
            with tempfile.TemporaryDirectory() as tmp:
                env, log = self.env(tmp, COREDNS_REPLICAS="3", FAKE_READY=str(ready), FAKE_NODES=str(ready), FAKE_ENDPOINTS=str(ready))
                result = self.run_live(env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"scale deployment coredns --replicas={wanted}", log.read_text())
        with tempfile.TemporaryDirectory() as tmp:
            env, log = self.env(tmp, CONTROL_PLANE_PREFER_NO_SCHEDULE="false")
            self.assertEqual(self.run_live(env).returncode, 0)
            self.assertEqual(self.run_live(env).returncode, 0)
            self.assertEqual(log.read_text().count("scale deployment coredns"), 2)
            self.assertEqual(log.read_text().count("taint nodes"), 0)
        with tempfile.TemporaryDirectory() as tmp:
            env, log = self.env(tmp)
            self.assertEqual(self.run_live(env).returncode, 0)
            self.assertEqual(self.run_live(env).returncode, 0)
            calls = log.read_text().splitlines()
            taints = [i for i, c in enumerate(calls) if c.startswith("taint nodes master-1 node-role.kubernetes.io/control-plane:PreferNoSchedule --overwrite")]
            scales = [i for i, c in enumerate(calls) if c.startswith("-n kube-system scale deployment coredns")]
            self.assertEqual(len(taints), 2)
            self.assertEqual(len(scales), 2)
            self.assertTrue(all(t < s for t, s in zip(taints, scales)), calls)

    def test_invalid_configuration_and_empty_cluster_refuse(self):
        for extra, expected in (({"COREDNS_REPLICAS": "0"}, 2), ({"CONTROL_PLANE_PREFER_NO_SCHEDULE": "True"}, 2),
                                ({"FAKE_READY": "0"}, 1), ({"FAKE_MASTERS": "0"}, 1)):
            with self.subTest(extra=extra), tempfile.TemporaryDirectory() as tmp:
                env, log = self.env(tmp, **extra)
                result = self.run_live(env)
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                self.assertNotIn("scale deployment", log.read_text() if log.exists() else "")
        with tempfile.TemporaryDirectory() as tmp:
            env, _ = self.env(tmp, COREDNS_REPLICAS="0")
            self.assertEqual(self.run_test37(env).returncode, 2)

    def test_provider_gate_and_ipv6(self):
        cases = [("https://192.168.77.10:6443", {}, True), ("https://127.0.0.1:6443", {}, False),
                 ("https://127.0.0.1:6443", {"COREDNS_HA_ENABLE":"1"}, True),
                 ("https://[::1]:6443", {"COREDNS_HA_ENABLE":"1"}, True),
                 ("https://127.0.0.1:16443", {}, False)]
        for server, extra, runs in cases:
            with tempfile.TemporaryDirectory() as tmp:
                env, log = self.env(tmp, FAKE_SERVER=server, **extra)
                result = self.run_live(env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual("scale deployment" in log.read_text(), runs)
                if not runs: self.assertIn("skip:", result.stdout)

    def test_test37_paths_and_null_json(self):
        cases = [({}, 0), ({"FAKE_ENDPOINTS":"1"}, 1), ({"FAKE_REPLICAS":"1"}, 1),
                 ({"FAKE_MASTERS":"0"}, 1), ({"FAKE_NULL":"missing-taint"}, 1), ({"CONTROL_PLANE_PREFER_NO_SCHEDULE":"false"}, 0),
                 ({"CONTROL_PLANE_PREFER_NO_SCHEDULE":"bad"}, 2),
                 ({"FAKE_NULL":"replicas"}, 1), ({"FAKE_NULL":"endpoints"}, 1), ({"FAKE_NULL":"taints"}, 1),
                 ({"FAKE_NODES":"1", "FAKE_READY":"1", "FAKE_ENDPOINTS":"1", "FAKE_REPLICAS":"1", "COREDNS_HA_ENABLE":"1", "FAKE_SERVER":"https://127.0.0.1:6443"}, 0)]
        for extra, expected in cases:
            with self.subTest(extra=extra), tempfile.TemporaryDirectory() as tmp:
                env, _ = self.env(tmp, **extra)
                result = self.run_test37(env)
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                self.assertNotIn("Traceback", result.stdout + result.stderr)
        # Kakao-like tunnel kubeconfig without opt-in: skipped even though the cluster state would fail.
        with tempfile.TemporaryDirectory() as tmp:
            env, log = self.env(tmp, FAKE_SERVER="https://127.0.0.1:16443", FAKE_ENDPOINTS="0", FAKE_REPLICAS="1")
            result = self.run_test37(env)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("skipped", result.stdout + result.stderr)
            self.assertNotIn("get nodes", log.read_text())

    def test_wiring_and_bootstrap_order(self):
        self.assertIn("37-cluster-dns-ha.sh", (ROOT / "tests/run-all.sh").read_text())
        self.assertIn("test_cluster_dns_ha.py", (ROOT / "Makefile").read_text())
        up = (ROOT / "scripts/up.sh").read_text()
        init = (ROOT / "scripts/cluster/02-k8s-init.sh").read_text()
        self.assertLess(up.index("03-cni-metallb.sh"), up.index("apply-coredns-ha.sh"))
        self.assertIn('"${BELUGA_SRC:-/vagrant}" != "/opt/beluga"', init)
        self.assertIn("COREDNS_HA_ENABLE=1 bash /vagrant/scripts/cluster/apply-coredns-ha.sh", up)
        self.assertIn("--node-taint=node-role.kubernetes.io/control-plane:PreferNoSchedule", init)


if __name__ == "__main__":
    unittest.main()
