"""Opt-in live check for issue #8: a new Iceberg table is denied to every human group until declared.

Run only by tests/49-new-table-default-deny.sh. No cluster or network access happens on import.

Claim under test (generated trino.rego, compiled from policies/*.yaml): `default allow := false` and
SelectFromColumns is granted per declared (catalog, schema, table). The `transformers` group (svc-dbt)
holds schema-wide CreateTable/InsertIntoTable/SelectFromColumns/DropTable on silver_shop and gold_shop.
So a table that svc-dbt creates in silver_shop and that policies/catalog.yaml does not declare must be
denied to analysts, engineers and admins for SELECT.

Subcommands (environment: PROBE_TABLE, PROBE_MARKER, BASE_DOMAIN):
  run   pre-check, create the scratch table, positive control as svc-dbt, then the denial checks.
  drop  drop the scratch table as svc-dbt and verify it is gone (called from the shell EXIT trap).

Secrets are read with `kubectl get secret -o json` (never on argv) and travel only in HTTPS request
bodies/headers through the gateway (https://sso.<baseDomain>, https://trino.<baseDomain>), the same
entry points and identities as tests 07 and 27. Nothing secret is printed.
"""
import base64
import json
import os
import re
import ssl
import subprocess
import sys
import time
import urllib.error
from pathlib import Path

from live_checks import kubectl, query, request_token

SCHEMA = 'silver_shop'
# Only names this test generates are ever created or dropped: epoch seconds plus 8 hex digits.
NAME_RE = re.compile(r'zz_probe_new_table_[0-9]{10}_[0-9a-f]{8}')
PERSONAS = ('analyst', 'engineer', 'admin')
# Declared in policies/catalog.yaml with select for admins, analysts and engineers (trino.rego
# "silver_shop.orders — select"). Reading it proves each persona's token, groups claim and query path
# work, so a later denial on the probe table is not an authentication or routing failure.
CONTROL_TABLE = 'iceberg.silver_shop.orders'
PROBE_ROW = [1, 'new-table-probe']
TRANSFORMER_USER = 'svc-dbt'


def probe_fqn(name):
    """Fully qualified probe table name; refuses anything this test did not generate."""
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise SystemExit(f'FAIL: refusing to touch non-probe table name {name!r}')
    return f'iceberg.{SCHEMA}.{name}'


def classify(error, table_fqn):
    """Classify a query outcome. `error` is None (success), a Trino error dict, or an int HTTP status.

    Only 'access-denied' proves the fail-closed claim: Trino's PERMISSION_DENIED whose message is an
    "Access Denied: " denial naming the probe table itself. A denial about something else (for
    example ExecuteQuery), a missing table, an HTTP-level authentication failure or any other error
    is a different outcome and must not pass.
    """
    if isinstance(error, bool) or (error is not None and not isinstance(error, (int, dict))):
        return 'other'
    if isinstance(error, int):
        return 'auth-failure' if error in (401, 403) else 'other'
    if error is None:
        return 'allowed'
    name = error.get('errorName')
    message = error.get('message') or ''
    if name == 'PERMISSION_DENIED':
        if message.startswith('Access Denied: ') and re.search(re.escape(table_fqn) + r'(?![\w])', message):
            return 'access-denied'
        return 'access-denied-other'
    if name in ('TABLE_NOT_FOUND', 'SCHEMA_NOT_FOUND', 'CATALOG_NOT_FOUND'):
        return 'not-found'
    return 'other'


def _describe(error):
    if isinstance(error, int):
        return f'HTTP {error}'
    if not error:
        return 'no error'
    return f"{error.get('errorName')}: {error.get('message')}"


class Session:
    def __init__(self, base, context, token, user):
        self.base = base
        self.context = context
        self.headers = {'Authorization': f'Bearer {token}', 'X-Trino-User': user}
        self.user = user

    def run(self, sql):
        try:
            return query(self.base, self.headers, self.context, sql)
        except urllib.error.HTTPError as exc:
            return [], exc.code


def _secret(namespace, name, key):
    obj = json.loads(kubectl('-n', namespace, 'get', 'secret', name, '-o', 'json'))
    return base64.b64decode(obj['data'][key]).decode()


def _endpoints():
    domain = os.environ.get('BASE_DOMAIN', 'local.beluga.internal')
    ca = json.loads(kubectl('-n', 'analytics', 'get', 'configmap', 'beluga-internal-ca', '-o', 'json'))
    context = ssl.create_default_context(cadata=ca['data']['ca.crt'])
    token_url = f'https://sso.{domain}/realms/beluga/protocol/openid-connect/token'
    return f'https://trino.{domain}', token_url, context


def _token(token_url, form, context, who):
    try:
        return request_token(token_url, form, context)
    except urllib.error.HTTPError as exc:
        raise SystemExit(f'FAIL: token request for {who} failed with HTTP {exc.code} (auth failure, not a denial)')


def transformer_session(endpoints):
    base, token_url, context = endpoints
    # Same client_credentials grant as test 27 (svc-dbt, transformers group); no new credential.
    token = _token(token_url, {'grant_type': 'client_credentials', 'client_id': 'dbt', 'scope': 'openid',
                               'client_secret': _secret('analytics', 'keycloak-dbt-client-secret', 'dbt')},
                   context, TRANSFORMER_USER)
    return Session(base, context, token, TRANSFORMER_USER)


def persona_session(base, token_url, context, trino_secret, persona):
    # Same ROPC grant on the trino client as test 07 (beluga-analyst), for each human persona.
    user = f'beluga-{persona}'
    token = _token(token_url, {'client_id': 'trino', 'client_secret': trino_secret, 'grant_type': 'password',
                               'username': user, 'scope': 'openid',
                               'password': _secret('platform-system', 'beluga-credentials',
                                                   f'user-password-{persona}')},
                   context, user)
    return Session(base, context, token, user)


def _listed(session, name):
    rows, error = session.run(
        'SELECT table_name FROM iceberg.information_schema.tables '
        f"WHERE table_schema = '{SCHEMA}' AND table_name = '{name}'")
    if error is not None:
        raise SystemExit(f'FAIL: information_schema lookup as {session.user}: {_describe(error)}')
    return len(rows) > 0


def run(name, marker):
    fqn = probe_fqn(name)
    endpoints = _endpoints()
    base, token_url, context = endpoints
    dbt = transformer_session(endpoints)

    # Pre-checks: the schema exists (dbt created it) and the generated name is not taken. Nothing has
    # been written yet, so a failure here leaves no marker and the EXIT trap drops nothing.
    rows, error = dbt.run(
        f"SELECT schema_name FROM iceberg.information_schema.schemata WHERE schema_name = '{SCHEMA}'")
    if error is not None or len(rows) != 1:
        raise SystemExit(f'FAIL: iceberg.{SCHEMA} not visible to svc-dbt ({_describe(error)}); '
                         'run dbt_shop_medallion first (dbt/README.md)')
    if _listed(dbt, name):
        raise SystemExit(f'FAIL: {fqn} already exists; refusing to reuse or drop a table this run did not create')

    # The marker is written before CREATE: if CREATE succeeds server-side but the client fails, the
    # EXIT trap still drops the table.
    Path(marker).write_text(fqn + '\n')
    _, error = dbt.run(f'CREATE TABLE {fqn} (id integer, probe varchar)')
    if error is not None:
        raise SystemExit(f'FAIL: CREATE TABLE {fqn} as svc-dbt: {_describe(error)}')
    _, error = dbt.run(f"INSERT INTO {fqn} VALUES ({PROBE_ROW[0]}, '{PROBE_ROW[1]}')")
    if error is not None:
        raise SystemExit(f'FAIL: INSERT INTO {fqn} as svc-dbt: {_describe(error)}')

    # Positive control: the table exists, holds the row and the query path works, so the denials
    # below cannot be a missing-table or routing error.
    rows, error = dbt.run(f'SELECT id, probe FROM {fqn}')
    if error is not None or rows != [PROBE_ROW]:
        raise SystemExit(f'FAIL: positive control SELECT as svc-dbt: {_describe(error)}, rows={len(rows)}')
    # information_schema must list the new table for svc-dbt; otherwise the post-drop "no longer listed"
    # check could pass vacuously (e.g. if a policy change hid silver_shop tables from svc-dbt).
    if not _listed(dbt, name):
        raise SystemExit(f'FAIL: {fqn} exists but information_schema does not list it for svc-dbt; '
                         'the drop check would be vacuous')
    print(f'PASS: svc-dbt created {fqn}, inserted one row and reads it back (positive control)', flush=True)

    trino_secret = _secret('iam', 'keycloak-client-secrets', 'trino')
    for persona in PERSONAS:
        session = persona_session(base, token_url, context, trino_secret, persona)
        _, error = session.run(f'SELECT count(*) FROM {CONTROL_TABLE}')
        if classify(error, CONTROL_TABLE) != 'allowed':
            raise SystemExit(f'FAIL: {session.user} control read of declared {CONTROL_TABLE}: '
                             f'{_describe(error)} (token, groups claim or query path broken; denial below '
                             'would prove nothing)')
        for sql in (f'SELECT id, probe FROM {fqn}', f'SELECT count(*) FROM {fqn}'):
            rows, error = session.run(sql)
            outcome = classify(error, fqn)
            if outcome != 'access-denied':
                detail = f'{len(rows)} row(s) returned' if outcome == 'allowed' else _describe(error)
                raise SystemExit(f'FAIL: {session.user} `{sql}` -> {outcome} ({detail}); '
                                 'expected Access Denied on an undeclared table')
        print(f'PASS: {session.user} reads declared {CONTROL_TABLE} but is denied SELECT and count(*) on '
              f'undeclared {fqn} (PERMISSION_DENIED naming the table)', flush=True)
        if persona == 'analyst':
            # Observation only, not asserted: trino.rego grants FilterTables catalog-wide on iceberg to
            # analysts, so names of undeclared tables are expected to be listed (owner decision D5,
            # docs/pii-classification-enforcement.md). The policy guarantees no hiding to assert.
            listed = 'listed' if _listed(session, name) else 'not listed'
            print(f'INFO: {fqn} is {listed} in information_schema for beluga-analyst (names only; not asserted)',
                  flush=True)


def drop(name):
    fqn = probe_fqn(name)
    last = None
    for attempt in range(3):
        try:
            dbt = transformer_session(_endpoints())
            _, error = dbt.run(f'DROP TABLE IF EXISTS {fqn}')
            if error is None and not _listed(dbt, name):
                print(f'PASS: dropped {fqn}; information_schema no longer lists it', flush=True)
                return
            last = _describe(error) if error is not None else 'still listed after DROP'
        except (OSError, ValueError, KeyError, TimeoutError, subprocess.SubprocessError) as exc:
            last = f'{type(exc).__name__}: {exc}'
        except SystemExit as exc:
            last = str(exc)
        time.sleep(5 * (attempt + 1))
    raise SystemExit(f'FAIL: MANUAL CLEANUP REQUIRED: could not drop {fqn} ({last}); '
                     f'as svc-dbt run: DROP TABLE {fqn}')


def main(argv):
    if len(argv) != 2 or argv[1] not in ('run', 'drop'):
        raise SystemExit('usage: new_table_deny_probe.py run|drop  (env PROBE_TABLE, PROBE_MARKER)')
    name = os.environ.get('PROBE_TABLE', '')
    if argv[1] == 'run':
        run(name, os.environ['PROBE_MARKER'])
    else:
        drop(name)


if __name__ == '__main__':
    main(sys.argv)
