#!/usr/bin/env python3
"""Impact report and sensitivity-propagation fixtures for the column-lineage report (#88)."""

import copy
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import column_lineage_impact as impact_mod  # noqa: E402

spec = importlib.util.spec_from_file_location('sensitivity', ROOT / 'scripts/ci/check-column-lineage-sensitivity.py')
sens = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sens)
IMPACT = ROOT / 'scripts/column_lineage_impact.py'
CHECK = ROOT / 'scripts/ci/check-column-lineage-sensitivity.py'


def col(name, sources, status='resolved', reasons=()):
    return {'target_column': name, 'expression': ' + '.join(c for _, c in sources) or '1',
            'sources': [{'dataset': d, 'column': c} for d, c in sources], 'status': status, 'reasons': list(reasons)}


def transformation(target, columns, status='resolved', reasons=(), statement=1, path='sql/f.sql'):
    return {'target': target, 'status': status, 'columns': columns, 'reasons': list(reasons),
            'statement': statement, 'path': path}


def report(*transformations):
    return {'version': 1, 'extractor_version': 1, 'source': 'static', 'confidence': 'x',
            'inputs': [], 'transformations': list(transformations)}


# raw.email -> mid.email -> top.contact (depth 2); raw.id -> mid.id
CHAIN = report(
    transformation('mid', [col('email', [('raw', 'email')]), col('id', [('raw', 'id')])], statement=1),
    transformation('top', [col('contact', [('mid', 'email')])], statement=2))

POLICY = {
    'metadata': {'classifications': ['internal', 'pii']},
    'tables': [
        {'id': 'pg.raw', 'ddl_object': 'raw', 'source': 'sql/f.sql', 'metadata': {'classification': 'pii'},
         'columns': {'email': {'classification': 'pii'}, 'id': {'classification': 'internal'}}},
        {'id': 'lake.mid', 'ddl_object': 'mid', 'source': 'sql/f.sql', 'metadata': {'classification': 'pii'},
         'columns': {'email': {'classification': 'pii'}, 'id': {'classification': 'internal'}}},
        {'id': 'lake.top', 'ddl_object': 'top', 'source': 'sql/f.sql', 'metadata': {'classification': 'pii'},
         'columns': {'contact': {'classification': 'pii'}}},
    ],
    'transport_sources': [{'id': 'kafka.t', 'classification': 'internal'}],
}
MAPPING = {'version': 1, 'datasets': {}}


class ImpactTests(unittest.TestCase):
    def test_transitive_depth_and_path(self):
        result = impact_mod.impact(CHAIN, 'raw.email')
        self.assertEqual([(d['column'], d['depth']) for d in result['downstream']],
                         [('mid.email', 1), ('top.contact', 2)])
        self.assertEqual(result['downstream'][1]['path'], ['raw.email', 'mid.email', 'top.contact'])
        self.assertTrue(all(d['status'] == 'known' for d in result['downstream']))
        self.assertEqual(result['unresolved'], [])

    def test_rename_and_type_change(self):
        rename = impact_mod.impact(CHAIN, 'raw.email', rename='contact')
        self.assertEqual(rename['change'], {'column': 'raw.email', 'kind': 'rename', 'new_name': 'contact'})
        self.assertIn('new name', rename['downstream'][0]['impact'])
        self.assertTrue(rename['downstream'][1]['impact'].startswith('transitive'))
        change = impact_mod.impact(CHAIN, 'raw.email', new_type='STRING')
        self.assertEqual(change['change']['kind'], 'type-change')
        self.assertIn('new type', change['downstream'][0]['impact'])

    def test_leaf_and_independent_column(self):
        self.assertEqual(impact_mod.impact(CHAIN, 'top.contact')['downstream'], [])
        self.assertEqual([d['column'] for d in impact_mod.impact(CHAIN, 'raw.id')['downstream']], ['mid.id'])

    def test_dotted_dataset_name(self):
        r = report(transformation('a.b.t', [col('x', [('a.b.s', 'y')])]))
        self.assertEqual(impact_mod.impact(r, 'a.b.s.y')['downstream'][0]['column'], 'a.b.t.x')

    def test_unresolved_edges_are_reported(self):
        r = copy.deepcopy(CHAIN)
        r['transformations'].append(transformation('opaque', [], status='unknown', reasons=['unsupported join'], statement=3))
        r['transformations'].append(transformation('part', [col('z', [], 'unknown', ['unknown function'])], statement=4))
        result = impact_mod.impact(r, 'raw.email')
        self.assertEqual([(u['target'], u['column']) for u in result['unresolved']], [('opaque', None), ('part', 'z')])
        self.assertTrue(all(u['impact'] == 'unresolved - cannot rule out impact' for u in result['unresolved']))
        self.assertIn('unsupported join', result['unresolved'][0]['reasons'])
        self.assertIn('unresolved - cannot rule out impact', impact_mod.to_markdown(result))

    def test_cycle_terminates(self):
        r = report(transformation('a', [col('x', [('b', 'x')])]), transformation('b', [col('x', [('a', 'x')])]))
        self.assertEqual([d['column'] for d in impact_mod.impact(r, 'a.x')['downstream']], ['b.x'])

    def test_determinism(self):
        shuffled = copy.deepcopy(CHAIN)
        shuffled['transformations'].reverse()
        a = impact_mod.to_json(impact_mod.impact(CHAIN, 'raw.email'))
        self.assertEqual(a, impact_mod.to_json(impact_mod.impact(CHAIN, 'raw.email')))
        self.assertEqual(impact_mod.to_markdown(impact_mod.impact(CHAIN, 'raw.email')),
                         impact_mod.to_markdown(impact_mod.impact(shuffled, 'raw.email')))
        self.assertNotIn('time', a.lower().replace('statement', ''))

    def test_real_report(self):
        result = impact_mod.impact(impact_mod.load_report(ROOT / 'docs/generated/column-lineage.json'),
                                   'cdc_customers_source.email')
        self.assertEqual([d['column'] for d in result['downstream']], ['lakekeeper.lake.customers.email'])
        self.assertEqual(len(result['unresolved']), 1)

    def test_errors(self):
        for kwargs, column in (({}, 'nodot'), ({}, 'raw.missing'), ({'rename': 'a', 'new_type': 'b'}, 'raw.email'),
                               ({'rename': ' '}, 'raw.email')):
            with self.subTest(kwargs=kwargs, column=column), self.assertRaises(ValueError):
                impact_mod.impact(CHAIN, column, **kwargs)

    def test_cli(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'r.json'
            path.write_text(json.dumps(CHAIN))
            run = lambda *a: subprocess.run([sys.executable, str(IMPACT), '--report', str(path), *a], capture_output=True, text=True)
            ok = run('--column', 'raw.email', '--rename', 'c')
            self.assertEqual(ok.returncode, 0)
            self.assertEqual(json.loads(ok.stdout)['downstream'][0]['column'], 'mid.email')
            self.assertIn('# Column impact', run('--column', 'raw.email', '--format', 'markdown').stdout)
            for args in (('--column', 'raw.nope'), ('--column', 'raw.email', '--rename', 'a', '--type', 'b'), ('--column', 'bad')):
                bad = run(*args)
                self.assertEqual(bad.returncode, 2, args)
                self.assertIn('FAIL', bad.stderr)
            path.write_text('{not json')
            self.assertEqual(run('--column', 'raw.email').returncode, 2)
            self.assertEqual(subprocess.run([sys.executable, str(IMPACT), '--report', str(Path(d) / 'none.json'),
                                             '--column', 'a.b'], capture_output=True, text=True).returncode, 2)


class SensitivityTests(unittest.TestCase):
    def run_check(self, r=CHAIN, policy=POLICY, mapping=MAPPING):
        return sens.check(r, policy, mapping)

    def test_pass(self):
        violations, notes = self.run_check()
        self.assertEqual((violations, notes), ([], []))

    def test_downgrade_fails(self):
        policy = copy.deepcopy(POLICY)
        policy['tables'][2]['columns']['contact']['classification'] = 'internal'
        violations, _ = self.run_check(policy=policy)
        self.assertEqual(len(violations), 1)
        self.assertIn('[sensitivity-downgrade]', violations[0])
        self.assertIn('top.contact <- mid.email', violations[0])

    def test_absent_target_fails(self):
        policy = copy.deepcopy(POLICY)
        del policy['tables'][2]['columns']['contact']
        self.assertIn('[target-undeclared]', self.run_check(policy=policy)[0][0])
        policy['tables'].pop()
        self.assertIn('[target-undeclared]', self.run_check(policy=policy)[0][0])

    def test_unclassified_source_fails_closed(self):
        r = report(transformation('mid', [col('email', [('nowhere', 'email')])]))
        self.assertIn('[source-unclassified]', self.run_check(r)[0][0])
        policy = copy.deepcopy(POLICY)
        del policy['tables'][0]['columns']['email']
        self.assertIn('[source-unclassified]', self.run_check(policy=policy)[0][0])

    def test_internal_source_into_undeclared_target_passes(self):
        r = report(transformation('unknown_tbl', [col('x', [('raw', 'id')])]))
        self.assertEqual(self.run_check(r)[0], [])

    def test_unresolved_sensitive_fails_and_non_sensitive_noted(self):
        r = copy.deepcopy(CHAIN)
        r['transformations'].append(transformation('top', [], status='unknown', reasons=['CTE'], statement=3))
        violations, _ = self.run_check(r)
        self.assertEqual(len(violations), 1)
        self.assertIn('[unresolved-sensitive]', violations[0])
        policy = copy.deepcopy(POLICY)
        policy['tables'].append({'id': 'pg.plain', 'ddl_object': 'plain', 'source': 'sql/f.sql',
                                 'metadata': {'classification': 'internal'}, 'columns': {'a': {'classification': 'internal'}}})
        r2 = report(transformation('plain', [col('a', [], 'unknown', ['x'])]))
        violations, notes = self.run_check(r2, policy)
        self.assertEqual(violations, [])
        self.assertEqual(len(notes), 1)
        r3 = report(transformation('unmapped', [], status='unknown', reasons=['x']))
        self.assertIn('[unresolved-unclassified-target]', self.run_check(r3)[0][0])

    def test_mapping(self):
        policy = copy.deepcopy(POLICY)
        mapping = {'datasets': {'conn': {'table': 'pg.raw'}, 'topic': {'transport': 'kafka.t'}}}
        r = report(transformation('mid', [col('email', [('conn', 'email')]), col('id', [('topic', 'whatever')])]))
        self.assertEqual(self.run_check(r, policy, mapping)[0], [])
        for bad in ({'conn': {'table': 'nope'}}, {'conn': {'table': 'pg.raw', 'transport': 'kafka.t'}}, {'conn': {}}):
            self.assertIn('[source-map-invalid]', self.run_check(r, policy, {'datasets': bad})[0][0])

    def test_repository_passes_and_downgrade_in_copy_fails(self):
        run = lambda *a: subprocess.run([sys.executable, str(CHECK), *a], capture_output=True, text=True)
        ok = run()
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertIn('PASS', ok.stdout)
        with tempfile.TemporaryDirectory() as d:
            policy = Path(d) / 'p.yaml'
            line = 'email: {description: Customer email address., classification: pii}'
            head, _, tail = (ROOT / 'policies/data-standards.yaml').read_text().partition(line)
            policy.write_text(head + line + tail.replace(line, line.replace('pii', 'internal'), 1))  # iceberg copy only
            bad = run('--policy', str(policy))
            self.assertEqual(bad.returncode, 1)
            self.assertIn('sensitivity-downgrade', bad.stderr)

    def test_cli_errors(self):
        run = lambda *a: subprocess.run([sys.executable, str(CHECK), *a], capture_output=True, text=True)
        with tempfile.TemporaryDirectory() as d:
            for flag in ('--report', '--policy', '--sources'):
                bad = run(flag, str(Path(d) / 'missing'))
                self.assertEqual(bad.returncode, 1, flag)
                self.assertIn('FAIL', bad.stderr)

    def test_determinism(self):
        r = copy.deepcopy(CHAIN)
        policy = copy.deepcopy(POLICY)
        policy['tables'][2]['columns']['contact']['classification'] = 'internal'
        policy['tables'][1]['columns']['email']['classification'] = 'internal'
        self.assertEqual(self.run_check(r, policy), self.run_check(copy.deepcopy(r), copy.deepcopy(policy)))


if __name__ == '__main__':
    unittest.main()
