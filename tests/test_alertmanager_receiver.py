#!/usr/bin/env python3
"""D-ALERT-32: the Alertmanager notification receiver is off by default and fail-closed.

Offline render checks, no cluster and no notification delivery:
1. disabled (default) renders exactly `alertmanager.config`, no extra volume and DNS-only egress;
2. enabled adds one receiver that reads its URL from a Secret file, routes critical/warning to it,
   keeps Watchdog on the default receiver, and opens only the egress rules given in values;
3. enabling it without a Secret reference, without an egress rule, or with a bad type/name fails.

The internal portal receiver (D-ALERT-34) is on by default; these checks render with it off so they isolate this
receiver. Both together are covered in test_alertmanager_portal_receiver.py.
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
from alerting_rule_contract import expected_alertmanager_config, validate_receiver_wiring  # noqa: E402

CHART = ROOT / "gitops/charts/beluga-platform"
VALUES = yaml.safe_load((CHART / "values.yaml").read_text())["observability"]["alertmanager"]
VALUES["portal"]["enabled"] = False  # matches PORTAL_OFF below
SINK = [{"to": [{"podSelector": {"matchLabels": {"app": "alert-sink"}}}],
         "ports": [{"protocol": "TCP", "port": 8080}]}]
PREFIX = "observability.alertmanager."
ENABLE = ["--set", PREFIX + "receiver.enabled=true",
          "--set", PREFIX + "receiver.secretName=alertmanager-receiver",
          "--set-json", PREFIX + "extraEgress=" + json.dumps(SINK)]


PORTAL_OFF = ["--set", "observability.alertmanager.portal.enabled=false"]


def render(*flags):
    return subprocess.run(["helm", "template", "beluga-platform", str(CHART), *PORTAL_OFF, *flags], capture_output=True,
                          text=True, env={**os.environ, "KUBECONFIG": os.devnull})


def docs_of(result):
    return [d for d in yaml.safe_load_all(result.stdout) if d]


def find(docs, kind, name):
    return next(d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name)


def alertmanager_config(docs):
    return yaml.safe_load(find(docs, "ConfigMap", "alertmanager-config")["data"]["alertmanager.yml"])


def checksum(docs):
    return find(docs, "Deployment", "alertmanager")["spec"]["template"]["metadata"]["annotations"]["checksum/config"]


def enabled_values(**receiver):
    values = copy.deepcopy(VALUES)
    values["receiver"].update({"enabled": True, "secretName": "alertmanager-receiver", **receiver})
    values["extraEgress"] = SINK
    return values


class AlertmanagerReceiverTest(unittest.TestCase):
    def test_default_is_off_and_renders_only_the_values_config(self):
        self.assertIs(VALUES["receiver"]["enabled"], False)
        self.assertEqual(VALUES["receiver"]["secretName"], "")
        self.assertEqual(VALUES["extraEgress"], [])
        default = render()
        self.assertEqual(default.returncode, 0, default.stderr)
        explicit = render("--set", PREFIX + "receiver.enabled=false")
        self.assertEqual(default.stdout, explicit.stdout)
        docs = docs_of(default)
        text = find(docs, "ConfigMap", "alertmanager-config")["data"]["alertmanager.yml"]
        config = yaml.safe_load(text)
        self.assertEqual(config, VALUES["config"])
        self.assertEqual(config["receivers"], [{"name": "null"}])
        self.assertNotIn("routes", config["route"])
        self.assertNotIn("_file", text)
        validate_receiver_wiring(docs, VALUES)
        egress = find(docs, "NetworkPolicy", "alertmanager-egress")["spec"]["egress"]
        self.assertEqual(len(egress), 1)
        self.assertEqual([p["port"] for p in egress[0]["ports"]], [53, 53])

    def test_enabled_webhook_reads_the_url_from_a_secret_file(self):
        result = render(*ENABLE)
        self.assertEqual(result.returncode, 0, result.stderr)
        docs = docs_of(result)
        values = enabled_values()
        config = alertmanager_config(docs)
        self.assertEqual(config, expected_alertmanager_config(values))
        self.assertEqual(config["receivers"][-1], {"name": "notify", "webhook_configs": [
            {"send_resolved": True, "url_file": "/etc/alertmanager-receiver/url"}]})
        self.assertEqual(config["route"]["receiver"], "null")
        self.assertEqual(config["route"]["routes"], [
            {"matchers": ['alertname="Watchdog"'], "receiver": "null"},
            {"matchers": ['severity="critical"'], "receiver": "notify", "group_wait": "10s", "repeat_interval": "1h"},
            {"matchers": ['severity="warning"'], "receiver": "notify"},
        ])
        self.assertEqual(config["inhibit_rules"], VALUES["config"]["inhibit_rules"])
        validate_receiver_wiring(docs, values)
        self.assertEqual(find(docs, "NetworkPolicy", "alertmanager-egress")["spec"]["egress"][1:], SINK)
        default_docs = docs_of(render())
        self.assertNotEqual(checksum(docs), checksum(default_docs))
        # Nothing but the Alertmanager config, pod and egress policy changes, and no Secret is rendered.
        self.assertEqual(len(docs), len(default_docs))
        changed = sorted((a["kind"], a["metadata"]["name"]) for a, b in zip(docs, default_docs) if a != b)
        self.assertEqual(changed, [("ConfigMap", "alertmanager-config"), ("Deployment", "alertmanager"),
                                   ("NetworkPolicy", "alertmanager-egress")])

    def test_enabled_slack_uses_api_url_file(self):
        result = render(*ENABLE, "--set", PREFIX + "receiver.type=slack",
                        "--set", PREFIX + "receiver.slackChannel=#ops")
        self.assertEqual(result.returncode, 0, result.stderr)
        docs = docs_of(result)
        values = enabled_values(type="slack", slackChannel="#ops")
        config = alertmanager_config(docs)
        self.assertEqual(config, expected_alertmanager_config(values))
        self.assertEqual(config["receivers"][-1]["slack_configs"], [
            {"send_resolved": True, "api_url_file": "/etc/alertmanager-receiver/url", "channel": "#ops"}])
        validate_receiver_wiring(docs, values)

    def test_enabling_without_secret_egress_or_valid_shape_fails_the_render(self):
        cases = {
            "requires secretName": ["--set", PREFIX + "receiver.enabled=true"],
            "requires secretName and secretKey": [*ENABLE, "--set", PREFIX + "receiver.secretKey="],
            "requires observability.alertmanager.extraEgress": [
                "--set", PREFIX + "receiver.enabled=true",
                "--set", PREFIX + "receiver.secretName=alertmanager-receiver"],
            "type must be webhook or slack": [*ENABLE, "--set", PREFIX + "receiver.type=email"],
            "collides with a receiver": [*ENABLE, "--set-string", PREFIX + "receiver.name=null"],
            "name must match": [*ENABLE, "--set", PREFIX + "receiver.name=Bad_Name"],
            "secretName and secretKey must be strings": [*ENABLE, "--set", PREFIX + "receiver.secretName=123"],
            "sendResolved must be a boolean": [*ENABLE, "--set-string", PREFIX + "receiver.sendResolved=yes"],
            "criticalGroupWait must be a duration": [*ENABLE, "--set-string", PREFIX + "receiver.criticalGroupWait="],
            "criticalRepeatInterval must be a duration": [
                *ENABLE, "--set-string", PREFIX + "receiver.criticalRepeatInterval=soon"],
        }
        for message, flags in cases.items():
            with self.subTest(message=message):
                result = render(*flags)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
        for rule in ({}, {"to": SINK[0]["to"]}, {"ports": SINK[0]["ports"]}, {"to": [], "ports": SINK[0]["ports"]}):
            with self.subTest(rule=rule):
                result = render(*ENABLE[:4], "--set-json", PREFIX + "extraEgress=" + json.dumps([SINK[0], rule]))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("need non-empty `to` and `ports`", result.stderr)

    def test_wiring_contract_rejects_an_inline_url_or_an_unexpected_mount(self):
        values = enabled_values()
        docs = docs_of(render(*ENABLE))
        inline = copy.deepcopy(docs)
        data = find(inline, "ConfigMap", "alertmanager-config")["data"]
        data["alertmanager.yml"] = data["alertmanager.yml"].replace(
            "url_file: /etc/alertmanager-receiver/url", "url: https://hooks.invalid/x")
        with self.assertRaises(ValueError):
            validate_receiver_wiring(inline, values)
        whole = copy.deepcopy(docs)
        volumes = find(whole, "Deployment", "alertmanager")["spec"]["template"]["spec"]["volumes"]
        next(v for v in volumes if v["name"] == "receiver")["secret"].pop("items")
        with self.assertRaises(ValueError):
            validate_receiver_wiring(whole, values)
        with self.assertRaises(ValueError):
            validate_receiver_wiring(docs, VALUES)  # mounted although values say disabled
        opened = copy.deepcopy(docs_of(render()))
        find(opened, "NetworkPolicy", "alertmanager-egress")["spec"]["egress"].append(SINK[0])
        with self.assertRaises(ValueError):
            validate_receiver_wiring(opened, VALUES)
        for egress in ([], [{}], [SINK[0], {"to": SINK[0]["to"]}], [{"ports": SINK[0]["ports"]}]):
            with self.subTest(egress=egress), self.assertRaises(ValueError):
                expected_alertmanager_config({**values, "extraEgress": egress})
        for field, bad in (("sendResolved", "yes"), ("criticalGroupWait", ""), ("criticalRepeatInterval", "soon"),
                           ("criticalRepeatInterval", 3600), ("secretName", 123)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                expected_alertmanager_config(enabled_values(**{field: bad}))

    def test_disabled_keeps_accepting_any_extra_egress_and_quotes_the_secret_reference(self):
        # The stricter rule shape applies only while the receiver is enabled (existing value sets keep working).
        loose = render("--set-json", PREFIX + "extraEgress=" + json.dumps([{"ports": SINK[0]["ports"]}]))
        self.assertEqual(loose.returncode, 0, loose.stderr)
        quoted = render(*ENABLE, "--set-string", PREFIX + "receiver.secretKey=true")
        self.assertEqual(quoted.returncode, 0, quoted.stderr)
        volumes = find(docs_of(quoted), "Deployment", "alertmanager")["spec"]["template"]["spec"]["volumes"]
        self.assertEqual(next(v for v in volumes if v["name"] == "receiver")["secret"]["items"],
                         [{"key": "true", "path": "url"}])


if __name__ == "__main__":
    unittest.main()
