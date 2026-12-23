#!/usr/bin/env python3
"""Static governance report (Issue #19 task 2): coverage, chain, fail-closed contracts, staleness, determinism."""

import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/ci/check-governance-report.py'
spec = importlib.util.spec_from_file_location('governance_report', SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

CHAIN = [
    'postgres.public.orders',
    'kafka.cdc.shop.public.orders',
    'flink.cdc_orders',
    'iceberg.lake.orders',
    'iceberg.silver_shop.orders',
    'iceberg.gold_shop.daily_revenue',
]


def registry_ids():
    policy = yaml.safe_load((ROOT / module.REGISTRY).read_text(encoding='utf-8'))
    return {item['id'] for item in policy['tables'] + policy['transport_sources']}


class GovernanceReportTests(unittest.TestCase):
    def scratch(self):
        """Temp copy of exactly the report inputs: registry, contracts, transport evidence, report."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        policy = yaml.safe_load((ROOT / module.REGISTRY).read_text(encoding='utf-8'))
        paths = {module.REGISTRY.as_posix(), module.REPORT.as_posix()}
        paths |= {p.relative_to(ROOT).as_posix() for p in (ROOT / module.CONTRACTS_DIR).glob('*.json')}
        paths |= {t['evidence'] for t in policy['transport_sources']}
        for rel in paths:
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / rel, root / rel)
        return root

    def run_cli(self, root, *args):
        return subprocess.run([sys.executable, str(SCRIPT), '--root', str(root), *args],
                              capture_output=True, text=True, check=False)

    def test_git_ignored_contract_is_not_read(self):
        root = self.scratch()
        subprocess.run(['git', 'init', '-q', str(root)], check=True)
        (root / '.gitignore').write_text('local.json\n', encoding='utf-8')
        (root / module.CONTRACTS_DIR / 'local.json').write_text('not json', encoding='utf-8')
        result = self.run_cli(root, '--check')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_every_registry_id_is_reported(self):
        report = module.generate(ROOT)
        ids = [entry['id'] for entry in report['entries']]
        self.assertEqual(set(ids), registry_ids())
        self.assertEqual(ids, sorted(ids))
        for entry in report['entries']:
            self.assertEqual(entry['freshness_status'], 'not-measured')
            if entry['kind'] == 'table':
                for key in ('owner', 'steward', 'classification', 'retention', 'freshness_target'):
                    self.assertTrue(entry[key], f'{entry["id"]} {key}')
                self.assertGreater(entry['column_count'], 0)

    def test_representative_chain_resolves(self):
        entries = {entry['id']: entry for entry in module.generate(ROOT)['entries']}
        for parent, child in zip(CHAIN, CHAIN[1:]):
            with self.subTest(edge=f'{parent} -> {child}'):
                self.assertEqual(entries[child]['lineage']['derived_from'], [parent])
                self.assertIn(child, entries[parent]['lineage']['downstream'])
        gold = entries[CHAIN[-1]]['lineage']
        self.assertEqual(gold['upstream'], sorted(CHAIN[:-1]))
        self.assertEqual(gold['upstream_roots'], ['postgres.public.orders'])
        self.assertEqual(entries[CHAIN[0]]['lineage']['upstream'], [])
        self.assertTrue(entries[CHAIN[0]]['lineage']['root'])
        self.assertEqual([c['name'] for c in entries[CHAIN[-1]]['contracts']], ['gold_shop.daily_revenue'])
        self.assertTrue(entries[CHAIN[-1]]['contracts'][0]['version'])

    def test_committed_report_is_current(self):
        result = self.run_cli(ROOT, '--check')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_contract_with_unknown_registry_id_fails(self):
        root = self.scratch()
        path = root / 'contracts/gold_shop.daily_revenue.json'
        contract = json.loads(path.read_text(encoding='utf-8'))
        for prop in contract['customProperties']:
            if prop['property'] == 'beluga.registry':
                prop['value'] = 'policies/data-standards.yaml#iceberg.gold_shop.missing'
        path.write_text(json.dumps(contract), encoding='utf-8')
        result = self.run_cli(root, '--check')
        self.assertEqual(result.returncode, 1)
        self.assertIn('unknown registry id iceberg.gold_shop.missing', result.stderr)

    def test_contract_without_registry_link_fails(self):
        root = self.scratch()
        path = root / 'contracts/lake.events_enriched.json'
        contract = json.loads(path.read_text(encoding='utf-8'))
        contract['customProperties'] = [p for p in contract['customProperties'] if p['property'] != 'beluga.registry']
        path.write_text(json.dumps(contract), encoding='utf-8')
        result = self.run_cli(root, '--check')
        self.assertEqual(result.returncode, 1)
        self.assertIn('no registry link', result.stderr)

    def edit_contract(self, root, name, change):
        path = root / 'contracts' / name
        contract = json.loads(path.read_text(encoding='utf-8'))
        change(contract)
        path.write_text(json.dumps(contract), encoding='utf-8')

    def test_contract_with_malformed_custom_properties_fails_cleanly(self):
        root = self.scratch()
        self.edit_contract(root, 'gold_shop.daily_revenue.json', lambda c: c.__setitem__('customProperties', 5))
        result = self.run_cli(root, '--check')
        self.assertEqual(result.returncode, 1)
        self.assertIn('customProperties must be a list', result.stderr)
        self.assertNotIn('Traceback', result.stderr)

    def test_contract_pointing_at_transport_fails(self):
        def point_at_transport(contract):
            for prop in contract['customProperties']:
                if prop['property'] == 'beluga.registry':
                    prop['value'] = 'policies/data-standards.yaml#flink.cdc_orders'
        root = self.scratch()
        self.edit_contract(root, 'gold_shop.daily_revenue.json', point_at_transport)
        result = self.run_cli(root, '--check')
        self.assertEqual(result.returncode, 1)
        self.assertIn('flink.cdc_orders, a transport, not a registry table', result.stderr)

    def test_duplicate_table_id_fails(self):
        root = self.scratch()
        path = root / module.REGISTRY
        policy = yaml.safe_load(path.read_text(encoding='utf-8'))
        policy['tables'].append(dict(policy['tables'][0]))
        path.write_text(yaml.safe_dump(policy, sort_keys=False), encoding='utf-8')
        result = self.run_cli(root, '--check')
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"duplicate registry table id: {policy['tables'][0]['id']}", result.stderr)
        self.assertNotIn('Traceback', result.stderr)

    def test_multi_parent_closure(self):
        """Synthetic registry: c derives from roots a and b; d derives from c."""
        def table(table_id, **lineage):
            return {'id': table_id, 'source': 'none.sql', 'ddl_object': table_id.split('.')[-1], **lineage,
                    'metadata': {'owner': 'team', 'steward': 'team', 'classification': 'internal',
                                 'description': 'x', 'retention': 'P1D', 'freshness': 'PT1H'},
                    'columns': {'id': {'description': 'x', 'classification': 'internal'}}}
        policy = {
            'version': 1, 'schema_sources': [], 'transport_sources': [], 'baselines': [],
            'naming': {'identifier_pattern': '^[a-z_]+$'},
            'metadata': {'table_required': ['owner'], 'column_required': ['description'],
                         'classifications': ['internal', 'pii'], 'completeness_threshold_percent': 100,
                         'duration_pattern': '^P'},
            'tables': [table('t.s.a', root='system of record a'), table('t.s.b', root='system of record b'),
                       table('t.s.c', derived_from=['t.s.b', 't.s.a']), table('t.s.d', derived_from=['t.s.c'])],
        }
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / module.REGISTRY).parent.mkdir(parents=True)
        (root / module.REGISTRY).write_text(yaml.safe_dump(policy), encoding='utf-8')
        entries = {e['id']: e['lineage'] for e in module.generate(root)['entries']}
        self.assertEqual(entries['t.s.c']['derived_from'], ['t.s.a', 't.s.b'])
        self.assertEqual(entries['t.s.c']['upstream'], ['t.s.a', 't.s.b'])
        self.assertEqual(entries['t.s.c']['upstream_roots'], ['t.s.a', 't.s.b'])
        self.assertEqual(entries['t.s.c']['downstream'], ['t.s.d'])
        self.assertEqual(entries['t.s.d']['upstream'], ['t.s.a', 't.s.b', 't.s.c'])
        self.assertEqual(entries['t.s.d']['upstream_roots'], ['t.s.a', 't.s.b'])
        self.assertEqual(entries['t.s.d']['downstream'], [])
        self.assertEqual(entries['t.s.a']['downstream'], ['t.s.c'])
        self.assertEqual(entries['t.s.b']['downstream'], ['t.s.c'])
        self.assertEqual(entries['t.s.a']['upstream_roots'], [])

    def test_registry_edit_makes_check_fail(self):
        root = self.scratch()
        self.assertEqual(self.run_cli(root, '--check').returncode, 0)
        path = root / module.REGISTRY
        text = path.read_text(encoding='utf-8')
        self.assertIn('freshness: P1D', text)
        path.write_text(text.replace('freshness: P1D', 'freshness: PT1H', 1), encoding='utf-8')
        result = self.run_cli(root, '--check')
        self.assertEqual(result.returncode, 1)
        self.assertIn('stale or tampered report', result.stderr)
        # Regenerating repairs it.
        self.assertEqual(self.run_cli(root, '--output', str(root / module.REPORT)).returncode, 0)
        self.assertEqual(self.run_cli(root, '--check').returncode, 0)

    def test_missing_report_fails(self):
        root = self.scratch()
        (root / module.REPORT).unlink()
        result = self.run_cli(root, '--check')
        self.assertEqual(result.returncode, 1)
        self.assertIn('missing report', result.stderr)

    def test_lineage_errors_are_surfaced(self):
        cases = {
            'unknown': ('derived_from: [iceberg.silver_shop.orders]', 'derived_from: [iceberg.silver_shop.nope]',
                        'undeclared lineage id: iceberg.silver_shop.nope'),
            'cycle': ('derived_from: [flink.cdc_orders]', 'derived_from: [iceberg.gold_shop.daily_revenue]',
                      'lineage cycle'),
        }
        for name, (old, new, message) in cases.items():
            with self.subTest(case=name):
                root = self.scratch()
                path = root / module.REGISTRY
                text = path.read_text(encoding='utf-8')
                self.assertIn(old, text)
                path.write_text(text.replace(old, new, 1), encoding='utf-8')
                result = self.run_cli(root, '--check')
                self.assertEqual(result.returncode, 1)
                self.assertIn('registry lineage is invalid', result.stderr)
                self.assertIn(message, result.stderr)

    def test_output_is_deterministic(self):
        first = self.run_cli(ROOT)
        second = self.run_cli(ROOT)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(first.stdout, second.stdout)
        self.assertEqual(first.stdout, module.render(module.generate(ROOT)))
        # Moved to a different checkout path, the content is identical (no absolute paths).
        self.assertEqual(self.run_cli(self.scratch()).stdout, first.stdout)


if __name__ == '__main__':
    unittest.main()
