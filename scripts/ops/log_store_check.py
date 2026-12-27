#!/usr/bin/env python3
"""LIVE check of the central audit log store (ADR-0016); run by tests/55-central-log-store.sh.

Causes activity (one beluga-analyst login and one read-only query through the gateway), then requires a record
of every source that is newer than that trigger. Cluster access is `kubectl get` and one port-forward to service
platform-system/victoria-logs. Prints counts and newest timestamps only: never a stored log line (they hold user
names and addresses).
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
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1] / 'common')]
import access_trace_live as live  # noqa: E402
from access_trace import parse_time  # noqa: E402
from live_checks import request_token  # noqa: E402

SOURCES = ('opa', 'apisix', 'lakekeeper', 'keycloak')
# Keycloak proves itself only with a successful login of the test user: server warnings and an old or new
# LOGIN_ERROR do not count.
USER = live.USER
SOURCE_FILTER = {'keycloak': f'"org.keycloak.events" "type=\\"LOGIN\\"" "username=\\"{USER}\\""'}
TABLE = 'iceberg.lake.orders'
SKEW = timedelta(seconds=30)  # node clocks against this machine's clock
RETENTION = '90d'
NS = 'platform-system'


def stamp(moment):
    return moment.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def source_query(source, since, until):
    return (f'_time:[{stamp(since)}, {stamp(until)}] {{audit_source="{source}"}} {SOURCE_FILTER.get(source, "")} '
            '| stats count() as rows, max(_time) as newest')


def judge_source(source, body, since):
    """body: the JSON-lines answer of the stats query; since: the earliest acceptable record time."""
    rows = [json.loads(line) for line in body.splitlines() if line.strip()]
    if not rows or int(rows[0].get('rows', 0)) < 1:
        raise ValueError(f'{source}: no record since the trigger')
    newest = rows[0].get('newest', '')
    if parse_time(newest) < since:
        raise ValueError(f'{source}: newest record {newest} is older than the trigger')
    return int(rows[0]['rows']), newest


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


def trigger(env):
    """One password login of the test user and one read-only query, both through the gateway."""
    domain = env.get('BASE_DOMAIN', 'local.beluga.internal')
    if env.get('BELUGA_GATEWAY_IP'):
        live.pin_gateway(domain, env['BELUGA_GATEWAY_IP'])
    context = live.ssl_context(live.secret('cert-manager', 'beluga-internal-ca-secret', 'ca.crt'))
    form = {'client_id': 'trino', 'client_secret': live.secret('iam', 'keycloak-client-secrets', 'trino'),
            'grant_type': 'password', 'username': USER, 'scope': 'openid',
            'password': live.secret(NS, 'beluga-credentials', 'user-password-analyst')}
    token = request_token(f'https://sso.{domain}/realms/beluga/protocol/openid-connect/token', form, context)
    headers = {'Authorization': 'Bearer ' + token, 'X-Trino-User': USER}
    _, error = live.run_query('https://trino.' + domain, headers, context, f'SELECT * FROM {TABLE} LIMIT 1')
    if error:
        raise ValueError(f'trigger query on {TABLE} failed: {error}')


def check(env=None):
    env = os.environ if env is None else env
    wait = float(env.get('LOG_STORE_WAIT', '90'))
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
        since = datetime.now(timezone.utc) - SKEW
        trigger(env)
        print(f'PASS trigger: {USER} logged in and queried {TABLE} through the gateway')
        deadline = time.monotonic() + wait
        pending = list(SOURCES)
        while pending:
            until = datetime.now(timezone.utc) + SKEW
            errors = {}
            for source in list(pending):
                try:
                    rows, newest = judge_source(
                        source, fetch(query, {'query': source_query(source, since, until)}), since)
                    print(f'PASS {source}: {rows} records since the trigger, newest {newest}')
                    pending.remove(source)
                except ValueError as error:
                    errors[source] = str(error)
            if pending and time.monotonic() >= deadline:
                failures += [errors[source] for source in pending]
                break
            if pending:
                time.sleep(3)
        judge_no_error_stream(fetch(query, {'query': '{audit_source="apisix"} stream:="stderr" '
                                                     '| stats count() as rows'}))
        print('PASS apisix: no error-log (stderr) record stored')
    if failures:
        raise ValueError('; '.join(failures))


if __name__ == '__main__':
    try:
        check()
    except ValueError as error:
        print(f'FAIL central log store: {error}', file=sys.stderr)
        sys.exit(1)
    except (live.TraceError, KeyError, OSError, subprocess.SubprocessError) as error:
        # The exception text can carry command output or URLs: print the class only.
        print(f'FAIL central log store: live read or request failed ({type(error).__name__})', file=sys.stderr)
        sys.exit(1)
