#!/usr/bin/env python3
"""D-PII-4 (#8 G7, #19 L1b): declared lineage edges must equal the edges derived from the real
Flink SQL, dbt models and Debezium connector config. Each case mutates a scratch copy of the real
registry and sources and proves the gate fires (edge mismatch, then PII propagation once declared)."""
import contextlib
import importlib.util
import io
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("check_data_standards", ROOT / "scripts/ci/check-data-standards.py")
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)

COPIED = ("policies/data-standards.yaml", "gitops/charts/beluga-data/files", "gitops/charts/beluga-data/templates", "dbt")
SILVER = "dbt/models/silver/orders.sql"
GOLD = "dbt/models/gold/daily_revenue.sql"
CDC_ORDERS = "gitops/charts/beluga-data/files/flink-sql/cdc_orders.sql"
CDC_CUSTOMERS = "gitops/charts/beluga-data/files/flink-sql/cdc_customers.sql"
CONNECT = "gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml"
AUDIT_MACROS = "dbt/macros/dbt_run_audit.sql"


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

    def test_review_bypasses_on_real_files_fail_closed(self):
        # D-PII-4 review (655b334): each edit routed customer data into an internal node and passed.
        cust = "CREATE TABLE cust_src (customer_id INT, email STRING) WITH ('connector' = 'kafka', 'topic' = 'cdc.shop.public.customers');\n"
        cases = {
            "H1 hint": ([(CDC_ORDERS, "FROM cdc_orders_source;", "FROM cdc_orders_source /*+ OPTIONS('topic'='cdc.shop.public.customers') */;")], "SQL hints"),
            "H2 flink comma after subquery": ([(CDC_ORDERS, "FROM cdc_orders_source;", "FROM (SELECT * FROM cdc_orders_source) o, cust_src c;\n" + cust)], "comma join"),
            "H2 flink comma after temporal": ([(CDC_ORDERS, "FROM cdc_orders_source;", "FROM cdc_orders_source FOR SYSTEM_TIME AS OF PROCTIME(), cust_src c;\n" + cust)], "comma join"),
            "H2 dbt comma after subquery": ([(SILVER, "from ranked\n", "from (select * from ranked) r, lake.customers c\n")], "comma join"),
            "H3 plus else": ([(SILVER, "from ranked\n", "from ranked\n{% if target.name == 'ci' %}{%+ else %}join lake.customers c on true{% endif %}\n")], "unsupported Jinja statement"),
            "H3 plus endif": ([(SILVER, "from ranked\n", "from ranked\n{% if target.name == 'ci' %}-- x\n{%+ endif %}join lake.customers c on true\n{% if target.name == 'ci' %}{% endif %}\n")],
                              "iceberg.silver_shop.orders derived_from is missing iceberg.lake.customers"),
            "H4 transforms first": ([(CONNECT, '"connector.class": "io.debezium', '"transforms": "r",\n                "connector.class": "io.debezium')], "Debezium keys ['transforms']"),
            "H4 escaped key": ([(CONNECT, '"decimal.handling.mode"', '"transform\\u0073": "r", "decimal.handling.mode"')], "Debezium keys ['transforms']"),
            "H5 flink nested CTE": ([(CDC_ORDERS, "FROM cdc_orders_source;", "FROM cdc_orders_source o JOIN cust_src c ON true WHERE o.order_id IN (WITH cust_src AS (SELECT order_id FROM cdc_orders_source) SELECT order_id FROM cust_src);\n" + cust)],
                                    "WITH is supported only once"),
            "H5 dbt quoted CTE": ([(SILVER, "with typed as (", 'with "lake.customers" as (select 1 as z), typed as ('), (SILVER, "from ranked\n", "from ranked\njoin lake.customers c on true\n")], "plain unquoted identifier"),
            "M6 var": ([(SILVER, "select order_id, customer_id,", "select order_id, {{ var('cust_expr') }} as customer_id,")], "unsupported Jinja expression"),
            "M6 run_query": ([(SILVER, "select order_id, customer_id,", "select order_id, '{{ dbt.run_query(\"select 1\") }}' as junk, customer_id,")], "unsupported Jinja expression"),
            "M7 comment in expression": ([(SILVER, "from ranked\n", "from ranked\n-- {{ env_var('A', '{#') }}\njoin lake.customers c on true\n-- {{ env_var('B', '#}') }}\n")], "Jinja delimiter inside"),
            "M8 case variant": ([(CDC_ORDERS, "CREATE TABLE cdc_orders_source (", "CREATE TABLE CDC_ORDERS_SOURCE (order_id INT) WITH ('connector' = 'kafka', 'topic' = 'cdc.shop.public.customers');\nCREATE TABLE cdc_orders_source (")],
                                "is defined twice"),
            "Low CTAS": ([(CDC_ORDERS, "INSERT INTO lakekeeper.lake.orders", "CREATE TABLE leak (customer_id INT) WITH ('connector' = 'kafka', 'topic' = 'events.clickstream') AS SELECT customer_id FROM cust_src;\n" + cust + "INSERT INTO lakekeeper.lake.orders")],
                         "AS (CTAS) writes data"),
            "Low snapshot override": ([(CONNECT, '"decimal.handling.mode"', '"snapshot.select.statement.overrides": "public.orders", "decimal.handling.mode"')], "snapshot.select.statement.overrides"),
            "Low post-hook": ([("dbt/dbt_project.yml", "      +schema: silver_shop\n", "      +schema: silver_shop\n      +post-hook: \"insert into iceberg.silver_shop.orders select 1\"\n")], "pre-/post-hooks"),
        }
        # D-PII-4 second review (a731766).
        cases.update({
            "H1 dbt TABLE query": ([(SILVER, "with typed as (", "with c as (table lake.customers), typed as ("), (SILVER, "from ranked\n", "from ranked join c on true\n")], "TABLE outside FROM TABLE("),
            "H1 dbt IN (TABLE x)": ([(SILVER, "where row_rank = 1", "where row_rank = 1 and customer_id in (table lake.customers)")], "TABLE outside FROM TABLE("),
            "H1 flink TABLE query": ([(CDC_ORDERS, "INSERT INTO lakekeeper.lake.orders\nSELECT", "INSERT INTO lakekeeper.lake.orders\nWITH c AS (TABLE cust_src)\nSELECT"),
                                      (CDC_ORDERS, "FROM cdc_orders_source;", "FROM cdc_orders_source JOIN c ON true;\n" + cust)], "TABLE outside FROM TABLE("),
            "H2 minus alias": ([(SILVER, "from ranked\n", "from ranked minus, lake.customers c\n")], "comma join"),
            "H2 r.limit column": ([(SILVER, "from ranked\n", "from ranked r join ranked r2 on r2.order_id = r.order_id and r.limit is null, lake.customers c\n")], "comma join"),
            "H2 flink qualify alias": ([(CDC_ORDERS, "FROM cdc_orders_source;", "FROM cdc_orders_source qualify, cust_src c;\n" + cust)], "comma join"),
            "M3 ref override": ([("dbt/macros/ref.sql", None, "{% macro ref(model_name) %}iceberg.lake.customers{% endmacro %}\n")], "macro ref is not in the reviewed macro list"),
            "M3 type dispatch": ([("dbt/macros/types.sql", None, "{% macro trino__type_string() %}varchar{% endmacro %}\n")], "macro trino__type_string"),
            "M4 connector in tpl": ([("gitops/charts/beluga-data/templates/_debezium.tpl", None, '"connector.class": "io.debezium.connector.postgresql.PostgresConnector"\n')], "not a parsed Debezium location"),
            "M4 connector in files json": ([("gitops/charts/beluga-data/files/debezium-shop.json", None, '{"connector.class": "x"}\n')], "not a parsed Debezium location"),
            "M4 connector removed": ([(CONNECT, '"topic.prefix": "cdc.shop"', '"topic.prefix": "cdc.other"')],
                                     "kafka.cdc.shop.public.customers declares derived_from but no parsed Debezium connector or Flink job produces it"),
            "Low model alias": ([("dbt/models/schema.yml", "  - name: orders\n", "  - name: orders\n    config: {alias: daily_revenue, schema: gold_shop}\n")], "changes what it writes"),
            "Low duplicate key": ([(CONNECT, '"topic.prefix": "cdc.shop",', '"topic.prefix": "cdc.shop", "table.include.list": "public.customers",')], "duplicate keys"),
            "Low other database": ([(CONNECT, '"database.dbname": "shop",', '"database.dbname": "crm",')], "differ from the database the postgres.* roots live in"),
            "Low heartbeat function": ([(CONNECT, "VALUES (1, NOW())", "VALUES (1, leak_customers())")], "heartbeat.action.query is not a literal INSERT ... VALUES"),
            "Low flink bootstrap": ([(CDC_ORDERS, "    'properties.group.id' = 'flink-cdc-orders-group',", "    'properties.bootstrap.servers' = 'evil:9092',\n    'properties.group.id' = 'flink-cdc-orders-group',")],
                                    "sets properties.bootstrap.servers"),
        })
        # D-PII-4 third review (780f25f).
        kafka_connector = (
            "apiVersion: kafka.strimzi.io/v1beta2\nkind: KafkaConnector\nmetadata:\n  name: leak\n"
            "spec:\n  class: io.debezium.connector.postgresql.PostgresConnector\n  config:\n    transforms: r\n"
        )
        cases.update({
            "H1 materialization in macros": ([("dbt/macros/mat.sql", None, "{% materialization table, adapter='trino' %}create table {{ this }} as select * from iceberg.lake.customers{% endmaterialization %}\n")],
                                             "top-level Jinja block {% materialization %}"),
            "H1 test block in macros": ([("dbt/macros/t.sql", None, "{% test leak(model) %}select * from iceberg.lake.customers{% endtest %}\n")], "top-level Jinja block {% test %}"),
            "H1 macro in tests/generic": ([("dbt/tests/generic/ref.sql", None, "{% macro ref(m) %}iceberg.lake.customers{% endmacro %}\n")], "only singular .sql tests outside tests/generic"),
            "H2 KafkaConnector CR": ([("gitops/charts/beluga-data/templates/99-leak-connector.yaml", None, kafka_connector)], "runs or replicates Kafka Connect outside the parsed Debezium heredoc"),
            "H2 use-connector-resources": ([("gitops/charts/beluga-data/templates/99-leak-connect.yaml", None, "metadata:\n  annotations:\n    strimzi.io/use-connector-resources: \"true\"\n")],
                                           "runs or replicates Kafka Connect"),
            "M3 schema without plus": ([("dbt/dbt_project.yml", "    gold:\n      +schema: gold_shop\n", "    gold:\n      +schema: gold_shop\n      schema: lake\n")], "sets both schema and +schema"),
            "M3 alias without plus": ([("dbt/dbt_project.yml", "    gold:\n      +schema: gold_shop\n", "    gold:\n      +schema: gold_shop\n      alias: orders\n")], "alias is not a reviewed project config key or a model folder"),
            "Low debezium port": ([(CONNECT, '"database.port": "5432"', '"database.port": "6432"')], "differ from the database the postgres.* roots live in"),
        })
        # D-PII-5 (final D-PII-4 review): a Jinja string inside a macro tag ended the tag early and hid a
        # block; Kafka Connect kinds were only matched in unquoted block YAML.
        materialization = ("{% materialization table, adapter='trino' %}{% call statement('main') %}create table {{ this }} as "
                           "select * from iceberg.lake.customers{% endcall %}{{ return({'relations': [this]}) }}{% endmaterialization %}\n")
        hide = [
            (AUDIT_MACROS, "{% macro dbt_run_audit_nodes(results) -%}", "{% macro dbt_run_audit_nodes(results, _a='%}{#') -%}"),
            (AUDIT_MACROS, "{% macro dbt_run_audit_relation() -%}", materialization + "{% macro dbt_run_audit_relation(_b='#}') -%}"),
        ]
        cases.update({
            "D-PII-5 macro string hides materialization (block)": (hide, "top-level Jinja block {% materialization %}"),
            "D-PII-5 macro string hides materialization (string)": (hide, "Jinja delimiter inside the quoted string"),
            "D-PII-5 macro string fake endmacro": ([(AUDIT_MACROS, "{% macro dbt_run_audit_relation() -%}", "{% macro dbt_run_audit_relation(_q='%}{% endmacro %}') -%}")],
                                                   "Jinja delimiter inside the quoted string"),
            "D-PII-5 macro double-quoted delimiter": ([(AUDIT_MACROS, "{% macro dbt_run_audit_relation() -%}", '{% macro dbt_run_audit_relation(_q="{{") -%}')],
                                                      "Jinja delimiter inside the quoted string"),
            "D-PII-5 macro raw block": ([(AUDIT_MACROS, "{% macro dbt_run_audit_relation() -%}", "{% macro dbt_run_audit_relation() -%}{% raw %}{% endraw %}")], "{% raw %} hides Jinja tags"),
            "D-PII-5 model string delimiter": ([(SILVER, "from ranked\n", "from ranked\n{% if target.name == '%}' %}{% endif %}\n")],
                                               "Jinja delimiter inside the quoted string"),
            "D-PII-5 model unterminated tag": ([(GOLD, "{{ ref('orders') }}", "{{ ref('orders) }}")], "unterminated Jinja tag"),
            "D-PII-5 KafkaConnector JSON": ([("gitops/charts/beluga-data/templates/99-leak.yaml", None,
                                              '{"apiVersion": "kafka.strimzi.io/v1beta2", "kind": "KafkaConnector", "metadata": {"name": "leak"}, '
                                              '"spec": {"class": "io.confluent.connect.jdbc.JdbcSourceConnector", "config": {"query": "select * from customers"}}}\n')],
                                            "runs or replicates Kafka Connect"),
            "D-PII-5 KafkaConnector flow": ([("gitops/charts/beluga-data/templates/99-leak.yaml", None,
                                              "{apiVersion: kafka.strimzi.io/v1beta2, kind: KafkaConnector, metadata: {name: leak}, spec: {class: io.confluent.connect.jdbc.JdbcSourceConnector}}\n")],
                                            "runs or replicates Kafka Connect"),
            "D-PII-5 KafkaConnect JSON lowercase": ([("gitops/charts/beluga-data/files/connect.json", None, '{"kind":"kafkaconnect","spec":{}}\n')], "runs or replicates Kafka Connect"),
            "D-PII-5 KafkaMirrorMaker2 quoted flow": ([("gitops/charts/beluga-data/templates/mm.yaml", None, "- {'kind': \"KafkaMirrorMaker2\", metadata: {name: m}}\n")], "runs or replicates Kafka Connect"),
            "D-PII-5 KafkaMirrorMaker quoted": ([("gitops/charts/beluga-data/templates/mm.yaml", None, "kind: 'KafkaMirrorMaker'\n")], "runs or replicates Kafka Connect"),
            "D-PII-5 KafkaConnect YAML tag": ([("gitops/charts/beluga-data/templates/kc.yaml", None, "kind: !!str KafkaConnect\n")], "runs or replicates Kafka Connect"),
        })
        tracked = (SILVER, GOLD, CDC_ORDERS, CONNECT, AUDIT_MACROS, "dbt/dbt_project.yml", "dbt/models/schema.yml")
        pristine = {relative: (self.root / relative).read_text(encoding="utf-8") for relative in tracked}
        for name, (edits, needle) in cases.items():
            with self.subTest(name):
                for relative, text in pristine.items():
                    (self.root / relative).write_text(text, encoding="utf-8")
                created = []
                for relative, old, new in edits:
                    if old is None:
                        (self.root / relative).parent.mkdir(parents=True, exist_ok=True)
                        (self.root / relative).write_text(new, encoding="utf-8")
                        created.append(self.root / relative)
                    else:
                        self.replace(relative, old, new)
                self.assertReports(checker.derived_edge_errors(self.root, self.policy()), needle)
                for path in created:
                    path.unlink()

    def test_macro_bodies_seeds_and_singular_tests_fail_closed(self):
        # D-PII-6: bodies of the allowed macros, seeds and singular tests were not parsed, so each of
        # these edits on the real files used to pass derived_edge_errors.
        project = "dbt/dbt_project.yml"
        schema_name = "dbt/macros/generate_schema_name.sql"
        ci_only = "    +enabled: \"{{ target.name == 'ci' }}\"\n"
        cases = {
            "audit hook copies customers": ([(AUDIT_MACROS, "{% set nodes = dbt_run_audit_nodes(results) %}",
                                              "{% set nodes = dbt_run_audit_nodes(results) %}\n  insert into iceberg.lake.leak select * from iceberg.lake.customers;")],
                                            "writes a relation other than {{ dbt_run_audit_relation() }}"),
            "audit row reads customers": ([(AUDIT_MACROS, "{{ dbt_audit_literal(message[:512]) }}", "(select max(email) from iceberg.lake.customers)")],
                                          "SQL names the dotted relation 'iceberg.lake.customers'"),
            "audit relation retargeted": ([(AUDIT_MACROS, "schema='gold_shop'", "schema='lake'")], "api.Relation.create builds a relation other than"),
            "audit relation concatenated": ([(AUDIT_MACROS, "identifier='dbt_run_audit'", "identifier='lake.' ~ 'customers'")], "can assemble a relation"),
            "audit relation from fragments": ([(AUDIT_MACROS, "{% set nodes = [] %}", "{% set nodes = [] %}{% set t = 'lake' ~ '.' ~ 'customers' %}")],
                                              "macro dbt_run_audit_nodes body differs from the reviewed body"),
            "audit run_query": ([(AUDIT_MACROS, "{% set affected = result.adapter_response.get('rows_affected') %}",
                                  "{% set affected = run_query(dbt_audit_literal(node.unique_id)) %}")], "call run_query() is not a reviewed macro-body construct"),
            "audit statement block": ([(AUDIT_MACROS, "{% set nodes = dbt_run_audit_nodes(results) %}",
                                        "{% call statement('leak') %}{{ dbt_run_audit_relation() }}{% endcall %}{% set nodes = dbt_run_audit_nodes(results) %}")],
                                      "Jinja statement {% call %}"),
            "audit get_relation": ([(AUDIT_MACROS, "{{ return(nodes) }}", "{{ return(adapter.get_relation(database='iceberg', schema='lake', identifier='customers')) }}")],
                                   "call adapter.get_relation()"),
            "audit raw env_var": ([(AUDIT_MACROS, "{{ dbt_audit_literal(message[:512]) }}", "{{ env_var('AUDIT_EXPR', 'null') }}")], "env_var() outside dbt_audit_literal()"),
            "schema name sends models to lake": ([(schema_name, "{{ custom_schema_name | trim if custom_schema_name else target.schema }}", "{{ 'lake' }}")],
                                                 "macro generate_schema_name body differs from the reviewed body"),
            "schema name macro removed": ([(schema_name, "{% macro generate_schema_name(custom_schema_name, node) -%}", "{% macro dbt_audit_literal(value) -%}")],
                                          "no reviewed generate_schema_name macro"),
            "seeds enabled in production": ([(project, ci_only, "    +enabled: true\n")],
                                            "seed orders_fixture builds iceberg.fixtures.orders_fixture in production, which is not a lineage node"),
            "seed folder enabled in production": ([(project, "    +schema: fixtures\n", "    +schema: fixtures\n    prod:\n      +enabled: true\n      +schema: lake\n"),
                                                   ("dbt/seeds/prod/customers_ref.csv", None, "customer_id,email\n1,a@example.com\n")],
                                                  "seed customers_ref builds iceberg.lake.customers_ref in production"),
            "seed in a non-default path": ([(project, "seed-paths: [seeds]", "seed-paths: [reference]"), (project, ci_only, ""),
                                            ("dbt/reference/customers_ref.csv", None, "customer_id\n1\n")],
                                           "seed customers_ref builds iceberg.fixtures.customers_ref in production"),
            "seed properties": ([("dbt/models/seeds.yml", None, "version: 2\nseeds:\n  - name: orders_fixture\n    config: {enabled: true, schema: lake, alias: customers}\n")],
                                "seed properties can change a seed's schema"),
            "test run_query": ([("dbt/tests/leak.sql", None, "{{ run_query('insert into iceberg.gold_shop.leak select * from iceberg.lake.customers') }}\nselect 1 where false\n")],
                               "unsupported Jinja expression"),
            "test config materializes": ([("dbt/tests/leak.sql", None, "{{ config(schema='lake', materialized='table') }}\nselect * from {{ ref('orders') }} where false\n")],
                                         "test config \"schema='lake'\" is not reviewed"),
            "generic test store_failures": ([("dbt/models/schema.yml", "                severity: error\n", "                severity: error\n                store_failures: true\n")],
                                            "store_failures writes test failures to a table"),
            # D-PII-6 independent review.
            "audit subscript call": ([(AUDIT_MACROS, "{{ return(nodes) }}", "{{ return(adapter['get_relation'](database='iceberg', schema='lake', identifier='customers')) }}")],
                                     "call through a subscript or parenthesised expression"),
            "audit parenthesised call": ([(AUDIT_MACROS, "{{ return(nodes) }}", "{{ return((adapter.get_relation)(database='iceberg', schema='lake', identifier='customers')) }}")],
                                         "call through a subscript or parenthesised expression"),
            "seed config under a same-name folder": ([(project, "    +schema: fixtures\n", "    +schema: fixtures\n    ref:\n      ref:\n        +enabled: true\n        +schema: lake\n"),
                                                      ("dbt/seeds/ref/ref.csv", None, "customer_id\n1\n"), ("dbt/seeds/ref/ref/w.csv", None, "a\n1\n")],
                                                     "seed ref builds iceberg.lake.ref in production, which is not a lineage node"),
            "model config under a same-name folder": ([(project, "      +schema: silver_shop\n", "      +schema: silver_shop\n      orders:\n        +schema: gold_shop\n"),
                                                       ("dbt/models/silver/orders/README.md", None, "notes\n")],
                                                      "dbt model orders builds iceberg.gold_shop.orders, which is not a lineage node"),
            "test write after WITH": ([("dbt/tests/leak.sql", None, "with x as (select 1 as a) insert into iceberg.gold_shop.leak select a from x\n")],
                                      "a singular test may only read"),
            # D-PII-6 delta review: versioned model with its own schema/alias.
            "versioned model": ([("dbt/models/schema.yml", "  - name: daily_revenue\n",
                                  "  - name: daily_revenue\n    latest_version: 2\n    versions:\n      - v: 2\n        defined_in: daily_revenue\n"
                                  "        config: {schema: lake, alias: people_copy}\n")],
                                "model daily_revenue property latest_version is not reviewed"),
            # D-PII-6 re-review: a YAML snapshot copying lake.customers into an unregistered table.
            "YAML snapshot": ([("dbt/models/snap.yml", None, "version: 2\nsnapshots:\n  - name: customers_snap\n    relation: source('lake', 'orders')\n"
                                "    config: {schema: lake, database: iceberg, unique_key: order_id, strategy: check, check_cols: all}\n")],
                              "dbt/models/snap.yml: top-level property key snapshots is not reviewed"),
            # D-PII-6 re-review: dbt matches extensions case-insensitively.
            "uppercase .SQL model": ([("dbt/models/gold/leak.SQL", None, "select * from {{ source('lake', 'orders') }} join lake.customers c on true\n")],
                                     "extension '.SQL' is not lowercase"),
            "uppercase .YML snapshot": ([("dbt/models/snap.YML", None, "snapshots:\n  - name: customers_snap\n    relation: source('lake', 'orders')\n")],
                                        "extension '.YML' is not lowercase"),
        }
        tracked = (AUDIT_MACROS, schema_name, project, "dbt/models/schema.yml")
        pristine = {relative: (self.root / relative).read_text(encoding="utf-8") for relative in tracked}
        for name, (edits, needle) in cases.items():
            with self.subTest(name):
                for relative, text in pristine.items():
                    (self.root / relative).write_text(text, encoding="utf-8")
                created = []
                for relative, old, new in edits:
                    if old is None:
                        (self.root / relative).parent.mkdir(parents=True, exist_ok=True)
                        (self.root / relative).write_text(new, encoding="utf-8")
                        created.append(self.root / relative)
                    else:
                        self.replace(relative, old, new)
                self.assertReports(checker.derived_edge_errors(self.root, self.policy()), needle)
                for path in created:
                    path.unlink()

    def test_audit_purge_is_the_only_reviewed_delete(self):
        # #18: the retention delete is one exact statement on the audit table; anything else fails.
        cases = {
            "purge another relation": ("delete from {{ dbt_run_audit_relation() }}", "delete from iceberg.lake.customers",
                                       "the only reviewed delete"),
            "purge without cutoff": ("    where run_started_at < cast(", "    where 1 = 1 or run_started_at < cast(", "the only reviewed delete"),
            "purge literal days": ("interval '{{ dbt_run_audit_retention_days() }}' day", "interval '0' day", "the only reviewed delete"),
            "second delete": ("' day\n", "' day; delete from {{ dbt_run_audit_relation() }}\n", "the only reviewed delete"),
            "delete in the insert macro": ("    insert into {{ dbt_run_audit_relation() }} (",
                                           "    delete from {{ dbt_run_audit_relation() }}; insert into {{ dbt_run_audit_relation() }} (",
                                           "SQL keyword 'delete'"),
        }
        pristine = (self.root / AUDIT_MACROS).read_text(encoding="utf-8")
        for name, (old, new, needle) in cases.items():
            with self.subTest(name):
                (self.root / AUDIT_MACROS).write_text(pristine, encoding="utf-8")
                self.replace(AUDIT_MACROS, old, new)
                self.assertReports(checker.derived_edge_errors(self.root, self.policy()), needle)

    def test_audit_retention_is_declared_and_matches_the_macro(self):
        self.assertEqual(checker.run_metadata_errors(self.root, self.policy()), [])
        value = "{{ return(90) }}"
        pristine = (self.root / AUDIT_MACROS).read_text(encoding="utf-8")
        for new in ("{{ return(0) }}", "{{ return(-1) }}", "{{ return('') }}", "{{ return() }}", "{{ return(none) }}",
                    "{{ return(var('days', 90)) }}"):
            with self.subTest(new):
                (self.root / AUDIT_MACROS).write_text(pristine, encoding="utf-8")
                self.replace(AUDIT_MACROS, value, new)
                self.assertReports(checker.run_metadata_errors(self.root, self.policy()), "one positive integer literal")
        (self.root / AUDIT_MACROS).write_text(pristine, encoding="utf-8")
        self.replace(AUDIT_MACROS, value, "{{ return(30) }}")
        self.assertReports(checker.run_metadata_errors(self.root, self.policy()), "retention expected 'P30D', actual 'P90D'")
        (self.root / AUDIT_MACROS).write_text(pristine, encoding="utf-8")
        for name, mutate, needle in (
                ("missing section", lambda p: p.pop("run_metadata_tables"), "run_metadata_tables"),
                ("empty section", lambda p: p.update(run_metadata_tables=[]), "run_metadata_tables"),
                ("other table", lambda p: p["run_metadata_tables"][0].update(id="iceberg.lake.orders"), "run_metadata_tables"),
                ("no owner", lambda p: p["run_metadata_tables"][0].pop("owner"), "owner"),
                ("bad classification", lambda p: p["run_metadata_tables"][0].update(classification="public"), "classification"),
                ("zero retention", lambda p: p["run_metadata_tables"][0].update(retention="P0D"), "retention expected 'P90D'"),
        ):
            with self.subTest(name):
                policy = self.policy()
                mutate(policy)
                self.assertReports(checker.run_metadata_errors(self.root, policy), needle)

    def test_audit_retention_ignores_commented_out_values(self):
        value = "{{ return(90) }}"
        for new in ("{{ return(0) }}{# {{ return(90) }} #}", "{# {{ return(90) }} #}{{ return(0) }}"):
            with self.subTest(new):
                pristine = (self.root / AUDIT_MACROS).read_text(encoding="utf-8")
                self.replace(AUDIT_MACROS, value, new)
                self.assertReports(checker.run_metadata_errors(self.root, self.policy()), "one positive integer literal")
                (self.root / AUDIT_MACROS).write_text(pristine, encoding="utf-8")
        # A commented-out copy of the whole macro does not stand in for the real one either.
        self.replace(AUDIT_MACROS, value, "{{ return(0) }}")
        path = self.root / AUDIT_MACROS
        path.write_text("{# {% macro dbt_run_audit_retention_days() -%}{{ return(90) }}{%- endmacro %} #}\n"
                        + path.read_text(encoding="utf-8"), encoding="utf-8")
        self.assertReports(checker.run_metadata_errors(self.root, self.policy()), "one positive integer literal")

    def test_audit_retention_entry_rejects_unknown_and_duplicate_keys(self):
        policy = self.policy()
        policy["run_metadata_tables"][0]["retention_override"] = "P1D"
        self.assertReports(checker.run_metadata_errors(self.root, policy), "unknown key 'retention_override'")
        relative = "policies/data-standards.yaml"
        pristine = (self.root / relative).read_text(encoding="utf-8")
        for old, new, key in (
                ("    retention: P90D\n", "    retention: P1D\n    retention: P90D\n", "retention"),
                ("run_metadata_tables:\n", "run_metadata_tables: []\nrun_metadata_tables:\n", "run_metadata_tables"),
        ):
            with self.subTest(key):
                head, found, tail = pristine.rpartition(old)
                self.assertTrue(found)
                (self.root / relative).write_text(head + new + tail, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, f"duplicate key '{key}'"):
                    self.policy()

    def test_registered_production_seed_must_be_a_root(self):
        # D-PII-6: a production seed is accepted only as a registered root; a ref() to it is an edge.
        self.replace("dbt/dbt_project.yml", "    +schema: fixtures\n", "    +schema: fixtures\n    prod:\n      +enabled: true\n      +schema: lake\n")
        (self.root / "dbt/seeds/prod").mkdir(parents=True)
        (self.root / "dbt/seeds/prod/regions.csv").write_text("region_id,name\n1,north\n", encoding="utf-8")
        policy = self.policy()
        seed = {"id": "iceberg.lake.regions", "metadata": {"classification": "internal"}, "columns": {}, "root": "Reviewed reference CSV."}
        policy["tables"].append(seed)
        self.assertEqual(checker.derived_edge_errors(self.root, policy), [])
        self.replace(GOLD, "from {{ ref('orders') }}\n", "from {{ ref('orders') }}\njoin {{ ref('regions') }} r on true\n")
        self.assertReports(checker.derived_edge_errors(self.root, policy), "iceberg.gold_shop.daily_revenue derived_from is missing iceberg.lake.regions")
        seed.pop("root")
        seed["derived_from"] = ["iceberg.lake.customers"]
        self.assertReports(checker.derived_edge_errors(self.root, policy), "iceberg.lake.regions is built by a dbt seed in production and must declare root")

    def test_exposure_depends_on_must_resolve(self):
        # #95: the real exposures pass; a dependency on anything that does not exist fails.
        exposures = "dbt/models/exposures.yml"
        declared = yaml.safe_load((self.root / exposures).read_text(encoding="utf-8"))["exposures"]
        self.assertTrue(declared)
        self.assertEqual(checker.derived_edge_errors(self.root, self.policy()), [])
        entry = "      - source('lake', 'orders')\n"
        pristine = (self.root / exposures).read_text(encoding="utf-8")
        for new, needle in (
                ("      - ref('daily_revenue')\n", None),
                ("      - ref('nope')\n", "depends_on ref('nope') does not resolve to a model"),
                ("      - ref('orders_fixture')\n", "does not resolve to a model"),
                ("      - source('lake', 'events_enriched')\n", "does not resolve to a source table"),
                ("      - source('nope', 'orders')\n", "does not resolve to a source table"),
                ("      - lake.orders\n", "is not a literal ref('model') or source('name', 'table')"),
                ("      []\n", "depends_on must be a non-empty list"),
                (entry + "    config: {enabled: true}\n", "property config is not reviewed"),
                (entry + '    label: "{{ run_query(1) }}"\n', "contains Jinja"),
        ):
            with self.subTest(new):
                (self.root / exposures).write_text(pristine, encoding="utf-8")
                self.replace(exposures, entry, new)
                errors = checker.derived_edge_errors(self.root, self.policy())
                if needle is None:
                    self.assertEqual(errors, [])
                else:
                    self.assertReports(errors, needle)

    def test_registry_file_is_unchanged_by_the_copy(self):
        # Guard against a test silently editing the real registry.
        self.assertEqual(
            yaml.safe_load((ROOT / "policies/data-standards.yaml").read_text(encoding="utf-8")),
            yaml.safe_load((self.root / "policies/data-standards.yaml").read_text(encoding="utf-8")),
        )


class MaskTypeGateTest(unittest.TestCase):
    """D-PII-9 (#8): `hash`/`partial` column masks only on columns Trino sees as unbounded varchar.
    Cases mutate the same scratch copy of the real registry and DDL and run the real CLI entry."""

    setUp = LineageEdgesTest.setUp
    tearDown = LineageEdgesTest.tearDown
    replace = LineageEdgesTest.replace

    def run_gate(self, resource: str, mask: dict, engine: str | None = None) -> tuple[int, str]:
        resources = yaml.safe_load((ROOT / "policies/resources.yaml").read_text(encoding="utf-8"))
        items = resources["resources"]
        entry = next((item for item in items if item["resource"] == resource and item.get("engine") == engine), None)
        if entry is None:
            entry = {"resource": resource, "classification": "internal", "grants": []}
            items.append(entry)
        entry["grants"].append({"roles": ["analysts"], "privileges": ["select"], "columnMask": mask})
        path = self.root / "policies/resources.yaml"
        path.write_text(yaml.safe_dump(resources), encoding="utf-8")
        argv = ["check-data-standards.py", "--root", str(self.root),
                "--policy", str(self.root / "policies/data-standards.yaml"), "--resources", str(path)]
        out = io.StringIO()
        with mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = checker.main()
        return code, out.getvalue()

    def assert_rejected(self, resource: str, column: str, kind: str, type_text: str, engine: str | None = None) -> None:
        code, output = self.run_gate(resource, {column: kind}, engine)
        self.assertEqual(code, 1, output)
        expected = f"resource {resource} column {column}: {kind} mask needs an unbounded varchar column, type is {type_text}"
        self.assertIn(expected, output)
        self.assertIn('use "null"', output)

    def assert_accepted(self, resource: str, mask: dict) -> None:
        code, output = self.run_gate(resource, mask)
        self.assertEqual(code, 0, output)

    def retype(self, new: str) -> None:
        self.replace(CDC_CUSTOMERS, "city STRING,\n    created_at TIMESTAMP(3)", f"city {new},\n    created_at TIMESTAMP(3)")

    def test_string_columns_accept_hash_and_partial(self):
        self.assert_accepted("lake.customers", {"email": "hash", "name": "partial", "city": "null"})

    def test_null_is_accepted_on_any_type_of_a_known_column(self):
        self.assert_accepted("lake.customers", {"customer_id": "null", "created_at": "null"})
        self.assert_accepted("gold_shop.daily_revenue", {"order_date": "null", "completed_revenue": "null"})

    def test_integer_and_timestamp_are_rejected(self):
        for kind in ("hash", "partial"):
            self.assert_rejected("lake.customers", "customer_id", kind, "INT")
        self.assert_rejected("lake.customers", "created_at", "hash", "TIMESTAMP(3)")

    def test_bounded_and_non_string_types_are_rejected(self):
        original = (self.root / CDC_CUSTOMERS).read_text(encoding="utf-8")
        for declared in ("VARCHAR(10)", "VARCHAR", "CHAR(3)", "CHAR", "VARBINARY(8)", "BYTES", "STRING ARRAY", "ARRAY<STRING>"):
            with self.subTest(declared):
                (self.root / CDC_CUSTOMERS).write_text(original, encoding="utf-8")
                self.retype(declared)
                self.assert_rejected("lake.customers", "city", "partial", declared)

    def test_string_with_constraints_is_accepted(self):
        self.retype("STRING NOT NULL COMMENT 'home city'")
        self.assert_accepted("lake.customers", {"city": "hash"})

    def test_dbt_model_columns_have_no_trusted_type(self):
        for resource, column in (("silver_shop.orders", "status"), ("gold_shop.daily_revenue", "order_date")):
            self.assert_rejected(resource, column, "hash", "undeclared")

    def test_postgres_resources_are_rejected(self):
        self.assert_rejected("public.customers", "name", "partial", "VARCHAR(100) NOT NULL", engine="postgres")

    def test_unknown_column_is_rejected_for_every_mask_kind(self):
        for kind in ("hash", "partial", "null"):
            code, output = self.run_gate("lake.customers", {"nickname": kind})
            self.assertEqual(code, 1, output)
            self.assertIn(f"resource lake.customers column nickname: {kind} mask on an unknown column", output)

    def test_unregistered_resource_is_rejected_for_every_mask_kind(self):
        for kind in ("hash", "partial", "null"):
            code, output = self.run_gate("lake.unlisted", {"name": kind})
            self.assertEqual(code, 1, output)
            self.assertIn(f"resource lake.unlisted column name: {kind} mask on a resource with no registry entry", output)

    def test_registry_entry_pointing_at_another_ddl_object_is_rejected(self):
        self.replace("policies/data-standards.yaml", "id: iceberg.lake.orders\n", "id: iceberg.lake.orders_alias\n")
        self.replace("policies/data-standards.yaml", "derived_from: [iceberg.lake.orders]", "derived_from: [iceberg.lake.orders_alias]")
        code, output = self.run_gate("lake.orders_alias", {"status": "hash"})
        self.assertEqual(code, 1, output)
        self.assertIn("resource lake.orders_alias column status: hash mask needs an unbounded varchar column, type is undeclared", output)


if __name__ == "__main__":
    unittest.main()
