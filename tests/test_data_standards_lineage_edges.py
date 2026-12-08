#!/usr/bin/env python3
"""D-PII-4 (#8 G7, #19 L1b): declared lineage edges must equal the edges derived from the real
Flink SQL, dbt models and Debezium connector config. Each case mutates a scratch copy of the real
registry and sources and proves the gate fires (edge mismatch, then PII propagation once declared)."""
import importlib.util
import shutil
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("check_data_standards", ROOT / "scripts/ci/check-data-standards.py")
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)

COPIED = ("policies/data-standards.yaml", "gitops/charts/beluga-data/files", "gitops/charts/beluga-data/templates", "dbt")
SILVER = "dbt/models/silver/orders.sql"
GOLD = "dbt/models/gold/daily_revenue.sql"
CDC_ORDERS = "gitops/charts/beluga-data/files/flink-sql/cdc_orders.sql"
CONNECT = "gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml"


class LineageEdgesTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="beluga-lineage-edges-")
        self.root = Path(self._tmp.name)
        for relative in COPIED:
            source, target = ROOT / relative, self.root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if source.is_dir():
                shutil.copytree(source, target)
            else:
                shutil.copy2(source, target)

    def tearDown(self):
        self._tmp.cleanup()

    def policy(self) -> dict:
        return checker.load_policy(self.root / "policies/data-standards.yaml")

    def node(self, policy: dict, node_id: str) -> dict:
        return next(item for item in [*policy["tables"], *policy["transport_sources"]] if item["id"] == node_id)

    def replace(self, relative: str, old: str, new: str) -> None:
        path = self.root / relative
        text = path.read_text(encoding="utf-8")
        self.assertEqual(text.count(old), 1, f"{old!r} must occur once in {relative}")
        path.write_text(text.replace(old, new), encoding="utf-8")

    def assertReports(self, errors: list[str], needle: str) -> None:
        self.assertTrue(any(needle in error for error in errors), f"missing {needle!r} in {errors}")

    def test_real_repo_edges_match_registry(self):
        policy = self.policy()
        self.assertEqual(checker.derived_edge_errors(self.root, policy), [])
        self.assertEqual(checker.lineage_errors(self.root, policy), [])

    def test_dbt_silver_joining_customers_fails_on_edge_then_on_pii(self):
        self.replace(SILVER, "from ranked\n", "from ranked\njoin lake.customers c on c.customer_id = ranked.customer_id\n")
        policy = self.policy()
        self.assertReports(
            checker.derived_edge_errors(self.root, policy),
            "iceberg.silver_shop.orders derived_from is missing iceberg.lake.customers",
        )
        self.node(policy, "iceberg.silver_shop.orders")["derived_from"].append("iceberg.lake.customers")
        self.assertEqual(checker.derived_edge_errors(self.root, policy), [])
        self.assertReports(
            checker.lineage_errors(self.root, policy),
            "iceberg.silver_shop.orders is derived from pii input(s) iceberg.lake.customers but classified 'internal'",
        )

    def test_dbt_gold_source_not_declared(self):
        self.replace(GOLD, "from {{ ref('orders') }}\n", "from {{ ref('orders') }}\njoin {{ source('lake', 'orders') }} raw on true\n")
        self.assertReports(
            checker.derived_edge_errors(self.root, self.policy()),
            "iceberg.gold_shop.daily_revenue derived_from is missing iceberg.lake.orders",
        )

    def test_flink_orders_joining_customer_topic_fails_on_edge_then_on_pii(self):
        self.replace(
            CDC_ORDERS,
            "FROM cdc_orders_source;",
            "FROM cdc_orders_source JOIN customers_src c ON c.customer_id = cdc_orders_source.customer_id;\n"
            "CREATE TABLE customers_src (customer_id INT) WITH ('connector' = 'kafka', 'topic' = 'cdc.shop.public.customers');",
        )
        policy = self.policy()
        self.assertReports(
            checker.derived_edge_errors(self.root, policy),
            "flink.cdc_orders derived_from is missing kafka.cdc.shop.public.customers",
        )
        self.node(policy, "flink.cdc_orders")["derived_from"].append("kafka.cdc.shop.public.customers")
        self.assertEqual(checker.derived_edge_errors(self.root, policy), [])
        self.assertReports(
            checker.lineage_errors(self.root, policy),
            "flink.cdc_orders is derived from pii input(s) kafka.cdc.shop.public.customers",
        )

    def test_registry_extra_edge(self):
        policy = self.policy()
        self.node(policy, "iceberg.gold_shop.daily_revenue")["derived_from"].append("iceberg.lake.orders")
        self.assertReports(
            checker.derived_edge_errors(self.root, policy),
            "iceberg.gold_shop.daily_revenue derived_from lists iceberg.lake.orders, which the Flink SQL, dbt and Debezium sources do not show",
        )

    def test_registry_edge_swapped_between_existing_nodes(self):
        # The D-PII-3 documented gap: a wrong edge between existing nodes used to pass.
        policy = self.policy()
        self.node(policy, "iceberg.lake.orders")["derived_from"] = ["flink.cdc_customers"]
        errors = checker.derived_edge_errors(self.root, policy)
        self.assertReports(errors, "iceberg.lake.orders derived_from is missing flink.cdc_orders")
        self.assertReports(errors, "iceberg.lake.orders derived_from lists flink.cdc_customers")

    def test_debezium_include_list_drops_customers(self):
        self.replace(CONNECT, "public.orders,public.customers,", "public.orders,")
        self.assertReports(
            checker.derived_edge_errors(self.root, self.policy()),
            "kafka.cdc.shop.public.customers derived_from lists postgres.public.customers",
        )

    def test_flink_view_fails_closed(self):
        self.replace(CDC_ORDERS, "FROM cdc_orders_source;", "FROM cdc_orders_source;\nCREATE TEMPORARY VIEW v AS SELECT * FROM cdc_orders_source;")
        self.assertReports(checker.derived_edge_errors(self.root, self.policy()), "unsupported Flink SQL statement")

    def test_registry_file_is_unchanged_by_the_copy(self):
        # Guard against a test silently editing the real registry.
        self.assertEqual(
            yaml.safe_load((ROOT / "policies/data-standards.yaml").read_text(encoding="utf-8")),
            yaml.safe_load((self.root / "policies/data-standards.yaml").read_text(encoding="utf-8")),
        )


if __name__ == "__main__":
    unittest.main()
