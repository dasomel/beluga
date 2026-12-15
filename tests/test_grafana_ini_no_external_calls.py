#!/usr/bin/env python3
"""Grafana must not call grafana.com (the platform-system default-deny blocks that egress)."""
import re
import unittest
from pathlib import Path

INI = Path(__file__).resolve().parents[1] / "gitops/charts/beluga-platform/files/observability/grafana.ini"


def section(text, name):
    m = re.search(rf"^\[{re.escape(name)}\]\s*$(.*?)(?=^\[|\Z)", text, re.M | re.S)
    return {k.strip(): v.strip() for k, v in
            (l.split("=", 1) for l in (m.group(1).splitlines() if m else [])
             if "=" in l and not l.lstrip().startswith(";"))}


class GrafanaNoExternalCalls(unittest.TestCase):
    def test_flags(self):
        t = INI.read_text()
        for sec, key in (("plugins", "public_key_retrieval_disabled"), ("plugins", "preinstall_disabled"),
                         ("analytics", "check_for_updates"), ("analytics", "check_for_plugin_updates")):
            want = "false" if key.startswith("check_") else "true"
            self.assertEqual(section(t, sec).get(key), want, f"[{sec}] {key}")

    def test_helper_detects_missing(self):
        self.assertIsNone(section("[plugins]\npreinstall_disabled = true\n", "plugins").get("public_key_retrieval_disabled"))


if __name__ == "__main__":
    unittest.main()
