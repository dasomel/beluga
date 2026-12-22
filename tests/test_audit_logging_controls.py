#!/usr/bin/env python3
"""Negative fixtures for scripts/ci/check-audit-logging-controls.py (Issue #44).

Renders the platform chart once (helm, Vagrant values) and mutates copies of the real OPA config
and keycloak-clients script, so every fixture differs from the shipped render by one change.
"""
import copy
import importlib.util
import json
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("audit_gate", ROOT / "scripts/ci/check-audit-logging-controls.py")
gate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gate)

EVENTS_LINE = 'audit_patch["eventsEnabled"] = True'
ADMIN_LINE = 'audit_patch["adminEventsEnabled"] = True'
EXPIRY_LINE = 'audit_patch["eventsExpiration"] = 2592000'


class AuditLoggingControlsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        values = gate.PROFILES["vagrant"][0]
        cls.docs = gate.render(gate.PLATFORM, "beluga-platform", values)
        cls.script = gate.keycloak_script(cls.docs)

    # ---- helpers ----
    def opa_docs(self, config_text=None, args=None):
        docs = copy.deepcopy(self.docs)
        if config_text is not None:
            gate.find_one(docs, "ConfigMap", "opa-config", "iam")["data"]["config.yaml"] = config_text
        if args is not None:
            gate.container(gate.find_one(docs, "Deployment", "opa", "iam"), "opa")["args"] = args
        return docs

    def script_with(self, old, new):
        self.assertIn(old, self.script, f"fixture anchor drifted: {old}")
        return self.script.replace(old, new, 1)

    def rejects_opa(self, docs, text):
        with self.assertRaises(ValueError) as ctx:
            gate.check_opa(docs)
        self.assertIn(text, str(ctx.exception))

    def rejects_keycloak(self, script, text):
        with self.assertRaises(ValueError) as ctx:
            gate.check_keycloak(script)
        self.assertIn(text, str(ctx.exception))

    # ---- positive ----
    def test_shipped_render_passes(self):
        gate.check_opa(self.docs)
        gate.check_keycloak(self.script)
        gate.check_realm_imports(self.docs)

    def test_gaps_never_fail(self):
        gate.report_gaps([], self.docs)  # prints INFO only, raises nothing

    # ---- OPA ----
    def test_decision_logs_removed_fails(self):
        self.rejects_opa(self.opa_docs("labels:\n  app: opa\n"), "decision_logs missing")

    def test_decision_logs_console_false_fails(self):
        self.rejects_opa(self.opa_docs("decision_logs:\n  console: false\n"), "console must be the boolean true")

    def test_decision_logs_console_string_fails(self):
        self.rejects_opa(self.opa_docs("decision_logs:\n  console: \"true\"\n"), "console must be the boolean true")

    def test_config_file_not_loaded_fails(self):
        args = [a for a in gate.container(gate.find_one(self.docs, "Deployment", "opa", "iam"), "opa")["args"]
                if not a.startswith("--config-file")]
        self.rejects_opa(self.opa_docs(args=args), "args must contain")

    def test_set_override_of_decision_logs_fails(self):
        args = gate.container(gate.find_one(self.docs, "Deployment", "opa", "iam"), "opa")["args"]
        for extra in (["--set", "decision_logs.console=false"], ["--set=decision_logs.console=false"]):
            self.rejects_opa(self.opa_docs(args=args[:4] + extra + args[4:]), "must not override decision_logs")

    # ---- Keycloak ----
    def test_events_disabled_outside_audit_patch_fails(self):
        for line in ('realm_now["eventsEnabled"] = False', 'other = {"adminEventsEnabled": False}',
                     'other = dict(eventsEnabled=False)'):
            with self.subTest(line=line):
                self.rejects_keycloak(self.script_with("audit_patch = {}", "audit_patch = {}; " + line),
                                      "script writes False")

    def test_details_set_outside_audit_patch_fails(self):
        script = self.script_with("audit_patch = {}", 'audit_patch = {}; extra = {"adminEventsDetailsEnabled": False}')
        self.rejects_keycloak(script, "must never set adminEventsDetailsEnabled")

    def test_events_flag_dropped_fails(self):
        self.rejects_keycloak(self.script_with(EVENTS_LINE, "pass"), "audit_patch['eventsEnabled'] = True")

    def test_events_flag_false_fails(self):
        self.rejects_keycloak(self.script_with(EVENTS_LINE, 'audit_patch["eventsEnabled"] = False'),
                              "script writes False to ['eventsEnabled']")

    def test_admin_events_dropped_fails(self):
        self.rejects_keycloak(self.script_with(ADMIN_LINE, "pass"), "audit_patch['adminEventsEnabled'] = True")

    def test_admin_events_guard_removed_fails(self):
        script = self.script_with('if not realm_now.get("adminEventsEnabled"):', "if False:")
        self.rejects_keycloak(script, "reconcile branch")

    def test_details_enabled_fails(self):
        script = self.script_with(ADMIN_LINE, ADMIN_LINE + '; audit_patch["adminEventsDetailsEnabled"] = True')
        self.rejects_keycloak(script, "must never set adminEventsDetailsEnabled")

    def test_details_via_update_fails(self):
        script = self.script_with('"bruteForceProtected": True,', '"bruteForceProtected": True, "adminEventsDetailsEnabled": True,')
        self.rejects_keycloak(script, "must never set adminEventsDetailsEnabled")

    def test_expiry_changed_fails(self):
        self.rejects_keycloak(self.script_with(EXPIRY_LINE, 'audit_patch["eventsExpiration"] = 86400'),
                              "eventsExpiration")

    def test_expiry_overridden_later_fails(self):
        script = self.script_with('"permanentLockout": False,', '"permanentLockout": False, "eventsExpiration": 60,')
        self.rejects_keycloak(script, "eventsExpiration")

    def test_patch_not_put_fails(self):
        script = self.script_with("data=audit_patch,", "data={},")
        self.rejects_keycloak(script, "must be PUT once")

    def test_other_realm_fails(self):
        self.rejects_keycloak(self.script_with('REALM = "beluga"', 'REALM = "master"'), "REALM must be 'beluga'")

    # ---- realm import ----
    def test_realm_import_enabling_details_fails(self):
        docs = copy.deepcopy(self.docs)
        docs.append({"kind": "ConfigMap", "metadata": {"name": "realm", "namespace": "iam"},
                     "data": {"realm.json": json.dumps({"realm": "beluga", "adminEventsDetailsEnabled": True})}})
        with self.assertRaises(ValueError) as ctx:
            gate.check_realm_imports(docs)
        self.assertIn("must not enable adminEventsDetailsEnabled", str(ctx.exception))

    # ---- INFO gap detection ----
    def test_postgres_and_trino_gap_detection(self):
        cluster = {"apiVersion": "postgresql.cnpg.io/v1", "kind": "Cluster",
                   "metadata": {"name": "pg", "namespace": "database"},
                   "spec": {"postgresql": {"parameters": {"pgaudit.log": "ddl,role", "wal_level": "logical"}}}}
        self.assertEqual(gate.gap_postgres([cluster]), ["database/pg: pgaudit.log"])
        listener = {"kind": "ConfigMap", "metadata": {"name": "trino", "namespace": "analytics"},
                    "data": {"config.properties": "event-listener.config-files=/etc/trino/http.properties\n"}}
        self.assertEqual(gate.gap_trino_event_listener([listener]), ["ConfigMap analytics/trino"])
        self.assertEqual(gate.gap_postgres(self.docs), [])


if __name__ == "__main__":
    unittest.main()
