#!/usr/bin/env python3
"""D-DNS-HA-1 / D-CP-SOFT-1 static and fake-kubectl coverage; no cluster access."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "configs/cluster.env"
INIT = ROOT / "scripts/cluster/02-k8s-init.sh"
LIVE = ROOT / "scripts/cluster/apply-coredns-ha.sh"


class ClusterDnsHaTest(unittest.TestCase):
    def test_defaults_validation_and_server_flag(self):
        config = CONFIG.read_text()
        init = INIT.read_text()
        self.assertRegex(config, r"(?m)^COREDNS_REPLICAS=2$")
        self.assertRegex(config, r"(?m)^CONTROL_PLANE_PREFER_NO_SCHEDULE=true$")
        live = (ROOT / "scripts/cluster/apply-coredns-ha.sh").read_text()
        self.assertIn('[[ "${COREDNS_REPLICAS}" =~ ^[1-9][0-9]*$ ]]', live)
        up = (ROOT / "scripts/up.sh").read_text()
        self.assertIn("sudo KUBECONFIG=/etc/rancher/k3s/k3s.yaml bash /vagrant/scripts/cluster/apply-coredns-ha.sh", up)
        self.assertIn('case "${CONTROL_PLANE_PREFER_NO_SCHEDULE:-true}" in\n  true|false)', init)
        self.assertIn('--node-taint=node-role.kubernetes.io/control-plane:PreferNoSchedule', init)
        self.assertIn('"${ROLE}" == "master"', init)

    def test_live_script_is_repeatable_and_scales_then_taints(self):
        with tempfile.TemporaryDirectory() as tmp:
            bindir = Path(tmp) / "bin"
            bindir.mkdir()
            log = Path(tmp) / "calls"
            fake = bindir / "kubectl"
            fake.write_text('''#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$FAKE_KUBECTL_LOG"
if [[ "$*" == "get nodes -l node-role.kubernetes.io/control-plane -o jsonpath="* ]]; then
  printf 'master-1\\n'
elif [[ "$*" == "get nodes -o jsonpath="* ]]; then
  printf "${FAKE_READY_NODES:-|True\\n|True\\ntrue|True\\n|True\\n|False\\n}"
fi
''')
            fake.chmod(0o755)
            env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "FAKE_KUBECTL_LOG": str(log),
                   "KUBECONFIG": "/fake/config", "BELUGA_SRC": "/vagrant"}
            for _ in range(2):
                result = subprocess.run(["bash", str(LIVE)], env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
            calls = log.read_text().splitlines()
            self.assertEqual(calls.count("-n kube-system scale deployment coredns --replicas=2"), 2)
            self.assertEqual(calls.count("-n kube-system rollout status deployment coredns --timeout=180s"), 2)
            self.assertEqual(calls.count("taint nodes master-1 node-role.kubernetes.io/control-plane:PreferNoSchedule --overwrite"), 2)
            log.unlink()
            single = {**env, "FAKE_READY_NODES": "|True\\ntrue|True\\n"}
            result = subprocess.run(["bash", str(LIVE)], env=single, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("-n kube-system scale deployment coredns --replicas=1", log.read_text().splitlines())

    def test_kakao_skip_does_not_require_kubeconfig_or_call_kubectl(self):
        bash = shutil.which("bash")
        env = {**os.environ, "PATH": "/nonexistent", "BELUGA_SRC": "/opt/beluga"}
        env.pop("KUBECONFIG", None)
        result = subprocess.run([bash, str(LIVE)], env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("skip: Kakao provider", result.stdout)


if __name__ == "__main__":
    unittest.main()
