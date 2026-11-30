#!/usr/bin/env python3
"""D-ES-OS-1 (#408): the OpenSearch index lives on a PVC, not on node-ephemeral storage.

Offline render checks, no cluster:
1. full profile: the data volume is the protected `opensearch-data` PVC, the remaining scratch
   volumes stay bounded emptyDirs, and the pod can write the volume as the image's non-root user;
2. the rollout strategy takes the old pod down first and is not `Recreate` (ArgoCD server-side
   apply rejects that switch on an existing Deployment);
3. default profile: neither the Deployment nor the PVC is rendered.
"""
import os
import subprocess
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "gitops/charts/beluga-data"
FULL = ROOT / "gitops/values/profile-full.yaml"


def render(*values):
    command = ["helm", "template", "beluga-data", str(CHART)]
    for value in values:
        command += ["-f", str(value)]
    out = subprocess.check_output(command, text=True, env={**os.environ, "KUBECONFIG": os.devnull})
    return [doc for doc in yaml.safe_load_all(out) if doc]


def find(docs, kind, name):
    return [d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name
            and d["metadata"].get("namespace") == "governance"]


class OpenSearchPvcTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.full = render(FULL)

    def test_index_volume_is_a_protected_pvc(self):
        (pvc,) = find(self.full, "PersistentVolumeClaim", "opensearch-data")
        self.assertEqual(pvc["spec"]["accessModes"], ["ReadWriteOnce"])
        self.assertEqual(pvc["spec"]["storageClassName"], "local-path")
        self.assertEqual(pvc["spec"]["resources"]["requests"]["storage"], "2Gi")
        self.assertEqual(pvc["metadata"]["annotations"]["argocd.argoproj.io/sync-options"],
                         "Prune=false,Delete=false")
        self.assertNotIn("argocd.argoproj.io/hook", pvc["metadata"]["annotations"])

    def test_deployment_mounts_the_pvc_and_keeps_scratch_bounded(self):
        (deployment,) = find(self.full, "Deployment", "opensearch")
        pod = deployment["spec"]["template"]["spec"]
        volumes = {v["name"]: v for v in pod["volumes"]}
        self.assertEqual(volumes["opensearch-data"], {
            "name": "opensearch-data", "persistentVolumeClaim": {"claimName": "opensearch-data"}})
        self.assertEqual({name: v["emptyDir"]["sizeLimit"] for name, v in volumes.items() if "emptyDir" in v},
                         {"opensearch-config": "64Mi", "opensearch-logs": "1Gi", "tmp": "512Mi"})
        (main,) = pod["containers"]
        mounts = {m["name"]: m["mountPath"] for m in main["volumeMounts"]}
        self.assertEqual(mounts["opensearch-data"], "/usr/share/opensearch/data")
        self.assertTrue(main["securityContext"]["readOnlyRootFilesystem"])
        self.assertEqual(main["resources"]["limits"]["ephemeral-storage"], "2Gi")
        # The image runs as UID/GID 1000; fsGroup makes a root-owned volume writable.
        self.assertEqual(pod["securityContext"]["fsGroup"], 1000)
        self.assertEqual(pod["securityContext"]["fsGroupChangePolicy"], "OnRootMismatch")

    def test_rollout_takes_the_old_pod_down_first_without_recreate(self):
        (deployment,) = find(self.full, "Deployment", "opensearch")
        self.assertEqual(deployment["spec"]["replicas"], 1)
        self.assertEqual(deployment["spec"]["strategy"], {
            "type": "RollingUpdate", "rollingUpdate": {"maxSurge": 0, "maxUnavailable": 1}})

    def test_default_profile_renders_no_opensearch(self):
        default = render()
        self.assertEqual(find(default, "Deployment", "opensearch"), [])
        self.assertEqual(find(default, "PersistentVolumeClaim", "opensearch-data"), [])


if __name__ == "__main__":
    unittest.main()
