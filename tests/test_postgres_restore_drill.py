#!/usr/bin/env python3
"""D-DR-1 (#5): static checks for the PostgreSQL restore drill (tests/34-postgres-restore-verify.sh).

1. The chart renders exactly one additive SeaweedFS ingress allowance for the drill: S3 port only,
   from the drill namespace and cluster label taken from `cnpg.restoreDrill`, and nothing when
   `cnpg.restoreDrill.enabled=false`.
2. The drill's names are not the production ones, and the script reads them from the chart values.
3. The script is opt-in (RESTORE_DRILL=1) and safe by construction: it refuses an existing
   namespace, guards node memory, keeps
   the restore target off the control-plane node, never declares a `backup` section, and always
   cleans up through an EXIT trap.
4. D-BCP-6: the restore target is built from the source as declared. For a Barman Cloud Plugin
   source (postgres-main after D-BCP-3, manager-db) it gets a drill-namespace ObjectStore copy and
   recovers through externalClusters[].plugin with the source's server name; for an in-tree source
   (a D-BCP-3 rollback) through externalClusters[].barmanObjectStore. Never a `plugins` entry or
   retention on the copy, so the drill cannot archive or prune. Sources are limited to the two
   backed-up clusters.
"""
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "gitops/charts/beluga-data"
PLATFORM = ROOT / "gitops/charts/beluga-platform"
SCRIPT = (ROOT / "tests/34-postgres-restore-verify.sh").read_text(encoding="utf-8")


def render(*args, chart=CHART):
    out = subprocess.check_output(["helm", "template", chart.name, str(chart), *args], text=True,
                                  env={**os.environ, "KUBECONFIG": os.devnull})
    return [d for d in yaml.safe_load_all(out) if d]


def heredoc(start):
    """The python program of the script's heredoc that follows `start`."""
    body = SCRIPT[SCRIPT.index(start):]
    body = body[body.index("<<'PY'\n") + len("<<'PY'\n"):]
    return body[:body.index("\nPY\n")]


def run_heredoc(start, *docs_and_args):
    with tempfile.TemporaryDirectory() as tmp:
        args = []
        for i, item in enumerate(docs_and_args):
            if isinstance(item, dict):
                path = Path(tmp) / f"{i}.json"
                path.write_text(json.dumps(item), encoding="utf-8")
                args.append(str(path))
            else:
                args.append(item)
        return subprocess.run(["python3", "-c", heredoc(start), *args], capture_output=True, text=True)


def one(docs, kind, name):
    (found,) = [d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name]
    return found


def drill_policies(docs):
    return [d for d in docs if d["kind"] == "NetworkPolicy" and d["metadata"]["name"] == "seaweedfs-restore-drill-ingress"]


class RestoreDrillTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        values = yaml.safe_load((CHART / "values.yaml").read_text(encoding="utf-8"))
        cls.drill = values["cnpg"]["restoreDrill"]
        cls.docs = render()

    def test_names_are_not_production(self):
        self.assertIs(self.drill["enabled"], True)
        self.assertNotEqual(self.drill["namespace"], "database")
        self.assertNotEqual(self.drill["clusterName"], "postgres-main")

    def test_ingress_allowance_is_narrow(self):
        (policy,) = drill_policies(self.docs)
        self.assertEqual(policy["metadata"]["namespace"], "storage")
        self.assertEqual(policy["spec"]["podSelector"], {"matchLabels": {"app": "seaweedfs"}})
        self.assertEqual(policy["spec"]["policyTypes"], ["Ingress"])
        (rule,) = policy["spec"]["ingress"]
        self.assertEqual(rule["from"], [{
            "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": self.drill["namespace"]}},
            "podSelector": {"matchLabels": {"cnpg.io/cluster": self.drill["clusterName"]}},
        }])
        self.assertEqual(rule["ports"], [{"protocol": "TCP", "port": 8333}])

    def test_disabling_removes_the_allowance(self):
        self.assertEqual(drill_policies(render("--set", "cnpg.restoreDrill.enabled=false")), [])

    def test_script_reads_names_from_values_and_refuses_production(self):
        self.assertIn("restoreDrill:", SCRIPT)
        self.assertIn("/^    namespace:/", SCRIPT)
        self.assertIn("/^    clusterName:/", SCRIPT)
        self.assertIn('"${DRILL_NS}" == "${SOURCE_NS}" || "${DRILL}" == "${SOURCE}"', SCRIPT)
        self.assertIn('get namespace "${DRILL_NS}"', SCRIPT)
        # The drill never names a production cluster as anything but the read-only source, and
        # accepts only the two backed-up clusters as sources.
        allowed = (r'^#|^SOURCE_REF="\$\{RESTORE_SOURCE:-database/postgres-main\}"$'
                   r'|^  database/postgres-main\|platform-system/manager-db\) ;;$'
                   r'|^  \*\) log_error "RESTORE_SOURCE must be database/postgres-main or platform-system/manager-db')
        for line in SCRIPT.splitlines():
            if "postgres-main" in line or "manager-db" in line:
                self.assertRegex(line, allowed)

    def test_script_is_opt_in_and_keeps_no_applied_copy_of_the_secret(self):
        self.assertIn("# LIVE ONLY, mutating: explicit opt-in (RESTORE_DRILL=1)", SCRIPT)
        gate = SCRIPT.index('if [[ "${RESTORE_DRILL:-}" != "1" ]]; then')
        self.assertLess(gate, SCRIPT.index("kubectl --kubeconfig"))
        self.assertIn("exit 0\nfi", SCRIPT[gate:gate + 200])
        self.assertIn("kubectl --request-timeout=30s create -f - >/dev/null", SCRIPT)
        self.assertNotIn("apply -f - >/dev/null", SCRIPT)

    def test_script_safety_guards(self):
        self.assertIn("trap cleanup EXIT", SCRIPT)
        self.assertIn('delete namespace "${DRILL_NS}"', SCRIPT)
        self.assertIn("MAX_NODE_MEM_PERCENT", SCRIPT)
        self.assertIn('"node-role.kubernetes.io/control-plane", "operator": "DoesNotExist"', SCRIPT)
        self.assertIn('"bootstrap": {"recovery": {"source": "origin"}}', SCRIPT)
        self.assertNotRegex(SCRIPT, re.compile(r'"backup"\s*:'))
        self.assertNotRegex(SCRIPT, re.compile(r'"plugins"\s*:'))
        self.assertNotRegex(SCRIPT, re.compile(r'"retentionPolicy"\s*:'))
        # The plugin sidecar is injected during recovery and the pod is recreated without it: wait for
        # that before READY_TS, so psql never hits the replaced pod and RTO includes the restart.
        wait = SCRIPT.index("*plugin-barman-cloud*")
        self.assertLess(SCRIPT.index('[[ "${phase}" == "Cluster in healthy state" ]] && break'), wait)
        self.assertLess(wait, SCRIPT.index('READY_TS="$(date +%s)"'))
        # The manifest is built before the namespace exists, so a source it cannot read leaves nothing.
        self.assertLess(SCRIPT.index('> "${CHECK_DIR}/drill.json" <<\'PY\''), SCRIPT.index('create namespace "${DRILL_NS}"'))

    def test_wal_distance_tolerates_non_segment_names_and_a_switch(self):
        # A timeline history file (00000002.history) must not reach the hex cast: only a name that
        # starts with a 24-hex segment is used, otherwise the distance is unknown (-1).
        self.assertIn("where last_archived_wal ~ '^[0-9A-F]{24}'", SCRIPT)
        self.assertIn("left(last_archived_wal, 24)", SCRIPT)
        self.assertIn(", -1)\"", SCRIPT)
        self.assertIn("if (( BEHIND < 0 )); then", SCRIPT)
        # Read once more before judging, since 2 can appear just after a segment switch.
        self.assertRegex(SCRIPT, re.compile(r'if \(\( BEHIND > 1 \)\); then\n  sleep 15\n  BEHIND="\$\(wal_segments_behind\)"'))
        # The judged threshold stays at one segment.
        self.assertIn('if (( BEHIND > 1 )); then\n  log_error "WAL archiving is', SCRIPT)

    def test_missing_table_list_has_no_early_exit_pipe(self):
        # `| head` under pipefail can SIGPIPE the writer; the list is cut by awk, which reads it all.
        self.assertIn("| awk 'NR<=5' | tr", SCRIPT)
        self.assertNotIn("| head -5", SCRIPT)



class DrillManifestTest(unittest.TestCase):
    """D-BCP-6: run the script's own manifest builder against the rendered sources."""
    START = '> "${CHECK_DIR}/drill.json" <<\'PY\''
    PLUGIN = "barman-cloud.cloudnative-pg.io"

    @classmethod
    def setUpClass(cls):
        cls.data = render()
        cls.platform = render(chart=PLATFORM)

    def build(self, cluster, store):
        res = run_heredoc(self.START, cluster, store, "beluga-restore-drill", "restore-drill")
        self.assertEqual(res.returncode, 0, res.stderr)
        return json.loads(res.stdout)

    def check_plugin_source(self, cluster, store, server, secret):
        out = self.build(cluster, store)
        self.assertEqual(out["secrets"], [secret])
        copy, drill = out["items"]
        self.assertEqual((copy["kind"], copy["metadata"]["namespace"]), ("ObjectStore", "beluga-restore-drill"))
        expected = json.loads(json.dumps(store["spec"]["configuration"]))
        expected["wal"]["maxParallel"] = 4
        self.assertEqual(copy["spec"]["configuration"], expected)
        self.assertNotIn("retentionPolicy", copy["spec"])
        self.assertEqual(copy["spec"]["instanceSidecarConfiguration"]["resources"],
                         store["spec"]["instanceSidecarConfiguration"]["resources"])
        spec = drill["spec"]
        self.assertNotIn("plugins", spec)
        self.assertNotIn("backup", spec)
        self.assertEqual(spec["externalClusters"], [{"name": "origin", "plugin": {"name": self.PLUGIN, "parameters": {
            "barmanObjectName": copy["metadata"]["name"], "serverName": server}}}])
        self.assertEqual(spec["bootstrap"], {"recovery": {"source": "origin"}})

    def test_postgres_main_plugin_source(self):
        self.check_plugin_source(one(self.data, "Cluster", "postgres-main"),
                                 one(self.data, "ObjectStore", "postgres-main-backups"),
                                 "postgres-main", "postgres-backup-s3-credential")

    def test_manager_db_plugin_source(self):
        # T8: the same drill restores manager-db's audit database.
        self.check_plugin_source(one(self.platform, "Cluster", "manager-db"),
                                 one(self.platform, "ObjectStore", "manager-db-backups"),
                                 "manager-db", "manager-db-backup-s3-credential")

    def test_endpoint_ca_secret_is_copied(self):
        store = json.loads(json.dumps(one(self.data, "ObjectStore", "postgres-main-backups")))
        store["spec"]["configuration"]["endpointCA"] = {"name": "s3-ca", "key": "ca.crt"}
        out = self.build(one(self.data, "Cluster", "postgres-main"), store)
        self.assertEqual(out["secrets"], ["postgres-backup-s3-credential", "s3-ca"])

    def test_in_tree_source_still_restores(self):
        # A D-BCP-3 rollback brings spec.backup.barmanObjectStore back; the drill must follow it.
        cluster = json.loads(json.dumps(one(self.data, "Cluster", "postgres-main")))
        store = one(self.data, "ObjectStore", "postgres-main-backups")
        del cluster["spec"]["plugins"]
        cluster["spec"]["backup"] = {"barmanObjectStore": store["spec"]["configuration"], "retentionPolicy": "30d"}
        out = self.build(cluster, {})
        (drill,) = out["items"]
        (origin,) = drill["spec"]["externalClusters"]
        self.assertEqual(origin["barmanObjectStore"]["serverName"], "postgres-main")
        self.assertEqual(origin["barmanObjectStore"]["destinationPath"], "s3://beluga-postgres-backups/")
        self.assertEqual(out["secrets"], ["postgres-backup-s3-credential"])

    def test_mechanism_detection(self):
        start = 'STORE_NAME="$(python3 - "${CHECK_DIR}/source.json" <<\'PY\''
        main = one(self.data, "Cluster", "postgres-main")
        res = run_heredoc(start, main)
        self.assertEqual((res.returncode, res.stdout.strip()), (0, "postgres-main-backups"))
        bare = json.loads(json.dumps(main))
        del bare["spec"]["plugins"]
        self.assertNotEqual(run_heredoc(start, bare).returncode, 0)
        bare["spec"]["backup"] = {"barmanObjectStore": {"destinationPath": "s3://x/"}}
        self.assertEqual(run_heredoc(start, bare).stdout.strip(), "-")


class MemoryGuardTest(unittest.TestCase):
    """The node memory guard counts only nodes the restore instance can land on (not the control plane)."""

    def run_guard(self, workers, top):
        prog = re.search(r"awk -v max=\"\$\{MEM_MAX\}\" '([^']*)'", SCRIPT)
        self.assertIsNotNone(prog, "guard awk program not found")
        with tempfile.TemporaryDirectory() as d:
            w, t = Path(d, "workers"), Path(d, "top")
            w.write_text("".join(n + "\n" for n in workers))
            t.write_text(top)
            return subprocess.run(["awk", "-v", "max=80", prog.group(1), str(w), str(t)],
                                  capture_output=True, text=True).returncode

    TOP = ("master-1 455m 22% 3631Mi 119%\n"
           "worker-1 726m 18% 6459Mi 64%\n"
           "worker-2 1112m 27% 7715Mi 76%\n")

    # Exit status 0 lets the drill start; anything else (including an awk error) refuses it: `if ! awk ...`.
    def test_guard_refuses_on_any_non_zero_exit(self):
        self.assertIn("if ! awk -v max=", SCRIPT)

    def test_control_plane_above_100_percent_does_not_block(self):
        self.assertEqual(self.run_guard(["worker-1", "worker-2"], self.TOP), 0)

    def test_busy_worker_blocks(self):
        top = self.TOP.replace("7715Mi 76%", "8715Mi 86%")
        self.assertEqual(self.run_guard(["worker-1", "worker-2"], top), 1)

    def test_missing_worker_metric_blocks(self):
        top = self.TOP.replace("worker-2 1112m 27% 7715Mi 76%\n", "")
        self.assertEqual(self.run_guard(["worker-1", "worker-2"], top), 1)

    def test_unknown_or_truncated_metric_blocks(self):
        # kubectl top prints <unknown> (and exits 0) while metrics-server has no sample for a node.
        unknown = self.TOP.replace("worker-2 1112m 27% 7715Mi 76%", "worker-2 <unknown> <unknown> <unknown> <unknown>")
        self.assertEqual(self.run_guard(["worker-1", "worker-2"], unknown), 1)
        truncated = self.TOP.replace("worker-2 1112m 27% 7715Mi 76%", "worker-2 1112m 27%")
        self.assertEqual(self.run_guard(["worker-1", "worker-2"], truncated), 1)

    def test_empty_worker_list_blocks(self):
        self.assertEqual(self.run_guard([], self.TOP), 1)

    def test_guard_selects_non_control_plane_nodes_and_requires_one(self):
        self.assertIn("-l '!node-role.kubernetes.io/control-plane'", SCRIPT)
        self.assertIn('[[ ! -s "${CHECK_DIR}/workers" ]]', SCRIPT)


if __name__ == "__main__":
    unittest.main()
