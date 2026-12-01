#!/usr/bin/env python3
"""D-DR-2 (#5 D4): the PostgreSQL backups have a continuously followed copy on another node.

Offline render checks, no cluster:
1. default: a second SeaweedFS (StatefulSet seaweedfs-backup-copy, filer but no S3 gateway) with a
   REQUIRED anti-affinity against the primary SeaweedFS pod and the postgres-main pods, off the
   control-plane node, plus one follower (Deployment seaweedfs-backup-sync) running
   `weed filer.sync -isActivePassive` for exactly the configured bucket path;
2. the copy uses the same D-FSYNC-4 init containers as the primary (shared named template);
3. network: the follower may reach only the two filers' HTTP and gRPC ports, the copy admits only
   the follower, and the primary gains only the follower on those two ports;
4. one follower at a time (maxSurge 0), hardened containers; its metrics port (D-ALERT-33) admits only
   VictoriaMetrics;
5. `seaweedfs.backupCopy.enabled=false` renders none of it and leaves the primary unchanged;
6. a path that is not a single /buckets/<bucket> fails the render;
7. D-BCP-4: every extraPaths bucket (manager-db backups) gets its own filer.sync container in the same
   follower pod with the same flags; bad, duplicate or repeated extra paths fail the render.
"""
import os
import subprocess
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "gitops/charts/beluga-data"
COPY = ("StatefulSet", "seaweedfs-backup-copy")
SYNC = ("Deployment", "seaweedfs-backup-sync")
NEW = {
    COPY, SYNC, ("Service", "seaweedfs-backup-copy"),
    ("NetworkPolicy", "seaweedfs-backup-sync-egress"),
    ("NetworkPolicy", "seaweedfs-backup-sync-ingress"),
    ("NetworkPolicy", "seaweedfs-backup-copy-ingress"),
    ("Service", "seaweedfs-backup-sync-metrics"),
    ("NetworkPolicy", "seaweedfs-backup-sync-metrics-ingress"),
}
NO_CONTROL_PLANE = {
    "requiredDuringSchedulingIgnoredDuringExecution": {
        "nodeSelectorTerms": [
            {"matchExpressions": [{"key": "node-role.kubernetes.io/control-plane", "operator": "DoesNotExist"}]}
        ]
    }
}
FILER_PORTS = [{"protocol": "TCP", "port": 8888}, {"protocol": "TCP", "port": 18888}]


def render(*args):
    out = subprocess.run(["helm", "template", "beluga-data", str(CHART), *args], text=True,
                         capture_output=True, env={**os.environ, "KUBECONFIG": os.devnull})
    return out


def objects(*args):
    out = render(*args)
    if out.returncode:
        raise AssertionError(out.stderr)
    return {(d["kind"], d["metadata"]["name"]): d for d in yaml.safe_load_all(out.stdout) if d}


class SeaweedfsBackupCopyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.on = objects()
        cls.off = objects("--set", "seaweedfs.backupCopy.enabled=false")

    def pod(self, key):
        return self.on[key]["spec"]["template"]["spec"]

    def test_all_objects_render_by_default(self):
        self.assertTrue(NEW <= set(self.on), NEW - set(self.on))

    def test_copy_is_a_second_failure_domain(self):
        affinity = self.pod(COPY)["affinity"]
        self.assertEqual(affinity["nodeAffinity"], NO_CONTROL_PLANE)
        terms = affinity["podAntiAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]
        self.assertNotIn("preferredDuringSchedulingIgnoredDuringExecution", affinity["podAntiAffinity"])
        self.assertIn({"topologyKey": "kubernetes.io/hostname",
                       "labelSelector": {"matchLabels": {"app": "seaweedfs"}}}, terms)
        self.assertIn({"topologyKey": "kubernetes.io/hostname",
                       "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "database"}},
                       "labelSelector": {"matchLabels": {"cnpg.io/cluster": "postgres-main"}}}, terms)
        self.assertEqual(self.pod(SYNC)["affinity"], {"nodeAffinity": NO_CONTROL_PLANE})

    def test_copy_has_no_s3_gateway(self):
        container = self.pod(COPY)["containers"][0]
        self.assertEqual(container["command"][:3], ["weed", "server", "-filer"])
        self.assertFalse(any(arg.startswith("-s3") for arg in container["command"]))
        self.assertEqual(sorted(p["containerPort"] for p in container["ports"]), [8888, 18888])
        service = self.on[("Service", "seaweedfs-backup-copy")]["spec"]
        self.assertEqual(sorted(p["port"] for p in service["ports"]), [8888, 18888])

    def test_follower_copies_exactly_the_backup_buckets(self):
        def command(path, port):
            return ["weed", "filer.sync", f"-metricsPort={port}",
                    "-a=seaweedfs-admin:8888", "-b=seaweedfs-backup-copy:8888",
                    "-isActivePassive", f"-a.path={path}", f"-b.path={path}",
                    "-a.filerProxy", "-b.filerProxy"]
        containers = {c["name"]: c["command"] for c in self.pod(SYNC)["containers"]}
        self.assertEqual(containers, {
            "filer-sync": command("/buckets/beluga-postgres-backups", 9327),
            "filer-sync-beluga-manager-db-backups": command("/buckets/beluga-manager-db-backups", 9328),
        })
        strategy = self.on[SYNC]["spec"]["strategy"]
        self.assertEqual(self.on[SYNC]["spec"]["replicas"], 1)
        self.assertEqual(strategy, {"type": "RollingUpdate", "rollingUpdate": {"maxSurge": 0, "maxUnavailable": 1}})

    def test_copy_reuses_the_primary_sync_init_containers(self):
        primary = self.on[("StatefulSet", "seaweedfs")]["spec"]["template"]["spec"]["initContainers"]
        shared = [c for c in primary if c["name"].startswith("sync-data-")]
        self.assertEqual([c["name"] for c in shared], ["sync-data-dir", "sync-data-files"])
        self.assertEqual(self.pod(COPY)["initContainers"], shared)

    def test_network_is_limited_to_the_follower_and_the_filers(self):
        egress = self.on[("NetworkPolicy", "seaweedfs-backup-sync-egress")]["spec"]
        self.assertEqual(egress["policyTypes"], ["Egress"])
        self.assertEqual(egress["egress"], [{
            "to": [{"podSelector": {"matchLabels": {"app": "seaweedfs"}}},
                   {"podSelector": {"matchLabels": {"app": "seaweedfs-backup-copy"}}}],
            "ports": FILER_PORTS,
        }])
        only_follower = [{"from": [{"podSelector": {"matchLabels": {"app": "seaweedfs-backup-sync"}}}],
                          "ports": FILER_PORTS}]
        for name, app in (("seaweedfs-backup-sync-ingress", "seaweedfs"),
                          ("seaweedfs-backup-copy-ingress", "seaweedfs-backup-copy")):
            policy = self.on[("NetworkPolicy", name)]["spec"]
            self.assertEqual(policy["podSelector"], {"matchLabels": {"app": app}})
            self.assertEqual(policy["policyTypes"], ["Ingress"])
            self.assertEqual(policy["ingress"], only_follower)

    def test_follower_metrics_are_reachable_only_by_victoria_metrics(self):
        # D-ALERT-33: each filer.sync container (one per followed path) serves its sync offset gauge on
        # metricsPort + i (the containers share the pod network), through one Service, to VictoriaMetrics only.
        ports = {c["name"]: c["ports"] for c in self.pod(SYNC)["containers"]}
        self.assertEqual(ports, {
            "filer-sync": [{"containerPort": 9327, "name": "metrics"}],
            "filer-sync-beluga-manager-db-backups": [{"containerPort": 9328, "name": "metrics-1"}],
        })
        service = self.on[("Service", "seaweedfs-backup-sync-metrics")]["spec"]
        self.assertEqual(service["selector"], {"app": "seaweedfs-backup-sync"})
        self.assertEqual(service["ports"], [
            {"name": "metrics", "port": 9327, "targetPort": 9327, "protocol": "TCP"},
            {"name": "metrics-1", "port": 9328, "targetPort": 9328, "protocol": "TCP"},
        ])
        policy = self.on[("NetworkPolicy", "seaweedfs-backup-sync-metrics-ingress")]["spec"]
        self.assertEqual(policy["podSelector"], {"matchLabels": {"app": "seaweedfs-backup-sync"}})
        self.assertEqual(policy["ingress"], [{
            "from": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "platform-system"}},
                      "podSelector": {"matchLabels": {"app": "victoria-metrics"}}}],
            "ports": [{"protocol": "TCP", "port": 9327}, {"protocol": "TCP", "port": 9328}],
        }])

    def test_metrics_ports_follow_the_path_list(self):
        # Without extra paths there is one container, one port; a third path gets metricsPort + 2.
        single = objects("--set", "seaweedfs.backupCopy.extraPaths=null")
        spec = single[SYNC]["spec"]["template"]["spec"]
        self.assertEqual([c["ports"] for c in spec["containers"]], [[{"containerPort": 9327, "name": "metrics"}]])
        self.assertEqual([p["port"] for p in single[("Service", "seaweedfs-backup-sync-metrics")]["spec"]["ports"]],
                         [9327])
        three = objects("--set", "seaweedfs.backupCopy.extraPaths={/buckets/beluga-manager-db-backups,/buckets/extra-one}")
        commands = [c["command"][2] for c in three[SYNC]["spec"]["template"]["spec"]["containers"]]
        self.assertEqual(commands, ["-metricsPort=9327", "-metricsPort=9328", "-metricsPort=9329"])

    def test_containers_are_hardened(self):
        for key in (COPY, SYNC):
            spec = self.pod(key)
            self.assertIs(spec["securityContext"]["runAsNonRoot"], True)
            self.assertIs(spec["automountServiceAccountToken"], False)
            for container in spec["containers"]:
                context = container["securityContext"]
                self.assertIs(context["readOnlyRootFilesystem"], True)
                self.assertIs(context["allowPrivilegeEscalation"], False)
                self.assertEqual(context["capabilities"], {"drop": ["ALL"]})
                self.assertIn("ephemeral-storage", container["resources"]["limits"])
                self.assertIn("memory", container["resources"]["limits"])

    def test_disabling_removes_everything_and_keeps_the_primary(self):
        self.assertFalse(NEW & set(self.off))
        for key in (("StatefulSet", "seaweedfs"), ("Service", "seaweedfs-admin"),
                    ("NetworkPolicy", "seaweedfs-data-plane-restrict")):
            self.assertEqual(self.on[key], self.off[key])

    def test_invalid_path_fails_the_render(self):
        for path in ("/buckets/beluga-postgres-backups/", "/buckets", "/buckets/a/b", "/topics/x"):
            with self.subTest(path=path):
                out = render("--set", f"seaweedfs.backupCopy.path={path}")
                self.assertNotEqual(out.returncode, 0)
                self.assertIn("seaweedfs.backupCopy.path", out.stderr)

    def test_invalid_extra_paths_fail_the_render(self):
        for value in ("{/buckets/a/b}", "{/buckets/beluga-postgres-backups}", "{/buckets/xyz,/buckets/xyz}"):
            with self.subTest(value=value):
                out = render("--set", f"seaweedfs.backupCopy.extraPaths={value}")
                self.assertNotEqual(out.returncode, 0)
                self.assertIn("seaweedfs.backupCopy.extraPaths", out.stderr)


if __name__ == "__main__":
    unittest.main()
