#!/usr/bin/env python3
"""LIVE, read-only check of the central audit log store (ADR-0016); run by tests/55-central-log-store.sh.

Uses `kubectl get` and one port-forward to service platform-system/victoria-logs. Prints counts and newest
timestamps only: never a stored log line (they hold user names and addresses).
"""
import contextlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

SOURCES = ('opa', 'apisix', 'lakekeeper', 'keycloak')
# A source proves itself only with its audit records: Keycloak's event logger, not its server warnings.
SOURCE_FILTER = {'keycloak': '"org.keycloak.events"'}
RETENTION = '90d'
NS = 'platform-system'


def source_query(source, window):
    return (f'_time:{window} {{audit_source="{source}"}} {SOURCE_FILTER.get(source, "")} '
            '| stats count() as rows, max(_time) as newest')


def judge_source(source, body):
    """body: the JSON-lines answer of the stats query."""
    rows = [json.loads(line) for line in body.splitlines() if line.strip()]
    if not rows or int(rows[0].get('rows', 0)) < 1:
        raise ValueError(f'{source}: no record in the window')
    return int(rows[0]['rows']), rows[0].get('newest', '')


def judge_retention(args, metrics):
    """Both the declared Deployment args and the running process must say 90d."""
    if f'-retentionPeriod={RETENTION}' not in args:
        raise ValueError(f'Deployment args do not set -retentionPeriod={RETENTION}')
    found = re.search(r'^flag\{name="retentionPeriod", value="([^"]*)", is_set="true"\}', metrics, re.M)
    if not found or found[1] != RETENTION:
        raise ValueError(f'the running store does not report retentionPeriod={RETENTION}')


def judge_no_error_stream(body):
    rows = [json.loads(line) for line in body.splitlines() if line.strip()]
    if rows and int(rows[0].get('rows', 0)):
        raise ValueError('APISIX error-log (stderr) records are stored; they can carry query strings')


def kubectl_json(*args):
    return json.loads(subprocess.check_output(['kubectl', '--request-timeout=30s', *args, '-o', 'json'],
                                              text=True, timeout=60))


@contextlib.contextmanager
def forward():
    with tempfile.TemporaryFile(mode='w+') as log:
        proc = subprocess.Popen(['kubectl', '-n', NS, 'port-forward', '--address=127.0.0.1',
                                 'svc/victoria-logs', ':9428'], stdout=log, stderr=log, text=True)
        try:
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                log.seek(0)
                match = re.search(r'Forwarding from 127\.0\.0\.1:(\d+)', log.read())
                if match:
                    yield f'http://127.0.0.1:{match[1]}'
                    return
                if proc.poll() is not None:
                    break
                time.sleep(0.2)
            raise ValueError('victoria-logs: port-forward failed')
        finally:
            proc.terminate()
            proc.wait(timeout=10)


def fetch(url, data=None):
    body = urllib.parse.urlencode(data).encode() if data else None
    with urllib.request.urlopen(url, data=body, timeout=60) as response:
        return response.read().decode()


def check():
    window = os.environ.get('LOG_STORE_WINDOW', '24h')
    if not re.fullmatch(r'[1-9][0-9]*[mhd]', window):
        raise ValueError('LOG_STORE_WINDOW must look like 30m, 24h or 7d')
    daemonset = kubectl_json('-n', 'log-collection', 'get', 'daemonset', 'log-collector')['status']
    desired = daemonset.get('desiredNumberScheduled', 0)
    nodes = len(kubectl_json('get', 'nodes')['items'])
    if not (desired == nodes == daemonset.get('numberReady', 0)):
        raise ValueError(f'log-collector ready {daemonset.get("numberReady", 0)}/{desired}, nodes {nodes}')
    print(f'PASS log-collector Ready on every node ({desired})')
    store = kubectl_json('-n', NS, 'get', 'deployment', 'victoria-logs')
    if store['status'].get('readyReplicas') != 1:
        raise ValueError('victoria-logs is not Ready')
    args = store['spec']['template']['spec']['containers'][0]['args']
    failures = []
    with forward() as base:
        judge_retention(args, fetch(base + '/metrics'))
        print(f'PASS retention {RETENTION} (Deployment args and running process)')
        query = base + '/select/logsql/query'
        for source in SOURCES:
            try:
                rows, newest = judge_source(source, fetch(query, {'query': source_query(source, window)}))
                print(f'PASS {source}: {rows} records in {window}, newest {newest}')
            except ValueError as error:
                failures.append(str(error))
        judge_no_error_stream(fetch(query, {'query': '{audit_source="apisix"} stream:="stderr" '
                                                     '| stats count() as rows'}))
        print('PASS apisix: no error-log (stderr) record stored')
    if failures:
        raise ValueError('; '.join(failures))


if __name__ == '__main__':
    try:
        check()
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
        print(f'FAIL central log store: {error}', file=sys.stderr)
        sys.exit(1)
