#!/usr/bin/env python3
"""#6: the live negative Kafka TLS test is wired in and its probe keeps every required case (static checks only)."""
import ast
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / "scripts/common/kafka_tls_negative.py"
LIVE = "48-kafka-tls-negative.sh"


class KafkaTlsNegativeWiring(unittest.TestCase):
    def test_probe_parses_and_never_prints_the_password(self):
        source = PROBE.read_text(encoding="utf-8")
        ast.parse(source)
        self.assertNotRegex(source, r"print\([^)]*password")

    def test_probe_keeps_the_control_and_every_negative(self):
        source = PROBE.read_text(encoding="utf-8")
        for label in ("control:", "plaintext client to the TLS port", "TLS without SASL (anonymous)",
                      "wrong SCRAM password", "unknown SCRAM user", "untrusted CA", "retired plaintext listener 9092"):
            self.assertIn(label, source)
        # A negative must be required to be rejected, the control to connect.
        self.assertIn("expected", source)
        self.assertEqual(len(re.findall(r'\bTrue\)\)', source)), 1)

    def test_live_test_is_registered_and_documented(self):
        run_all = (ROOT / "tests/run-all.sh").read_text(encoding="utf-8")
        self.assertIn(f'bash "${{SCRIPT_DIR}}/{LIVE}"', run_all)
        self.assertTrue((ROOT / "tests" / LIVE).is_file())
        for doc in ("docs/development.md", "docs/development-ko.md"):
            self.assertIn(f"`{LIVE}`", (ROOT / doc).read_text(encoding="utf-8"), doc)
        live = (ROOT / "tests" / LIVE).read_text(encoding="utf-8")
        self.assertIn("kafka_tls_negative.py", live)
        self.assertNotIn("kafka-topics.sh", live)


if __name__ == "__main__":
    unittest.main()
