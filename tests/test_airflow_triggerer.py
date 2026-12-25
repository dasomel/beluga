#!/usr/bin/env python3
"""D-AIRFLOW-MEM-2: the Airflow triggerer is off by default, and no shipped DAG may need it while it is off.

A task that defers without a running triggerer hangs until its trigger timeout, if it has one, and a deadline's
AsyncCallback never runs. The scan follows the chart default, so it stops applying once that is true. The DAG scan is static: it finds the ways a DAG file can
ask for deferral by name; an operator that defers by its own default is not seen.
"""
import os
import re
import subprocess
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "gitops/charts/beluga-data"
DEFERS = re.compile(r"""deferrable["']?\]?\s*[=:](?!\s*False\b)|\.defer\(|start_from_trigger|\btriggers\b|BaseTrigger"""
                    r"""|AsyncCallback|AssetWatcher|\w+(?:Sensor|Operator)Async\b""")


def airflow_container(*extra: str) -> dict:
    out = subprocess.run(["helm", "template", "t", str(CHART), *extra], capture_output=True, text=True, check=True,
                         env={"PATH": os.environ["PATH"], "KUBECONFIG": os.devnull}).stdout
    for doc in yaml.safe_load_all(out):
        if doc and doc.get("kind") == "Deployment" and doc["metadata"]["name"] == "airflow-webserver":
            return next(c for c in doc["spec"]["template"]["spec"]["containers"] if c["name"] == "airflow")
    raise AssertionError("airflow container not rendered")


def started(container: dict) -> list[str]:
    script = "\n".join(container.get("command", []) + container.get("args", []))
    return re.findall(r"^airflow (\S+) &$", script, re.M)


class AirflowTriggererTests(unittest.TestCase):
    def test_off_starts_everything_but_the_triggerer(self):
        self.assertEqual(started(airflow_container("--set", "airflow.triggererEnabled=false")), ["scheduler", "dag-processor", "api-server"])

    def test_escape_hatch_starts_it(self):
        self.assertEqual(started(airflow_container("--set", "airflow.triggererEnabled=true")),
                         ["scheduler", "dag-processor", "triggerer", "api-server"])

    def test_no_dag_defers_while_it_is_off(self):
        if "triggerer" in started(airflow_container()):
            self.skipTest("the chart default starts the triggerer; DAGs may defer")
        self.assertNotIn("DEFAULT_DEFERRABLE", str(airflow_container().get("env")))
        dags = sorted((CHART / "files/dags").glob("*.py"))
        self.assertGreaterEqual(len(dags), 3, "DAG files moved: this scan no longer covers them")
        for dag in dags:
            self.assertIsNone(DEFERS.search(dag.read_text(encoding="utf-8")), f"{dag.name} defers: set "
                              "airflow.triggererEnabled to true")

    def test_scan_sees_each_form(self):
        for text in ("X(deferrable=True)", "X(deferrable = FLAG)", '{"deferrable": True}', "self.defer(trigger=t)",
                     "from airflow.triggers.base import BaseTrigger", "from airflow.providers.x.triggers.pod import P",
                     "DateTimeSensorAsync(task_id='a')", "{'deferrable': True}", 'args["deferrable"] = True',
                     "start_from_trigger = True", "from airflow.providers.standard.triggers import temporal",
                     "DeadlineAlert(callback=AsyncCallback(f))", "AssetWatcher(name='w', trigger=t)"):
            self.assertIsNotNone(DEFERS.search(text), text)
        for text in ("X(deferrable=False)", "X(deferrable = False)", "{'deferrable': False}", "trigger_rule='all_done'"):
            self.assertIsNone(DEFERS.search(text), text)


if __name__ == "__main__":
    unittest.main()
