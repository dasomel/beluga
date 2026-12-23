#!/usr/bin/env python3
"""D-ALERT-38 (#14): behaviour of rules/services.yml evaluated by vmalert-tool (embedded VictoriaMetrics).

Needs the vmalert-tool of the pinned vmalert release (VMALERT_TOOL=/path or on PATH); without it the test
is skipped, and only the static contract (check-alerting-pipeline.py) covers these rules. Annotations are
stripped from temporary copies of the rule files: expressions, windows and labels are the shipped ones.
pipeline.yml is loaded too, to show which alert reports lost scraping while these rules are gated off.
Input series carry the labels after the kubelet-resource job's relabeling (not measured through VictoriaMetrics).
"""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
RULES = ROOT / 'gitops/charts/beluga-platform/files/observability/rules'
TOOL = os.environ.get('VMALERT_TOOL') or shutil.which('vmalert-tool')
# service label -> (namespace, pod, container, node)
SERVICES = {
    'apisix': ('platform-system', 'apisix-77656685f4-zw6rg', 'apisix', 'worker-1'),
    'apisix-ingress-controller': ('platform-system', 'apisix-ingress-controller-f9d48f8c4-gdvvf',
                                  'ingress-controller', 'worker-3'),
    'manager-domain-api': ('platform-system', 'manager-domain-api-54bb7b7c9c-vl6t7', 'domain-api', 'worker-1'),
    'manager-web': ('platform-system', 'manager-web-66959b877b-j644v', 'web', 'worker-1'),
    'keycloak': ('iam', 'keycloak-6dd9b6688d-k5bnf', 'keycloak', 'worker-3'),
    'openldap': ('iam', 'openldap-6bfc6488cd-kvsgr', 'openldap', 'worker-2'),
    'opa': ('iam', 'opa-84bfcdd44b-srf7h', 'opa', 'worker-3'),
    'openfga': ('iam', 'openfga-69865f6cc5-pft2k', 'openfga', 'worker-3'),
    'lakekeeper': ('lakehouse', 'lakekeeper-6875496b5-sjzf5', 'lakekeeper', 'worker-3'),
    'seaweedfs': ('storage', 'seaweedfs-0', 'master-volume-s3', 'worker-2'),
    'airflow': ('orchestration', 'airflow-webserver-744d85fb96-p56kv', 'airflow', 'worker-1'),
    'trino-coordinator': ('analytics', 'trino-coordinator-54986c4b49-pvqxx', 'trino', 'master-1'),
    'superset': ('analytics', 'superset-85c5cf8797-92m88', 'superset', 'worker-1'),
    'debezium-connect': ('streaming', 'debezium-connect-57b65457f7-clxjp', 'connect', 'worker-3'),
}
BROKERS = {0: 'worker-3', 1: 'worker-1', 2: 'worker-2'}
NODES = ('master-1', 'worker-1', 'worker-2', 'worker-3')
START = 946684800


def container(namespace, pod, name, node, values):
    labels = f'job="kubelet-resource",namespace="{namespace}",pod="{pod}",container="{name}",node="{node}",instance="{node}"'
    return {'series': f'container_start_time_seconds{{{labels}}}', 'values': values}


def held(minutes, value=START):
    return f'{value}x{minutes}'


def scrape(minutes, down=(), values=None):
    return [{'series': f'up{{job="kubelet-resource",node="{n}",instance="{n}"}}',
             'values': (values or f'0x{minutes}') if n in down else f'1x{minutes}'} for n in NODES]


def services(minutes, skip=(), **changed):
    return [container(*spec, changed.get(name, held(minutes))) for name, spec in SERVICES.items() if name not in skip]


def brokers(minutes, skip=(), **changed):
    return [container('streaming', f'beluga-kafka-mixed-{i}', 'kafka', node, changed.get(f'b{i}', held(minutes)))
            for i, node in BROKERS.items() if i not in skip]


def down(service):
    namespace, _, name, _ = SERVICES[service]
    return {'exp_labels': {'alertgroup': 'services', 'severity': 'critical', 'service': service,
                           'job': 'kubelet-resource', 'namespace': namespace, 'container': name}}


def kafka(severity, **extra):
    return {'exp_labels': {'alertgroup': 'services', 'severity': severity, 'service': 'kafka',
                           'namespace': 'streaming', **extra}}


def all_down():
    return kafka('critical', job='kubelet-resource', container='kafka')


def scrape_down(node):
    return {'exp_labels': {'alertgroup': 'pipeline', 'severity': 'warning', 'job': 'kubelet-resource',
                           'node': node, 'instance': node}}


def check(alert, minute, *expected, group='services'):
    return {'groupname': group, 'alertname': alert, 'eval_time': f'{minute}m', 'exp_alerts': list(expected)}


KAFKA = ('KafkaBrokerMissing', 'KafkaQuorumLost', 'KafkaAllBrokersDown')
ALL = ('ServiceDown',) + KAFKA


def quiet(*minutes):
    return [check(alert, m) for alert in ALL for m in minutes]


def case(name, inputs, *checks):
    return {'name': name, 'interval': '1m', 'input_series': inputs, 'alert_rule_test': list(checks)}


CASES = [
    case('everything running', scrape(60) + services(60) + brokers(60), *quiet(30, 60)),
    *[case(f'{name} absent', scrape(30) + services(30, skip=(name,)) + brokers(30),
           check('ServiceDown', 9), check('ServiceDown', 20, down(name)), *[check(a, 20) for a in KAFKA])
      for name in SERVICES],
    case('pod disappears while running', scrape(60) + services(60, keycloak=f'{START}x10 stale') + brokers(60),
         check('ServiceDown', 19), check('ServiceDown', 30, down('keycloak'))),
    case('same container name in another workload does not mask the coordinator',
         scrape(30) + services(30, skip=('trino-coordinator',)) + brokers(30)
         + [container('analytics', 'trino-worker-7c9d8f6b5-xk2lp', 'trino', 'worker-2', held(30))],
         check('ServiceDown', 20, down('trino-coordinator'))),
    case('rolling update: new pod before the old one goes',
         scrape(60) + services(60, keycloak=f'{START}x20 stale') + brokers(60)
         + [container('iam', 'keycloak-7f8b9c6d54-q2w4z', 'keycloak', 'worker-2', '_x18 ' + held(40))],
         *quiet(25, 45)),
    case('recreate rollout with an 8 minute gap',
         scrape(60) + services(60, superset=f'{START}x20 stale _x7 {START}x30') + brokers(60),
         *quiet(26, 29, 45)),
    case('laptop boot: containers appear after 8 minutes',
         scrape(60) + [dict(s, values='_x7 ' + held(50)) for s in services(60) + brokers(60)],
         *quiet(7, 9, 30)),
    case('kubelet scraping fails on every node: gated, ScrapeTargetDown reports it',
         scrape(60, down=NODES),
         *quiet(30),
         check('ScrapeTargetDown', 30, *[scrape_down(n) for n in NODES], group='pipeline')),
    case('kubelet discovery lost: gated, NodeMemoryMetricsMissing reports it', [],
         *quiet(30),
         check('NodeMemoryMetricsMissing', 30, *[{'exp_labels': {'alertgroup': 'pipeline', 'severity': 'warning', 'job': job}}
                                                 for job in ('kubelet-resource', 'kubelet-cadvisor')], group='pipeline')),
    case('one node lost: only its services and broker are reported',
         scrape(60, down=('worker-2',), values='1x10 0x50')
         + services(60, openldap=f'{START}x10 stale', seaweedfs=f'{START}x10 stale')
         + brokers(60, b2=f'{START}x10 stale'),
         check('ServiceDown', 30, down('openldap'), down('seaweedfs')),
         check('KafkaBrokerMissing', 30, kafka('warning')), check('KafkaQuorumLost', 30),
         check('KafkaAllBrokersDown', 30),
         check('ScrapeTargetDown', 30, scrape_down('worker-2'), group='pipeline')),
    case('one broker missing', scrape(30) + services(30) + brokers(30, skip=(1,)),
         check('KafkaBrokerMissing', 9), check('KafkaBrokerMissing', 20, kafka('warning')),
         check('KafkaQuorumLost', 20), check('KafkaAllBrokersDown', 20), check('ServiceDown', 20)),
    case('two brokers missing', scrape(30) + services(30) + brokers(30, skip=(0, 1)),
         check('KafkaBrokerMissing', 20, kafka('warning')), check('KafkaQuorumLost', 8),
         check('KafkaQuorumLost', 20, kafka('critical')), check('KafkaAllBrokersDown', 20)),
    case('all brokers missing', scrape(30) + services(30) + brokers(30, skip=(0, 1, 2)),
         check('KafkaBrokerMissing', 20, kafka('warning')), check('KafkaQuorumLost', 20, kafka('critical')),
         check('KafkaAllBrokersDown', 9), check('KafkaAllBrokersDown', 20, all_down()), check('ServiceDown', 20)),
    case('broker rolling restart',
         scrape(60) + services(60) + brokers(60, b0=f'{START}x10 stale _x2 {START}x40',
                                             b1=f'{START}x15 stale _x2 {START}x40',
                                             b2=f'{START}x20 stale _x2 {START}x35'),
         *quiet(13, 18, 23, 40)),
    case('one broker gone while another flaps (up 1 minute in 5)',
         scrape(60) + services(60) + brokers(60, skip=(0,), b1=' '.join([f'{START} stale _ _ _'] * 12)),
         *[check('KafkaBrokerMissing', m, kafka('warning')) for m in (11, 20, 21, 22, 23, 24, 40, 55)],
         *[check('KafkaQuorumLost', m, kafka('critical')) for m in (20, 21, 30, 46, 55)],
         check('KafkaAllBrokersDown', 55)),
    case('staggered loss 3 to 2 to 1 to 0 stays firing at every step, then resolves together',
         scrape(90) + services(90) + brokers(90, b0=f'{START}x19 stale _x49 ' + held(20),
                                             b1=f'{START}x34 stale _x34 ' + held(20),
                                             b2=f'{START}x49 stale _x19 ' + held(20)),
         check('KafkaBrokerMissing', 15),
         *[check('KafkaBrokerMissing', m, kafka('warning')) for m in range(31, 70)],
         check('KafkaQuorumLost', 40),
         *[check('KafkaQuorumLost', m, kafka('critical')) for m in range(46, 70)],
         check('KafkaAllBrokersDown', 55),
         *[check('KafkaAllBrokersDown', m, all_down()) for m in (62, 69)],
         *[check(a, 75) for a in KAFKA]),
    case('brokers back after an outage: nothing lingers',
         scrape(60) + services(60) + brokers(60, b1='_x29 ' + held(30), b2='_x29 ' + held(30)),
         check('KafkaQuorumLost', 20, kafka('critical')), *[check(a, 32) for a in KAFKA]),
]


@unittest.skipUnless(TOOL, 'vmalert-tool not available (set VMALERT_TOOL); behaviour not evaluated')
class ServiceDownAlertTests(unittest.TestCase):
    def test_rules_fire_and_stay_quiet(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            files = ['services.yml', 'pipeline.yml']
            for name in files:
                rules = yaml.safe_load((RULES / name).read_text())
                for group in rules['groups']:
                    for rule in group['rules']:
                        del rule['annotations']
                (path / name).write_text(yaml.safe_dump(rules))
            (path / 'services.test.yml').write_text(yaml.safe_dump(
                {'rule_files': files, 'evaluation_interval': '1m', 'tests': CASES}))
            result = subprocess.run([TOOL, 'unittest', f'--files={path / "services.test.yml"}'],
                                    cwd=path, capture_output=True, text=True, timeout=600)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
