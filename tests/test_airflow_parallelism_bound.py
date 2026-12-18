#!/usr/bin/env python3
"""#704: the Airflow LocalExecutor worker pool must be bounded (default parallelism 32 pre-forks 32 workers).

Renders the beluga-data chart and requires AIRFLOW__CORE__PARALLELISM on the airflow container to be a small
positive integer, so the single container cannot grow towards its memory limit by spawning workers.
"""
import subprocess
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
MAX_PARALLELISM = 8


def airflow_env(*extra: str) -> dict:
    out = subprocess.run(["helm", "template", "t", str(ROOT / "gitops/charts/beluga-data"), *extra],
                         capture_output=True, text=True, check=True, env={"PATH": __import__("os").environ["PATH"], "KUBECONFIG": "/dev/null"}).stdout
    for doc in yaml.safe_load_all(out):
        if doc and doc.get("kind") == "Deployment" and doc["metadata"]["name"] == "airflow-webserver":
            return {e["name"]: e.get("value") for c in doc["spec"]["template"]["spec"]["containers"] for e in c.get("env", [])}
    raise AssertionError("airflow-webserver Deployment not rendered")


class AirflowParallelismBound(unittest.TestCase):
    def test_default_is_bounded(self):
        value = airflow_env().get("AIRFLOW__CORE__PARALLELISM")
        self.assertIsNotNone(value, "AIRFLOW__CORE__PARALLELISM is not set; Airflow defaults to 32 workers")
        self.assertTrue(1 <= int(value) <= MAX_PARALLELISM, value)

    def test_value_override_is_honoured(self):
        self.assertEqual(airflow_env("--set", "airflow.parallelism=6")["AIRFLOW__CORE__PARALLELISM"], "6")


if __name__ == "__main__":
    unittest.main()
