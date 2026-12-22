#!/usr/bin/env python3
"""Tests for the pull-request column-lineage impact summary (scripts/ci/column-lineage-pr-impact.py, #19)."""

import importlib.util
import html
import json
import os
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

    def run_script(self, base, head):
        with tempfile.NamedTemporaryFile(delete=False) as handle:
            summary = Path(handle.name)
        self.addCleanup(summary.unlink)
        env = {**os.environ, 'BASE_SHA': base, 'HEAD_SHA': head, 'GITHUB_STEP_SUMMARY': str(summary)}
        proc = subprocess.run([sys.executable, str(SCRIPT), '--repo', str(self.repo.path)],
                              capture_output=True, text=True, env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.stdout = proc.stdout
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

    def test_compares_from_merge_base(self):
        start = self.repo.commit(SQL)
        self.repo.git('checkout', '-q', '-b', 'pr')
        head = self.repo.commit({'README.md': 'x'})
        self.repo.git('checkout', '-q', 'main')
        base = self.repo.commit({'sql/a.sql': SQL['sql/a.sql'].replace('email STRING', 'email INT')})
        self.assertNotEqual(start, base)
        self.assertIn('No column changes detected', self.run_script(base, head))

    def test_exposures_affected(self):
        files = {**SQL, 'dbt/models/exposures.yml': EXPOSURES}
        text = self.change('email STRING', 'email VARCHAR', files)
        section = self.section(text, 'Exposures')
        self.assertIn('contact_dashboard', section)
        # 'other' is not a dataset the lineage report knows, so it cannot be ruled out.
        self.assertIn('unrelated', section)
        self.assertIn('cannot determine', section.lower())

    def test_broken_exposure_yaml_is_incomplete(self):
        text = self.change('email STRING', 'email VARCHAR', {**SQL, 'dbt/models/e.yml': 'exposures: [\n'})
        self.assertIn('cannot determine', self.section(text, 'Exposures').lower())

    def test_untrusted_names_are_escaped(self):
        evil = '"<img src=x>|[a](http://e) @team $(touch pwned)\n::error::x"'
        self.change('email STRING', f'email STRING, {evil} INT')
        for marker in ('<img', '](', '@team', '$(', '\n::'):
            self.assertNotIn(marker, self.raw)
        self.assertNotIn('<img', self.stdout)
        self.assertFalse((self.repo.path / 'pwned').exists())


class WorkflowTest(unittest.TestCase):
    def test_step_is_informational_and_read_only(self):
        text = (ROOT / '.github/workflows/ci.yml').read_text(encoding='utf-8')
        self.assertIn('make column-lineage-pr-impact', text)
        self.assertNotIn('pull-requests: write', text)
        self.assertNotIn('pull_request_target', text)


if __name__ == '__main__':
    unittest.main()
