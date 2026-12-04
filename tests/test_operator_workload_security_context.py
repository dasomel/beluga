#!/usr/bin/env python3
"""D-OPSC-1 (#125 T-013): Pod Security `restricted` contexts on operator-managed workloads.

Offline render checks, no cluster. The operator CRs declare their pods' security contexts through
the operators' own configuration surface:
1. Strimzi: the `mixed` KafkaNodePool and the Kafka CR (`template.pod`, `template.kafkaContainer`,
   `template.initContainer`) and the entity operator (`template.pod`, `topicOperatorContainer`,
   `userOperatorContainer`). The broker and both entity-operator containers have a read-only root;
   `kafka-init` (opt-in NodePort listener only) does not.
2. Flink: the top-level FlinkDeployment `podTemplate` (JobManager and TaskManagers) sets the pod and
   `flink-main-container` contexts; the JobManager role template must not override them, and the
   `ha-handle-guard` init container stays restricted with a read-only root. No read-only root on the
   main container (documented residual: plugins/, log/ and /tmp are written in the image filesystem).
3. CNPG: the `Cluster` CRs set no security context, so CNPG 1.30's restricted defaults apply (live
   2026-12-04: UID 26, RuntimeDefault, no escalation, drop ALL, read-only root on every container).
Each check holds in the default render and in the alternative profiles that change these templates.
"""
import os
import subprocess
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "gitops/charts/beluga-data"
PROFILES = {
    "default": (),
    "external-listener+oauth": ("--set", "strimzi.externalListenerEnabled=true",
                                "--set", "strimzi.oauthListener=true"),
    "guard-off+single-node": ("--set", "flink.haHandleGuard.mode=off",
                              "--set", "flink.avoidControlPlane=false"),
}


def render(*args):
    out = subprocess.check_output(["helm", "template", "beluga-data", str(CHART), *args], text=True,
                                  env={**os.environ, "KUBECONFIG": os.devnull})
    return [d for d in yaml.safe_load_all(out) if d]


def one(docs, kind, name):
    found = [d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name]
    if len(found) != 1:
        raise AssertionError(f"expected one {kind}/{name}, found {len(found)}")
    return found[0]


def restricted_gaps(pod_sc, container_sc):
    """Pod Security `restricted` gaps for one container, with the pod context as fallback."""
    pod_sc, sc = pod_sc or {}, container_sc or {}
    gaps = []
    if sc.get("runAsNonRoot", pod_sc.get("runAsNonRoot")) is not True:
        gaps.append("runAsNonRoot")
    if sc.get("runAsUser", pod_sc.get("runAsUser")) == 0:
        gaps.append("runAsUser 0")
    if sc.get("allowPrivilegeEscalation") is not False:
        gaps.append("allowPrivilegeEscalation")
    if "ALL" not in ((sc.get("capabilities") or {}).get("drop") or []):
        gaps.append("capabilities.drop ALL")
    if (sc.get("capabilities") or {}).get("add"):
        gaps.append("capabilities.add")
    seccomp = (sc.get("seccompProfile") or pod_sc.get("seccompProfile") or {}).get("type")
    if seccomp != "RuntimeDefault":
        gaps.append("seccompProfile")
    if sc.get("privileged") is True:
        gaps.append("privileged")
    return gaps


class RestrictedGapsSelfTest(unittest.TestCase):
    def test_detects_each_missing_field(self):
        good_pod = {"runAsNonRoot": True, "seccompProfile": {"type": "RuntimeDefault"}}
        good = {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}}
        self.assertEqual(restricted_gaps(good_pod, good), [])
        self.assertEqual(restricted_gaps({}, good), ["runAsNonRoot", "seccompProfile"])
        self.assertEqual(restricted_gaps(good_pod, {}), ["allowPrivilegeEscalation", "capabilities.drop ALL"])
        self.assertIn("runAsUser 0", restricted_gaps(good_pod, {**good, "runAsUser": 0}))
        self.assertIn("capabilities.add",
                      restricted_gaps(good_pod, {**good, "capabilities": {"drop": ["ALL"], "add": ["NET_RAW"]}}))


class OperatorWorkloadSecurityContextTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.renders = {name: render(*args) for name, args in PROFILES.items()}

    def strimzi_templates(self, docs):
        pool = one(docs, "KafkaNodePool", "mixed")["spec"]["template"]
        kafka = one(docs, "Kafka", "beluga-kafka")["spec"]["kafka"]["template"]
        return {"KafkaNodePool/mixed": pool, "Kafka/beluga-kafka": kafka}

    def test_kafka_broker_pods_are_restricted(self):
        for profile, docs in self.renders.items():
            for label, template in self.strimzi_templates(docs).items():
                with self.subTest(profile=profile, cr=label):
                    pod_sc = template["pod"]["securityContext"]
                    # Strimzi's own default for PVC-backed pods; overriding the pod context drops it.
                    self.assertEqual(pod_sc.get("fsGroup"), 0)
                    broker = template["kafkaContainer"]["securityContext"]
                    self.assertEqual(restricted_gaps(pod_sc, broker), [])
                    self.assertIs(broker.get("readOnlyRootFilesystem"), True)
                    init = template["initContainer"]["securityContext"]
                    self.assertEqual(restricted_gaps(pod_sc, init), [])
                    self.assertIsNot(init.get("readOnlyRootFilesystem"), True,
                                     "kafka-init was never observed live; no read-only root without evidence")

    def test_pool_and_kafka_templates_match(self):
        for profile, docs in self.renders.items():
            with self.subTest(profile=profile):
                templates = list(self.strimzi_templates(docs).values())
                self.assertEqual(templates[0], templates[1])

    def test_entity_operator_is_restricted_with_read_only_root(self):
        for profile, docs in self.renders.items():
            with self.subTest(profile=profile):
                template = one(docs, "Kafka", "beluga-kafka")["spec"]["entityOperator"]["template"]
                pod_sc = template["pod"]["securityContext"]
                for container in ("topicOperatorContainer", "userOperatorContainer"):
                    sc = template[container]["securityContext"]
                    self.assertEqual(restricted_gaps(pod_sc, sc), [], container)
                    self.assertIs(sc.get("readOnlyRootFilesystem"), True, container)

    def test_flink_jobmanager_and_taskmanagers_are_restricted(self):
        for profile, docs in self.renders.items():
            with self.subTest(profile=profile):
                spec = one(docs, "FlinkDeployment", "flink-cluster")["spec"]
                pod = spec["podTemplate"]["spec"]
                pod_sc = pod["securityContext"]
                # The image's USER is the name `flink`; the kubelet needs a numeric UID to verify
                # runAsNonRoot. 9999 is the UID the live pods run as.
                self.assertEqual(pod_sc.get("runAsUser"), 9999)
                main = [c for c in pod["containers"] if c["name"] == "flink-main-container"]
                self.assertEqual(len(main), 1)
                sc = main[0]["securityContext"]
                self.assertEqual(restricted_gaps(pod_sc, sc), [])
                self.assertIsNot(sc.get("readOnlyRootFilesystem"), True,
                                 "read-only root needs writable plugins/, log/ and /tmp first (T-013 residual)")
                for role in ("jobManager", "taskManager"):
                    role_pod = ((spec.get(role) or {}).get("podTemplate") or {}).get("spec") or {}
                    self.assertNotIn("securityContext", role_pod, f"{role} would override the pod context")
                    for container in role_pod.get("containers") or []:
                        self.assertNotIn("securityContext", container, f"{role} {container['name']}")
                    for init in role_pod.get("initContainers") or []:
                        init_sc = init.get("securityContext")
                        self.assertEqual(restricted_gaps(pod_sc, init_sc), [], init["name"])
                        self.assertIs(init_sc.get("readOnlyRootFilesystem"), True, init["name"])

    def test_cnpg_clusters_keep_operator_restricted_defaults(self):
        for profile, docs in self.renders.items():
            clusters = [d for d in docs if d["kind"] == "Cluster"
                        and d["apiVersion"].startswith("postgresql.cnpg.io/")]
            self.assertTrue(clusters, profile)
            for cluster in clusters:
                with self.subTest(profile=profile, cluster=cluster["metadata"]["name"]):
                    for field in ("podSecurityContext", "securityContext"):
                        self.assertNotIn(field, cluster["spec"],
                                         "an override replaces CNPG's restricted default; prove it live first")


if __name__ == "__main__":
    unittest.main()
