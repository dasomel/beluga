#!/usr/bin/env python3
"""#738: netpol probe pods wait for their Cilium security identity before probing (offline, no cluster).

A pod is Ready before Cilium has necessarily replaced its endpoint's reserved `init` identity (id 5) with the pod's
own; until then default-deny drops its packets (measured: the probe's first DNS query, retried by musl after 2.5s),
so tests/46-47's "dropped needs a lookup under 1s" rule and every "connected" assertion right after probe creation
failed intermittently.

1. Behaviour: wait_cilium_endpoint_ready (scripts/common/cilium-endpoint.sh) against a fake kubectl serving canned
   pod and CiliumEndpoint reads: ready with a real identity returns 0 at once; init (id 5) then a real id waits,
   then 0; never ready times out non-zero naming the pod and the last state/id; a missing CiliumEndpoint that appears
   later is waited for; a stale CiliumEndpoint of an earlier same-named pod (owner uid differs from the pod's uid)
   is waited out, or times out naming both uids; a cluster without the CiliumEndpoint resource fails closed at
   once (2).
2. Wiring: every live test's probe() that creates a pod sources the helper and ends with the call after its own
   readiness wait, and the netpol tests create pods only through probe(), so a new test cannot forget the wait.
"""
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "scripts/common/cilium-endpoint.sh"
LOGGING = ROOT / "scripts/common/logging.sh"
CALL = 'wait_cilium_endpoint_ready "${ns}" "${name}"'
SOURCE = 'source "${SCRIPT_DIR}/../scripts/common/cilium-endpoint.sh"'
# The netpol tests known to define a pod-creating probe() (#738); the scan below must find at least these.
EXPECTED = {"16", "39", "40", "41", "42", "43", "44", "45", "46", "47"}

FAKE_KUBECTL = r'''#!PYTHON
"""Fake kubectl: the pod uid is $FAKE_STATE's pod_uid; each CiliumEndpoint read gets the next canned response
(the last repeats)."""
import json, os, sys

with open(os.environ["FAKE_LOG"], "a") as fh:
    fh.write("kubectl " + " ".join(sys.argv[1:]) + "\n")
args = [a for a in sys.argv[1:] if not a.startswith("--request-timeout")]
path = os.environ["FAKE_STATE"]
if len(args) >= 4 and args[0] == "-n" and args[2:4] == ["get", "pod"]:
    with open(path) as fh:
        sys.stdout.write(json.load(fh).get("pod_uid", "uid-new"))
    sys.exit(0)
if not (len(args) >= 4 and args[0] == "-n" and args[2:4] == ["get", "ciliumendpoints.cilium.io"]):
    sys.stderr.write("fake kubectl: unexpected call " + " ".join(sys.argv[1:]) + "\n")
    sys.exit(3)
with open(path) as fh:
    state = json.load(fh)
calls = state.get("calls", 0)
resp = state["responses"][min(calls, len(state["responses"]) - 1)]
state["calls"] = calls + 1
with open(path, "w") as fh:
    json.dump(state, fh)
if "err" in resp:
    sys.stderr.write(resp["err"] + "\n")
    sys.exit(1)
cep = resp["cep"]
ident = cep.get("identity") or {}
labels = json.dumps(ident["labels"], separators=(",", ":")) if "labels" in ident else ""
sys.stdout.write(f"{cep.get('owner', 'uid-new')}|{cep.get('state', '')}|{ident.get('id', '')}|{labels}")
'''


def cep(state, ident_id, ns="storage", extra=(), owner="uid-new"):
    labels = list(extra) or ["k8s:app=x", f"k8s:io.kubernetes.pod.namespace={ns}"]
    return {"cep": {"owner": owner, "state": state, "identity": {"id": ident_id, "labels": labels}}}


READY = cep("ready", 31339)
INIT = cep("ready", 5, extra=["reserved:init"])
STALE = cep("ready", 31339, owner="uid-old")  # the earlier same-named pod's endpoint: same labels, same identity
NOT_FOUND = {"err": 'Error from server (NotFound): ciliumendpoints.cilium.io "p" not found'}
NO_CRD = {"err": 'error: the server doesn\'t have a resource type "ciliumendpoints"'}


def shells():
    """Every distinct bash available: CI's bash 5 and, on macOS, /bin/bash 3.2 (the netpol tests run on the host)."""
    found = []
    for candidate in (shutil.which("bash"), "/bin/bash"):
        if candidate and os.path.exists(candidate) and os.path.realpath(candidate) not in map(os.path.realpath, found):
            found.append(candidate)
    return found


class WaitBehaviourTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        kubectl = self.tmp / "kubectl"
        kubectl.write_text(FAKE_KUBECTL.replace("#!PYTHON", f"#!{sys.executable}"), encoding="utf-8")
        kubectl.chmod(kubectl.stat().st_mode | stat.S_IEXEC)
        self.state = self.tmp / "state.json"
        self.log = self.tmp / "log"

    def run_wait(self, responses, shell, ns="storage", timeout="3", interval="0.1"):
        self.state.write_text(json.dumps({"responses": responses}), encoding="utf-8")
        self.log.write_text("", encoding="utf-8")
        env = dict(os.environ, PATH=f"{self.tmp}:{os.environ['PATH']}", FAKE_STATE=str(self.state),
                   FAKE_LOG=str(self.log), BELUGA_CEP_POLL_INTERVAL=interval)
        env.pop("BELUGA_CEP_TIMEOUT_SECONDS", None)
        started = time.monotonic()
        proc = subprocess.run([shell, "-c", f'set -euo pipefail; source "{LOGGING}"; source "{LIB}"; '
                               f'wait_cilium_endpoint_ready "$1" probe-pod {timeout}', "_", ns],
                              capture_output=True, text=True, env=env, timeout=30)
        return proc, time.monotonic() - started, json.loads(self.state.read_text(encoding="utf-8"))["calls"]

    def test_ready_with_real_identity_returns_at_once(self):
        for shell in shells():
            with self.subTest(shell):
                proc, elapsed, calls = self.run_wait([READY], shell)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(calls, 1)
                self.assertLess(elapsed, 2)
                self.assertEqual(proc.stdout + proc.stderr, "", "success is silent")
                self.assertIn("-n storage get ciliumendpoints.cilium.io probe-pod", self.log.read_text())

    def test_init_identity_then_real_identity_waits(self):
        for shell in shells():
            with self.subTest(shell):
                proc, _, calls = self.run_wait([INIT, INIT, cep("ready", 31339)], shell)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(calls, 3, "returned only after the real identity")

    def test_not_ready_states_are_waited_for(self):
        # Regenerating with a real id, an id without labels yet, a non-numeric id: none is accepted.
        for shell in shells():
            with self.subTest(shell):
                proc, _, calls = self.run_wait([cep("waiting-for-identity", 31339), cep("regenerating", 31339),
                                                {"cep": {"state": "ready", "identity": {"id": 31339}}},
                                                {"cep": {"state": "ready"}}, READY], shell)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(calls, 5)

    def test_identity_of_another_namespace_or_init_label_is_refused(self):
        for shell in shells():
            with self.subTest(shell):
                proc, _, _ = self.run_wait([cep("ready", 31339, ns="storage-x")], shell, timeout="1")
                self.assertEqual(proc.returncode, 1, "namespace label must match exactly")
                proc, _, _ = self.run_wait([cep("ready", 77, extra=["reserved:init",
                                                                    "k8s:io.kubernetes.pod.namespace=storage"])],
                                           shell, timeout="1")
                self.assertEqual(proc.returncode, 1, "a reserved:init label is never accepted")

    def test_never_ready_times_out_with_a_clear_message(self):
        for shell in shells():
            with self.subTest(shell):
                proc, elapsed, calls = self.run_wait([INIT], shell, timeout="2")
                self.assertEqual(proc.returncode, 1)
                self.assertGreaterEqual(elapsed, 1)
                self.assertLess(elapsed, 10)
                self.assertGreater(calls, 2, "polled repeatedly")
                self.assertIn("CiliumEndpoint storage/probe-pod not ready with a security identity after 2s",
                              proc.stderr)
                self.assertIn("last state=ready, identity id=5", proc.stderr)
                self.assertIn("reserved:init", proc.stderr)

    def test_missing_endpoint_then_appears(self):
        for shell in shells():
            with self.subTest(shell):
                proc, _, calls = self.run_wait([NOT_FOUND, NOT_FOUND, READY], shell)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(calls, 3)

    def test_missing_endpoint_forever_names_the_error(self):
        for shell in shells():
            with self.subTest(shell):
                proc, _, _ = self.run_wait([NOT_FOUND], shell, timeout="1")
                self.assertEqual(proc.returncode, 1)
                self.assertIn("last state=none, identity id=none, last error: Error from server (NotFound)",
                              proc.stderr)

    def test_stale_endpoint_of_the_old_pod_then_the_new_one(self):
        for shell in shells():
            with self.subTest(shell):
                proc, _, calls = self.run_wait([STALE, STALE, READY], shell)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(calls, 3, "the old pod's ready endpoint is not accepted")
                self.assertIn("-n storage get pod probe-pod", self.log.read_text())

    def test_stale_endpoint_forever_times_out_naming_both_uids(self):
        for shell in shells():
            with self.subTest(shell):
                proc, _, _ = self.run_wait([STALE], shell, timeout="1")
                self.assertEqual(proc.returncode, 1)
                self.assertIn("pod uid=uid-new, CiliumEndpoint owner uid=uid-old, last state=ready, identity id=31339",
                              proc.stderr)

    def test_no_cilium_endpoint_resource_fails_closed_at_once(self):
        for shell in shells():
            with self.subTest(shell):
                proc, elapsed, calls = self.run_wait([NO_CRD], shell, timeout="30")
                self.assertEqual(proc.returncode, 2)
                self.assertEqual(calls, 1)
                self.assertLess(elapsed, 5)
                self.assertIn("need Cilium", proc.stderr)
                self.assertIn("storage/probe-pod", proc.stderr)


def probe_body(text):
    m = re.search(r"^probe\(\) \{\n(?P<body>.*?)^\}\n", text, re.S | re.M)
    return m.group("body") if m else None


def strip_comments(text):
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


class WiringTest(unittest.TestCase):
    def live_tests(self):
        return sorted((ROOT / "tests").glob("[0-9][0-9]-*.sh"))

    def test_every_pod_creating_probe_waits_for_the_identity(self):
        found = set()
        for path in self.live_tests():
            text = path.read_text(encoding="utf-8")
            body = probe_body(text)
            if body is None or not re.search(r"\bkubectl\b.*\brun\b", strip_comments(body)):
                continue  # no probe(), or one that creates no pod (tests/18 probes env profiles)
            found.add(path.name[:2])
            with self.subTest(path.name):
                self.assertIn(SOURCE, text)
                self.assertLess(text.index(SOURCE), text.index("\nprobe() {"))
                lines = [line.strip() for line in strip_comments(body).splitlines() if line.strip()]
                self.assertEqual(lines[-1], CALL, "probe() ends with the identity wait")
                self.assertEqual(body.count(CALL), 1)
                ready = max(body.rfind("--for=condition=Ready"), body.rfind("--for=jsonpath='{.status.phase}'=Running"))
                self.assertGreater(ready, -1, "probe() keeps its own readiness wait")
                self.assertLess(ready, body.index(CALL), "the identity wait follows the readiness wait")
        self.assertTrue(EXPECTED <= found, f"probe() without the wait or not found: {sorted(EXPECTED - found)}")

    def test_netpol_tests_create_pods_only_through_probe(self):
        for path in self.live_tests():
            if "netpol" not in path.name:
                continue
            text = strip_comments(path.read_text(encoding="utf-8"))
            body = probe_body(text) or ""
            with self.subTest(path.name):
                outside = text.replace(body, "")
                self.assertNotRegex(outside, r"\bkubectl\b[^\n|]*\s(run|debug)\s",
                                    "a pod created outside probe() skips the identity wait")

    def test_lookup_rule_kept(self):
        # The fix removes the race; it must not relax the "dropped needs a lookup under 1s" rule.
        for name in ("46-platform-system-netpol.sh", "47-storage-netpol.sh"):
            text = (ROOT / "tests" / name).read_text(encoding="utf-8")
            with self.subTest(name):
                self.assertIn(r'"${lookup}" =~ ^0\.[0-9]+$', text.replace("${lookup:-}", "${lookup}"))


if __name__ == "__main__":
    unittest.main()
