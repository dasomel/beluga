#!/usr/bin/env python3
"""Negative fixtures for check-dbt-source-drift.py: tampered copies of the real inputs, offline."""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/ci/check-dbt-source-drift.py"
SOURCES = "dbt/models/sources.yml"
FLINK = "gitops/charts/beluga-data/files/flink-sql"
SINK = f"{FLINK}/cdc_orders.sql"
SHOP = "gitops/charts/beluga-data/files/shop-schema.sql"

# (name, file, old, new, expected diagnostic). `old` must occur exactly once.
TAMPERED = [
    # sources.yml vs sink DDL
    ("declared type", SOURCES, "decimal(10,2)", "decimal(12,2)", "drift"),
    ("declared extra column", SOURCES, "- {name: status, data_type: varchar}",
     "- {name: status, data_type: varchar}\n          - {name: note, data_type: varchar}", "drift"),
    ("declared missing column", SOURCES, "          - {name: status, data_type: varchar}\n", "", "drift"),
    ("declared renamed column", SOURCES, "name: status", "name: state", "drift"),
    ("data_type absent", SOURCES, "{name: status, data_type: varchar}", "{name: status}", "data_type"),
    ("duplicate column", SOURCES, "name: customer_id", "name: order_id", "duplicate"),
    ("duplicate yaml key", SOURCES, "name: status, data_type: varchar",
     "name: status, data_type: varchar, data_type: varchar", "duplicate"),
    ("unknown column key", SOURCES, "data_type: varchar}", "data_type: varchar, quote: true}", "unsupported"),
    ("unknown table key", SOURCES, "        columns:\n", "        quoting: {identifier: true}\n        columns:\n",
     "unsupported"),
    ("no columns", SOURCES, "        columns:\n", "        description: x\n        data_tests:\n", "unsupported"),
    ("unmapped database", SOURCES, "else 'iceberg'", "else 'hive'", "map"),
    ("unmapped identifier", SOURCES, "else 'orders' }}", "else 'refunds' }}", "exactly one CREATE TABLE"),
    ("unreadable jinja", SOURCES, "else 'orders' }}", "else var('t') }}", "Jinja"),
    ("chained conditional", SOURCES, "('orders_invalid' if var('gate_negative', false) else 'orders_fixture')",
     "'a' if var('x') else 'b'", "Jinja"),
    # sink DDL
    ("sink type", SINK, "total_amount DECIMAL(10, 2),", "total_amount DECIMAL(12, 2),", "drift"),
    ("sink added column", SINK, "    updated_at TIMESTAMP(3),\n", "    updated_at TIMESTAMP(3),\n    note STRING,\n",
     "drift"),
    ("sink unknown type", SINK, "updated_at TIMESTAMP(3),", "updated_at TIMESTAMP_LTZ(3),", "unsupported"),
    ("sink computed column", SINK, "    updated_at TIMESTAMP(3),\n",
     "    updated_at TIMESTAMP(3),\n    doubled AS order_id * 2,\n", "unsupported"),
    ("sink altered", SINK, "INSERT INTO lakekeeper.lake.orders",
     "ALTER TABLE lakekeeper.lake.orders ADD note STRING;\nINSERT INTO lakekeeper.lake.orders",
     "unsupported statement"),
    ("sink not inserted", SINK, "INSERT INTO lakekeeper.lake.orders", "INSERT INTO lakekeeper.lake.other",
     "exactly one INSERT"),
    ("sink altered via USE", SINK, "INSERT INTO lakekeeper.lake.orders",
     "USE lakekeeper.lake;\nALTER TABLE orders ADD note STRING;\nINSERT INTO lakekeeper.lake.orders",
     "USE"),
    ("sink extra clause", SINK, "    PRIMARY KEY (order_id) NOT ENFORCED\n) WITH (\n    'format-version'",
     "    PRIMARY KEY (order_id) NOT ENFORCED\n) PARTITIONED BY (status) WITH (\n    'format-version'",
     "unsupported CREATE TABLE"),
    ("wrong warehouse", SINK, "'warehouse' = 'lake',", "'warehouse' = 'other',", "warehouse"),
    ("unterminated literal", SINK, "'warehouse' = 'lake',", "'warehouse' = 'lake,", "unterminated"),
    # upstream
    ("insert swaps columns", SINK, "    customer_id,\n    CAST", "    order_id AS customer_id,\n    CAST", "lineage"),
    ("insert constant", SINK, "    status,\n    CAST", "    'x',\n    CAST", "lineage"),
    ("insert star", SINK, "SELECT\n    order_id,", "SELECT\n    *,\n    order_id,", "lineage"),
    ("wrong topic", SINK, "cdc.shop.public.orders", "cdc.shop.public.customers", "drift"),
    ("non-cdc source", SINK, "cdc.shop.public.orders", "events.clickstream", "CDC"),
    ("postgres type", SHOP, "DECIMAL(10, 2) NOT NULL", "DECIMAL(12, 2) NOT NULL", "drift"),
    ("postgres new column", SHOP, "    status VARCHAR(20) NOT NULL,\n",
     "    status VARCHAR(20) NOT NULL,\n    note TEXT,\n", "drift"),
    ("postgres unknown type", SHOP, "status VARCHAR(20) NOT NULL", "status order_state NOT NULL", "unsupported"),
    ("postgres alter", SHOP, "ALTER TABLE orders REPLICA IDENTITY FULL;",
     "ALTER TABLE orders REPLICA IDENTITY FULL;\nALTER TABLE orders DROP COLUMN status;", "unsupported statement"),
]


class DbtSourceDriftTests(unittest.TestCase):
    def run_check(self, root):
        return subprocess.run([sys.executable, str(SCRIPT), "--root", str(root)],
                              capture_output=True, text=True, check=False)

    def prepare(self, root):
        shutil.copytree(ROOT / "dbt/models", root / "dbt/models")
        shutil.copytree(ROOT / FLINK, root / FLINK)
        shutil.copy(ROOT / SHOP, root / SHOP)

    def assert_fails(self, root, expected):
        result = self.run_check(root)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(expected, result.stderr)

    def test_repository_and_untampered_copy_pass(self):
        with tempfile.TemporaryDirectory() as directory:
            self.prepare(Path(directory))
            for root in (ROOT, Path(directory)):
                result = self.run_check(root)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("static only", result.stdout)

    def test_tampered_inputs_fail_closed(self):
        for name, path, old, new, expected in TAMPERED:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                self.prepare(root)
                text = (root / path).read_text(encoding="utf-8")
                self.assertEqual(text.count(old), 1, "stale tamper fixture")
                (root / path).write_text(text.replace(old, new), encoding="utf-8")
                self.assert_fails(root, expected)

    def test_second_producer_and_stray_sources_fail_closed(self):
        ddl = "CREATE TABLE lakekeeper.lake.orders (order_id INT);\n"
        extra = "version: 2\nsources:\n  - name: other\n    tables: [{name: t}]\n"
        for name, path, content, expected in (
            ("second sink DDL", f"{FLINK}/again.sql", ddl, "exactly one CREATE TABLE"),
            ("sources in another file", "dbt/models/more.yml", extra, "sources.yml"),
        ):
            with self.subTest(case=name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                self.prepare(root)
                (root / path).write_text(content, encoding="utf-8")
                self.assert_fails(root, expected)

    def test_missing_input_fails_closed(self):
        for path in (SOURCES, SINK, SHOP):
            with self.subTest(path=path), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                self.prepare(root)
                (root / path).unlink()
                self.assertEqual(self.run_check(root).returncode, 1)


if __name__ == "__main__":
    unittest.main()
