#!/usr/bin/env python3
"""D-TRINO-TX-1: Trino's Iceberg REST catalog refreshes OAuth2 tokens with client_credentials, not token exchange.

Keycloak refuses RFC 8693 exchange for the `trino` client (only `flink` carries
standard.token.exchange.enabled), and Iceberg 1.11 then abandons the refresh. The catalog must turn exchange off
whenever it uses OAUTH2, and the property must not appear without it.
"""
from pathlib import Path
import subprocess
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
PROP = "iceberg.rest-catalog.oauth2.token-exchange-enabled=false"


def catalog(*extra):
    out = subprocess.run(["helm", "template", str(ROOT / "gitops/charts/beluga-data"), *extra],
                         capture_output=True, text=True, check=True).stdout
    for doc in yaml.safe_load_all(out):
        if doc and doc.get("kind") == "ConfigMap" and doc["metadata"]["name"] == "trino-catalog-iceberg":
            return doc["data"]["iceberg.properties"].splitlines()
    raise AssertionError("trino-catalog-iceberg not rendered")


class TrinoCatalogTokenRefreshTest(unittest.TestCase):
    def test_oauth2_catalog_disables_token_exchange(self):
        lines = [line.strip() for line in catalog("--set", "lakekeeper.openfga.enabled=true")]
        self.assertIn("iceberg.rest-catalog.security=OAUTH2", lines)
        self.assertIn(PROP, lines)

    def test_property_absent_without_oauth2(self):
        lines = [line.strip() for line in catalog("--set", "lakekeeper.openfga.enabled=false")]
        self.assertNotIn("iceberg.rest-catalog.security=OAUTH2", lines)
        self.assertNotIn(PROP, lines)

    def test_trino_client_still_has_no_token_exchange(self):
        # The fix must not be "grant trino exchange": only flink may carry the attribute.
        text = (ROOT / "gitops/charts/beluga-platform/templates/keycloak-clients.yaml").read_text(encoding="utf-8")
        lines = [line for line in text.splitlines() if "standard.token.exchange.enabled" in line]
        self.assertTrue(lines, "keycloak-clients.yaml no longer sets the exchange attribute anywhere")
        for line in lines:
            self.assertNotIn("trino", line, line)


if __name__ == "__main__":
    unittest.main()
