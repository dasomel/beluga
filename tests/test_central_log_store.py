#!/usr/bin/env python3
"""Offline checks for the central audit log store (ADR-0016): tests/55 judging fixtures and the chart render."""
import contextlib
import io
import json
import os
import subprocess
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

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
    SINCE = datetime(2026, 12, 27, tzinfo=timezone.utc)

    def answer(self, rows, newest):
        return json.dumps({'rows': rows, 'newest': newest}) + '\n'

    def test_source_with_a_newer_record_passes(self):
        body = self.answer('3', '2026-12-27T00:00:05.123456789Z')
        self.assertEqual(check.judge_source('opa', body, self.SINCE), (3, '2026-12-27T00:00:05.123456789Z'))

    def test_source_without_records_fails(self):
        for body in ('', self.answer('0', '')):
            with self.assertRaisesRegex(ValueError, 'opa: no record'):
                check.judge_source('opa', body, self.SINCE)

    def test_record_older_than_the_trigger_fails(self):
        with self.assertRaisesRegex(ValueError, 'older than the trigger'):
            check.judge_source('keycloak', self.answer('1', '2026-12-26T23:59:59Z'), self.SINCE)

    def test_every_query_is_bounded_and_keycloak_needs_a_successful_login(self):
        for source in check.SOURCES:
            query = check.source_query(source, self.SINCE, self.SINCE)
            self.assertIn(f'{{audit_source="{source}"}}', query)
            self.assertIn('_time:[2026-12-27T00:00:00Z, ', query)
        keycloak = check.source_query('keycloak', self.SINCE, self.SINCE)
        for part in ('"org.keycloak.events"', '"type=\\"LOGIN\\""', '"username=\\"beluga-analyst\\""'):
            self.assertIn(part, keycloak)

    def test_live_check_triggers_and_fails_a_source_that_stays_silent(self):
        def fetch(url, data=None):
            if url.endswith('/metrics'):
                return self.METRICS
            query = data['query']
            if 'stderr' in query or '{audit_source="opa"}' in query:
                return self.answer('0', '')
            return self.answer('1', '2999-01-01T00:00:00Z')

        def kubectl_json(*args):
            if 'daemonset' in args:
                return {'status': {'desiredNumberScheduled': 1, 'numberReady': 1}}
            if 'nodes' in args:
                return {'items': [{}]}
            return {'status': {'readyReplicas': 1},
                    'spec': {'template': {'spec': {'containers': [{'args': self.ARGS}]}}}}

        with mock.patch.object(check, 'fetch', fetch), mock.patch.object(check, 'kubectl_json', kubectl_json), \
                mock.patch.object(check, 'forward', lambda: contextlib.nullcontext('http://store')), \
                mock.patch.object(check, 'trigger') as trigger, contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(ValueError, '^opa: no record since the trigger$'):
                check.check({'LOG_STORE_WAIT': '0'})
        trigger.assert_called_once()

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
        self.assertIn('-retention.maxDiskSpaceUsageBytes=16GiB', args)
        self.assertFalse([a for a in args if a.startswith('-delete.enable')])
        claim = one(self.docs, 'PersistentVolumeClaim', 'victoria-logs-data', 'platform-system')
        self.assertEqual(claim['spec']['resources']['requests']['storage'], '20Gi')
        # Disabling or reverting the store must not delete the records.
        self.assertEqual(claim['metadata']['annotations']['argocd.argoproj.io/sync-options'],
                         'Prune=false,Delete=false')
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

    def test_disabled_store_loads_no_log_rules(self):
        off = render('beluga-platform', '-f', str(ROOT / 'gitops/values/sso.yaml'),
                     '--set', 'observability.logStore.enabled=false')
        rules = one(off, 'ConfigMap', 'vmalert-rules', 'platform-system')['data']
        self.assertNotIn('logs.yml', rules)
        self.assertIn('storage.yml', rules)
        self.assertFalse([d['kind'] for d in off if d['metadata']['name'] in ('victoria-logs', 'log-collector')])
        self.assertNotIn('job_name: victoria-logs', json.dumps(off).replace('\\n', '\n'))
        on = one(self.docs, 'ConfigMap', 'vmalert-rules', 'platform-system')['data']
        self.assertEqual(set(on) - set(rules), {'logs.yml'})

    def test_each_source_has_a_stop_alert_and_a_kept_counter(self):
        kept = {f['match']: f.get('alias') for f in self.config['pipeline']['filters']
                if f['name'] == 'record_modifier'}
        self.assertEqual(kept, {**{f'audit.{s}': f'{s}-kept' for s in check.SOURCES},
                                'loginfail.keycloak': 'keycloak-login-error'})
        rules = yaml.safe_load((ROOT / 'gitops/charts/beluga-platform/files/observability/rules/logs.yml')
                               .read_text())['groups'][0]['rules']
        expr = next(r['expr'] for r in rules if r['alert'] == 'LogSourceStopped')
        self.assertIn('name="apisix-kept"}[30m]', expr)
        self.assertIn('name=~"(opa|lakekeeper|keycloak)-kept"}[3h]', expr)
        failing = next(r for r in rules if r['alert'] == 'LogDeliveryFailing')
        # A window longer than `for` would turn one short outage into an alert.
        self.assertIn('[5m]', failing['expr'])
        self.assertEqual(failing['for'], '15m')

    def test_live_test_is_registered(self):
        self.assertIn('55-central-log-store.sh', (ROOT / 'tests/run-all.sh').read_text())


if __name__ == '__main__':
    unittest.main()
