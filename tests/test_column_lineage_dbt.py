#!/usr/bin/env python3
"""Offline dbt model lineage: repository connectivity and fail-closed fixtures (#19, #88)."""

import importlib.util
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import column_lineage_impact as impact_mod  # noqa: E402


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gen = load('gen_dbt', 'scripts/ci/check-column-lineage.py')
sens = load('sens_dbt', 'scripts/ci/check-column-lineage-sensitivity.py')

SILVER = 'lakekeeper.silver_shop.orders'
GOLD = 'lakekeeper.gold_shop.daily_revenue'
LAKE = 'lakekeeper.lake.orders'


def by_target(report):
    return {t['target']: t for t in report['transformations'] if t['path'].startswith('dbt/')}


def columns(transformation):
    return {c['target_column']: sorted(f"{s['dataset']}.{s['column']}" for s in c['sources'])
            for c in transformation['columns']}


class RepositoryDbtLineageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = gen.generate(ROOT)

    def test_models_resolved_and_connected(self):
        models = by_target(self.report)
        self.assertEqual(sorted(models), [GOLD, SILVER])
        self.assertTrue(all(t['status'] == 'resolved' for t in models.values()), models)
        self.assertEqual(columns(models[SILVER]), {c: [f'{LAKE}.{c}'] for c in
                         ('order_id', 'customer_id', 'total_amount', 'status', 'updated_at')})
        self.assertEqual(columns(models[GOLD]), {
            'order_date': [f'{SILVER}.updated_at'], 'order_count': [],
            'completed_order_count': [f'{SILVER}.status'],
            'completed_revenue': [f'{SILVER}.status', f'{SILVER}.total_amount']})

    def test_source_change_reaches_silver_and_gold(self):
        aliases = impact_mod.load_aliases(ROOT / 'policies/column-lineage-sources.yaml')
        for name in ('cdc_orders_source.status', 'postgres.public.orders.status'):
            found = {d['column'] for d in impact_mod.impact(self.report, name, aliases=aliases)['downstream']}
            self.assertTrue({f'{SILVER}.status', f'{GOLD}.completed_revenue'} <= found, found)

    def test_every_dbt_input_is_a_report_output(self):
        targets = {t['target'] for t in self.report['transformations']}
        for t in by_target(self.report).values():
            for c in t['columns']:
                for s in c['sources']:
                    self.assertIn(s['dataset'], targets)

    def test_inputs_cover_resolution_files(self):
        paths = {i['path'] for i in self.report['inputs']}
        for expected in ('dbt/dbt_project.yml', 'dbt/profiles.yml', 'dbt/models/sources.yml',
                         'dbt/models/schema.yml', 'dbt/macros/generate_schema_name.sql', 'dbt/macros/dbt_run_audit.sql',
                         'dbt/models/silver/orders.sql', 'dbt/models/gold/daily_revenue.sql'):
            self.assertIn(expected, paths)

    def test_catalog_alias_matches_one_warehouse(self):
        flink = (ROOT / 'gitops/charts/beluga-data/files/flink-sql/cdc_orders.sql').read_text()
        trino = (ROOT / 'gitops/charts/beluga-data/templates/06-trino.yaml').read_text()
        self.assertIn('CREATE CATALOG lakekeeper', flink)
        self.assertIn("'warehouse' = 'lake'", flink)
        self.assertIn('iceberg.rest-catalog.warehouse=lake', trino)


class FailClosedDbtLineageTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        shutil.copytree(ROOT / 'dbt', self.root / 'dbt',
                        ignore=shutil.ignore_patterns('target', 'logs'))
        self.silver = self.root / 'dbt/models/silver/orders.sql'
        self.gold = self.root / 'dbt/models/gold/daily_revenue.sql'

    def models(self):
        return by_target(gen.generate(self.root))

    def edit(self, path, old, new):
        text = path.read_text()
        self.assertIn(old, text)
        path.write_text(text.replace(old, new, 1))

    def assert_unknown(self, transformation, fragment):
        reasons = list(transformation['reasons'])
        for c in transformation['columns']:
            reasons += c['reasons']
            if c['status'] == 'unknown':
                self.assertEqual(c['sources'], [])
        self.assertEqual(transformation['status'], 'unknown', transformation)
        self.assertTrue(any(fragment in r for r in reasons), reasons)

    def test_unresolved_jinja_is_reported_and_propagates(self):
        for snippet in ("{{ var('x') }}", '{% for x in y %}{% endfor %}', "{{ ref('a', 'b') }}",
                        "{% if target.name == 'trino' %} where 1 = 1 {% endif %}",
                        "{% if target.name == 'ci' %} a {% else %} b {% endif %}", '{{ some_macro() }}'):
            with self.subTest(snippet=snippet):
                original = self.silver.read_text()
                self.silver.write_text(original + '\n' + snippet + '\n')
                models = self.models()
                self.assert_unknown(models[SILVER], 'unresolved Jinja')
                self.assert_unknown(models[GOLD], 'upstream model unresolved')
                self.silver.write_text(original)

    def test_unknown_ref_source_and_hardcoded_relation(self):
        for old, new in (("{{ source('lake', 'orders') }}", "{{ source('lake', 'missing') }}"),
                         ("{{ source('lake', 'orders') }}", "{{ ref('missing') }}"),
                         ("{{ source('lake', 'orders') }}", 'iceberg.lake.orders')):
            with self.subTest(new=new):
                original = self.silver.read_text()
                self.edit(self.silver, old, new)
                self.assertEqual(self.models()[SILVER]['status'], 'unknown')
                self.silver.write_text(original)

    def test_referenced_window_column_is_unknown(self):
        self.edit(self.silver, 'select order_id, customer_id', 'select row_rank, customer_id')
        self.assert_unknown(self.models()[SILVER], 'window')

    def test_unknown_column_stays_unknown_through_ref(self):
        self.edit(self.silver, 'total_amount, status, updated_at\nfrom ranked', 'total_amount, row_rank as status, updated_at\nfrom ranked')
        gold = self.models()[GOLD]
        self.assert_unknown(gold, 'upstream column unresolved')
        self.assertEqual(columns(gold)['order_date'], [f'{SILVER}.updated_at'])

    def test_project_macro_overrides_fail_closed(self):
        for snippet in ('{% macro ref(a) %}x{% endmacro %}', '{%- macro source(a, b) -%}x{%- endmacro -%}',
                        '{% macro config() %}{% endmacro %}', '{% macro generate_alias_name(a, node) %}x{% endmacro %}',
                        '{% macro generate_database_name(a, node) %}x{% endmacro %}',
                        '{% macro trino__type_string() %}x{% endmacro %}', '{% macro default__create_table_as() %}{% endmacro %}',
                        "{% materialization table, adapter='trino' %}{% endmaterialization %}",
                        '{% macro generate_schema_name(a, b) %}x{% endmacro %}'):
            with self.subTest(snippet=snippet):
                path = self.root / 'dbt/macros/override.sql'
                path.write_text(snippet + '\n')
                for t in self.models().values():
                    self.assert_unknown(t, 'macro')
                path.unlink()
        generic = self.root / 'dbt/tests/generic/g.sql'
        generic.parent.mkdir(parents=True)
        generic.write_text('{% macro ref(a) %}x{% endmacro %}\n')
        self.assert_unknown(self.models()[SILVER], 'macro')

    def test_root_model_config_and_unsupported_project_settings_raise(self):
        project = self.root / 'dbt/dbt_project.yml'
        original = project.read_text()
        for old, new in (('models:\n  beluga:', 'models:\n  +schema: x\n  beluga:'),
                         ('models:\n  beluga:', 'models:\n  +alias: x\n  beluga:'),
                         ('models:\n  beluga:', 'dispatch: []\nmodels:\n  beluga:')):
            with self.subTest(new=new):
                self.edit(project, old, new)
                with self.assertRaises(ValueError):
                    gen.generate(self.root)
                project.write_text(original)

    def test_snapshots_and_packages_raise(self):
        for name in ('snapshots/s.sql', 'packages.yml', 'dependencies.yml'):
            with self.subTest(name=name):
                path = self.root / 'dbt' / name
                path.parent.mkdir(exist_ok=True)
                path.write_text('packages: []\n')
                with self.assertRaises(ValueError):
                    gen.generate(self.root)
                path.unlink()

    def test_keyword_named_column_missing_from_partial_source_is_unknown(self):
        for column in ('date', 'day', 'hour', 'timestamp'):
            for expr in (column, f'coalesce({column}, order_id)', f'order_id + {column}'):
                with self.subTest(expr=expr):
                    self.silver.write_text(f"select {expr} as x from {{{{ source('lake', 'orders') }}}}\n")
                    self.assert_unknown(self.models()[SILVER], 'unresolved or ambiguous column')

    def test_type_and_interval_positions_are_not_columns(self):
        self.silver.write_text("select cast(order_id as date) as a, updated_at + interval '1' day as b, "
                               "date '2020-01-01' as c from {{ source('lake', 'orders') }}\n")
        silver = self.models()[SILVER]
        self.assertEqual(silver['status'], 'resolved', silver)
        self.assertEqual(columns(silver)['b'], [f'{LAKE}.updated_at'])

    def test_hardcoded_name_is_not_accepted_because_another_model_declared_it(self):
        extra = self.root / 'dbt/models/gold/zz.sql'
        extra.write_text('select status from lakekeeper.lake.orders\n')
        self.assert_unknown(self.models()['lakekeeper.gold_shop.zz'], 'not a ref()')
        self.silver.write_text("select a.status from {{ source('lake', 'orders') }} as a "
                               "join lakekeeper.lake.orders as b on a.order_id = b.order_id\n")
        self.assert_unknown(self.models()[SILVER], 'not a ref()')

    def test_star_over_source_is_unknown(self):
        self.silver.write_text("select * from {{ source('lake', 'orders') }}\n")
        self.assert_unknown(self.models()[SILVER], 'wildcard')

    def test_unsupported_cte_only_matters_when_referenced(self):
        self.silver.write_text("with bad as (select order_id from {{ source('lake', 'orders') }} where order_id in (select 1)), "
                               "good as (select order_id from {{ source('lake', 'orders') }}) select order_id from good\n")
        self.assertEqual(self.models()[SILVER]['status'], 'resolved')
        self.edit(self.silver, 'from good\n', 'from bad\n')
        self.assert_unknown(self.models()[SILVER], 'nested')

    def test_naming_overrides_fail_closed(self):
        self.edit(self.root / 'dbt/models/schema.yml', 'contract:', 'alias: other\n      contract:')
        self.assert_unknown(self.models()[GOLD], 'config')

    def test_changed_schema_macro_fails_closed(self):
        self.edit(self.root / 'dbt/macros/generate_schema_name.sql', 'else target.schema', "else 'x'")
        for t in self.models().values():
            self.assert_unknown(t, 'generate_schema_name')

    def test_unsupported_project_config_and_missing_project_raise(self):
        self.edit(self.root / 'dbt/dbt_project.yml', '+materialized: table', '+alias: x')
        with self.assertRaises(ValueError):
            gen.generate(self.root)
        (self.root / 'dbt/dbt_project.yml').unlink()
        with self.assertRaises(ValueError):
            gen.generate(self.root)

    def test_exposures_are_accepted_and_other_property_keys_are_not(self):
        path = self.root / 'dbt/models/extra.yml'
        path.write_text("version: 2\nexposures:\n  - {name: x, type: dashboard, depends_on: [\"ref('orders')\"]}\n")
        self.assertEqual({t['status'] for t in self.models().values()}, {'resolved'})
        for key in ('metrics', 'semantic_models', 'seeds', 'snapshots', 'macros', 'unit_tests'):
            with self.subTest(key=key):
                path.write_text(f'version: 2\nexposures: []\n{key}: []\n')
                with self.assertRaises(ValueError):
                    gen.generate(self.root)

    def test_non_sql_model_raises(self):
        (self.root / 'dbt/models/gold/extra.py').write_text('def model(dbt, session): pass\n')
        with self.assertRaises(ValueError):
            gen.generate(self.root)


class SensitivityDbtTests(unittest.TestCase):
    def test_resolved_columns_of_partly_unknown_model_are_still_propagated(self):
        policy = sens.load_yaml(ROOT / 'policies/data-standards.yaml')
        mapping = sens.load_yaml(ROOT / 'policies/column-lineage-sources.yaml')
        report = json.loads(json.dumps(gen.generate(ROOT)))
        silver = by_target(report)[SILVER]
        silver['columns'][0]['sources'] = [{'dataset': 'lakekeeper.lake.customers', 'column': 'email'}]
        silver['columns'][1].update(status='unknown', sources=[], reasons=['x'])
        silver['status'] = 'unknown'
        mapping['unresolved_allowlist'].append({'path': silver['path'], 'target': SILVER, 'reviewed': True,
                                                'reason': 'test', 'statement_sha256': 'a' * 64})
        violations, _ = sens.check(report, policy, mapping, lambda path, index: 'a' * 64 if path == silver['path'] else None)
        self.assertTrue(any('[sensitivity-downgrade]' in v and SILVER in v for v in violations), violations)
        found = impact_mod.impact(report, 'lakekeeper.lake.customers.email')['downstream']
        self.assertIn(f'{SILVER}.order_id', [d['column'] for d in found])

    def test_dbt_allowlist_hash_covers_resolution_files(self):
        with tempfile.TemporaryDirectory() as directory:
            shutil.copytree(ROOT / 'dbt', Path(directory) / 'dbt', ignore=shutil.ignore_patterns('target', 'logs'))
            digest = lambda: sens.file_statement_hash(directory)('dbt/models/silver/orders.sql', 1)
            for name in ('models/sources.yml', 'dbt_project.yml', 'profiles.yml'):
                with self.subTest(name=name):
                    before = digest()
                    path = Path(directory) / 'dbt' / name
                    path.write_text(path.read_text() + '# changed\n')
                    self.assertNotEqual(before, digest())

    def test_dbt_allowlist_hash_covers_whole_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'dbt/models/m.sql'
            path.parent.mkdir(parents=True)
            for name in ('dbt_project.yml', 'profiles.yml'):
                (path.parents[1] / name).write_text('{}\n')
            path.write_text("select 1 as a\n")
            first = sens.file_statement_hash(directory)('dbt/models/m.sql', 1)
            path.write_text("-- {{ var('x') }}\nselect 1 as a\n")
            self.assertNotEqual(first, sens.file_statement_hash(directory)('dbt/models/m.sql', 1))

    def test_mapped_dbt_target_uses_registry_classification(self):
        policy = sens.load_yaml(ROOT / 'policies/data-standards.yaml')
        mapping = sens.load_yaml(ROOT / 'policies/column-lineage-sources.yaml')
        report = json.loads(json.dumps(gen.generate(ROOT)))
        silver = by_target(report)[SILVER]
        silver['columns'][0]['sources'] = [{'dataset': 'lakekeeper.lake.customers', 'column': 'email'}]
        violations, _ = sens.check(report, policy, mapping)
        self.assertTrue(any('[sensitivity-downgrade]' in v and SILVER in v for v in violations), violations)


if __name__ == '__main__':
    unittest.main()
