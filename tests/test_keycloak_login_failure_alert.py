#!/usr/bin/env python3
"""KeycloakLoginFailures (#49): which log lines the collector counts, and when the alert fires.

The filter tests run always, with the rendered pattern evaluated by Python's re (the collector uses Onigmo; the
pattern stays in their common subset). The alert cases need the vmalert-tool of the pinned vmalert release
(VMALERT_TOOL=/path or on PATH); without it they are skipped. Annotations are stripped from a temporary copy of the
rule file: expression, window and labels are the shipped ones.
"""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / 'gitops/charts/beluga-platform'
RULES = CHART / 'files/observability/rules/logs.yml'
TOOL = os.environ.get('VMALERT_TOOL') or shutil.which('vmalert-tool')


def line(event='LOGIN_ERROR', error='invalid_user_credentials', client='beluga', address='192.0.2.1', extra='',
         logger='org.keycloak.events'):
    """A Keycloak event log line; values are already escaped the way Keycloak writes them (quote -> backslash quote)."""
    failed = f', error="{error}"' if error else ''
    return (f'2026-12-28 05:09:51,676 {"WARN " if error else "INFO "} [{logger}] (executor-thread-2) type="{event}", '
            f'realmId="r", realmName="beluga", clientId="{client}", userId="null", ipAddress="{address}"'
            f'{failed}{extra}')


class Filters(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        out = subprocess.run(['helm', 'template', str(CHART), '-f', str(ROOT / 'gitops/values/sso.yaml')], check=True,
                             capture_output=True, text=True, env={**os.environ, 'KUBECONFIG': os.devnull}).stdout
        config = next(d for d in yaml.safe_load_all(out)
                      if d and d['kind'] == 'ConfigMap' and d['metadata']['name'] == 'log-collector-config')
        cls.pipeline = yaml.safe_load(config['data']['fluent-bit.yaml'])['pipeline']
        cls.rewrite = next(f for f in cls.pipeline['filters'] if f['name'] == 'rewrite_tag')
        cls.key, cls.pattern, cls.tag, cls.keep = cls.rewrite['rule'].split(' ')

    def test_copy_is_emitted_counted_and_sent_nowhere(self):
        self.assertEqual((self.rewrite['match'], self.key, self.tag, self.keep),
                         ('audit.keycloak', '$log', 'loginfail.keycloak', 'true'))
        counter = [f for f in self.pipeline['filters'] if f.get('match') == self.tag]
        self.assertEqual([(f['name'], f['alias']) for f in counter], [('record_modifier', 'keycloak-login-error')])
        self.assertEqual([o['match'] for o in self.pipeline['outputs']], ['audit.*'])

    def test_credential_failures_are_counted(self):
        for found in (line(extra=', auth_method="openid-connect", username="x"'), line(error='user_not_found'),
                      line(error='user_temporarily_disabled'),
                      # A quote or a trailing backslash in an earlier value must not hide the failure.
                      line(address='1\\", error=\\"x'), line(client='tail\\')):
            self.assertRegex(found, self.pattern)

    def test_other_events_and_user_supplied_text_are_not_counted(self):
        errors = ('expired_code', 'cookie_not_found', 'invalid_redirect_uri', 'invalid_request', 'invalid_code',
                  'user_disabled')
        forged = 'type=\\"LOGIN_ERROR\\", error=\\"user_not_found\\"'
        for other in ([line(error=e) for e in errors] + [
                line(event='CLIENT_LOGIN_ERROR', error='invalid_client_credentials'),
                line(event='CODE_TO_TOKEN_ERROR'), line(event='RESET_PASSWORD_ERROR', error='user_not_found'),
                line(event='LOGIN', error=None),
                line(error='client_not_found', client='x\\", error=\\"invalid_user_credentials'),
                line(error='client_not_found', client='x\\\\", error=\\\\"invalid_user_credentials'),
                line(error='invalid_redirect_uri', extra=f', redirect_uri="{forged}"'),
                line(logger='org.keycloak.services'), 'quoted: ' + line()]):
            self.assertIsNone(re.search(self.pattern, other), other)


def failures(instance, values):
    return {'series': f'fluentbit_filter_records_total{{job="log-collector",instance="{instance}",'
                      'name="keycloak-login-error"}', 'values': values}


def uptime(instance, values):
    return {'series': f'fluentbit_uptime{{job="log-collector",instance="{instance}",hostname="{instance}"}}',
            'values': values}


def old(instance, values):
    """A collector that has been up for hours."""
    return [failures(instance, values), uptime(instance, '36000+60x60')]


def check(minute, fires):
    expected = [{'exp_labels': {'alertgroup': 'logs', 'severity': 'warning'}}] if fires else []
    return {'groupname': 'logs', 'alertname': 'KeycloakLoginFailures', 'eval_time': f'{minute}m',
            'exp_alerts': expected}


def case(name, inputs, *checks):
    return {'name': name, 'interval': '1m', 'input_series': inputs, 'alert_rule_test': list(checks)}


CASES = [
    case('ten failures within 10m, summed over collectors', old('a', '0x20 6x40') + old('b', '0x22 4x38'),
         check(20, False), check(25, True), check(45, False)),
    case('nine failures stay quiet', old('a', '0x20 5x40') + old('b', '0x20 4x40'), check(25, False)),
    case('slow failures stay quiet (at most 5 in any 10m)',
         old('a', ' '.join(f'{n}x1' for n in range(30))), check(20, False), check(40, False)),
    case('replaced collector replays 50 old failures after its first scrape',
         [failures('n', '0 50x60'), uptime('n', '30+60x60')],
         check(3, False), check(11, False), check(15, False), check(20, False), check(30, False)),
    case('replaced collector already holds the replay at its first scrape',
         [failures('n', '50x60'), uptime('n', '30+60x60')], check(3, False), check(20, False), check(30, False)),
    case('new failures on a replaced collector count once it is 15m old',
         [failures('n', '0 50x30 62x30'), uptime('n', '30+60x60')], check(30, False), check(34, True)),
    # increase() would fire here: 6 + 6 old failures seen again after the collectors were not scraped.
    case('old totals reappearing after a scrape gap stay quiet',
         [failures('a', '6x5 _x30 6x30'), uptime('a', '36000+60x70'),
          failures('b', '6x5 _x30 6x30'), uptime('b', '36000+60x70')], check(37, False), check(45, False)),
]


@unittest.skipUnless(TOOL, 'vmalert-tool not available (set VMALERT_TOOL); behaviour not evaluated')
class Alert(unittest.TestCase):
    def test_fires_and_stays_quiet(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            rules = yaml.safe_load(RULES.read_text())
            for group in rules['groups']:
                for rule in group['rules']:
                    del rule['annotations']
            (path / 'logs.yml').write_text(yaml.safe_dump(rules))
            (path / 'logs.test.yml').write_text(yaml.safe_dump(
                {'rule_files': ['logs.yml'], 'evaluation_interval': '1m', 'tests': CASES}))
            result = subprocess.run([TOOL, 'unittest', f'--files={path / "logs.test.yml"}'],
                                    cwd=path, capture_output=True, text=True, timeout=600)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
