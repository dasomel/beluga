#!/usr/bin/env python3
"""D-NP-RESTART-1 (#737): restart of workloads that predate their namespace's default-deny-all (offline, no cluster).

1. Order: scripts/common/deny-restart.sh is the single source of the restart order (cert-manager webhook last; the
   ArgoCD runbook order), tests/43 and tests/44 take their lists from it, and the runbooks name the same order and
   point at the script.
2. Bootstrap: scripts/gitops/01-argocd-bootstrap.sh sources it and calls restart_predating_deny after the
   beluga-platform apply and before the app-of-apps root apply, cert-manager before argocd, recording a failure in
   BOOTSTRAP_FAILURES (D-WAIT-1) instead of aborting.
3. Behaviour: scripts/gitops/restart-predating-deny.sh against a fake kubectl (canned deny and pod start times,
   every call logged) and a fake sleep: only predating workloads restart, in order, one rollout at a time; a second
   run restarts nothing; a missing deny times out non-zero without restarting; a failed rollout stops the run.
"""
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "scripts/common/deny-restart.sh"
SCRIPT = ROOT / "scripts/gitops/restart-predating-deny.sh"
BOOTSTRAP = ROOT / "scripts/gitops/01-argocd-bootstrap.sh"
T43 = ROOT / "tests/43-cert-manager-netpol.sh"
T44 = ROOT / "tests/44-argocd-netpol.sh"
RUNBOOKS = {
    "argocd": [ROOT / "docs/runbooks/argocd-network-policy.md", ROOT / "docs/runbooks/argocd-network-policy-ko.md"],
    "cert-manager": [ROOT / "docs/runbooks/cert-manager-network-policy.md",
                     ROOT / "docs/runbooks/cert-manager-network-policy-ko.md"],
}

CERT_MANAGER = ["deployment/cert-manager", "deployment/cert-manager-cainjector", "deployment/cert-manager-webhook"]
ARGOCD = ["deployment/argocd-dex-server", "deployment/argocd-notifications-controller",
          "deployment/argocd-applicationset-controller", "deployment/argocd-server", "deployment/argocd-redis",
          "deployment/argocd-repo-server", "statefulset/argocd-application-controller"]
STREAMING = ["deployment/strimzi-cluster-operator", "deployment/flink-kubernetes-operator"]
DENY = "2026-12-18T15:09:13Z"
BEFORE, AFTER, NEW = "2026-12-18T15:07:12Z", "2026-12-18T15:10:00Z", "2099-01-01T00:00:00Z"

FAKE_KUBECTL = r'''#!PYTHON
"""Fake kubectl: serves the JSON state in $FAKE_STATE, appends each call to $FAKE_LOG."""
import json, os, sys

args = [a for a in sys.argv[1:] if not a.startswith("--request-timeout")]
ns = None
if len(args) > 1 and args[0] == "-n":
    ns, args = args[1], args[2:]
state_path = os.environ["FAKE_STATE"]
with open(state_path) as fh:
    state = json.load(fh)
with open(os.environ["FAKE_LOG"], "a") as fh:
    fh.write("kubectl " + " ".join(args) + "\n")


def save():
    with open(state_path, "w") as fh:
        json.dump(state, fh)


def name_of(workload):
    return workload.split("/", 1)[1]


if args[:2] == ["config", "current-context"]:
    print("fake")
elif args[:2] == ["config", "view"]:
    print("https://fake:6443", end="")
elif args[:3] == ["get", "networkpolicy", "default-deny-all"]:
    state["deny_calls"] = state.get("deny_calls", 0) + 1
    save()
    if state.get("deny") and state["deny_calls"] > state.get("deny_after", 0):
        print(state["deny"], end="")
    else:
        sys.stderr.write('Error from server (NotFound): networkpolicies "default-deny-all" not found\n')
        sys.exit(1)
elif args[:2] == ["get", "pods"]:
    name = args[args.index("-l") + 1].split("=", 1)[1]
    pods = list(state["pods"].get(name, []))
    linger = state.get("linger", {})
    if linger.get(name) and name in state.get("old", {}):  # replaced pods still terminating after the rollout
        pods += state["old"][name]
        linger[name] -= 1
        save()
    print("".join(f"{p} {t}\n" for p, t in pods), end="")
elif args[0] == "get" and "/" in args[1]:
    print(f"app.kubernetes.io/name={name_of(args[1])},", end="")
elif args[:2] == ["rollout", "restart"]:
    name = name_of(args[2])
    state.setdefault("old", {})[name] = state["pods"].get(name, [])
    state["pods"][name] = [[f"{name}-new", state.get("new_start", "2099-01-01T00:00:00Z")]]
    state.setdefault("restarted", []).append(args[2])
    save()
elif args[:2] == ["rollout", "status"]:
    if args[2] in state.get("fail_status", []) or (
            args[2] in state.get("fail_status_after_restart", []) and args[2] in state.get("restarted", [])):
        sys.stderr.write(f"error: timed out waiting for the condition on {args[2]}\n")
        sys.exit(1)
else:
    sys.stderr.write("fake kubectl: unexpected call " + " ".join(sys.argv[1:]) + "\n")
    sys.exit(3)
'''

FAKE_SLEEP = '#!/bin/sh\necho "sleep $*" >> "$FAKE_LOG"\n'


def shells():
    """Every distinct bash available: CI's bash 5 and, on macOS, /bin/bash 3.2 (tests/43-44 run on the host)."""
    found = []
    for candidate in (shutil.which("bash"), "/bin/bash"):
        if candidate and os.path.exists(candidate) and os.path.realpath(candidate) not in map(os.path.realpath, found):
            found.append(candidate)
    return found


def section(text, start, end=None):
    i = text.index(start)
    j = text.index(end, i + len(start)) if end else len(text)
    return text[i:j]


class OrderTest(unittest.TestCase):
    def lib_list(self, ns):
        out = subprocess.run(["bash", "-c", f'source "{LIB}" && deny_restart_order {ns}'],
                             capture_output=True, text=True, check=True).stdout
        return out.split()

    def test_lists(self):
        self.assertEqual(self.lib_list("cert-manager"), CERT_MANAGER)
        self.assertEqual(self.lib_list("cert-manager")[-1], "deployment/cert-manager-webhook", "webhook restarts last")
        self.assertEqual(self.lib_list("argocd"), ARGOCD)
        self.assertEqual(self.lib_list("argocd")[-1], "statefulset/argocd-application-controller")
        self.assertEqual(self.lib_list("streaming"), STREAMING)
        rc = subprocess.run(["bash", "-c", f'source "{LIB}" && deny_restart_order iam'], capture_output=True).returncode
        self.assertEqual(rc, 1, "a namespace without a list is refused")

    def test_live_tests_take_the_lists_from_the_lib(self):
        for path, line in ((T43, 'DEPLOYMENTS=("${DENY_RESTART_ORDER_CERT_MANAGER[@]#deployment/}")'),
                           (T44, 'WORKLOADS=("${DENY_RESTART_ORDER_ARGOCD[@]}")')):
            text = path.read_text(encoding="utf-8")
            with self.subTest(path.name):
                self.assertIn('source "${SCRIPT_DIR}/../scripts/common/deny-restart.sh"', text)
                self.assertIn(line, text)
                self.assertIn("restart-predating-deny.sh", text, "the failure message names the scripted restart")
        # The arrays the tests expand are the same lists (tests/43 strips the kind, as it did before).
        out = subprocess.run(["bash", "-c", f'source "{LIB}"; D=("${{DENY_RESTART_ORDER_CERT_MANAGER[@]#deployment/}}");'
                              ' printf "%s\\n" "${D[@]}"'], capture_output=True, text=True, check=True).stdout
        self.assertEqual(out.split(), [w.split("/", 1)[1] for w in CERT_MANAGER])
        # No literal copy of a list is left in the live tests.
        self.assertNotRegex(T43.read_text(encoding="utf-8"), r"DEPLOYMENTS=\(cert-manager ")
        self.assertNotRegex(T44.read_text(encoding="utf-8"), r"WORKLOADS=\(deployment/")

    def test_runbooks_name_the_same_order_and_the_script(self):
        for path in RUNBOOKS["argocd"]:
            text = path.read_text(encoding="utf-8")
            with self.subTest(path.name):
                self.assertIn("scripts/gitops/restart-predating-deny.sh argocd", text)
                order = section(text, "restart-predating-deny.sh argocd")
                positions = [order.index(f"`{w}`") for w in ARGOCD]
                self.assertEqual(positions, sorted(positions), "runbook restart order differs from the lib")
        for path in RUNBOOKS["cert-manager"]:
            text = path.read_text(encoding="utf-8")
            with self.subTest(path.name):
                self.assertIn("scripts/gitops/restart-predating-deny.sh cert-manager", text)
                manual = text  # the manual commands stay next to the scripted form
                self.assertLess(manual.index("deployment/cert-manager-cainjector deployment/cert-manager"),
                                manual.index("rollout restart deployment/cert-manager-webhook"), "webhook last")


class BootstrapTest(unittest.TestCase):
    text = BOOTSTRAP.read_text(encoding="utf-8")

    def test_sources_the_lib(self):
        self.assertIn('source "${SCRIPT_DIR}/../common/deny-restart.sh"', self.text)

    def test_called_after_the_platform_apply_and_before_the_root_apply(self):
        platform = self.text.index('helm template beluga-platform "${BELUGA_ROOT}/gitops/charts/beluga-platform" \\\n'
                                   '  "${PLATFORM_EXTRA_VALUES[@]}" \\\n  --namespace platform-system | kubectl apply')
        call = self.text.index('restart_predating_deny "${deny_ns}"')
        root = self.text.index('log_info "Applying App-of-Apps root manifest..."')
        oidc = self.text.rindex("\nsync_sso_and_argocd_oidc\n")
        self.assertLess(platform, call)
        self.assertLess(call, root, "ArgoCD restarts before the root Application exists")
        self.assertLess(call, oidc)

    def test_cert_manager_before_argocd_and_failures_recorded(self):
        loop = re.search(r'for entry in "cert-manager cert-manager-network-policy\.yaml" '
                         r'"argocd argocd-network-policy\.yaml"; do\n(?P<body>.*?)\ndone\n', self.text, re.S)
        self.assertIsNotNone(loop, "cert-manager first, then argocd")
        body = loop.group("body")
        self.assertRegex(body, r'restart_predating_deny "\$\{deny_ns\}" \\\n\s+\|\| BOOTSTRAP_FAILURES\+=\(')
        self.assertIn("restart-predating-deny.sh ${deny_ns}", body, "the failure names the manual re-run")
        self.assertNotRegex(body, r"\bexit\b", "a restart failure is recorded, not fatal")
        # Only a rendered deny is waited for (a gate turned off renders no policy).
        self.assertIn('platform_renders_deny "${entry##* }" 2> "${FETCH_DIR}/deny-${entry##* }.err"', body)
        self.assertIn('"${PLATFORM_EXTRA_VALUES[@]}"', section(self.text, "platform_renders_deny() {", "\n}\n"))
        # A render error is recorded as a failure, not logged as "no deny, no restart needed".
        probe = section(self.text, "platform_renders_deny() {", "\n}\n")
        self.assertIn("grep -q 'could not find template'", probe)
        self.assertIn("return 2", probe)
        self.assertRegex(body, r'elif \[\[ "\$\{deny_rc\}" -ne 0 \]\]; then\n(?:.*\n)*?\s+BOOTSTRAP_FAILURES\+=\(')

    def test_streaming_operators_after_the_data_apply(self):
        data = self.text.index("--namespace storage \\\n  \"${DATA_PROFILE_VALUES[@]}\" | kubectl apply")
        call = re.search(r"\nrestart_predating_deny streaming \\\n\s+\|\| BOOTSTRAP_FAILURES\+=\(", self.text)
        self.assertIsNotNone(call, "a failure is recorded, not fatal")
        self.assertLess(data, call.start(), "the beluga-data chart creates the streaming deny")
        self.assertLess(call.start(), self.text.index('log_info "Applying App-of-Apps root manifest..."'))
        for operator in STREAMING:
            self.assertRegex(self.text[:call.start()], rf"\b{operator.split('/')[1]}\b")
        helm = shutil.which("helm")
        if not helm:
            self.skipTest("helm not installed")
        out = subprocess.run([helm, "template", "beluga-data", str(ROOT / "gitops/charts/beluga-data"),
                              "-f", str(ROOT / "gitops/values/sso.yaml"), "--namespace", "storage",
                              "--show-only=templates/03b-streaming-network-policy.yaml"],
                             capture_output=True, text=True, check=True)
        self.assertRegex(out.stdout, r"(?m)^  name: default-deny-all\n  namespace: streaming$")

    def test_platform_render_gate_matches_the_chart(self):
        helm = shutil.which("helm")
        if not helm:
            self.skipTest("helm not installed")
        for template in ("cert-manager-network-policy.yaml", "argocd-network-policy.yaml"):
            with self.subTest(template):
                out = subprocess.run([helm, "template", "beluga-platform", str(ROOT / "gitops/charts/beluga-platform"),
                                      "-f", str(ROOT / "gitops/values/sso.yaml"), "--namespace", "platform-system",
                                      f"--show-only=templates/{template}"], capture_output=True, text=True, check=True)
                self.assertRegex(out.stdout, r"(?m)^  name: default-deny-all$")
        off = subprocess.run([helm, "template", "beluga-platform", str(ROOT / "gitops/charts/beluga-platform"),
                              "-f", str(ROOT / "gitops/values/sso.yaml"), "--set", "argocd.ciliumPolicies=false",
                              "--show-only=templates/argocd-network-policy.yaml"], capture_output=True, text=True)
        self.assertNotEqual(off.returncode, 0, "a gate turned off renders nothing, so the bootstrap skips the restart")
        # The bootstrap tells "gate off" from a broken render by this helm message; anything else is a failure.
        self.assertIn("could not find template", off.stderr)


class BehaviourTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        bindir = self.tmp / "bin"
        bindir.mkdir()
        for name, body in (("kubectl", FAKE_KUBECTL.replace("#!PYTHON", "#!" + sys.executable)),
                           ("sleep", FAKE_SLEEP)):
            (bindir / name).write_text(body)
            (bindir / name).chmod(stat.S_IRWXU)
        self.state = self.tmp / "state.json"
        self.log = self.tmp / "calls.log"
        (self.tmp / "kubeconfig").write_text("fake\n")
        self.env = dict(os.environ, PATH=f"{bindir}{os.pathsep}{os.environ['PATH']}", FAKE_STATE=str(self.state),
                        FAKE_LOG=str(self.log), KUBECONFIG=str(self.tmp / "kubeconfig"), DENY_WAIT_SECONDS="3",
                        DENY_ROLLOUT_TIMEOUT_SECONDS="30", DENY_SETTLE_SECONDS="7", DENY_POLL_INTERVAL="1")

    def write_state(self, pods, **extra):
        self.state.write_text(json.dumps(dict({"deny": DENY, "pods": pods}, **extra)))

    def run_script(self, *args, shell="bash", env=None):
        self.log.write_text("")
        return subprocess.run([shell, str(SCRIPT), *args], capture_output=True, text=True,
                              env=env or self.env, timeout=60)

    def calls(self, prefix):
        return [line.split()[-1] for line in self.log.read_text().splitlines() if line.startswith(prefix)]

    @staticmethod
    def pods(workloads, start):
        return {w.split("/", 1)[1]: [[w.split("/", 1)[1] + "-old", start]] for w in workloads}

    def test_restarts_only_predating_in_order_and_is_idempotent(self):
        for shell in shells():
            with self.subTest(shell=shell):
                pods = self.pods(ARGOCD, BEFORE)
                pods["argocd-server"] = [["argocd-server-x", AFTER]]  # already restarted after the deny
                pods.update(self.pods(CERT_MANAGER, BEFORE))
                self.write_state(pods)
                res = self.run_script("cert-manager", "argocd", shell=shell)
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
                expected = CERT_MANAGER + [w for w in ARGOCD if w != "deployment/argocd-server"]
                self.assertEqual(self.calls("kubectl rollout restart"), expected)
                # One at a time: each restart is followed by its own rollout status before the next restart.
                lines = [ln for ln in self.log.read_text().splitlines() if ln.startswith("kubectl rollout")]
                for workload in expected:
                    i = lines.index(f"kubectl rollout restart {workload}")
                    self.assertTrue(lines[i + 1].startswith(f"kubectl rollout status {workload} --timeout=30s"),
                                    lines[i:i + 2])
                self.assertEqual(self.calls("sleep 7"), ["7"] * 2, "one settle per namespace, before its restarts")
                # Second run: nothing predates the deny any more.
                res = self.run_script("cert-manager", "argocd", shell=shell)
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
                self.assertEqual(self.calls("kubectl rollout restart"), [])
                self.assertEqual(self.calls("sleep"), [], "no settle and no poll when nothing restarts")

    def test_streaming_restarts_only_the_operators(self):
        pods = self.pods(STREAMING, BEFORE) | {"debezium-connect": [["debezium-connect-a", BEFORE]]}
        self.write_state(pods)
        res = self.run_script("streaming")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(self.calls("kubectl rollout restart"), STREAMING)

    def test_webhook_only(self):
        pods = self.pods(CERT_MANAGER, AFTER)
        pods["cert-manager-webhook"] = [["cert-manager-webhook-a", BEFORE], ["cert-manager-webhook-b", AFTER]]
        self.write_state(pods)
        res = self.run_script("cert-manager")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(self.calls("kubectl rollout restart"), ["deployment/cert-manager-webhook"])
        self.assertIn("cert-manager-webhook-a started before default-deny-all", res.stdout)

    def test_missing_deny_times_out_without_restarting(self):
        self.write_state(self.pods(CERT_MANAGER, BEFORE), deny=None)
        res = self.run_script("cert-manager")
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("did not appear in cert-manager within 3s", res.stderr)
        self.assertEqual(self.calls("kubectl rollout"), [], "nothing is touched before the deny exists")
        self.assertGreaterEqual(len(self.calls("sleep")), 1, "the wait polls")

    def test_waits_for_a_late_deny(self):
        self.write_state(self.pods(CERT_MANAGER, BEFORE), deny_after=2, new_start="2026-12-18T15:20:00Z")
        res = self.run_script("cert-manager")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(self.calls("kubectl rollout restart"), CERT_MANAGER)

    def test_waits_for_terminating_old_pods(self):
        self.write_state(self.pods(["deployment/cert-manager"], BEFORE)
                         | self.pods(CERT_MANAGER[1:], AFTER), linger={"cert-manager": 2})
        res = self.run_script("cert-manager")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(self.calls("kubectl rollout restart"), ["deployment/cert-manager"])
        self.assertEqual(self.calls("sleep 1"), ["1"] * 2, "polled until the replaced pod was gone")

    def test_failed_rollout_stops_before_later_workloads(self):
        self.write_state(self.pods(ARGOCD, BEFORE), fail_status_after_restart=["deployment/argocd-server"])
        res = self.run_script("argocd")
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertEqual(self.calls("kubectl rollout restart"), ARGOCD[:4])
        self.assertIn("argocd/deployment/argocd-server did not become ready under the deny", res.stderr)

    def test_unready_workload_is_not_restarted(self):
        self.write_state(self.pods(CERT_MANAGER, BEFORE), fail_status=["deployment/cert-manager"])
        res = self.run_script("cert-manager")
        self.assertEqual(res.returncode, 1)
        self.assertEqual(self.calls("kubectl rollout restart"), [])

    def test_usage_and_kubeconfig_guard(self):
        self.write_state({})
        self.assertEqual(self.run_script().returncode, 2)
        res = self.run_script("iam")
        self.assertEqual(res.returncode, 2)
        self.assertIn("unknown namespace 'iam'", res.stderr)
        env = dict(self.env)
        del env["KUBECONFIG"]
        res = self.run_script("argocd", env=env)
        self.assertEqual(res.returncode, 2)
        self.assertIn("KUBECONFIG is not set", res.stderr)
        self.assertEqual(self.calls("kubectl rollout"), [])


if __name__ == "__main__":
    unittest.main()
