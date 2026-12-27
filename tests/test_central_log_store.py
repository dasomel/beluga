#!/usr/bin/env python3
"""Offline checks for the central audit log store (ADR-0016): tests/55 judging fixtures and the chart render."""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts/ops'))
import log_store_check as check  # noqa: E402


def render(chart, *extra):
    out = subprocess.run(['helm', 'template', str(ROOT / 'gitops/charts' / chart), *extra], check=True,
                         capture_output=True, text=True, env={**os.environ, 'KUBECONFIG': os.devnull}).stdout
    return [d for d in yaml.safe_load_all(out) if d]


def one(docs, kind, name, namespace):
    found = [d for d in docs if d['kind'] == kind and d['metadata']['name'] == name
             and d['metadata'].get('namespace') == namespace]
    assert len(found) == 1, f'{kind} {namespace}/{name}: {len(found)}'
    return found[0]


class Judging(unittest.TestCase):
    ARGS = ['-retentionPeriod=90d']
    METRICS = 'flag{name="retentionPeriod", value="90d", is_set="true"} 1\n'

    def test_source_with_records_passes(self):
        body = json.dumps({'rows': '3', 'newest': '2026-12-27T00:00:00Z'}) + '\n'
        self.assertEqual(check.judge_source('opa', body), (3, '2026-12-27T00:00:00Z'))

    def test_source_without_records_fails(self):
        for body in ('', json.dumps({'rows': '0', 'newest': ''}) + '\n'):
            with self.assertRaisesRegex(ValueError, 'opa: no record'):
                check.judge_source('opa', body)

    def test_every_source_has_a_query_and_keycloak_needs_events(self):
        for source in check.SOURCES:
            self.assertIn(f'{{audit_source="{source}"}}', check.source_query(source, '24h'))
        self.assertIn('org.keycloak.events', check.source_query('keycloak', '24h'))

    def test_retention_needs_args_and_running_value(self):
        check.judge_retention(self.ARGS, self.METRICS)
        for args, metrics in ((['-retentionPeriod=7d'], self.METRICS),
                              (self.ARGS, self.METRICS.replace('90d', '7d')), (self.ARGS, '')):
            with self.assertRaises(ValueError):
                check.judge_retention(args, metrics)

    def test_stored_error_stream_fails(self):
        check.judge_no_error_stream('{"rows":"0"}\n')
        with self.assertRaises(ValueError):
            check.judge_no_error_stream('{"rows":"1"}\n')


class Render(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = render('beluga-platform', '-f', str(ROOT / 'gitops/values/sso.yaml'))
        cls.data = render('beluga-data', '-f', str(ROOT / 'gitops/values/sso.yaml'))
        cls.config = yaml.safe_load(one(cls.docs, 'ConfigMap', 'log-collector-config',
                                        'log-collection')['data']['fluent-bit.yaml'])

    def test_store_retention_cap_and_no_route(self):
        spec = one(self.docs, 'Deployment', 'victoria-logs', 'platform-system')['spec']['template']['spec']
        args = spec['containers'][0]['args']
        self.assertIn('-retentionPeriod=90d', args)
        self.assertIn('-retention.maxDiskSpaceUsageBytes=4GiB', args)
        self.assertFalse([a for a in args if a.startswith('-delete.enable')])
        claim = one(self.docs, 'PersistentVolumeClaim', 'victoria-logs-data', 'platform-system')
        self.assertEqual(claim['spec']['resources']['requests']['storage'], '5Gi')
        self.assertNotIn('victoria-logs', json.dumps([d for d in self.docs if d['kind'].startswith('Apisix')]))

    def test_exactly_the_four_sources_and_their_containers_exist(self):
        inputs = {i['alias']: i for i in self.config['pipeline']['inputs']}
        self.assertEqual(set(inputs), set(check.SOURCES))
        workloads = {(d['metadata'].get('namespace'), d['metadata']['name']): d
                     for d in self.docs + self.data if d['kind'] == 'Deployment'}
        for name, item in inputs.items():
            _, _, _, _, pod, container, _ = item['path'].split('/')
            namespace, workload = pod.removesuffix('-*').split('_')
            containers = workloads[(namespace, workload)]['spec']['template']['spec']['containers']
            self.assertIn(container, [c['name'] for c in containers], name)

    def test_apisix_error_stream_is_dropped(self):
        greps = {f['match']: f['regex'] for f in self.config['pipeline']['filters'] if f['name'] == 'grep'}
        self.assertEqual(greps['audit.apisix'], 'stream ^stdout$')

    def test_collector_has_no_api_access_and_read_only_logs(self):
        spec = one(self.docs, 'DaemonSet', 'log-collector', 'log-collection')['spec']['template']['spec']
        self.assertFalse(spec['automountServiceAccountToken'])
        self.assertNotIn('serviceAccountName', spec)
        self.assertTrue(spec['securityContext']['runAsNonRoot'])
        container = spec['containers'][0]
        self.assertEqual(container['securityContext']['capabilities'], {'drop': ['ALL']})
        self.assertTrue(container['securityContext']['readOnlyRootFilesystem'])
        self.assertEqual([v['hostPath']['path'] for v in spec['volumes'] if 'hostPath' in v], ['/var/log/pods'])
        mount = next(m for m in container['volumeMounts'] if m['name'] == 'pod-logs')
        self.assertTrue(mount['readOnly'])
        bindings = [d for d in self.docs if d['kind'] in ('RoleBinding', 'ClusterRoleBinding')
                    and any(s.get('namespace') == 'log-collection' for s in d.get('subjects', []))]
        self.assertEqual(bindings, [])

    def test_live_test_is_registered(self):
        self.assertIn('55-central-log-store.sh', (ROOT / 'tests/run-all.sh').read_text())


if __name__ == '__main__':
    unittest.main()
