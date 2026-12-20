"""Offline structure and decision tests for tests/49-new-table-default-deny.sh (issue #8, D-PII-7).

No cluster or network access: the probe module is imported (it does nothing on import) and the shell
script is run with stub `kubectl`/`python3` on PATH.
"""
import ast
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'tests/49-new-table-default-deny.sh'
PROBE = ROOT / 'scripts/ops/new_table_deny_probe.py'
sys.path[:0] = [str(ROOT / 'scripts/common'), str(ROOT / 'scripts/ops')]
import new_table_deny_probe as probe  # noqa: E402

FQN = 'iceberg.silver_shop.zz_probe_new_table_1766300000_0a1b2c3d'


class ClassifyTests(unittest.TestCase):
    def test_only_access_denied_naming_the_table_passes(self):
        denied = {'errorName': 'PERMISSION_DENIED',
                  'message': f'Access Denied: Cannot select from columns [id, probe] in table or view {FQN}'}
        self.assertEqual(probe.classify(denied, FQN), 'access-denied')
        count = {'errorName': 'PERMISSION_DENIED',
                 'message': f'Access Denied: Cannot select from columns [] in table or view {FQN}'}
        self.assertEqual(probe.classify(count, FQN), 'access-denied')

    def test_other_outcomes_are_distinguished(self):
        cases = {
            'allowed': None,
            'auth-failure': 401,
            'not-found': {'errorName': 'TABLE_NOT_FOUND', 'message': f"line 1:15: Table '{FQN}' does not exist"},
            'access-denied-other': {'errorName': 'PERMISSION_DENIED', 'message': 'Access Denied: Cannot execute query'},
            'other': {'errorName': 'GENERIC_INTERNAL_ERROR', 'message': 'boom'},
        }
        for expected, error in cases.items():
            self.assertEqual(probe.classify(error, FQN), expected, error)
        self.assertEqual(probe.classify(403, FQN), 'auth-failure')
        self.assertEqual(probe.classify(500, FQN), 'other')
        self.assertEqual(probe.classify(True, FQN), 'other')
        self.assertEqual(probe.classify('PERMISSION_DENIED', FQN), 'other')

    def test_denial_of_another_table_or_a_prefix_is_not_enough(self):
        other = {'errorName': 'PERMISSION_DENIED',
                 'message': 'Access Denied: Cannot select from columns [id] in table or view iceberg.lake.customers'}
        self.assertEqual(probe.classify(other, FQN), 'access-denied-other')
        longer = {'errorName': 'PERMISSION_DENIED',
                  'message': f'Access Denied: Cannot select from columns [id] in table or view {FQN}x'}
        self.assertEqual(probe.classify(longer, FQN), 'access-denied-other')
        no_prefix = {'errorName': 'PERMISSION_DENIED', 'message': f'denied {FQN}'}
        self.assertEqual(probe.classify(no_prefix, FQN), 'access-denied-other')


class NameTests(unittest.TestCase):
    def test_only_generated_probe_names_are_accepted(self):
        self.assertEqual(probe.probe_fqn(FQN.rsplit('.', 1)[1]), FQN)
        for bad in ('orders', 'daily_revenue', '', None, 'zz_probe_new_table_1_0a1b2c3d',
                    'zz_probe_new_table_1766300000_0A1B2C3D', 'zz_probe_new_table_1766300000_0a1b2c3d; DROP',
                    'zz_probe_new_table_1766300000_0a1b2c3d\n', "x' OR '1'='1"):
            with self.assertRaises(SystemExit, msg=repr(bad)):
                probe.probe_fqn(bad)

    def test_shell_generates_unique_names_matching_the_probe(self):
        text = SCRIPT.read_text()
        line = next(l for l in text.splitlines() if l.startswith('PROBE_TABLE='))
        self.assertIn('$(date +%s)', line)
        self.assertIn('od -An -N4 -tx1 /dev/urandom', line)
        names = {subprocess.run(['bash', '-c', line + '; printf %s "$PROBE_TABLE"'], capture_output=True,
                                text=True, check=True).stdout for _ in range(3)}
        self.assertEqual(len(names), 3)
        for name in names:
            self.assertRegex(name, r'\A' + probe.NAME_RE.pattern + r'\Z')


class ProbeStructureTests(unittest.TestCase):
    def setUp(self):
        self.source = PROBE.read_text()
        self.tree = ast.parse(self.source)
        self.functions = {n.name: n for n in self.tree.body if isinstance(n, ast.FunctionDef)}

    def segment(self, name):
        return ast.get_source_segment(self.source, self.functions[name])

    def test_positive_control_precedes_denial_checks(self):
        run = self.segment('run')
        order = [run.index('Path(marker).write_text'), run.index("CREATE TABLE {fqn}"),
                 run.index('INSERT INTO {fqn}'), run.index("SELECT id, probe FROM {fqn}'"),
                 run.index('rows != [PROBE_ROW]'), run.index('for persona in PERSONAS'),
                 run.index('CONTROL_TABLE'), run.index("!= 'access-denied'")]
        self.assertEqual(order, sorted(order))
        self.assertEqual(probe.PERSONAS, ('analyst', 'engineer', 'admin'))
        self.assertIn('already exists', run)  # a pre-existing name aborts before the marker

    def test_listing_is_observed_not_asserted(self):
        run = self.segment('run')
        listing = run[run.index("if persona == 'analyst'"):]
        self.assertIn('INFO:', listing)
        self.assertNotIn('SystemExit', listing.split('flush=True)', 1)[0].split('_listed(session, name)', 1)[1])

    def test_drop_verifies_and_names_table_on_failure(self):
        drop = self.segment('drop')
        self.assertIn('DROP TABLE IF EXISTS {fqn}', drop)
        self.assertIn('not _listed(dbt, name)', drop)
        self.assertIn('MANUAL CLEANUP REQUIRED', drop)
        self.assertIn('probe_fqn(name)', drop)

    def test_every_sql_targets_only_the_probe_or_declared_tables(self):
        writes = re.findall(r"(CREATE TABLE|INSERT INTO|DROP TABLE(?: IF EXISTS)?) ([^ ')\n]+)", self.source)
        self.assertTrue(writes)
        for _, target in writes:
            self.assertEqual(target, '{fqn}')

    def test_secrets_never_reach_argv_or_stdout(self):
        self.assertNotIn('curl', self.source)
        self.assertNotIn('subprocess.run', self.source)
        self.assertNotIn('Popen', self.source)
        for call in ast.walk(self.tree):
            if isinstance(call, ast.Call) and getattr(call.func, 'id', None) == 'kubectl':
                args = [a.value if isinstance(a, ast.Constant) else ast.unparse(a) for a in call.args]
                self.assertIn('get', args, args)
                self.assertNotIn('exec', args, args)
            if isinstance(call, ast.Call) and getattr(call.func, 'id', None) == 'print':
                text = ast.unparse(call)
                for word in ('secret', 'password', 'token'):
                    self.assertNotIn(word, text.lower(), text)
        # Secrets are only form fields of the HTTPS token request, as in tests 07/27.
        self.assertIn("'client_secret': _secret('analytics', 'keycloak-dbt-client-secret', 'dbt')", self.source)
        self.assertIn("f'user-password-{persona}'", self.source)

    def test_no_live_access_on_import(self):
        top = [n for n in self.tree.body if not isinstance(
            n, (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.ClassDef, ast.Assign, ast.Expr, ast.If))]
        self.assertEqual(top, [])


def _stub_env(directory, run_body, drop_body, opt_in='1'):
    root = Path(directory)
    (root / 'kubectl').write_text('#!/bin/sh\necho fixture-config\n')
    (root / 'python3').write_text(
        '#!/bin/sh\n'
        'echo "$2" >> "$FIXTURE_ROOT/calls"\n'
        'case "$2" in\n'
        f'  run) {run_body} ;;\n'
        f'  drop) {drop_body} ;;\n'
        'esac\n')
    for name in ('kubectl', 'python3'):
        (root / name).chmod(0o755)
    return {**os.environ, 'NEW_TABLE_DENY': opt_in, 'KUBECONFIG': '/dev/null', 'FIXTURE_ROOT': directory,
            'PATH': directory + os.pathsep + os.environ['PATH']}


class ShellTrapTests(unittest.TestCase):
    def run_script(self, run_body, drop_body, opt_in='1'):
        with tempfile.TemporaryDirectory() as directory:
            env = _stub_env(directory, run_body, drop_body, opt_in)
            result = subprocess.run(['bash', str(SCRIPT)], env=env, capture_output=True, text=True, timeout=20)
            calls_file = Path(directory) / 'calls'
            calls = calls_file.read_text().split() if calls_file.exists() else []
            return result, calls

    def test_skip_without_opt_in(self):
        result, calls = self.run_script('exit 0', 'exit 0', opt_in='')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('SKIP: set NEW_TABLE_DENY=1', result.stdout)
        self.assertEqual(calls, [])

    def test_trap_drops_after_failure_once_create_was_attempted(self):
        result, calls = self.run_script(': > "$PROBE_MARKER"; exit 1', 'exit 0')
        self.assertEqual(result.returncode, 1)
        self.assertEqual(calls, ['run', 'drop'])

    def test_trap_drops_after_success(self):
        result, calls = self.run_script(': > "$PROBE_MARKER"; exit 0', 'exit 0')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ['run', 'drop'])

    def test_no_drop_when_nothing_was_created(self):
        result, calls = self.run_script('exit 1', 'exit 0')
        self.assertEqual(result.returncode, 1)
        self.assertEqual(calls, ['run'])

    def test_failed_drop_fails_loudly_with_the_table_name(self):
        result, calls = self.run_script(': > "$PROBE_MARKER"; exit 0', 'exit 1')
        self.assertEqual(result.returncode, 1)
        self.assertEqual(calls, ['run', 'drop'])
        self.assertRegex(result.stderr, r'MANUAL CLEANUP REQUIRED: iceberg\.silver_shop\.'
                         + probe.NAME_RE.pattern)

    def test_script_text_contract(self):
        text = SCRIPT.read_text()
        self.assertIn('trap cleanup EXIT', text)
        self.assertIn('config view --minify --flatten --raw', text)
        self.assertNotRegex(text, r'curl|client_secret|password=|--data')


class WiringTests(unittest.TestCase):
    def test_matrix_entry(self):
        data = yaml.safe_load((ROOT / 'tests/release-verification-matrix.yaml').read_text())
        entries = [e for e in data['verifications'] if e['id'] == 'tests/49-new-table-default-deny.sh']
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry['category'], 'security')
        self.assertEqual(entry['environment'], 'live-opt-in')
        self.assertEqual(entry['opt_in'], 'NEW_TABLE_DENY=1')
        self.assertIs(entry['release_critical'], False)
        self.assertEqual(entry['invoked_by'], ['run-all.sh', 'make test'])
        self.assertIn('Opt-in', entry['note'])

    def test_run_all_and_validate_wiring(self):
        self.assertIn('bash "${SCRIPT_DIR}/49-new-table-default-deny.sh"', (ROOT / 'tests/run-all.sh').read_text())
        self.assertIn('\tpython3 tests/test_new_table_default_deny.py\n', (ROOT / 'Makefile').read_text())


if __name__ == '__main__':
    unittest.main()
