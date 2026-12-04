#!/usr/bin/env python3
"""D-POD-DNS-1/2/3: cluster DNS must not depend on the VMware NAT DNS (bogus EDNS answers).

Offline checks, no cluster:
1. scripts/cluster/k3s-pod-dns.sh resolves the upstream list: "auto" gives a Vagrant node
   MASTER_IP + two public resolvers and every other node (Kakao BELUGA_SRC=/opt/beluga, Colima)
   nothing; explicit lists are validated (1-3 unicast addresses, no loopback/link-local/multicast,
   no duplicates); the drop-in sets only k3s's `resolv-conf` to the Beluga file; write and
   --remove touch only their two files;
2. the node bootstrap runs the helper before both k3s installs and resolves its path after
   sourcing scripts/common/env.sh; Kakao's bootstrap passes BELUGA_SRC=/opt/beluga (so auto is off);
3. 10-dnsmasq.sh leaves the k3s-managed Corefile alone when the drop-in exists (D-POD-DNS-2);
4. the live procedure (apply-pod-dns.sh) refuses without KUBECONFIG, plans by default, and refuses
   before changing anything when an upstream fails the EDNS preflight;
5. the live regression test (tests/36) exists, is in tests/run-all.sh, and checks the Go-resolver
   path plus the k3s-managed Corefile.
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
HELPER = ROOT / "scripts/cluster/k3s-pod-dns.sh"
APPLY = ROOT / "scripts/cluster/apply-pod-dns.sh"
INIT = ROOT / "scripts/cluster/02-k8s-init.sh"
DNSMASQ = ROOT / "scripts/cluster/10-dnsmasq.sh"
KAKAO_UP = ROOT / "csp/kakao-cloud/scripts/kakao-up.sh"
LIVE = ROOT / "tests/36-cluster-dns-upstream.sh"
CLEAN_ENV = {k: v for k, v in os.environ.items()
             if not k.startswith(("K3S_", "BELUGA_", "MASTER_IP", "KUBECONFIG"))}


def helper(*args, vagrant=True, **env):
    with tempfile.TemporaryDirectory() as tmp:
        marker = Path(tmp) / "Vagrantfile"
        if vagrant:
            marker.write_text("")
        full = {**CLEAN_ENV, "BELUGA_VAGRANT_MARKER": str(marker), "K3S_POD_DNS_NO_SUDO": "1",
                "K3S_CONFIG_DROPIN_DIR": f"{tmp}/config.yaml.d", "BELUGA_POD_RESOLV_CONF": f"{tmp}/k3s-resolv.conf",
                **env}
        result = subprocess.run(["bash", str(HELPER), *args], capture_output=True, text=True, env=full)
        files = {p.relative_to(tmp).as_posix(): p.read_text() for p in Path(tmp).rglob("*")
                 if p.is_file() and p.name != "Vagrantfile"}
        return result, files


class UpstreamResolutionTest(unittest.TestCase):
    def upstreams(self, **kw):
        result, _ = helper("--upstreams", **kw)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def test_auto_on_vagrant_uses_master_dnsmasq_and_two_public_resolvers(self):
        self.assertEqual(self.upstreams(MASTER_IP="192.168.77.10"), "192.168.77.10 8.8.8.8 1.1.1.1")
        self.assertEqual(self.upstreams(MASTER_IP="192.168.77.10", BELUGA_SRC="/vagrant"),
                         "192.168.77.10 8.8.8.8 1.1.1.1")

    def test_auto_is_off_on_kakao_and_colima(self):
        # Kakao: BELUGA_SRC=/opt/beluga (kakao-up.sh); Colima: no synced Vagrantfile.
        self.assertEqual(self.upstreams(BELUGA_SRC="/opt/beluga"), "off")
        self.assertEqual(self.upstreams(vagrant=False), "off")
        self.assertEqual(self.upstreams(K3S_POD_UPSTREAM_DNS="off"), "off")

    def test_explicit_list_on_any_provider(self):
        self.assertEqual(self.upstreams(vagrant=False, K3S_POD_UPSTREAM_DNS=" 10.0.0.2  9.9.9.9 "), "10.0.0.2 9.9.9.9")
        for good in ("2001:4860:4860::8888", "2606:4700:4700::1111", "2001:db8:0:0:0:0:0:1", "2001::"):
            with self.subTest(value=good):
                self.assertEqual(self.upstreams(K3S_POD_UPSTREAM_DNS=good), good)

    def test_invalid_lists_are_refused(self):
        for bad in ("127.0.0.53", "169.254.169.254", "0.0.0.0", "224.0.0.1", "256.1.1.1", "8.8.8",
                    "01.2.3.4", "fe80::1", "::1", "dns.google", "8.8.8.8 8.8.8.8",
                    "1.1.1.1 8.8.8.8 9.9.9.9 8.8.4.4", "8.8.8.8;reboot",
                    # malformed IPv6 (review finding 4)
                    "2:", "2001::1::2", "2001:db8::1:", "2001:db8:1", "2001:db8::12345", "2001:::1",
                    "2001:db8::g", "2001:db8:0:0:0:0:0:0:1"):
            with self.subTest(value=bad):
                result, files = helper(K3S_POD_UPSTREAM_DNS=bad)
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertEqual(files, {})


class FilesTest(unittest.TestCase):
    def test_write_creates_resolv_conf_and_k3s_dropin(self):
        result, files = helper(MASTER_IP="192.168.77.10")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(files), ["config.yaml.d/40-beluga-pod-dns.yaml", "k3s-resolv.conf"])
        nameservers = [l.split()[1] for l in files["k3s-resolv.conf"].splitlines() if l.startswith("nameserver")]
        self.assertEqual(nameservers, ["192.168.77.10", "8.8.8.8", "1.1.1.1"])
        self.assertNotIn("192.168.219.2", files["k3s-resolv.conf"])
        # Only comments and nameserver lines: no search/options that would change pod lookups.
        self.assertTrue(all(l.startswith(("#", "nameserver ")) for l in files["k3s-resolv.conf"].splitlines()))
        doc = yaml.safe_load(files["config.yaml.d/40-beluga-pod-dns.yaml"])
        self.assertEqual(list(doc), ["resolv-conf"])
        self.assertTrue(doc["resolv-conf"].endswith("/k3s-resolv.conf"))

    def test_off_writes_nothing(self):
        for env in ({"BELUGA_SRC": "/opt/beluga"}, {"K3S_POD_UPSTREAM_DNS": "off"}):
            with self.subTest(env=env):
                result, files = helper(**env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(files, {})

    def test_default_paths(self):
        text = HELPER.read_text()
        self.assertIn('RESOLV="${BELUGA_POD_RESOLV_CONF:-/etc/beluga/k3s-resolv.conf}"', text)
        self.assertIn('DROPIN="${DROPIN_DIR}/40-beluga-pod-dns.yaml"', text)
        self.assertIn('DROPIN_DIR="${K3S_CONFIG_DROPIN_DIR:-/etc/rancher/k3s/config.yaml.d}"', text)

    def test_remove(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {**CLEAN_ENV, "K3S_POD_DNS_NO_SUDO": "1", "K3S_CONFIG_DROPIN_DIR": tmp,
                   "BELUGA_POD_RESOLV_CONF": f"{tmp}/k3s-resolv.conf"}
            for name in ("40-beluga-pod-dns.yaml", "k3s-resolv.conf", "50-beluga-kubelet-reserve.yaml"):
                Path(tmp, name).write_text("x")
            result = subprocess.run(["bash", str(HELPER), "--remove"], capture_output=True, text=True, env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ["50-beluga-kubelet-reserve.yaml"])


class BootstrapTest(unittest.TestCase):
    def test_bootstrap_runs_the_helper_before_both_k3s_installs(self):
        text = INIT.read_text()
        call = text.index('scripts/cluster/k3s-pod-dns.sh"')
        installs = list(re.finditer(r'^\s*(INSTALL_K3S_SKIP_DOWNLOAD=true .*)sh "\$\{K3S_INSTALLER\}"$', text, re.M))
        self.assertEqual(len(installs), 2)
        self.assertTrue(all(call < m.start() for m in installs))
        self.assertIn('BELUGA_SRC="${BELUGA_SRC}"', text)

    def test_bootstrap_resolves_the_helper_after_sourcing_env_sh(self):
        line = next(l for l in INIT.read_text().splitlines() if "k3s-pod-dns.sh" in l and l.lstrip().startswith("bash "))
        path_expr = re.search(r'bash ("[^"]+")', line).group(1)
        snippet = (f'SCRIPT_DIR="{ROOT}/scripts/cluster"; source "$SCRIPT_DIR/../common/env.sh" >/dev/null 2>&1; '
                   f'printf %s {path_expr}')
        resolved = subprocess.run(["bash", "-c", snippet], capture_output=True, text=True, env=CLEAN_ENV).stdout
        self.assertEqual(Path(resolved).resolve(), HELPER.resolve())

    def test_kakao_bootstrap_is_not_a_vagrant_node(self):
        text = KAKAO_UP.read_text()
        self.assertRegex(text, r'SRC_ENV="BELUGA_SRC=\$\{REMOTE_SRC\}"')
        self.assertRegex(text, r'remote_root master-1 "\$\{SRC_ENV\}" bash "\$\{REMOTE_SRC\}/scripts/cluster/02-k8s-init.sh"')

    def test_dnsmasq_leaves_the_k3s_corefile_alone_with_the_dropin(self):
        text = DNSMASQ.read_text()
        guard = text.index("/etc/rancher/k3s/config.yaml.d/40-beluga-pod-dns.yaml")
        rewrite = text.index('COREFILE_SAFE="${COREFILE//')
        self.assertLess(guard, rewrite)
        between = text[guard:rewrite]
        self.assertIn("elif", between)


FAKE_KUBECTL = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
state = json.load(open(os.environ["FAKE_STATE"]))
open(os.environ["FAKE_LOG"], "a").write("kubectl " + " ".join(args) + "\n")
if args[:2] == ["config", "current-context"]: print("fake"); sys.exit(0)
if args[:2] == ["config", "view"]: print("https://fake:6443"); sys.exit(0)
if args[:2] == ["get", "nodes"]:
    want_master = "!node-role" not in args[3]
    print(" ".join(n for n, m in state["nodes"].items() if m == want_master)); sys.exit(0)
if "svc" in args: print("10.43.0.10"); sys.exit(0)
if args[:2] == ["get", "--raw"]:
    # A node reports the Beluga file once its k3s service was restarted through NODE_EXEC.
    node = args[2].split("/")[4]
    log = open(os.environ["FAKE_LOG"]).read()
    restarted = any(l.startswith(f"exec {node} ") and "systemctl restart" in l for l in log.splitlines())
    path = "/etc/beluga/k3s-resolv.conf" if restarted else "/run/systemd/resolve/resolv.conf"
    print(json.dumps({"kubeletconfig": {"resolvConf": path}})); sys.exit(0)
if "rollout" in args or args[:1] == ["wait"]: sys.exit(0)
if "configmap" in args: print("    forward . /etc/resolv.conf"); sys.exit(0)
if "pods" in args and "k8s-app=kube-dns" in args: print(os.environ.get("FAKE_DNS_NODES", "worker-1 ")); sys.exit(0)
sys.exit(1)
'''

FAKE_NODE_EXEC = r'''#!/usr/bin/env python3
import os, re, sys
node, cmd = sys.argv[1], sys.argv[3]
open(os.environ["FAKE_LOG"], "a").write(f"exec {node} {cmd}\n")
if node in os.environ.get("FAKE_UNREACHABLE", "").split():
    sys.exit(255)  # like a failed `vagrant ssh`: no output at all
if "crictl" in cmd:
    print(os.environ.get("FAKE_SANDBOX", "192.168.77.10 8.8.8.8 1.1.1.1 ")); sys.exit(0)
m = re.search(r"for ip in ([^;]+);", cmd)
bad = os.environ.get("FAKE_BAD", "").split()
skip = os.environ.get("FAKE_SKIP", "").split()
for ip in (m.group(1).split() if m else []):
    if ip in skip:
        continue
    print(f"BAD {ip} . 5 CLASS1232 OPT" if ip in bad else f"OK {ip}")
'''


class ApplyProcedureTest(unittest.TestCase):
    NODES = {"worker-1": False, "master-1": True}

    def run_apply(self, *args, kubeconfig=True, **extra):
        with tempfile.TemporaryDirectory() as tmp:
            for name, body in (("kubectl", FAKE_KUBECTL), ("node-exec", FAKE_NODE_EXEC)):
                path = Path(tmp) / name
                path.write_text(body)
                path.chmod(path.stat().st_mode | stat.S_IEXEC)
            Path(tmp, "state.json").write_text(json.dumps({"nodes": self.NODES}))
            log = Path(tmp) / "log"
            env = {**CLEAN_ENV, "PATH": f"{tmp}:{os.environ['PATH']}", "FAKE_STATE": f"{tmp}/state.json",
                   "FAKE_LOG": str(log), "NODE_EXEC": f"{tmp}/node-exec", **extra}
            if kubeconfig:
                env["KUBECONFIG"] = "/dev/null"
            result = subprocess.run(["bash", str(APPLY), *args], capture_output=True, text=True, env=env)
            return result, (log.read_text() if log.exists() else "")

    def test_refuses_without_kubeconfig(self):
        result, _ = self.run_apply(kubeconfig=False)
        self.assertEqual(result.returncode, 2)

    def test_plans_by_default_with_an_edns_preflight_per_node(self):
        result, log = self.run_apply()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("pod upstream DNS for this provider: 192.168.77.10 8.8.8.8 1.1.1.1", result.stdout)
        self.assertEqual(result.stdout.count("preflight OK"), 6)
        self.assertIn("plan only", result.stdout)
        self.assertIn("+edns=0", log)
        self.assertNotIn("systemctl", log)
        self.assertNotIn("rollout", log)

    def test_refuses_when_an_upstream_fails_the_edns_preflight(self):
        result, log = self.run_apply("--apply", K3S_POD_UPSTREAM_DNS="192.168.219.2 8.8.8.8", FAKE_BAD="192.168.219.2")
        self.assertEqual(result.returncode, 4)
        self.assertIn("preflight BAD 192.168.219.2", result.stdout)
        self.assertNotIn("systemctl", log)
        self.assertNotIn("rollout", log)
        self.assertNotIn("patch", log)

    def test_preflight_fails_when_a_node_is_unreachable(self):
        # Review finding 1: a failed NODE_EXEC yields no lines; that must not pass as "no BAD line".
        result, log = self.run_apply(NODE_EXEC="false")
        self.assertEqual(result.returncode, 4, result.stdout)
        self.assertIn("expected one result line, got 0", result.stdout)
        result, log = self.run_apply("--apply", FAKE_UNREACHABLE="master-1")
        self.assertEqual(result.returncode, 4, result.stdout)
        self.assertNotIn("systemctl", log)

    def test_preflight_fails_when_an_upstream_has_no_result(self):
        result, log = self.run_apply("--apply", FAKE_SKIP="1.1.1.1")
        self.assertEqual(result.returncode, 4, result.stdout)
        self.assertIn("BAD 1.1.1.1 expected one result line, got 0", result.stdout)
        self.assertNotIn("systemctl", log)

    def test_verify_fails_when_a_node_is_unreachable(self):
        result, _ = self.run_apply("--verify", FAKE_UNREACHABLE="worker-1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("FAIL CoreDNS pod on worker-1: no sandbox resolv.conf read", result.stdout)
        self.assertIn("FAIL worker-1: EDNS lookup through CoreDNS: BAD 10.43.0.10 expected one result line, got 0",
                      result.stdout)
        self.assertIn("ok   master-1: EDNS lookup", result.stdout)

    def test_verify_fails_without_a_coredns_pod(self):
        result, _ = self.run_apply("--verify", FAKE_DNS_NODES=" ")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("FAIL no CoreDNS pod", result.stdout)

    def test_apply_order_workers_coredns_master_coredns(self):
        result, log = self.run_apply("--apply")
        self.assertIn("preflight OK", result.stdout)
        events = []
        for line in log.splitlines():
            if line.startswith("exec ") and "systemctl restart" in line:
                events.append("restart " + line.split()[1])
            elif line.startswith("kubectl") and "rollout restart" in line:
                events.append("coredns")
            elif "patch addon" in line:
                events.append("patch")
        self.assertEqual(events, ["restart worker-1", "coredns", "restart master-1", "coredns"])
        self.assertIn("k3s-agent", next(l for l in log.splitlines() if "exec worker-1" in l and "systemctl" in l))
        self.assertIn("restart k3s", next(l for l in log.splitlines() if "exec master-1" in l and "systemctl" in l))

    def test_nothing_to_do_off_vagrant(self):
        result, log = self.run_apply("--apply", REMOTE_ROOT="/opt/beluga")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("nothing to do", result.stdout)
        self.assertNotIn("exec ", log)


class LiveRegressionTest(unittest.TestCase):
    def test_live_test_is_wired_and_checks_the_go_path(self):
        text = LIVE.read_text()
        # The probe pod is argocd-server: its DNS does not pass the Cilium DNS proxy the repo-server uses (D-NP-ARGO-1).
        self.assertIn("app.kubernetes.io/name=argocd-server", text)
        self.assertNotIn("app.kubernetes.io/name=argocd-repo-server", text)
        self.assertIn("GODEBUG=netdns=go+1", text)
        self.assertIn("lfs locks", text)
        self.assertIn('PROBE_HOSTS="${DNS_PROBE_HOSTS:-github.com ghcr.io quay.io}"', text)
        self.assertIn("no such host", text)
        self.assertIn('"forward . /etc/resolv.conf"', text)
        self.assertIn('bash "${SCRIPT_DIR}/36-cluster-dns-upstream.sh"', (ROOT / "tests/run-all.sh").read_text())


if __name__ == "__main__":
    unittest.main()
