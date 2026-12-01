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
"""
import os
import re
import subprocess
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "gitops/charts/beluga-data"
SCRIPT = (ROOT / "tests/34-postgres-restore-verify.sh").read_text(encoding="utf-8")


def render(*args):
    out = subprocess.check_output(["helm", "template", "beluga-data", str(CHART), *args], text=True,
                                  env={**os.environ, "KUBECONFIG": os.devnull})
    return [d for d in yaml.safe_load_all(out) if d]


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
        # The drill never names postgres-main as anything but the read-only source.
        for line in SCRIPT.splitlines():
            if "postgres-main" in line:
                self.assertRegex(line, r"^SOURCE=postgres-main$|^#")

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


if __name__ == "__main__":
    unittest.main()
