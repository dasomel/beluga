#!/usr/bin/env python3
"""D-GOV-NODE-1 (#516): governance JVMs never schedule onto the control-plane node.

Offline render checks, no cluster:
1. full profile: the OpenMetadata server, the migration hook Job and OpenSearch each carry a
   REQUIRED node affinity that excludes nodes with the control-plane role label (a preferred rule
   would not have prevented the 2026-11-30 System OOM on master-1);
2. `openmetadata.avoidControlPlane: false` (single-node clusters) removes the rule everywhere and
   leaves the rest of those pod specs unchanged;
3. default profile: OpenMetadata is off, so nothing is rendered and nothing else gains an affinity.

Debezium Connect carries the same rule under its own knob (D-CDC-NODE-1, `debezium.avoidControlPlane`,
tests/test_connect_liveness.py), and the off-node backup copy and its follower carry it under
`seaweedfs.backupCopy` (D-DR-2). They are the only other expected owners, so any further workload
that gains an affinity still fails here.
"""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "gitops/charts/beluga-data"
FULL = ROOT / "gitops/values/profile-full.yaml"
OWNERS = (("Deployment", "openmetadata"), ("Deployment", "opensearch"), ("Job", "openmetadata-migration"))
OTHER_OWNERS = {
    ("Deployment", "debezium-connect"),  # D-CDC-NODE-1, independent knob
    # D-DR-2: the off-node backup copy and its follower (seaweedfs.backupCopy, tests/test_seaweedfs_backup_copy.py)
    ("StatefulSet", "seaweedfs-backup-copy"),
    ("Deployment", "seaweedfs-backup-sync"),
}
RULE = {
    "nodeAffinity": {
        "requiredDuringSchedulingIgnoredDuringExecution": {
            "nodeSelectorTerms": [
                {"matchExpressions": [{"key": "node-role.kubernetes.io/control-plane", "operator": "DoesNotExist"}]}
            ]
        }
    }
}


def render(*values):
    command = ["helm", "template", "beluga-data", str(CHART)]
    for value in values:
        command += ["-f", str(value)]
    out = subprocess.check_output(command, text=True, env={**os.environ, "KUBECONFIG": os.devnull})
    return [doc for doc in yaml.safe_load_all(out) if doc]


def pod_spec(docs, kind, name):
    (owner,) = [d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name
                and d["metadata"].get("namespace") == "governance"]
    return owner["spec"]["template"]["spec"]


def affinities(docs):
    found = {}
    for doc in docs:
        spec = doc.get("spec")
        template = spec.get("template") if isinstance(spec, dict) else None
        pod = template.get("spec") if isinstance(template, dict) else None
        if isinstance(pod, dict) and "affinity" in pod:
            found[(doc["kind"], doc["metadata"]["name"])] = pod["affinity"]
    return found


class GovernanceNodePlacementTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.full = render(FULL)
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as handle:
            handle.write("openmetadata:\n  avoidControlPlane: false\n")
        cls.addClassCleanup(os.unlink, handle.name)
        cls.single = render(FULL, handle.name)
        cls.default = render()

    def test_full_profile_requires_a_non_control_plane_node(self):
        for kind, name in OWNERS:
            with self.subTest(owner=name):
                self.assertEqual(pod_spec(self.full, kind, name).get("affinity"), RULE)

    def test_the_rule_is_required_not_preferred(self):
        for kind, name in OWNERS:
            node_affinity = pod_spec(self.full, kind, name)["affinity"]["nodeAffinity"]
            self.assertNotIn("preferredDuringSchedulingIgnoredDuringExecution", node_affinity)

    def test_only_the_three_governance_owners_gain_the_rule(self):
        self.assertEqual(set(affinities(self.full)), set(OWNERS) | OTHER_OWNERS)

    def test_single_node_opt_out_removes_the_rule(self):
        self.assertEqual(set(affinities(self.single)), OTHER_OWNERS)
        for kind, name in OWNERS:
            with self.subTest(owner=name):
                expected = dict(pod_spec(self.full, kind, name))
                expected.pop("affinity")
                self.assertEqual(pod_spec(self.single, kind, name), expected)

    def test_default_profile_renders_no_governance_and_no_affinity(self):
        self.assertEqual([d for d in self.default if d["metadata"].get("namespace") == "governance"
                          and d["kind"] in ("Deployment", "Job")], [])
        self.assertEqual(set(affinities(self.default)), OTHER_OWNERS)

    def test_chart_default_is_on(self):
        values = yaml.safe_load((CHART / "values.yaml").read_text())
        self.assertIs(values["openmetadata"]["avoidControlPlane"], True)


if __name__ == "__main__":
    unittest.main()
