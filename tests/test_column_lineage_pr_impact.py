#!/usr/bin/env python3
"""Tests for the pull-request column-lineage impact summary (scripts/ci/column-lineage-pr-impact.py, #19)."""

import importlib.util
import html
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/ci/column-lineage-pr-impact.py'


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


generator = load('check_column_lineage', ROOT / 'scripts/ci/check-column-lineage.py')

SQL = {
    'sql/a.sql': '''CREATE TABLE src (id INT, email STRING, city STRING);
CREATE TABLE mid (id INT, contact STRING);
INSERT INTO mid SELECT id, email FROM src;
CREATE VIEW leaf AS SELECT contact FROM mid;
''',
}
EXPOSURES = '''version: 2
exposures:
  - name: contact_dashboard
    type: dashboard
    depends_on: [ref('leaf')]
  - name: unrelated
    type: dashboard
    depends_on: [ref('other')]
'''
DBT = {
    'dbt/dbt_project.yml': 'name: beluga\nprofile: beluga\nmodel-paths: [models]\nmodels:\n  beluga:\n    silver:\n      +schema: silver_shop\n    gold:\n      +schema: gold_shop\n',
    'dbt/profiles.yml': 'beluga:\n  outputs:\n    trino:\n      database: iceberg\n      schema: s\n',
    'dbt/macros/generate_schema_name.sql': (
        '{% macro generate_schema_name(custom_schema_name, node) -%} '
        '{{ custom_schema_name | trim if custom_schema_name else target.schema }} {%- endmacro %}\n'),
}
SOURCES = '''version: 2
sources:
  - name: lake
    database: iceberg
    schema: lake
    tables:
      - name: orders
        columns:
          - {name: order_id, data_type: integer}
          - {name: total_amount, data_type: 'decimal(10,2)', description: d}
'''
MEDALLION = {
    **DBT,
    'sql/a.sql': '''CREATE TABLE cdc_orders_source (order_id INT, total_amount STRING);
INSERT INTO lakekeeper.lake.orders (order_id, total_amount) SELECT order_id, CAST(total_amount AS DECIMAL(10,2)) AS total_amount FROM cdc_orders_source;
''',
    'dbt/models/sources.yml': SOURCES,
    'dbt/models/silver/orders.sql': (
        "select order_id, cast(total_amount as decimal(10,2)) as total_amount from {{ source('lake', 'orders') }}\n"),
    'dbt/models/gold/revenue.sql': "select sum(total_amount) as revenue from {{ ref('orders') }}\n",
    'dbt/models/exposures.yml': '''version: 2
exposures:
  - name: bronze_dashboard
    type: dashboard
    depends_on:
      - source('lake', 'orders')
  - name: gold_report
    type: dashboard
    depends_on: [ref('revenue')]
''',
}


# Source database -> CDC -> lake, linked only by the declared mapping. No statement here is unresolved.
PIPELINE = {
    'sql/pg.sql': '''CREATE TABLE orders (order_id INT, status VARCHAR(20), note VARCHAR(20));
INSERT INTO orders VALUES (1, 'a', 'b');
''',
    'sql/cdc.sql': '''CREATE TABLE cdc_orders_source (order_id INT, status STRING) WITH ('topic' = 'cdc.public.orders');
CREATE TABLE lake_orders (order_id INT, status STRING);
INSERT INTO lake_orders SELECT order_id, status FROM cdc_orders_source;
''',
    'policies/column-lineage-sources.yaml': 'datasets:\n  cdc_orders_source:\n    table: postgres.public.orders\n',
    'policies/data-standards.yaml': ('tables:\n  - id: postgres.public.orders\n    source: sql/pg.sql\n'
                                     '    ddl_object: orders\n'),
    'gitops/t/connector.yaml': ('"connector.class": "io.debezium.connector.postgresql.PostgresConnector",\n'
                                '"table.include.list": "public.orders,public.customers",\n'
                                '"decimal.handling.mode": "string",\n'),
    'gitops/t/jobs.yaml': 'submit /work/cdc.sql\n',
    'gitops/t/topics.yaml': 'topicName: cdc.public.orders\npartitions: 1\n',
    'gitops/t/unrelated.yaml': 'replicas: 1\n',
}


class Repo:
    def __init__(self, path):
        self.path = Path(path)
        self.git('init', '-q', '-b', 'main')

    def git(self, *args):
        env = {**os.environ, 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}
        return subprocess.run(['git', '-C', str(self.path), '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                               '-c', 'commit.gpgsign=false', *args], check=True, capture_output=True,
                              text=True, env=env).stdout.strip()

    def commit(self, files, report=True):
        for name, text in files.items():
            target = self.path / name
            if text is None:
                target.unlink()
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding='utf-8')
        if report:
            out = self.path / generator.REPORT
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(generator.generate(self.path)), encoding='utf-8')
        self.git('add', '-A')
        self.git('commit', '-q', '--allow-empty', '-m', 'c')
        return self.git('rev-parse', 'HEAD')


class PrImpactTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Repo(tmp.name)

    def run_script(self, base, head, script=SCRIPT):
        with tempfile.NamedTemporaryFile(delete=False) as handle:
            summary = Path(handle.name)
        self.addCleanup(summary.unlink)
        env = {**os.environ, 'BASE_SHA': base, 'HEAD_SHA': head, 'GITHUB_STEP_SUMMARY': str(summary)}
        proc = subprocess.run([sys.executable, str(script), '--repo', str(self.repo.path)],
                              capture_output=True, text=True, env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        self.raw = summary.read_text(encoding='utf-8')
        return html.unescape(self.raw)

    def change(self, old, new, base_files=None):
        base = self.repo.commit(base_files or SQL)
        sql = (self.repo.path / 'sql/a.sql').read_text()
        self.assertIn(old, sql)
        head = self.repo.commit({'sql/a.sql': sql.replace(old, new)})
        return self.run_script(base, head)

    def section(self, text, title):
        return text.split(f'### {title}', 1)[1].split('\n### ', 1)[0]

    def test_no_change_says_so_without_claiming_no_impact(self):
        base = self.repo.commit(SQL)
        head = self.repo.commit({'README.md': 'x'})
        text = self.run_script(base, head)
        self.assertIn('No column changes detected', text)
        self.assertNotIn('cannot determine', text.lower())
        self.assertIn('none declared', text)

    def test_source_type_change_lists_transitive_downstream(self):
        text = self.change('email STRING', 'email VARCHAR')
        self.assertIn('src.email', self.section(text, 'Changed columns'))
        down = self.section(text, 'Affected downstream columns')
        self.assertIn('mid.contact', down)
        self.assertIn('leaf.contact', down)
        self.assertNotIn('mid.id', down)

    def test_removed_source_column_uses_base_edges(self):
        base = self.repo.commit(SQL)
        head = self.repo.commit({'sql/a.sql': SQL['sql/a.sql'].replace(', email STRING', '')})
        text = self.run_script(base, head)
        self.assertIn('removed', self.section(text, 'Changed columns'))
        self.assertIn('leaf.contact', self.section(text, 'Affected downstream columns'))
        self.assertIn('Cannot determine', text)

    def test_expression_change_marks_only_that_output(self):
        text = self.change('SELECT id, email FROM', 'SELECT id, upper(email) FROM')
        changed = self.section(text, 'Changed columns')
        self.assertIn('mid.contact', changed)
        self.assertNotIn('mid.id', changed)
        self.assertIn('leaf.contact', self.section(text, 'Affected downstream columns'))

    def test_filter_change_marks_every_output_of_the_statement(self):
        text = self.change('FROM src;', "FROM src WHERE city = 'x';")
        changed = self.section(text, 'Changed columns')
        self.assertIn('mid.id', changed)
        self.assertIn('mid.contact', changed)

    def test_comment_only_change_is_not_a_column_change(self):
        text = self.change('CREATE TABLE src', '-- note\nCREATE TABLE src')
        self.assertIn('No column changes detected', text)

    def test_unresolved_head_is_never_no_impact(self):
        text = self.change('SELECT id, email FROM', 'SELECT id, mystery(email) FROM')
        self.assertIn('Cannot determine', text)
        self.assertNotIn('No column changes detected', text)
        self.assertIn('mid', self.section(text, 'Unresolved in the head report'))

    def test_alter_statement_is_incomplete(self):
        text = self.change('CREATE VIEW leaf', 'ALTER TABLE src DROP COLUMN city;\nCREATE VIEW leaf')
        self.assertIn('Cannot determine', text)
        self.assertNotIn('No column changes detected', text)

    def test_stale_report_is_incomplete(self):
        base = self.repo.commit(SQL)
        head = self.repo.commit({'sql/a.sql': SQL['sql/a.sql'].replace('email STRING', 'email INT')}, report=False)
        text = self.run_script(base, head)
        self.assertIn('Cannot determine', text)
        self.assertIn('stale', text)

    def test_uncovered_sql_is_incomplete(self):
        base = self.repo.commit(SQL)
        head = self.repo.commit({'dbt/models/x.sql': 'select 1'}, report=False)
        self.assertIn('Cannot determine', self.run_script(base, head))

    def test_unavailable_base(self):
        head = self.repo.commit(SQL)
        for base in ('', '0' * 40, '--output=x'):
            text = self.run_script(base, head)
            self.assertIn('Cannot determine', text)
            self.assertNotIn('No column changes detected', text)

    def test_base_without_report(self):
        base = self.repo.commit({'README.md': 'x'}, report=False)
        head = self.repo.commit(SQL)
        self.assertIn('Cannot determine', self.run_script(base, head))

    def test_malformed_report_does_not_fail_the_job(self):
        base = self.repo.commit(SQL)
        head = self.repo.commit({str(generator.REPORT): '{"version": 1, "transformations": [], "inputs": 5}'},
                                report=False)
        self.assertIn('Cannot determine', self.run_script(base, head))
        self.assertIn('Traceback', self.stderr)
        self.assertIn('::warning::Column lineage impact analysis crashed; see the step log.\n', self.stdout)
        token = self.stderr.split('::stop-commands::', 1)[1].split('\n', 1)[0]
        self.assertTrue(self.stderr.rstrip().endswith(f'::{token}::'))

    def test_compares_from_merge_base(self):
        start = self.repo.commit(SQL)
        self.repo.git('checkout', '-q', '-b', 'pr')
        head = self.repo.commit({'README.md': 'x'})
        self.repo.git('checkout', '-q', 'main')
        base = self.repo.commit({'sql/a.sql': SQL['sql/a.sql'].replace('email STRING', 'email INT')})
        self.assertNotEqual(start, base)
        self.assertIn('No column changes detected', self.run_script(base, head))

    def test_exposures_affected(self):
        files = {**SQL, **DBT, 'dbt/models/exposures.yml': EXPOSURES}
        text = self.change('email STRING', 'email VARCHAR', files)
        section = self.section(text, 'Exposures')
        self.assertIn('contact_dashboard', section)
        # 'other' is not a dataset the lineage report knows, so it cannot be ruled out.
        self.assertIn('unrelated', section)
        self.assertIn('cannot determine', section.lower())

    def test_broken_exposure_yaml_is_incomplete(self):
        base = self.repo.commit(SQL)
        self.repo.commit({'sql/a.sql': SQL['sql/a.sql'].replace('email STRING', 'email VARCHAR')})
        head = self.repo.commit({'dbt/models/e.yml': 'exposures: [\n'}, report=False)
        text = self.run_script(base, head)
        self.assertIn('cannot determine', self.section(text, 'Exposures').lower())

    def test_untrusted_names_are_escaped(self):
        evil = '"<img src=x>|[a](http://e) @team $(touch pwned)\n::error::x"'
        self.change('email STRING', f'email STRING, {evil} INT')
        for marker in ('<img', '](', '@team', '$(', '\n::'):
            self.assertNotIn(marker, self.raw)
        self.assertNotIn('<img', self.stdout)
        self.assertFalse((self.repo.path / 'pwned').exists())

    def edit(self, path, old, new, report=True):
        base = self.repo.commit(MEDALLION)
        self.assertIn(old, MEDALLION[path])
        head = self.repo.commit({path: MEDALLION[path].replace(old, new)}, report=report)
        return self.run_script(base, head)

    def test_flink_change_reaches_dbt_models_and_exposures_transitively(self):
        text = self.edit('sql/a.sql', 'DECIMAL(10,2)', 'DECIMAL(12,2)')
        down = self.section(text, 'Affected downstream columns')
        self.assertIn('lakekeeper.silver_shop.orders.total_amount', down)
        self.assertIn('lakekeeper.gold_shop.revenue.revenue', down)
        exposed = self.section(text, 'Exposures')
        self.assertIn('Affected: bronze_dashboard', exposed)
        self.assertIn('Affected: gold_report', exposed)

    def test_dbt_model_change_marks_its_columns_not_upstream_exposures(self):
        text = self.edit('dbt/models/silver/orders.sql', 'decimal(10,2)', 'decimal(12,2)')
        self.assertIn('lakekeeper.silver_shop.orders.total_amount', self.section(text, 'Changed columns'))
        self.assertIn('lakekeeper.gold_shop.revenue.revenue', self.section(text, 'Affected downstream columns'))
        exposed = self.section(text, 'Exposures')
        self.assertIn('Affected: gold_report', exposed)
        self.assertNotIn('bronze_dashboard', exposed)

    def test_dbt_comment_only_change_cannot_be_determined(self):
        text = self.edit('dbt/models/silver/orders.sql', 'select order_id', '-- note\nselect order_id')
        self.assertIn('Cannot determine', text)
        self.assertNotIn('No column changes detected', text)

    def test_source_column_type_change(self):
        text = self.edit('dbt/models/sources.yml', "'decimal(10,2)'", "'decimal(12,2)'")
        self.assertIn('lakekeeper.lake.orders.total_amount', self.section(text, 'Changed columns'))
        self.assertIn('lakekeeper.gold_shop.revenue.revenue', self.section(text, 'Affected downstream columns'))

    def test_sources_change_without_derivable_column_cannot_be_determined(self):
        text = self.edit('dbt/models/sources.yml', 'description: d', 'description: e')
        self.assertIn('Cannot determine', text)
        self.assertNotIn('No column changes detected', text)

    def test_unsupported_dbt_sql_cannot_be_determined(self):
        text = self.edit('dbt/models/silver/orders.sql', 'select order_id', 'select mystery(order_id) as order_id')
        self.assertIn('Cannot determine', text)

    def test_dbt_project_wide_change_cannot_be_determined(self):
        base = self.repo.commit(MEDALLION)
        head = self.repo.commit({'dbt/macros/extra.sql': '-- x\n'}, report=False)
        self.assertIn('Cannot determine', self.run_script(base, head))
        head = self.repo.commit({'dbt/macros/extra.sql': None,
                                 'dbt/profiles.yml': DBT['dbt/profiles.yml'] + '# c\n'})
        self.assertIn('Cannot determine', self.run_script(base, head))

    def run_edit(self, sql, old, new, extra=None):
        base = self.repo.commit({**(extra or {}), 'sql/a.sql': sql})
        self.assertIn(old, sql)
        head = self.repo.commit({'sql/a.sql': sql.replace(old, new)})
        return self.run_script(base, head)

    def test_swapped_filters_between_inserts_are_a_change(self):
        sql = '''CREATE TABLE src (k INT, a INT, b INT);
CREATE TABLE sink (v INT);
INSERT INTO sink SELECT a FROM src WHERE k = 1;
INSERT INTO sink SELECT b FROM src WHERE k = 2;
'''
        text = self.run_edit(sql, 'k = 1;\nINSERT INTO sink SELECT b FROM src WHERE k = 2',
                             'k = 2;\nINSERT INTO sink SELECT b FROM src WHERE k = 1')
        self.assertNotIn('No column changes detected', text)
        self.assertIn('sink.v', self.section(text, 'Changed columns'))

    def test_column_pairing_swapped_between_inserts_is_a_change(self):
        sql = '''CREATE TABLE src (a INT, b INT, c INT, d INT);
CREATE TABLE sink (x INT, y INT);
INSERT INTO sink SELECT a, b FROM src;
INSERT INTO sink SELECT c, d FROM src;
'''
        text = self.run_edit(sql, 'a, b FROM src;\nINSERT INTO sink SELECT c, d',
                             'a, d FROM src;\nINSERT INTO sink SELECT c, b')
        changed = self.section(text, 'Changed columns')
        self.assertIn('sink.x', changed)
        self.assertIn('sink.y', changed)

    FILTERED = '''CREATE TABLE src (id INT, city STRING);
CREATE TABLE mid (id INT);
INSERT INTO mid SELECT id FROM src WHERE city = 'x';
'''

    def assert_unrulable(self, text):
        self.assertIn('Cannot determine', text.split('### ', 1)[0])
        self.assertIn('src.city', text.split('### ', 1)[0])
        self.assertIn('Cannot determine', self.section(text, 'Affected downstream columns'))
        self.assertNotIn('No declared exposure', text)

    def test_retyped_filter_only_column_is_incomplete(self):
        files = {**DBT, 'dbt/models/exposures.yml': EXPOSURES}
        text = self.run_edit(self.FILTERED, 'city STRING', 'city INT', files)
        self.assert_unrulable(text)
        self.assertIn('Cannot determine', self.section(text, 'Exposures'))

    def test_removed_filter_only_column_is_incomplete(self):
        self.assert_unrulable(self.run_edit(self.FILTERED, ', city STRING', ''))

    def test_join_only_table_column_is_incomplete(self):
        sql = '''CREATE TABLE src (id INT, city STRING);
CREATE TABLE other (id INT);
CREATE TABLE mid (id INT);
INSERT INTO mid SELECT o.id FROM other o JOIN src s ON o.id = s.id;
'''
        text = self.run_edit(sql, 'city STRING', 'city INT')
        self.assertIn('Cannot determine', self.section(text, 'Affected downstream columns'))

    def test_unread_source_column_is_not_a_known_leaf(self):
        sql = 'CREATE TABLE src (id INT, city STRING);\n'
        text = self.run_edit(sql, 'city STRING', 'city INT')
        self.assertIn('src.city', text.split('### ', 1)[0])
        self.assert_cannot_determine(text)

    def test_leaf_output_column_stays_determinable(self):
        sql = 'CREATE TABLE src (a INT, b INT);\nCREATE TABLE sink (v INT);\nINSERT INTO sink SELECT a FROM src;\n'
        text = self.run_edit(sql, 'SELECT a', 'SELECT b')
        self.assertNotIn('Cannot determine', text)
        self.assertIn('1 changed columns', text)

    def assert_cannot_determine(self, text):
        self.assertIn('Cannot determine', text.split('### ', 1)[0])
        self.assertNotIn('No column changes detected', text)

    def pipeline(self, path, old, new, files=PIPELINE, report=True):
        base = self.repo.commit(files)
        self.assertIn(old, files[path])
        head = self.repo.commit({path: files[path].replace(old, new)}, report=report)
        return self.run_script(base, head)

    def test_source_database_type_change_crosses_cdc(self):
        text = self.pipeline('sql/pg.sql', 'status VARCHAR(20)', 'status INT')
        down = self.section(text, 'Affected downstream columns')
        self.assertIn('cdc_orders_source.status', down)
        self.assertIn('lake_orders.status', down)
        self.assertNotIn('Cannot determine', text)

    def test_source_database_rename_crosses_cdc(self):
        text = self.pipeline('sql/pg.sql', 'status VARCHAR(20)', 'state VARCHAR(20)')
        self.assertIn('lake_orders.status', self.section(text, 'Affected downstream columns'))

    def test_source_database_column_without_cdc_counterpart_is_incomplete(self):
        self.assert_cannot_determine(self.pipeline('sql/pg.sql', 'note VARCHAR(20)', 'note INT'))

    def test_unreadable_source_mapping_is_incomplete(self):
        self.assert_cannot_determine(self.pipeline('policies/data-standards.yaml', 'tables:', 'tables: [',
                                                   {**PIPELINE, 'README.md': 'x'}))

    def test_unchanged_unanalysed_reader_of_a_changed_table_is_incomplete(self):
        sql = SQL['sql/a.sql'] + 'CREATE MATERIALIZED VIEW mv AS SELECT email FROM src;\n'
        text = self.run_edit(sql, 'email STRING', 'email VARCHAR')
        self.assert_cannot_determine(text)

    def test_unchanged_unanalysed_reader_of_a_downstream_table_is_incomplete(self):
        sql = SQL['sql/a.sql'] + 'CREATE MATERIALIZED VIEW mv AS SELECT contact FROM mid;\n'
        self.assert_cannot_determine(self.run_edit(sql, 'email STRING', 'email VARCHAR'))

    def assert_pipeline_note(self, text, path):
        self.assert_cannot_determine(text)
        self.assertIn(path, text.split('### ', 1)[0])

    def test_debezium_include_list_change_is_incomplete(self):
        self.assert_pipeline_note(self.pipeline('gitops/t/connector.yaml', 'public.orders,', ''),
                                  'gitops/t/connector.yaml')

    def test_debezium_decimal_mode_change_is_incomplete(self):
        self.assert_pipeline_note(self.pipeline('gitops/t/connector.yaml', '"string"', '"double"'),
                                  'gitops/t/connector.yaml')

    def test_dropped_job_submission_is_incomplete(self):
        self.assert_pipeline_note(self.pipeline('gitops/t/jobs.yaml', 'submit /work/cdc.sql\n', ''),
                                  'gitops/t/jobs.yaml')

    def test_pipeline_topic_change_is_incomplete(self):
        self.assert_pipeline_note(self.pipeline('gitops/t/topics.yaml', 'partitions: 1', 'partitions: 2'),
                                  'gitops/t/topics.yaml')

    def test_unrelated_yaml_is_not_a_pipeline_change_and_limits_are_stated(self):
        text = self.pipeline('gitops/t/unrelated.yaml', '1', '2')
        self.assertIn('No column changes detected', text)
        self.assertNotIn('cannot determine', text.lower())
        self.assertIn('Coverage limits', text)

    ORDERED = '''CREATE TABLE src (k INT);
CREATE TABLE sink (v INT);
ALTER TABLE src RENAME COLUMN a TO b;
ALTER TABLE src RENAME COLUMN b TO c;
USE one;
INSERT INTO sink SELECT k FROM src;
'''

    def test_swapped_alter_statements_are_a_change(self):
        self.assert_cannot_determine(self.run_edit(
            self.ORDERED, 'a TO b;\nALTER TABLE src RENAME COLUMN b TO c',
            'b TO c;\nALTER TABLE src RENAME COLUMN a TO b'))

    def test_use_moved_after_insert_is_a_change(self):
        self.assert_cannot_determine(self.run_edit(
            self.ORDERED, 'USE one;\nINSERT INTO sink SELECT k FROM src;',
            'INSERT INTO sink SELECT k FROM src;\nUSE one;'))

    def test_duplicated_statement_is_a_change(self):
        self.assert_cannot_determine(self.run_edit(self.ORDERED, 'USE one;', 'USE one;\nUSE one;'))

    def test_reordered_table_columns_are_reported(self):
        sql = 'CREATE TABLE src (a INT, b INT);\nINSERT INTO src VALUES (1, 2);\n'
        text = self.run_edit(sql, 'a INT, b INT', 'b INT, a INT')
        changed = self.section(text, 'Changed columns')
        self.assertIn('src.a', changed)
        self.assertIn('column order changed', changed)
        self.assertNotIn('No column changes detected', text)

    def test_model_entry_with_only_config_is_reported(self):
        files = {**MEDALLION, 'dbt/models/schema.yml': 'version: 2\nmodels: []\n'}
        text = self.pipeline('dbt/models/schema.yml', 'models: []',
                             'models:\n  - name: revenue\n    config: {materialized: view}', files)
        self.assertIn('lakekeeper.gold_shop.revenue.revenue', self.section(text, 'Changed columns'))

    def test_model_entry_with_only_description_is_not_a_change(self):
        files = {**MEDALLION, 'dbt/models/schema.yml': 'version: 2\nmodels: []\n'}
        text = self.pipeline('dbt/models/schema.yml', 'models: []',
                             'models:\n  - name: revenue\n    description: d', files)
        self.assertNotIn('model contract or config changed', text)

    def test_broken_lineage_module_still_exits_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copytree(ROOT / 'scripts', Path(tmp) / 'scripts', ignore=shutil.ignore_patterns('__pycache__'))
            with open(Path(tmp) / 'scripts/lineage/sql_lineage.py', 'a', encoding='utf-8') as handle:
                handle.write('def (:\n')
            head = self.repo.commit(SQL)
            text = self.run_script(head, head, Path(tmp) / 'scripts/ci' / SCRIPT.name)
        self.assert_cannot_determine_impact(text)
        self.assertIn('SyntaxError', text)
        self.assertIn('::warning::', self.stdout)

    def assert_cannot_determine_impact(self, text):
        self.assertIn('Cannot determine impact', text)
        self.assertNotIn('No column changes detected', text)

    def test_dbt_source_column_used_only_in_filter_is_incomplete(self):
        files = {**MEDALLION, 'dbt/models/sources.yml': SOURCES + '          - {name: status, data_type: varchar}\n',
                 'dbt/models/silver/orders.sql': MEDALLION['dbt/models/silver/orders.sql'].rstrip()
                 + " where status = 'x'\n"}
        base = self.repo.commit(files)
        head = self.repo.commit({'dbt/models/sources.yml': files['dbt/models/sources.yml'].replace(
            'data_type: varchar', 'data_type: integer')})
        text = self.run_script(base, head)
        self.assertIn('Cannot determine', text)
        self.assertIn('lakekeeper.lake.orders.status', text.split('### ', 1)[0])


class WorkflowTest(unittest.TestCase):
    def test_step_is_informational_and_read_only(self):
        text = (ROOT / '.github/workflows/ci.yml').read_text(encoding='utf-8')
        self.assertIn('make column-lineage-pr-impact', text)
        self.assertNotIn('pull-requests: write', text)
        self.assertNotIn('pull_request_target', text)


if __name__ == '__main__':
    unittest.main()
