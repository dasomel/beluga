#!/usr/bin/env python3
"""D-ALERT-34: the internal portal (Beluga Manager) Alertmanager receiver.

Offline render checks, no cluster and no delivery:
1. on by default since the Manager image with the intake is pinned (main 2f3ed0d); off renders nothing of it;
2. on: one webhook receiver reading URL and bearer token from files of the bootstrap Secret, Watchdog routed only
   to the portal every 10m, every other alert to the portal with `continue: true`, egress to manager-domain-api:8787
   only, the Manager mounting the token key only, and an ingress policy admitting Alertmanager pods only;
3. on together with the external receiver (D-ALERT-32): both receivers, portal routes first;
4. bad names fail the render, and the wiring contract rejects drift (URL inline, url key on the Manager, a wider
   ingress, a missing egress rule).
"""
import copy
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ci"))
from alerting_rule_contract import PORTAL_EGRESS, expected_alertmanager_config, validate_receiver_wiring  # noqa: E402

CHART = ROOT / "gitops/charts/beluga-platform"
VALUES = yaml.safe_load((CHART / "values.yaml").read_text())["observability"]["alertmanager"]
PREFIX = "observability.alertmanager."
ON = ["--set", PREFIX + "portal.enabled=true"]
OFF = ["--set", PREFIX + "portal.enabled=false"]
SINK = [{"to": [{"podSelector": {"matchLabels": {"app": "alert-sink"}}}], "ports": [{"protocol": "TCP", "port": 8080}]}]


def render(*flags):
    return subprocess.run(["helm", "template", "beluga-platform", str(CHART), *flags], capture_output=True,
                          text=True, env={**os.environ, "KUBECONFIG": os.devnull})


def docs_of(result):
    return [d for d in yaml.safe_load_all(result.stdout) if d]


def find(docs, kind, name):
    return next(d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name)


def am_config(docs):
    return yaml.safe_load(find(docs, "ConfigMap", "alertmanager-config")["data"]["alertmanager.yml"])


def values(**portal):
    v = copy.deepcopy(VALUES)
    v["portal"].update({"enabled": True, **portal})
    return v


class PortalReceiverTest(unittest.TestCase):
    def test_on_by_default_and_off_renders_nothing_of_the_portal(self):
        self.assertIs(VALUES["portal"]["enabled"], True)
        self.assertEqual(VALUES["portal"]["secretName"], "alertmanager-portal-receiver")
        default, on = render(), render(*ON)
        self.assertEqual(default.returncode, 0, default.stderr)
        self.assertEqual(default.stdout, on.stdout)
        result = render(*OFF)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("alertmanager-portal", result.stdout)
        self.assertNotIn("ALERT_INTAKE_TOKEN_FILE", result.stdout)
        self.assertNotIn("manager-alert-intake-ingress", result.stdout)
        validate_receiver_wiring(docs_of(result), values(enabled=False))

    def test_on_renders_receiver_routes_secrets_and_network(self):
        result = render(*ON)
        self.assertEqual(result.returncode, 0, result.stderr)
        docs = docs_of(result)
        config = am_config(docs)
        self.assertEqual(config, expected_alertmanager_config(values()))
        self.assertEqual(config["receivers"][-1], {"name": "manager-portal", "webhook_configs": [{
            "url_file": "/etc/alertmanager-portal/url", "send_resolved": True, "max_alerts": 100,
            "http_config": {"authorization": {"type": "Bearer", "credentials_file": "/etc/alertmanager-portal/token"}}}]})
        self.assertEqual(config["route"]["receiver"], "null")
        self.assertEqual(config["route"]["routes"], [
            {"matchers": ['alertname="Watchdog"'], "receiver": "manager-portal",
             "group_wait": "10s", "group_interval": "5m", "repeat_interval": "10m"},
            {"receiver": "manager-portal", "continue": True},
        ])
        validate_receiver_wiring(docs, values())
        egress = find(docs, "NetworkPolicy", "alertmanager-egress")["spec"]["egress"]
        self.assertEqual(egress[1:], [PORTAL_EGRESS])
        # Only Alertmanager, the Manager and the network policies change; no Secret is rendered by the chart.
        default_docs = docs_of(render(*OFF))
        self.assertEqual(len(docs), len(default_docs) + 1)
        self.assertFalse(any(d["kind"] == "Secret" and "portal" in d["metadata"]["name"] for d in docs))
        key = lambda d: (d["kind"], d["metadata"].get("namespace", ""), d["metadata"]["name"])  # noqa: E731
        before = {key(d): d for d in default_docs}
        changed = sorted(key(d)[::2] for d in docs if before.get(key(d)) != d)
        self.assertEqual(changed, [("ConfigMap", "alertmanager-config"), ("Deployment", "alertmanager"),
                                   ("Deployment", "manager-domain-api"), ("NetworkPolicy", "alertmanager-egress"),
                                   ("NetworkPolicy", "manager-alert-intake-ingress")])

    def test_on_with_the_external_receiver_keeps_both(self):
        result = render(*ON, "--set", PREFIX + "receiver.enabled=true",
                        "--set", PREFIX + "receiver.secretName=alertmanager-receiver",
                        "--set-json", PREFIX + "extraEgress=" + json.dumps(SINK))
        self.assertEqual(result.returncode, 0, result.stderr)
        docs = docs_of(result)
        v = values()
        v["receiver"].update({"enabled": True, "secretName": "alertmanager-receiver"})
        v["extraEgress"] = SINK
        config = am_config(docs)
        self.assertEqual(config, expected_alertmanager_config(v))
        self.assertEqual([r["name"] for r in config["receivers"]], ["null", "notify", "manager-portal"])
        self.assertEqual([r.get("receiver") for r in config["route"]["routes"]],
                         ["manager-portal", "manager-portal", "null", "notify", "notify"])
        validate_receiver_wiring(docs, v)
        self.assertEqual(find(docs, "NetworkPolicy", "alertmanager-egress")["spec"]["egress"][1:], [PORTAL_EGRESS, *SINK])

    def test_bad_values_fail_the_render(self):
        cases = {
            "portal.name must match": [*ON, "--set", PREFIX + "portal.name=Bad_Name"],
            "portal.name collides": [*ON, "--set-string", PREFIX + "portal.name=null"],
            "portal.secretName must be a non-empty string": [*ON, "--set", PREFIX + "portal.secretName="],
        }
        for message, flags in cases.items():
            with self.subTest(message=message):
                result = render(*flags)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)

    def test_wiring_contract_rejects_drift(self):
        docs = docs_of(render(*ON))
        v = values()
        mutations = {
            "inline url": lambda d: find(d, "ConfigMap", "alertmanager-config")["data"].update({"alertmanager.yml": find(
                d, "ConfigMap", "alertmanager-config")["data"]["alertmanager.yml"].replace(
                "url_file: /etc/alertmanager-portal/url", "url: http://manager-domain-api:8787/x")}),
            "url key on the Manager": lambda d: next(x for x in find(d, "Deployment", "manager-domain-api")["spec"]["template"][
                "spec"]["volumes"] if x["name"] == "alert-intake")["secret"]["items"].append({"key": "url", "path": "url"}),
            "wider intake ingress": lambda d: find(d, "NetworkPolicy", "manager-alert-intake-ingress")["spec"]["ingress"][0][
                "from"].append({"namespaceSelector": {}}),
            "missing egress": lambda d: find(d, "NetworkPolicy", "alertmanager-egress")["spec"]["egress"].pop(1),
            "required Secret": lambda d: next(x for x in find(d, "Deployment", "alertmanager")["spec"]["template"]["spec"][
                "volumes"] if x["name"] == "portal")["secret"].pop("optional"),
            "token env": lambda d: find(d, "Deployment", "manager-domain-api")["spec"]["template"]["spec"]["containers"][0][
                "env"].pop(),
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                bad = copy.deepcopy(docs)
                mutate(bad)
                with self.assertRaises((ValueError, StopIteration)):
                    validate_receiver_wiring(bad, v)
        with self.assertRaises(ValueError):
            validate_receiver_wiring(docs, values(enabled=False))  # rendered on although values say off


class PortalBootstrapTest(unittest.TestCase):
    """The bootstrap creates the Secret both pods read, idempotently and without printing it."""

    BOOTSTRAP = (ROOT / "scripts/gitops/01-argocd-bootstrap.sh").read_text()

    def test_secret_shape_and_url_match_the_chart_and_the_manager_route(self):
        body = self.BOOTSTRAP[self.BOOTSTRAP.index("ensure_alert_receiver_secret() {"):]
        body = body[:body.index("\n}\n")]
        self.assertIn("name: alertmanager-portal-receiver", body)
        self.assertIn("namespace: platform-system", body)
        self.assertIn('url: "${ALERT_PORTAL_URL}"', body)
        self.assertIn('token: "${token}"', body)
        self.assertIn("kubectl apply -f - >/dev/null", body)  # apply output is not shown either
        self.assertNotRegex(body, r"\b(echo|printf|log_\w+)\b")  # the token is never printed
        self.assertIn("ensure_cred alertmanager-portal-token", body)
        service = next(d for d in docs_of(render()) if d["kind"] == "Service" and d["metadata"]["name"] == "manager-domain-api")
        port = service["spec"]["ports"][0]["port"]
        route = (ROOT / "manager/packages/domain-api/src/routes/alerts.ts").read_text()
        self.assertIn('ALERT_INTAKE_PATH = "/api/v1/alerts/alertmanager"', route)
        self.assertIn(f'ALERT_PORTAL_URL="http://manager-domain-api.platform-system.svc.cluster.local:{port}'
                      '/api/v1/alerts/alertmanager"', self.BOOTSTRAP)
        self.assertEqual(VALUES["portal"]["secretName"], "alertmanager-portal-receiver")

    def test_secrets_only_flag_exits_before_any_install_and_full_bootstrap_calls_it(self):
        flag = self.BOOTSTRAP.index('if [[ "${1:-}" == "--alert-receiver-secrets-only" ]]')
        self.assertLess(flag, self.BOOTSTRAP.index("Bootstrapping ArgoCD"))
        only = self.BOOTSTRAP[flag:self.BOOTSTRAP.index("\nfi\n", flag)]
        self.assertIn("ensure_alert_receiver_secret", only)
        self.assertIn("exit 0", only)
        self.assertIn("beluga-credentials", only)
        self.assertRegex(self.BOOTSTRAP[self.BOOTSTRAP.index("Bootstrapping ArgoCD"):], r"\nensure_alert_receiver_secret\n")


if __name__ == "__main__":
    unittest.main()
