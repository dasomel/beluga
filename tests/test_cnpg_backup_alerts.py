#!/usr/bin/env python3
"""D-ALERT-37 (#5): behaviour of rules/cnpg.yml evaluated by vmalert-tool (embedded VictoriaMetrics).

Needs the vmalert-tool of the pinned vmalert release (VMALERT_TOOL=/path or on PATH); without it the test
is skipped, and only the static contract (check-alerting-pipeline.py) covers these rules. Annotations are
stripped from a temporary copy of the rule file: expressions, windows and labels are the shipped ones.
Input series carry the labels after the cnpg job's relabeling (not measured through VictoriaMetrics).
"""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
RULES = ROOT / 'gitops/charts/beluga-platform/files/observability/rules/cnpg.yml'
TOOL = os.environ.get('VMALERT_TOOL') or shutil.which('vmalert-tool')
AVAILABLE = 'barman_cloud_cloudnative_pg_io_last_available_backup_timestamp'
FAILED = 'barman_cloud_cloudnative_pg_io_last_failed_backup_timestamp'
UP = 'cnpg_collector_up'
CLUSTERS = {'postgres-main': 'database', 'manager-db': 'platform-system'}
HOUR = 60
# vmalert-tool starts its clock at 2000-01-01T00:00:00Z; backup timestamps are written relative to that.
BASE = 946684800


def series(metric, cluster, values):
    labels = f'job="cnpg",namespace="{CLUSTERS[cluster]}",cluster="{cluster}",pod="{cluster}-1"'
    return {'series': f'{metric}{{{labels}}}', 'values': values}


def held(value, minutes):
    return f'{value}x{minutes}'


def healthy(cluster, minutes, up=1, available=BASE + 60, failed=0):
    """Series of one cluster; pass None to leave a metric out."""
    return [series(metric, cluster, held(value, minutes) if isinstance(value, int) else value)
            for metric, value in ((UP, up), (AVAILABLE, available), (FAILED, failed)) if value is not None]


def labels(severity, cluster, job=False):
    found = {'alertgroup': 'cnpg', 'severity': severity, 'namespace': CLUSTERS[cluster], 'cluster': cluster}
    if job:
        found['job'] = 'cnpg'
    return {'exp_labels': found}


def check(alert, minute, *expected):
    return {'groupname': 'cnpg', 'alertname': alert, 'eval_time': f'{minute}m', 'exp_alerts': list(expected)}


def case(name, inputs, *checks):
    return {'name': name, 'interval': '1m', 'input_series': inputs, 'alert_rule_test': list(checks)}


def both(minutes, **postgres_main):
    return healthy('postgres-main', minutes, **postgres_main) + healthy('manager-db', minutes)


ALL = ('CNPGDatabaseDown', 'CNPGBackupMetricsMissing', 'CNPGBackupFailed', 'CNPGBackupStale',
       'CNPGBackupNeverSucceeded')
PG = 'postgres-main'
DB = 'manager-db'
CASES = [
    case('healthy clusters raise nothing', both(120),
         *(check(alert, 120) for alert in ALL)),
    case('pod gone altogether: series go stale', both(60, up='1x5 stale', available=f'{BASE + 60}x5 stale',
                                                     failed='0x5 stale'),
         check('CNPGDatabaseDown', 10), check('CNPGDatabaseDown', 30, labels('critical', PG, job=True)),
         check('CNPGBackupMetricsMissing', 40)),
    case('cluster never scraped', healthy(PG, 60),
         check('CNPGDatabaseDown', 9), check('CNPGDatabaseDown', 30, labels('critical', DB, job=True)),
         check('CNPGBackupMetricsMissing', 40)),
    case('both clusters gone', [],
         check('CNPGDatabaseDown', 30, labels('critical', PG, job=True), labels('critical', DB, job=True))),
    case('exporter up but postgres down', both(60, up=0),
         check('CNPGDatabaseDown', 30, labels('critical', PG, job=True))),
    case('short restart stays quiet', both(60, up='1x10 0x5 1x40'),
         check('CNPGDatabaseDown', 14), check('CNPGDatabaseDown', 30)),
    case('backup metrics gone while the database is up', both(60, available=None, failed=None),
         check('CNPGBackupMetricsMissing', 10),
         check('CNPGBackupMetricsMissing', 30, labels('warning', PG, job=True))),
    case('only the failed-backup metric gone', both(60, failed=None),
         check('CNPGBackupMetricsMissing', 30, labels('warning', PG, job=True))),
    case('only manager-db last-backup metric gone',
         healthy(PG, 60) + healthy(DB, 60, available=None),
         check('CNPGBackupMetricsMissing', 30, labels('warning', DB, job=True))),
    case('only manager-db failed-backup metric gone',
         healthy(PG, 60) + healthy(DB, 60, failed=None),
         check('CNPGBackupMetricsMissing', 30, labels('warning', DB, job=True))),
    case('failed backup newer than the last good one', both(60, available=BASE + 60, failed=BASE + 120),
         check('CNPGBackupFailed', 3), check('CNPGBackupFailed', 10, labels('warning', PG))),
    case('older failure followed by a good backup', both(60, available=BASE + 120, failed=BASE + 60),
         check('CNPGBackupFailed', 30)),
    case('first backup failed, none ever succeeded', both(90, available=0, failed=BASE + 120),
         check('CNPGBackupFailed', 10, labels('warning', PG)),
         check('CNPGBackupNeverSucceeded', 75, labels('critical', PG)),
         check('CNPGBackupStale', 90)),
    case('fresh cluster: no backup yet, first one completes', both(120, available=f'0x40 {BASE + 2400}x80'),
         check('CNPGBackupNeverSucceeded', 40), check('CNPGBackupNeverSucceeded', 90),
         check('CNPGBackupStale', 120), check('CNPGBackupFailed', 40)),
    case('stale after 26h plus the 1h window', both(28 * HOUR),
         check('CNPGBackupStale', 26 * HOUR), check('CNPGBackupStale', 26 * HOUR + 50),
         check('CNPGBackupStale', 28 * HOUR, labels('critical', PG), labels('critical', DB))),
    case('boot after a long stop: missed backup runs within the window',
         # Both last backups are 30h old at boot; only postgres-main's catch-up completes, 40 minutes later.
         healthy('manager-db', 180, available=BASE - 30 * HOUR * 60)
         + healthy('postgres-main', 180, available=f'{BASE - 30 * HOUR * 60}x40 {BASE + 2400}x200'),
         check('CNPGBackupStale', 59), check('CNPGBackupStale', 120, labels('critical', DB))),
]


@unittest.skipUnless(TOOL, 'vmalert-tool not available (set VMALERT_TOOL); behaviour not evaluated')
class CnpgBackupAlertTests(unittest.TestCase):
    def test_rules_fire_and_stay_quiet(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            rules = yaml.safe_load(RULES.read_text())
            for group in rules['groups']:
                for rule in group['rules']:
                    del rule['annotations']
            (path / 'cnpg.yml').write_text(yaml.safe_dump(rules))
            (path / 'cnpg.test.yml').write_text(yaml.safe_dump(
                {'rule_files': ['cnpg.yml'], 'evaluation_interval': '1m', 'tests': CASES}))
            result = subprocess.run([TOOL, 'unittest', f'--files={path / "cnpg.test.yml"}'],
                                    cwd=path, capture_output=True, text=True, timeout=600)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
