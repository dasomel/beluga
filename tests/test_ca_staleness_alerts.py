#!/usr/bin/env python3
"""#47: behaviour of the two start-before-issuance alerts in rules/certificates.yml (vmalert-tool).

Needs the vmalert-tool of the pinned vmalert release (VMALERT_TOOL=/path or on PATH); without it the test
is skipped, and only the static contract (check-alerting-pipeline.py, test_alerting_pipeline_contract.py)
covers these rules. Annotations are stripped from a temporary copy of the rule file.
A gap in either metric (scrape failure, vmalert restart) resets the 6h `for` timer.
"""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts/common'))
from ca_consumers import CA_CONSUMERS, LEAF_CONSUMERS  # noqa: E402

RULES = ROOT / 'gitops/charts/beluga-platform/files/observability/rules/certificates.yml'
TOOL = os.environ.get('VMALERT_TOOL') or shutil.which('vmalert-tool')
CA_ALERT = 'CAConsumerStartedBeforeCA'
LEAF_ALERT = 'LeafConsumerStartedBeforeCertificate'
NOT_BEFORE = 'certmanager_certificate_not_before_timestamp_seconds'
# vmalert-tool starts its clock at 2000-01-01T00:00:00Z.
BASE = 946684800
OLD, ISSUED, FRESH = BASE - 7200, BASE - 3600, BASE - 60
HOUR = 60
MINUTES = 15 * HOUR
ALL = CA_CONSUMERS + tuple(c[:3] for c in LEAF_CONSUMERS)


def pod(workload):
    return f'{workload}-bcdfg24567-bcdfg'


def start(consumer, values, name=None):
    namespace, workload, container = consumer[:3]
    labels = f'job="kubelet-resource",namespace="{namespace}",pod="{name or pod(workload)}",container="{container}"'
    return {'series': f'container_start_time_seconds{{{labels}}}', 'values': values}


def held(value, minutes=MINUTES):
    return f'{value}x{minutes}'


def certificate(name, namespace, values):
    labels = f'job="cert-manager",namespace="{namespace}",name="{name}"'
    return {'series': f'{NOT_BEFORE}{{{labels}}}', 'values': values}


def certificates(ca=held(ISSUED), leaf=held(ISSUED)):
    return ([certificate('beluga-internal-ca', 'cert-manager', ca)] if ca else []) + (
        [certificate('openldap-tls', 'iam', leaf)] if leaf else [])


def expected(consumer):
    namespace, workload, container = consumer[:3]
    return {'exp_labels': {'alertgroup': 'certificates', 'severity': 'warning', 'job': 'kubelet-resource',
                           'namespace': namespace, 'container': container, 'pod': pod(workload)}}


def check(alert, minute, *consumers):
    return {'groupname': 'certificates', 'alertname': alert, 'eval_time': f'{minute}m',
            'exp_alerts': [expected(c) for c in consumers]}


def case(name, inputs, *checks):
    return {'name': name, 'interval': '1m', 'input_series': inputs, 'alert_rule_test': list(checks)}


CASES = [
    case('every consumer started after issuance',
         [start(c, held(FRESH)) for c in ALL] + certificates(),
         check(CA_ALERT, 14 * HOUR), check(LEAF_ALERT, 14 * HOUR)),
    case('every consumer predates both certificates: fires after 6h, not before',
         [start(c, held(OLD)) for c in ALL] + certificates(),
         check(CA_ALERT, 5 * HOUR), check(LEAF_ALERT, 5 * HOUR),
         check(CA_ALERT, 7 * HOUR, *CA_CONSUMERS), check(LEAF_ALERT, 7 * HOUR, *LEAF_CONSUMERS)),
    case('CA renewed at run time, then one consumer restarts',
         [start(CA_CONSUMERS[0], held(FRESH)),
          start(CA_CONSUMERS[1], f'{FRESH}x{8 * HOUR} {BASE + 30000}x{MINUTES - 8 * HOUR}')]
         + certificates(ca=f'{ISSUED}x{HOUR} {BASE + 3600}x{MINUTES - HOUR}'),
         check(CA_ALERT, 6 * HOUR),
         check(CA_ALERT, 7 * HOUR + 30, *CA_CONSUMERS[:2]),
         check(CA_ALERT, 9 * HOUR, CA_CONSUMERS[0]),
         check(LEAF_ALERT, 9 * HOUR)),
    case('CA renewal alone does not fire the leaf alert',
         [start(c, held(ISSUED + 60)) for c in ALL] + certificates(ca=held(FRESH)),
         check(CA_ALERT, 7 * HOUR, *CA_CONSUMERS), check(LEAF_ALERT, 7 * HOUR)),
    case('pods outside the list stay quiet (Job pod, other workload, same container name elsewhere)',
         [start(('iam', 'keycloak', 'keycloak'), held(OLD), name='keycloak-clients-bcdfg'),
          start(('iam', 'opa', 'opa'), held(OLD)),
          start(('streaming', 'superset', 'superset'), held(OLD))] + certificates(),
         check(CA_ALERT, 14 * HOUR), check(LEAF_ALERT, 14 * HOUR)),
    # Known silent case: without the certificate series nothing fires; test 31 requires both series.
    case('no certificate series', [start(c, held(OLD)) for c in ALL],
         check(CA_ALERT, 14 * HOUR), check(LEAF_ALERT, 14 * HOUR)),
]


@unittest.skipUnless(TOOL, 'vmalert-tool not available (set VMALERT_TOOL); behaviour not evaluated')
class CaStalenessAlertTests(unittest.TestCase):
    def test_rules_fire_and_stay_quiet(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            rules = yaml.safe_load(RULES.read_text())
            for group in rules['groups']:
                for rule in group['rules']:
                    del rule['annotations']
            (path / 'certificates.yml').write_text(yaml.safe_dump(rules))
            (path / 'certificates.test.yml').write_text(yaml.safe_dump(
                {'rule_files': ['certificates.yml'], 'evaluation_interval': '1m', 'tests': CASES}))
            result = subprocess.run([TOOL, 'unittest', f'--files={path / "certificates.test.yml"}'],
                                    cwd=path, capture_output=True, text=True, timeout=600)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    if not TOOL:
        print('SKIP: vmalert-tool not available (set VMALERT_TOOL); alert behaviour not evaluated', file=sys.stderr)
    unittest.main()
