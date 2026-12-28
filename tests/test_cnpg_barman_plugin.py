#!/usr/bin/env python3
"""D-BCP-1..3 (#5): static checks for the CNPG Barman Cloud Plugin and the manager-db backups.

1. Install (D-BCP-1): the bootstrap installs the plugin after the CNPG rollout and before the
   beluga-platform apply, from a SHA-256-locked upstream manifest; the overlay pins the plugin and the
   injected sidecar by digest (the sidecar Secret decodes to exactly that reference), bounds the plugin
   pod and keeps it off the control-plane node by preference.
2. manager-db (D-BCP-2): ObjectStore + spec.plugins (WAL archiver) + ScheduledBackup with method plugin,
   at a different time than postgres-main; credentials from a Secret, never rendered; disabling the value
   removes all three. Own bucket and own bucket-scoped SeaweedFS identity; manager-db pods reach S3 only
   (not the unauthenticated filer port).
3. postgres-main (D-BCP-3): migrated to the plugin with the same destination, credentials, retention and
   server name as the in-tree configuration it replaces, so the existing archive stays one catalogue;
   ObjectStore before the Cluster; in-tree spec.backup gone; ScheduledBackup with method plugin; the
   off-node copy still follows the same bucket; its pods (sidecar included) still reach S3.
"""
import base64
import json
import os
import re
import subprocess
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
PLATFORM = ROOT / "gitops/charts/beluga-platform"
DATA = ROOT / "gitops/charts/beluga-data"
OVERLAY = ROOT / "scripts/gitops/barman-cloud-plugin"
BOOTSTRAP = (ROOT / "scripts/gitops/01-argocd-bootstrap.sh").read_text(encoding="utf-8")
LIB = (ROOT / "scripts/common/barman-cloud-plugin.sh").read_text(encoding="utf-8")
INSTALLER = (ROOT / "scripts/gitops/install-barman-cloud-plugin.sh").read_text(encoding="utf-8")
LOCK = (ROOT / "configs/upstream-artifacts.sha256").read_text(encoding="utf-8")

PLUGIN = "barman-cloud.cloudnative-pg.io"
BUCKET = "beluga-manager-db-backups"
IDENTITY = "manager-db-backup-service"
DIGEST = re.compile(r"^ghcr\.io/cloudnative-pg/(plugin-barman-cloud(?:-sidecar)?):(v[0-9.]+)@sha256:[0-9a-f]{64}$")


def render(chart, *args):
    out = subprocess.check_output(["helm", "template", chart.name, str(chart), *args], text=True,
                                  env={**os.environ, "KUBECONFIG": os.devnull})
    return [d for d in yaml.safe_load_all(out) if d]


def one(docs, kind, name):
    found = [d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name]
    if len(found) != 1:
        raise AssertionError(f"expected one {kind}/{name}, found {len(found)}")
    return found[0]


def version():
    m = re.search(r'^BARMAN_CLOUD_PLUGIN_VERSION="(v[0-9.]+)"$', LIB, re.M)
    if not m:
        raise AssertionError("BARMAN_CLOUD_PLUGIN_VERSION not found")
    return m.group(1)


class InstallTest(unittest.TestCase):
    def test_manifest_is_locked(self):
        url = f"https://github.com/cloudnative-pg/plugin-barman-cloud/releases/download/{version()}/manifest.yaml"
        self.assertRegex(LOCK, rf"(?m)^[0-9a-f]{{64}}  {re.escape(url)}$")
        self.assertIn("fetch_verified", LIB)
        self.assertIn("releases/download/${BARMAN_CLOUD_PLUGIN_VERSION}/manifest.yaml", LIB)

    def test_images_pinned_by_digest(self):
        dep = yaml.safe_load((OVERLAY / "plugin-deployment.yaml").read_text(encoding="utf-8"))
        (container,) = dep["spec"]["template"]["spec"]["containers"]
        m = DIGEST.match(container["image"])
        self.assertTrue(m, container["image"])
        self.assertEqual(m.groups(), ("plugin-barman-cloud", version()))
        sidecar = yaml.safe_load((OVERLAY / "sidecar-image.yaml").read_text(encoding="utf-8"))
        ref = base64.b64decode(sidecar["data"]["SIDECAR_IMAGE"]).decode()
        m = DIGEST.match(ref)
        self.assertTrue(m, ref)
        self.assertEqual(m.groups(), ("plugin-barman-cloud-sidecar", version()))
        # The readable copy in the comment must match the encoded value.
        self.assertIn(ref, (OVERLAY / "sidecar-image.yaml").read_text(encoding="utf-8"))

    def test_plugin_pod_bounded_and_off_control_plane(self):
        dep = yaml.safe_load((OVERLAY / "plugin-deployment.yaml").read_text(encoding="utf-8"))
        spec = dep["spec"]["template"]["spec"]
        res = spec["containers"][0]["resources"]
        for key in ("memory", "ephemeral-storage"):
            self.assertIn(key, res["requests"])
            self.assertIn(key, res["limits"])
        (pref,) = spec["affinity"]["nodeAffinity"]["preferredDuringSchedulingIgnoredDuringExecution"]
        self.assertEqual(pref["preference"]["matchExpressions"],
                         [{"key": "node-role.kubernetes.io/control-plane", "operator": "DoesNotExist"}])

    def test_kustomization_patches_the_upstream_manifest(self):
        k = yaml.safe_load((OVERLAY / "kustomization.yaml").read_text(encoding="utf-8"))
        self.assertEqual(k["resources"], ["manifest.yaml"])
        self.assertEqual(sorted(p["path"] for p in k["patches"]), ["plugin-deployment.yaml", "sidecar-image.yaml"])
        self.assertFalse((OVERLAY / "manifest.yaml").exists(), "upstream manifest must be fetched, not vendored")

    def test_bootstrap_order(self):
        cnpg = BOOTSTRAP.index("kubectl rollout status deployment/cnpg-controller-manager")
        install = BOOTSTRAP.index("\ninstall_barman_cloud_plugin\n")
        platform = BOOTSTRAP.index('helm template beluga-platform "${BELUGA_ROOT}/gitops/charts/beluga-platform"')
        cert_manager = BOOTSTRAP.index("rollout status deployment/cert-manager-webhook")
        self.assertLess(cert_manager, install)
        self.assertLess(cnpg, install)
        self.assertLess(install, platform)
        self.assertIn('source "${SCRIPT_DIR}/../common/barman-cloud-plugin.sh"', BOOTSTRAP)

    def test_standalone_installer_refuses_default_kubeconfig(self):
        self.assertRegex(INSTALLER, r'if \[\[ -z "\$\{KUBECONFIG:-\}" \]\]; then\n[^\n]*\n\s*exit 2')
        self.assertIn("install_barman_cloud_plugin", INSTALLER)

    def test_credentials_created_on_both_paths(self):
        only = BOOTSTRAP[BOOTSTRAP.index('if [[ "${1:-}" == "--manager-db-secrets-only" ]]'):]
        only = only[:only.index("exit 0")]
        self.assertIn("ensure_manager_db_backup_secrets", only)
        main = BOOTSTRAP[BOOTSTRAP.index('kubectl create secret generic seaweedfs-s3-credentials -n storage'):]
        self.assertIn("--from-file=manager-db-backup-access-key=", main)
        self.assertIn("\nensure_manager_db_backup_secrets\n", main)
        fn = BOOTSTRAP[BOOTSTRAP.index("ensure_manager_db_backup_secrets() {"):]
        fn = fn[:fn.index("\n}\n")]
        self.assertIn("--patch-file /dev/stdin", fn)
        self.assertNotIn("--from-literal", fn)


class ManagerDbBackupTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.platform = render(PLATFORM)
        cls.data = render(DATA)
        cls.values = yaml.safe_load((PLATFORM / "values.yaml").read_text(encoding="utf-8"))["managerDb"]["backup"]

    def test_object_store(self):
        store = one(self.platform, "ObjectStore", "manager-db-backups")
        self.assertEqual(store["apiVersion"], "barmancloud.cnpg.io/v1")
        self.assertEqual(store["metadata"]["namespace"], "platform-system")
        conf = store["spec"]["configuration"]
        self.assertEqual(conf["destinationPath"], f"s3://{BUCKET}/")
        self.assertEqual(conf["endpointURL"], "http://seaweedfs-s3.storage.svc.cluster.local:8333")
        self.assertNotIn("serverName", conf)
        for field in ("accessKeyId", "secretAccessKey"):
            self.assertEqual(conf["s3Credentials"][field]["name"], "manager-db-backup-s3-credential")
        self.assertEqual(conf["wal"]["compression"], "gzip")
        self.assertRegex(store["spec"]["retentionPolicy"], r"^[1-9][0-9]*[dwm]$")
        res = store["spec"]["instanceSidecarConfiguration"]["resources"]
        self.assertIn("memory", res["limits"])
        self.assertIn("ephemeral-storage", res["limits"])
        self.assertLess(int(store["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"]),
                        int(one(self.platform, "Cluster", "manager-db")["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"]))

    def test_cluster_uses_plugin_as_wal_archiver(self):
        spec = one(self.platform, "Cluster", "manager-db")["spec"]
        self.assertNotIn("backup", spec, "in-tree barmanObjectStore must not be used for manager-db")
        # enabled is spelled out: CNPG defaults it, and leaving it out keeps ArgoCD OutOfSync (D-BCP-5).
        self.assertEqual(spec["plugins"], [{"name": PLUGIN, "enabled": True, "isWALArchiver": True,
                                            "parameters": {"barmanObjectName": "manager-db-backups"}}])

    def test_scheduled_backup(self):
        sb = one(self.platform, "ScheduledBackup", "manager-db-backup")
        self.assertEqual(sb["spec"]["cluster"], {"name": "manager-db"})
        self.assertEqual(sb["spec"]["method"], "plugin")
        self.assertEqual(sb["spec"]["pluginConfiguration"], {"name": PLUGIN})
        self.assertEqual(sb["spec"]["backupOwnerReference"], "self")
        main = one(self.data, "ScheduledBackup", "postgres-main-backup")["spec"]["schedule"]
        self.assertNotEqual(sb["spec"]["schedule"].split()[:3], main.split()[:3],
                            "manager-db and postgres-main base backups must not start at the same time")

    def test_bootstrap_leaves_the_first_backup_to_argocd(self):
        """D-BCP-7: an immediate backup before the bucket exists fails and is not retried until the next daily run."""
        for chart, flag, name in ((PLATFORM, "managerDb.backup.scheduled=false", "manager-db-backup"),
                                  (DATA, "cnpg.scheduledBackup=false", "postgres-main-backup")):
            full, boot = render(chart), render(chart, "--set", flag)
            self.assertTrue(one(full, "ScheduledBackup", name)["spec"]["immediate"])
            self.assertEqual([d for d in full if d not in boot], [one(full, "ScheduledBackup", name)])
            self.assertEqual([d for d in boot if d not in full], [])
        lines = BOOTSTRAP.splitlines()  # whole lines, so a commented-out step does not count
        order = [lines.index(s) for s in (
            "PLATFORM_EXTRA_VALUES+=(--set managerDb.backup.scheduled=false)",
            "DATA_PROFILE_VALUES+=(--set cnpg.scheduledBackup=false)",
            'helm template beluga-platform "${BELUGA_ROOT}/gitops/charts/beluga-platform" \\',
            'helm template beluga-data "${BELUGA_ROOT}/gitops/charts/beluga-data" \\',
            "wait_job_complete storage postgres-backup-bucket 300 \\",
            'log_info "Applying App-of-Apps root manifest..."')]
        self.assertEqual([n for n, s in enumerate(lines) if s.lstrip().startswith("DATA_PROFILE_VALUES=(") and n > order[1]],
                         [], "a later reassignment would drop the flag")
        self.assertEqual(order, sorted(order))

    def test_no_secret_rendered(self):
        for d in self.platform:
            self.assertFalse(d["kind"] == "Secret" and d["metadata"]["name"] == "manager-db-backup-s3-credential")

    def test_disable_removes_everything(self):
        docs = render(PLATFORM, "--set", "managerDb.backup.enabled=false")
        self.assertFalse([d for d in docs if d["kind"] in ("ObjectStore", "ScheduledBackup")])
        self.assertNotIn("plugins", one(docs, "Cluster", "manager-db")["spec"])

    def test_identity_is_bucket_scoped(self):
        cm = one(self.data, "ConfigMap", "seaweedfs-s3-identities-template")
        idents = {i["name"]: i for i in json.loads(cm["data"]["identities.json"])["identities"]}
        self.assertEqual(sorted(idents[IDENTITY]["actions"]),
                         sorted(f"{a}:{BUCKET}" for a in ("Read", "Write", "List", "Tagging")))
        for name, ident in idents.items():
            if name not in (IDENTITY, "postgres-backup-provisioner"):
                self.assertFalse([a for a in ident["actions"] if a.endswith(f":{BUCKET}")], name)
        self.assertNotIn("Admin:beluga-lake", idents["postgres-backup-provisioner"]["actions"])
        self.assertIn(f"Admin:{BUCKET}", idents["postgres-backup-provisioner"]["actions"])
        sts = one(self.data, "StatefulSet", "seaweedfs")
        init = next(c for c in sts["spec"]["template"]["spec"]["initContainers"]
                    if "__MANAGER_DB_BACKUP_ACCESS_KEY__" in " ".join(c.get("command", []) + c.get("args", [])))
        keys = {e["valueFrom"]["secretKeyRef"]["key"] for e in init["env"] if "valueFrom" in e}
        self.assertTrue({"manager-db-backup-access-key", "manager-db-backup-secret-key"} <= keys)

    def test_bucket_hook_creates_both_buckets(self):
        job = one(self.data, "Job", "postgres-backup-bucket")
        script = job["spec"]["template"]["spec"]["containers"][0]["args"][0]
        # D-AIRFLOW-RLOG-1: the same hook may create further buckets after these two (airflow-logs).
        self.assertRegex(script, rf"for b in beluga-postgres-backups {BUCKET}( [a-z0-9-]+)*; do")

    def test_manager_db_reaches_s3_only(self):
        pol = one(self.data, "NetworkPolicy", "seaweedfs-data-plane-restrict")
        rules = [r for r in pol["spec"]["ingress"]
                 if any(f.get("podSelector", {}).get("matchLabels", {}).get("cnpg.io/cluster") == "manager-db"
                        for f in r["from"])]
        self.assertEqual(len(rules), 1)
        (rule,) = rules
        self.assertEqual(rule["from"], [{
            "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "platform-system"}},
            "podSelector": {"matchLabels": {"cnpg.io/cluster": "manager-db"}},
        }])
        self.assertEqual(rule["ports"], [{"protocol": "TCP", "port": 8333}])


class PostgresMainPluginTest(unittest.TestCase):
    """D-BCP-3: the values the in-tree spec.backup.barmanObjectStore had before the migration (main
    at 51b16cd). They must carry over unchanged, or the plugin writes a second catalogue."""
    IN_TREE = {
        "destinationPath": "s3://beluga-postgres-backups/",
        "endpointURL": "http://seaweedfs-s3.storage.svc.cluster.local:8333",
        "s3Credentials": {
            "accessKeyId": {"name": "postgres-backup-s3-credential", "key": "access-key"},
            "secretAccessKey": {"name": "postgres-backup-s3-credential", "key": "secret-key"},
        },
        "wal": {"compression": "gzip"},
        "data": {"compression": "gzip"},
    }

    @classmethod
    def setUpClass(cls):
        cls.data = render(DATA)
        cls.platform = render(PLATFORM)
        cls.values = yaml.safe_load((DATA / "values.yaml").read_text(encoding="utf-8"))

    def test_object_store_is_the_in_tree_configuration(self):
        store = one(self.data, "ObjectStore", "postgres-main-backups")
        self.assertEqual(store["apiVersion"], "barmancloud.cnpg.io/v1")
        self.assertEqual(store["metadata"]["namespace"], "database")
        self.assertEqual(store["spec"]["configuration"], self.IN_TREE)
        self.assertEqual(store["spec"]["retentionPolicy"], "30d")
        res = store["spec"]["instanceSidecarConfiguration"]["resources"]
        for key in ("memory", "ephemeral-storage"):
            self.assertIn(key, res["requests"])
            self.assertIn(key, res["limits"])
        cluster = one(self.data, "Cluster", "postgres-main")
        wave = lambda d: int(d["metadata"].get("annotations", {}).get("argocd.argoproj.io/sync-wave", "0"))
        self.assertLess(wave(store), wave(cluster))

    def test_cluster_uses_plugin_with_the_same_server_name(self):
        spec = one(self.data, "Cluster", "postgres-main")["spec"]
        self.assertNotIn("backup", spec, "in-tree barmanObjectStore and the plugin cannot both archive")
        self.assertEqual(spec["plugins"], [{"name": PLUGIN, "enabled": True, "isWALArchiver": True,
                                            "parameters": {"barmanObjectName": "postgres-main-backups",
                                                           "serverName": "postgres-main"}}])

    def test_scheduled_backup(self):
        sb = one(self.data, "ScheduledBackup", "postgres-main-backup")["spec"]
        self.assertEqual(sb["method"], "plugin")
        self.assertEqual(sb["pluginConfiguration"], {"name": PLUGIN})
        self.assertEqual(sb["cluster"], {"name": "postgres-main"})
        self.assertEqual(sb["backupOwnerReference"], "self")
        self.assertEqual(sb["schedule"], "0 0 2 * * *")

    def test_buckets_stay_separate_and_copy_path_unchanged(self):
        main = one(self.data, "ObjectStore", "postgres-main-backups")["spec"]["configuration"]
        mdb = one(self.platform, "ObjectStore", "manager-db-backups")["spec"]["configuration"]
        self.assertNotEqual(main["destinationPath"], mdb["destinationPath"])
        self.assertNotEqual(main["s3Credentials"], mdb["s3Credentials"])
        bucket = main["destinationPath"][len("s3://"):].strip("/")
        self.assertEqual(self.values["seaweedfs"]["backupCopy"]["path"], f"/buckets/{bucket}")

    def test_postgres_main_pods_still_reach_s3(self):
        # The sidecar runs in the instance pod, so it carries the same cnpg.io/cluster label.
        pol = one(self.data, "NetworkPolicy", "seaweedfs-data-plane-restrict")
        allowed = [r for r in pol["spec"]["ingress"]
                   if any(f.get("namespaceSelector", {}).get("matchLabels", {}).get("kubernetes.io/metadata.name") == "database"
                          and f.get("podSelector", {}).get("matchLabels", {}).get("cnpg.io/cluster") == "postgres-main"
                          for f in r["from"])]
        self.assertTrue(any({"protocol": "TCP", "port": 8333} in r["ports"] for r in allowed))
        # D-NP-DB-1 (#125): database is default-deny, so the sidecar's own egress must name S3 and the API server.
        egress = one(self.data, "NetworkPolicy", "postgres-main-egress")["spec"]
        self.assertEqual(egress["podSelector"], {"matchLabels": {"cnpg.io/cluster": "postgres-main"}})
        self.assertTrue(any(
            any(t.get("namespaceSelector", {}).get("matchLabels", {}).get("kubernetes.io/metadata.name") == "storage"
                and t.get("podSelector", {}).get("matchLabels", {}).get("app") == "seaweedfs" for t in r["to"])
            and {"protocol": "TCP", "port": 8333} in r["ports"] for r in egress["egress"]),
            "postgres-main-egress must allow the sidecar to reach SeaweedFS S3")
        api = one(self.data, "CiliumNetworkPolicy", "postgres-main-kube-apiserver-egress")["spec"]
        self.assertEqual(api["endpointSelector"], {"matchLabels": {"cnpg.io/cluster": "postgres-main"}})
        self.assertEqual(api["egress"][0]["toEntities"], ["kube-apiserver"])


if __name__ == "__main__":
    unittest.main()
