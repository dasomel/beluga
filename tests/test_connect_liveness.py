#!/usr/bin/env python3
"""D-CDC-LIVE-1 / D-CDC-ADV-1: Kafka Connect liveness probe and advertised REST host.

1. The probe script, driven by a stub curl, fails on exactly the state seen after the
   2026-12-01 broker roll (connector UNASSIGNED, task RUNNING), on FAILED/UNASSIGNED tasks and
   on an unreachable REST API, and passes for RUNNING, not-yet-registered (404), PAUSED and STOPPED.
2. The chart wires the probe (script from the ConfigMap, ~10 minute threshold), rolls Connect
   when the script changes, and advertises the pod IP instead of the image's ip-addr guess.
"""
import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "gitops/charts/beluga-data"
SCRIPT = CHART / "files/connect-liveness.sh"

OBSERVED_STALL = {"name": "shop-cdc", "connector": {"state": "UNASSIGNED", "worker_id": "null:-1"},
                  "tasks": [{"id": 0, "state": "RUNNING", "worker_id": "null:-1"}], "type": "source"}


def status(connector, *tasks):
    return {"name": "shop-cdc", "connector": {"state": connector, "worker_id": "10.42.0.7:8083"},
            "tasks": [{"id": i, "state": s, "worker_id": "10.42.0.7:8083"} for i, s in enumerate(tasks)]}


def run_probe(body, code=200, curl_rc=0, spaced=False):
    with tempfile.TemporaryDirectory() as tmp:
        curl = Path(tmp) / "curl"
        # Connect's REST API answers compact JSON (as measured live); spaced=True checks tolerance.
        payload = body if isinstance(body, str) else json.dumps(body, separators=None if spaced else (",", ":"))
        curl.write_text(f"#!/bin/sh\nprintf '%s\\n%s' '{payload}' '{code}'\nexit {curl_rc}\n")
        curl.chmod(curl.stat().st_mode | stat.S_IEXEC)
        env = {**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}"}
        return subprocess.run(["sh", str(SCRIPT), "shop-cdc"], env=env, capture_output=True).returncode


class ProbeTest(unittest.TestCase):
    def test_fails_on_the_observed_stall(self):
        self.assertEqual(run_probe(OBSERVED_STALL), 1)

    def test_unhealthy_states_fail(self):
        for body in (status("RUNNING", "FAILED"), status("RUNNING", "UNASSIGNED"), status("FAILED", "RUNNING"),
                     status("RESTARTING", "RUNNING"), status("RUNNING", "RUNNING", "FAILED")):
            with self.subTest(body=body):
                self.assertEqual(run_probe(body), 1)

    def test_rest_errors_fail(self):
        self.assertEqual(run_probe("", code=500), 1)
        self.assertEqual(run_probe("", code=409), 1)
        self.assertEqual(run_probe("", code=0, curl_rc=7), 1)

    def test_healthy_and_intentional_states_pass(self):
        self.assertEqual(run_probe(status("RUNNING", "RUNNING")), 0)
        self.assertEqual(run_probe('{"error_code":404}', code=404), 0)
        self.assertEqual(run_probe(status("PAUSED", "PAUSED")), 0)
        self.assertEqual(run_probe(status("STOPPED")), 0)

    def test_whitespace_in_json_does_not_change_the_verdict(self):
        self.assertEqual(run_probe(status("RUNNING", "RUNNING"), spaced=True), 0)
        self.assertEqual(run_probe(OBSERVED_STALL, spaced=True), 1)
        self.assertEqual(run_probe(status("RUNNING", "FAILED"), spaced=True), 1)


def render(*args):
    out = subprocess.check_output(["helm", "template", "beluga-data", str(CHART), *args], text=True,
                                  env={**os.environ, "KUBECONFIG": os.devnull})
    return [d for d in yaml.safe_load_all(out) if d]


def connect(docs):
    (deploy,) = [d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "debezium-connect"]
    return deploy


AVOID_CONTROL_PLANE = {"nodeAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": {"nodeSelectorTerms": [
    {"matchExpressions": [{"key": "node-role.kubernetes.io/control-plane", "operator": "DoesNotExist"}]}]}}}


class ChartTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        docs = render()
        cls.deploy = connect(docs)
        (cls.probe_cm,) = [d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "debezium-connect-probe"]

    def test_stays_off_the_control_plane_by_default(self):
        """D-CDC-NODE-1: required (not preferred) anti-affinity on the control-plane role label."""
        self.assertEqual(self.deploy["spec"]["template"]["spec"]["affinity"], AVOID_CONTROL_PLANE)

    def test_single_node_opt_out_removes_only_the_affinity(self):
        off = connect(render("--set", "debezium.avoidControlPlane=false"))
        self.assertNotIn("affinity", off["spec"]["template"]["spec"])
        on_spec = dict(self.deploy["spec"]["template"]["spec"])
        on_spec.pop("affinity")
        self.assertEqual(off["spec"]["template"]["spec"], on_spec)

    def test_single_worker_is_replaced_not_overlapped(self):
        """D-CDC-RECREATE-1: no second Connect worker contends for the replication slot."""
        self.assertEqual(self.deploy["spec"]["strategy"],
                         {"type": "RollingUpdate", "rollingUpdate": {"maxSurge": 0, "maxUnavailable": 1}})
        self.assertEqual(self.deploy["spec"]["replicas"], 1)

    def test_advertises_the_pod_ip(self):
        env = {e["name"]: e for e in self.deploy["spec"]["template"]["spec"]["containers"][0]["env"]}
        self.assertEqual(env["ADVERTISED_HOST_NAME"]["valueFrom"], {"fieldRef": {"fieldPath": "status.podIP"}})
        self.assertNotIn("HOST_NAME", env)

    def test_liveness_probe_wiring(self):
        pod = self.deploy["spec"]["template"]["spec"]
        container = pod["containers"][0]
        probe = container["livenessProbe"]
        self.assertEqual(probe["exec"]["command"], ["sh", "/probe/connect-liveness.sh", "shop-cdc"])
        self.assertGreaterEqual(probe["periodSeconds"] * probe["failureThreshold"], 600)
        self.assertGreaterEqual(probe["initialDelaySeconds"], 120)
        self.assertIn({"name": "probe", "mountPath": "/probe", "readOnly": True}, container["volumeMounts"])
        self.assertIn({"name": "probe", "configMap": {"name": "debezium-connect-probe"}}, pod["volumes"])
        self.assertEqual(self.probe_cm["data"]["connect-liveness.sh"].strip(), SCRIPT.read_text().strip())
        self.assertIn("checksum/probe", self.deploy["spec"]["template"]["metadata"]["annotations"])


if __name__ == "__main__":
    unittest.main()
