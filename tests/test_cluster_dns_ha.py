#!/usr/bin/env python3
"""D-DNS-HA-1 / D-CP-SOFT-1 offline and fake-kubectl coverage."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIVE = ROOT / "scripts/cluster/apply-coredns-ha.sh"
TEST = ROOT / "tests/37-cluster-dns-ha.sh"


def fake_kubectl(tmp, behavior="normal"):
    bindir = Path(tmp) / "bin"
    bindir.mkdir(exist_ok=True)
    script = bindir / "kubectl"
    script.write_text(r'''#!/usr/bin/env python3
import json, os, sys
a=sys.argv[1:]
with open(os.environ["CALL_LOG"], "a") as f: f.write(" ".join(a)+"\n")
if a[:2] == ["config", "current-context"]: print(os.environ.get("FAKE_CONTEXT", "vagrant")); raise SystemExit
if a[:3] == ["config", "view", "--minify"]: print(os.environ.get("FAKE_SERVER", "https://192.168.77.10:6443")); raise SystemExit
if a[:2] == ["config", "view"]: print("fake-config"); raise SystemExit
if a[:2] == ["get", "nodes"] and "-o" in a and "jsonpath=" in " ".join(a):
    if "-l" in a: print("master-1" if os.environ.get("FAKE_MASTERS", "1") == "1" else ""); raise SystemExit
    print("".join("|True\n" for _ in range(int(os.environ.get("FAKE_READY", "2"))))); raise SystemExit
if "-o" in a and "json" in a:
    if a[0:2] == ["get", "nodes"]:
        items=[]
        for i in range(int(os.environ.get("FAKE_NODES", "2"))):
            n={"metadata":{"name":f"node-{i}","labels":({"node-role.kubernetes.io/control-plane":"true"} if i==0 else {})},"spec":{"unschedulable":False,"taints":[{"key":"node-role.kubernetes.io/control-plane","effect":"PreferNoSchedule"}] if i==0 else []},"status":{"conditions":[{"type":"Ready","status":"True"}]}}
            items.append(n)
        print(json.dumps({"items":items})); raise SystemExit
    if "deployment" in a: print(json.dumps({"spec":{"replicas":int(os.environ.get("FAKE_REPLICAS", "2"))}})); raise SystemExit
    if "endpointslices" in a:
        eps=[{"nodeName":f"node-{i}","conditions":{"ready":True}} for i in range(int(os.environ.get("FAKE_ENDPOINTS", "2")))]
        print(json.dumps({"items":[{"endpoints":eps}]})); raise SystemExit
    print("{}"); raise SystemExit
raise SystemExit(0)
''')
    script.chmod(0o755)
    return bindir


class ClusterDnsHaTest(unittest.TestCase):
    def env(self, tmp, **extra):
        log = Path(tmp) / "calls"
        bindir = fake_kubectl(tmp)
        return {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "CALL_LOG": str(log),
                "KUBECONFIG": "/fake/kubeconfig", "FAKE_REPLICAS": "2", **extra}, log

    def run_live(self, env):
        return subprocess.run(["bash", str(LIVE)], env=env, text=True, capture_output=True)

    def test_kubeconfig_required_and_environment_overrides_are_honored(self):
        result = subprocess.run(["bash", str(LIVE)], env={**os.environ, "PATH": os.environ["PATH"]}, text=True, capture_output=True)
        self.assertEqual(result.returncode, 2)
        with tempfile.TemporaryDirectory() as tmp:
            env, log = self.env(tmp, COREDNS_REPLICAS="3", CONTROL_PLANE_PREFER_NO_SCHEDULE="false")
            result = self.run_live(env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("scale deployment coredns --replicas=2", log.read_text())  # capped to ready nodes
            self.assertNotIn("taint nodes", log.read_text())

    def test_invalid_configuration_and_empty_cluster_refuse(self):
        for key, value in (("COREDNS_REPLICAS", "0"), ("CONTROL_PLANE_PREFER_NO_SCHEDULE", "True")):
            with tempfile.TemporaryDirectory() as tmp:
                env, _ = self.env(tmp, **{key: value})
                self.assertEqual(self.run_live(env).returncode, 2)
        for overrides, message in (({"FAKE_READY":"0"}, "no Ready"), ({"FAKE_MASTERS":"0"}, "no control-plane")):
            with tempfile.TemporaryDirectory() as tmp:
                env, _ = self.env(tmp, **overrides)
                result = self.run_live(env)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(message, result.stderr)

    def test_taint_precedes_scale_and_kakao_context_skips(self):
        with tempfile.TemporaryDirectory() as tmp:
            env, log = self.env(tmp)
            self.assertEqual(self.run_live(env).returncode, 0)
            calls = log.read_text().splitlines()
            self.assertLess(next(i for i,c in enumerate(calls) if c.startswith("taint nodes")),
                            next(i for i,c in enumerate(calls) if " scale deployment coredns " in c))
        with tempfile.TemporaryDirectory() as tmp:
            env, log = self.env(tmp, FAKE_CONTEXT="kakao-prod")
            self.assertEqual(self.run_live(env).returncode, 0)
            self.assertNotIn(" scale deployment ", log.read_text())
        with tempfile.TemporaryDirectory() as tmp:
            env, log = self.env(tmp, FAKE_SERVER="https://10.0.0.10:6443")
            self.assertEqual(self.run_live(env).returncode, 0)
            self.assertNotIn(" scale deployment ", log.read_text())
        with tempfile.TemporaryDirectory() as tmp:
            env, log = self.env(tmp, FAKE_SERVER="https://127.0.0.1:6443")
            self.assertEqual(self.run_live(env).returncode, 0)
            self.assertIn(" scale deployment ", log.read_text())

    def test_test37_passes_and_fails_with_fake_kubectl(self):
        for overrides, expected in (({}, 0), ({"FAKE_ENDPOINTS":"1"}, 1), ({"FAKE_REPLICAS":"1"}, 1)):
            with tempfile.TemporaryDirectory() as tmp:
                env, _ = self.env(tmp, **overrides)
                result = subprocess.run(["bash", str(TEST)], env=env, text=True, capture_output=True)
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)

    def test_wiring_and_bootstrap_order(self):
        self.assertIn("37-cluster-dns-ha.sh", (ROOT / "tests/run-all.sh").read_text())
        self.assertIn("test_cluster_dns_ha.py", (ROOT / "Makefile").read_text())
        up = (ROOT / "scripts/up.sh").read_text()
        init = (ROOT / "scripts/cluster/02-k8s-init.sh").read_text()
        self.assertLess(up.index("03-cni-metallb.sh"), up.index("apply-coredns-ha.sh"))
        self.assertIn('"${BELUGA_SRC:-/vagrant}" != "/opt/beluga"', init)
        self.assertIn("--node-taint=node-role.kubernetes.io/control-plane:PreferNoSchedule", init)


if __name__ == "__main__":
    unittest.main()
