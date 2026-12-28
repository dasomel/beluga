#!/usr/bin/env python3
"""D-ALERT-39 (#47): the CNPG certificate expiry push script, its CronJob render and the CNPG/Strimzi expiry rules.
No cluster is contacted. The rule behaviour test needs the vmalert-tool of the pinned vmalert release
(VMALERT_TOOL=/path or on PATH) and is skipped without it, like tests/test_cnpg_backup_alerts.py."""
import datetime as dt
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "gitops/charts/beluga-platform"
SPEC = importlib.util.spec_from_file_location("push", CHART / "files/cnpg-cert-expiry/push.py")
push = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(push)
VALUE = "2027-03-27 22:41:49 +0000 UTC"
EPOCH = int(dt.datetime(2027, 3, 27, 22, 41, 49, tzinfo=dt.timezone.utc).timestamp())


def cluster(expirations):
    return {"status": {"certificates": {"expirations": expirations}}}


class ParseTests(unittest.TestCase):
    def test_exposition_covers_every_certificate_of_every_cluster(self):
        body = push.exposition(lambda namespace, name: cluster({f"{name}-server": VALUE, f"{name}-ca": VALUE}))
        lines = body.splitlines()
        self.assertEqual(len(lines), 4)
        self.assertEqual(lines[0], 'beluga_cnpg_certificate_not_after_timestamp_seconds{job="cnpg-cert-expiry",'
                                   f'namespace="database",cluster="postgres-main",certificate="postgres-main-ca"}} {EPOCH}')
        self.assertIn('namespace="platform-system",cluster="manager-db",certificate="manager-db-server"', body)
        self.assertTrue(body.endswith("\n"))

    def test_empty_or_unreadable_maps_fail(self):
        for bad in ({}, {"status": {}}, cluster({}), cluster(None), cluster({"a": None}), cluster({"a": ""}),
                    cluster({"a": "2027-03-27T22:41:49Z"}), cluster({"a": "2027-03-27 22:41:49 +0900 KST"}),
                    cluster({"a": "2027-13-27 22:41:49 +0000 UTC"}), cluster({'a"} 1': VALUE}),
                    cluster({"ok": VALUE, "bad": "soon"})):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                push.expirations(bad, "x/y")

    def test_one_bad_cluster_pushes_nothing(self):
        reads = {"postgres-main": cluster({"a": VALUE}), "manager-db": cluster({})}
        with mock.patch.dict(os.environ, {"VM_URL": "http://vm"}), \
                mock.patch.object(push, "read_cluster", lambda namespace, name: reads[name]), \
                mock.patch.object(push, "push") as sent:
            with self.assertRaises(ValueError):
                push.main()
        sent.assert_not_called()

    def test_retry_is_bounded_and_reraises(self):
        calls = []

        def fail():
            calls.append(1)
            raise OSError("down")

        with self.assertRaises(OSError):
            push.retry(fail, attempts=3, wait=0)
        self.assertEqual(len(calls), 3)


class RenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        out = subprocess.check_output(["helm", "template", "beluga-platform", str(CHART)], text=True,
                                      env={**os.environ, "KUBECONFIG": os.devnull})
        cls.docs = [d for d in yaml.safe_load_all(out) if d]

    def test_rbac_is_get_on_exactly_the_two_clusters(self):
        bindings = [d for d in self.docs if d["kind"] in ("RoleBinding", "ClusterRoleBinding")
                    and any(s.get("name") == "cnpg-cert-expiry" for s in d.get("subjects", []))]
        self.assertEqual({(d["kind"], d["metadata"]["namespace"]) for d in bindings},
                         {("RoleBinding", "database"), ("RoleBinding", "platform-system")})
        roles = {d["metadata"]["namespace"]: d["rules"] for d in self.docs
                 if d["kind"] == "Role" and d["metadata"]["name"] == "cnpg-cert-expiry-reader"}
        self.assertEqual(roles, {namespace: [{"apiGroups": ["postgresql.cnpg.io"], "resources": ["clusters"],
                                              "resourceNames": [name], "verbs": ["get"]}]
                                 for namespace, name in push.CLUSTERS})

    def test_configmap_carries_the_tested_script(self):
        data = next(d for d in self.docs if d["kind"] == "ConfigMap"
                    and d["metadata"]["name"] == "cnpg-cert-expiry")["data"]
        self.assertEqual(data["push.py"].rstrip(), (CHART / "files/cnpg-cert-expiry/push.py").read_text().rstrip())

TOOL = os.environ.get("VMALERT_TOOL") or shutil.which("vmalert-tool")
# vmalert-tool starts its clock at 2000-01-01T00:00:00Z; notAfter values are written relative to that.
BASE = 946684800
DAY = 86400
CLUSTER_LABELS = {namespace: f'job="cnpg-cert-expiry",namespace="{namespace}",cluster="{name}"'
                  for namespace, name in push.CLUSTERS}


def pushed(namespace, days, hours=8):
    """One sample per hour, as the CronJob pushes it."""
    name = dict(push.CLUSTERS)[namespace]
    return {"series": f'{push.METRIC}{{{CLUSTER_LABELS[namespace]},certificate="{name}-server"}}',
            "values": " ".join([f"{BASE + days * DAY} _x59"] * hours)}


def kafka_ca(kind, days, minutes=120):
    return {"series": 'strimzi_certificate_expiration_timestamp_ms{job="strimzi-operator",cluster="beluga-kafka",'
                      f'kind="Kafka",namespace="streaming",resource_namespace="streaming",type="{kind}"}}',
            "values": f"{(BASE + days * DAY) * 1000}x{minutes}"}


def expected(labels):
    return {"exp_labels": {"alertgroup": "certificates", "severity": "warning", **labels}}


def check(alert, minute, *alerts):
    return {"groupname": "certificates", "alertname": alert, "eval_time": f"{minute}m",
            "exp_alerts": [expected(a) for a in alerts]}


def case(name, series, *checks):
    return {"name": name, "interval": "1m", "input_series": series, "alert_rule_test": list(checks)}


PG = {"namespace": "database", "cluster": "postgres-main"}
MDB = {"namespace": "platform-system", "cluster": "manager-db"}
PG_PUSHED = {**PG, "job": "cnpg-cert-expiry"}
MDB_PUSHED = {**MDB, "job": "cnpg-cert-expiry"}
CA = {"job": "strimzi-operator", "cluster": "beluga-kafka"}


def ca_labels(kind):
    return {**CA, "kind": "Kafka", "namespace": "streaming", "resource_namespace": "streaming", "type": kind}


CASES = [
    case("healthy, renewal window and hourly gaps stay quiet",
         [pushed("database", 7), pushed("platform-system", 60), kafka_ca("cluster-ca", 30, 500),
          kafka_ca("client-ca", 300, 500)],
         *(check(alert, minute) for minute in (100, 410) for alert in
           ("CNPGCertificateExpiringSoon", "CNPGCertificateExpiryStale", "StrimziCACertificateExpiringSoon",
            "StrimziCACertificateMetricsMissing"))),
    case("CNPG certificate under 5 days",
         [pushed("database", 4), pushed("platform-system", 60)],
         check("CNPGCertificateExpiringSoon", 20),
         check("CNPGCertificateExpiringSoon", 100, {**PG_PUSHED, "certificate": "postgres-main-server"})),
    case("CronJob stops: stale after the 3h window and 90m", [pushed("database", 60, 2), pushed("platform-system", 60)],
         check("CNPGCertificateExpiryStale", 200), check("CNPGCertificateExpiryStale", 360, PG_PUSHED)),
    case("never pushed", [],
         check("CNPGCertificateExpiryStale", 80), check("CNPGCertificateExpiryStale", 100, PG_PUSHED, MDB_PUSHED),
         check("StrimziCACertificateMetricsMissing", 40, {**CA, "type": "cluster-ca"}, {**CA, "type": "client-ca"})),
    case("Kafka CA under 14 days", [kafka_ca("cluster-ca", 13), kafka_ca("client-ca", 15)],
         check("StrimziCACertificateExpiringSoon", 20),
         check("StrimziCACertificateExpiringSoon", 40, ca_labels("cluster-ca"))),
    case("one Kafka CA gauge missing", [kafka_ca("cluster-ca", 300)],
         check("StrimziCACertificateMetricsMissing", 40, {**CA, "type": "client-ca"})),
]


@unittest.skipUnless(TOOL, "vmalert-tool not available (set VMALERT_TOOL); behaviour not evaluated")
class CertificateExpiryRuleTests(unittest.TestCase):
    def test_rules_fire_and_stay_quiet(self):
        rules = yaml.safe_load((CHART / "files/observability/rules/certificates.yml").read_text())
        for group in rules["groups"]:
            for rule in group["rules"]:
                del rule["annotations"]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "certificates.yml").write_text(yaml.safe_dump(rules))
            (path / "certificates.test.yml").write_text(yaml.safe_dump(
                {"rule_files": ["certificates.yml"], "evaluation_interval": "1m", "tests": CASES}))
            result = subprocess.run([TOOL, "unittest", f"--files={path / 'certificates.test.yml'}"],
                                    cwd=path, capture_output=True, text=True, timeout=600)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
