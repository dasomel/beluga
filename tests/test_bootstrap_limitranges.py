#!/usr/bin/env python3
"""D-ES-LR-2 (#408): the bootstrap applies the chart LimitRanges before any operator pod exists.

A LimitRange only defaults containers at admission, and the Strimzi and Flink operators are
installed by the bootstrap before ArgoCD syncs the charts. Offline checks, no cluster:
1. the pre-apply block sits after namespace creation and before the first operator install;
2. it renders the charts' own template (single source), and that template yields exactly the
   nine chart-owned namespaces with only the 32Mi/1Gi ephemeral-storage defaults.
"""
import os
import subprocess
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
BOOTSTRAP = (ROOT / "scripts/gitops/01-argocd-bootstrap.sh").read_text()
TEMPLATE = "templates/00-ephemeral-limitranges.yaml"
NAMESPACES = {"platform-system", "iam", "database", "storage", "streaming", "lakehouse",
              "analytics", "orchestration", "governance"}


class BootstrapLimitRangeTest(unittest.TestCase):
    def test_pre_apply_runs_between_namespaces_and_operators(self):
        namespaces = BOOTSTRAP.index("for ns in platform-system iam database storage streaming")
        pre_apply = BOOTSTRAP.index(f"--show-only {TEMPLATE}")
        operators = min(BOOTSTRAP.index(marker) for marker in (
            "cnpg-1.30.0.yaml", "strimzi-cluster-operator-", "helm upgrade --install flink-kubernetes-operator"))
        self.assertLess(namespaces, pre_apply)
        self.assertLess(pre_apply, operators)
        self.assertIn("for chart in beluga-platform beluga-data; do", BOOTSTRAP)

    def test_template_renders_only_storage_defaults_for_chart_namespaces(self):
        seen = set()
        for chart in ("beluga-platform", "beluga-data"):
            out = subprocess.check_output(
                ["helm", "template", chart, str(ROOT / "gitops/charts" / chart), "--show-only", TEMPLATE],
                text=True, env={**os.environ, "KUBECONFIG": os.devnull})
            for doc in filter(None, yaml.safe_load_all(out)):
                self.assertEqual(doc["kind"], "LimitRange")
                self.assertEqual(doc["spec"]["limits"], [{
                    "type": "Container",
                    "default": {"ephemeral-storage": "1Gi"},
                    "defaultRequest": {"ephemeral-storage": "32Mi"},
                }])
                seen.add(doc["metadata"]["namespace"])
        self.assertEqual(seen, NAMESPACES)


if __name__ == "__main__":
    unittest.main()
