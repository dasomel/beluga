#!/usr/bin/env python3
"""D-NODE-RES-1 / D-FLINK-NODE-1: keep memory headroom on the control-plane node.

Offline checks, no cluster:
1. the kubelet drop-in written by scripts/cluster/k3s-kubelet-reserve.sh reserves memory for k3s
   and the OS, sized by the node's own memory (every RAM profile gets a value that leaves at least
   half the node for pods), restores a memory.available eviction threshold while keeping k3s's
   nodefs/imagefs thresholds, appends (`kubelet-arg+`) and rejects malformed quantities;
2. the node bootstrap resolves the helper exactly as it runs (after sourcing scripts/common/env.sh,
   which overwrites SCRIPT_DIR) to a file that exists, and writes the drop-in before both k3s installs;
3. the live procedure (apply-kubelet-reserve.sh) refuses without KUBECONFIG, plans by default, and
   refuses before changing anything when a node's pod requests exceed the new allocatable;
4. the FlinkDeployment's shared pod template carries a REQUIRED control-plane anti-affinity by
   default, and `flink.avoidControlPlane: false` removes it.
"""
import json
import os
import re
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts/cluster/k3s-kubelet-reserve.sh"
APPLY = ROOT / "scripts/cluster/apply-kubelet-reserve.sh"
INIT = ROOT / "scripts/cluster/02-k8s-init.sh"
CHART = ROOT / "gitops/charts/beluga-data"
RULE = {
    "nodeAffinity": {
        "requiredDuringSchedulingIgnoredDuringExecution": {
            "nodeSelectorTerms": [
                {"matchExpressions": [{"key": "node-role.kubernetes.io/control-plane", "operator": "DoesNotExist"}]}
            ]
        }
    }
}
CLEAN_ENV = {k: v for k, v in os.environ.items() if not k.startswith("K3S_")}


def helper(*args, **env):
    return subprocess.run(["bash", str(HELPER), *args], capture_output=True, text=True,
                          env={**CLEAN_ENV, **env})


def dropin(role, memtotal, **env):
    return helper(role, K3S_KUBELET_RESERVE_PRINT="1", K3S_NODE_MEMTOTAL_MIB=str(memtotal), **env)


def flink(*args):
    out = subprocess.check_output(["helm", "template", "beluga-data", str(CHART), *args], text=True,
                                  env={**os.environ, "KUBECONFIG": os.devnull})
    (doc,) = [d for d in yaml.safe_load_all(out) if d and d["kind"] == "FlinkDeployment"]
    return doc["spec"]


class KubeletReserveTest(unittest.TestCase):
    # (role, MemTotal MiB of the VM, kube-reserved, system-reserved, expected allocatable MiB)
    CASES = [
        ("master", 5383, "1536Mi", "512Mi", 3035),   # profile 64 (6 GiB VM), measured capacity
        ("master", 3900, "768Mi", "256Mi", 2576),    # profiles 32/48 (4 GiB VM)
        ("master", 7800, "1536Mi", "512Mi", 5452),   # Kakao 8 GiB master
        ("worker", 11407, "512Mi", "512Mi", 10083),  # profile 64 (12 GiB VM), measured capacity
        ("worker", 9900, "512Mi", "256Mi", 8832),    # profile 48 (10 GiB VM)
        ("worker", 7900, "512Mi", "256Mi", 6832),    # profile 32 (8 GiB VM)
    ]

    def test_sizing_per_profile(self):
        for role, memtotal, kube, system, allocatable in self.CASES:
            with self.subTest(role=role, memtotal=memtotal):
                result = dropin(role, memtotal)
                self.assertEqual(result.returncode, 0, result.stderr)
                doc = yaml.safe_load(result.stdout)
                self.assertEqual(list(doc), ["kubelet-arg+"])
                self.assertEqual(doc["kubelet-arg+"], [
                    f"kube-reserved=memory={kube}",
                    f"system-reserved=memory={system}",
                    "eviction-hard=memory.available<300Mi,nodefs.available<5%,imagefs.available<5%",
                ])
                got = helper("--expected-allocatable", role, K3S_NODE_MEMTOTAL_MIB=str(memtotal))
                self.assertEqual(got.stdout.strip(), str(allocatable))
                self.assertGreaterEqual(allocatable * 2, memtotal)

    def test_profile_32_master_still_fits_the_pinned_workloads(self):
        # master-1 runs about 1546Mi of requests (Kafka broker 1Gi, PV-pinned; Strimzi 384Mi; small pods).
        got = helper("--expected-allocatable", "master", K3S_NODE_MEMTOTAL_MIB="3900")
        self.assertGreater(int(got.stdout), 1546)

    def test_overrides_validation_and_floor(self):
        result = dropin("master", 7800, K3S_MASTER_KUBE_RESERVED_MEMORY="2Gi", K3S_EVICTION_MEMORY_AVAILABLE="500Mi")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("kube-reserved=memory=2Gi", result.stdout)
        self.assertIn("memory.available<500Mi", result.stdout)
        for bad in ("0Mi", "1.5Gi", "512", "512MB", "1Gi;rm"):
            with self.subTest(value=bad):
                self.assertEqual(dropin("worker", 11407, K3S_WORKER_SYSTEM_RESERVED_MEMORY=bad).returncode, 2)
        self.assertEqual(dropin("other", 5383).returncode, 2)
        self.assertEqual(dropin("master", 0).returncode, 2)
        # A reservation leaving less than half the node for pods is refused.
        self.assertEqual(dropin("master", 3900, K3S_MASTER_KUBE_RESERVED_MEMORY="2Gi").returncode, 3)

    def test_bootstrap_resolves_the_helper_after_sourcing_env_sh(self):
        text = INIT.read_text()
        line = next(l for l in text.splitlines() if "k3s-kubelet-reserve.sh" in l and l.lstrip().startswith("bash "))
        path_expr = re.search(r'bash ("[^"]+")', line).group(1)
        # Reproduce the script's own setup: SCRIPT_DIR is scripts/cluster, then env.sh is sourced.
        snippet = (f'SCRIPT_DIR="{ROOT}/scripts/cluster"; source "$SCRIPT_DIR/../common/env.sh" >/dev/null 2>&1; '
                   f'printf %s {path_expr}')
        resolved = subprocess.run(["bash", "-c", snippet], capture_output=True, text=True, env=CLEAN_ENV).stdout
        self.assertTrue(Path(resolved).is_file(), f"bootstrap resolves the helper to {resolved!r}")
        self.assertEqual(Path(resolved).resolve(), HELPER.resolve())

    def test_bootstrap_writes_the_dropin_before_installing_k3s(self):
        text = INIT.read_text()
        call = text.index('k3s-kubelet-reserve.sh" "${RESERVE_ROLE}"')
        # Both installs run the pinned installer with the pre-fetched binary (D-UPS-7).
        installs = [m for m in re.finditer(r'^\s*(INSTALL_K3S_SKIP_DOWNLOAD=true .*)sh "\$\{K3S_INSTALLER\}"$',
                                           text, re.M)]
        self.assertEqual(len(installs), 2)
        self.assertTrue(all(call < m.start() for m in installs))


FAKE_KUBECTL = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
state = json.load(open(os.environ["FAKE_STATE"]))
log = open(os.environ["FAKE_LOG"], "a"); log.write(" ".join(args) + "\n")
if args[:2] == ["config", "current-context"]: print("fake"); sys.exit(0)
if args[:2] == ["config", "view"]: print("https://fake:6443"); sys.exit(0)
if args[:2] == ["get", "nodes"]:
    want_master = "!node-role" not in args[3]
    print(" ".join(n for n, v in state["nodes"].items() if v["master"] == want_master)); sys.exit(0)
if args[:2] == ["get", "node"]:
    node = state["nodes"][args[2]]
    field = "capacity" if "capacity" in args[-1] else "allocatable"
    print(f"{node[field] * 1024}Ki"); sys.exit(0)
if args[:2] == ["get", "pods"]:
    sel = args[args.index("--field-selector") + 1]
    node = sel.split(",")[0].split("=")[1]
    items = [{"spec": {"containers": [{"resources": {"requests": {"memory": f"{node_req}Mi"}}}]}}
             for node_req in [state["nodes"][node]["requests"]]]
    print(json.dumps({"items": items})); sys.exit(0)
sys.exit(1)
'''


class ApplyProcedureTest(unittest.TestCase):
    def run_apply(self, nodes, *args, kubeconfig=True):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "kubectl"
            fake.write_text(FAKE_KUBECTL)
            fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
            state = Path(tmp) / "state.json"
            state.write_text(json.dumps({"nodes": nodes}))
            log = Path(tmp) / "log"
            env = {**CLEAN_ENV, "PATH": f"{tmp}:{os.environ['PATH']}", "FAKE_STATE": str(state),
                   "FAKE_LOG": str(log), "NODE_EXEC": "false"}
            if kubeconfig:
                env["KUBECONFIG"] = "/dev/null"
            else:
                env.pop("KUBECONFIG", None)
            result = subprocess.run(["bash", str(APPLY), *args], capture_output=True, text=True, env=env)
            return result, (log.read_text() if log.exists() else "")

    NODES = {
        "worker-1": {"master": False, "capacity": 11407, "allocatable": 11407, "requests": 6816},
        "master-1": {"master": True, "capacity": 5383, "allocatable": 5383, "requests": 1546},
    }

    def test_refuses_without_kubeconfig(self):
        result, _ = self.run_apply(self.NODES, kubeconfig=False)
        self.assertEqual(result.returncode, 2)

    def test_plans_by_default(self):
        result, _ = self.run_apply(self.NODES)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("master-1 (master): capacity 5383Mi, allocatable now 5383Mi -> 3035Mi, pod requests 1546Mi: fits", result.stdout)
        self.assertIn("plan only", result.stdout)

    def test_refuses_when_requests_do_not_fit(self):
        nodes = {**self.NODES, "master-1": {**self.NODES["master-1"], "capacity": 3900, "allocatable": 3900, "requests": 2700}}
        result, _ = self.run_apply(nodes, "--apply")
        self.assertEqual(result.returncode, 4)
        self.assertIn("DOES NOT FIT", result.stdout)
        self.assertNotIn("writing the drop-in", result.stdout)


class FlinkNodePlacementTest(unittest.TestCase):
    def test_default_requires_a_non_control_plane_node(self):
        spec = flink()
        self.assertEqual(spec["podTemplate"]["spec"].get("affinity"), RULE)
        self.assertNotIn("affinity", spec["jobManager"].get("podTemplate", {}).get("spec", {}))

    def test_single_node_opt_out(self):
        on, off = flink(), flink("--set", "flink.avoidControlPlane=false")
        self.assertNotIn("affinity", off["podTemplate"]["spec"])
        on["podTemplate"]["spec"].pop("affinity")
        self.assertEqual(on, off)


if __name__ == "__main__":
    unittest.main()
