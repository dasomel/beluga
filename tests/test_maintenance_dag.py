"""Offline execution of the actual maintenance bootstrap, with synthetic transport."""
import ast
import contextlib
import io
from pathlib import Path
import re
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
DAGS = ROOT / 'gitops/charts/beluga-data/files/dags'
SOURCE = (DAGS / 'iceberg_maintenance.py').read_text()
TREE = ast.parse(SOURCE)
BOOTSTRAP = next(ast.literal_eval(n.value) for n in TREE.body
                 if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'BOOTSTRAP' for t in n.targets))
TABLES = ('lake.orders', 'lake.customers', 'lake.events_enriched', 'silver_shop.orders', 'gold_shop.daily_revenue',
          'gold_shop.dbt_run_audit')


class QueryError(Exception):
    def __init__(self, name):
        self.error_name = name


class UserError(QueryError):
    pass


class ExternalError(QueryError):
    # Trino 483 reports ICEBERG_COMMIT_ERROR (optimize vs concurrent upsert) as EXTERNAL.
    pass


class MaintenanceTest(unittest.TestCase):
    def run_bootstrap(self, error_name=None, failed_table='silver_shop.orders', fail_fetch=False,
                      error_class=UserError):
        env = {'MAINTENANCE_CLIENT_SECRET': 'synthetic-secret'}
        executed, fetched = [], []
        self.last_executed = executed
        def post(url, data, timeout):
            self.assertEqual(url, 'http://keycloak.iam.svc.cluster.local:8080/realms/beluga/protocol/openid-connect/token')
            self.assertEqual(data, {'grant_type': 'client_credentials', 'client_id': 'maintenance',
                                    'scope': 'openid', 'client_secret': 'synthetic-secret'})
            self.assertEqual(timeout, 30)
            self.assertNotIn('MAINTENANCE_CLIENT_SECRET', env)
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {'access_token': 'synthetic-token'})
        class Cursor:
            def execute(self, sql):
                executed.append(sql)
                if error_name and f'iceberg.{failed_table} ' in sql and not fail_fetch:
                    raise error_class(error_name)
            def fetchall(self):
                if error_name and f'iceberg.{failed_table} ' in executed[-1] and fail_fetch:
                    raise error_class(error_name)
                fetched.append(executed[-1])
            def close(self):
                pass
        def connect(**kwargs):
            self.assertEqual(kwargs, dict(host='trino.analytics.svc.cluster.local', port=8443,
                http_scheme='https', user='svc-maintenance', auth=('jwt', 'synthetic-token'),
                verify='/etc/internal-ca/ca.crt'))
            return SimpleNamespace(cursor=Cursor, close=lambda: None)
        modules = {'os': SimpleNamespace(environ=env), 'requests': SimpleNamespace(post=post),
                   'trino.auth': SimpleNamespace(JWTAuthentication=lambda token: ('jwt', token)),
                   'trino.dbapi': SimpleNamespace(connect=connect),
                   'trino.exceptions': SimpleNamespace(TrinoQueryError=QueryError, TrinoUserError=UserError)}
        output = io.StringIO()
        self.last_output = output
        try:
            with patch.dict(sys.modules, modules), contextlib.redirect_stdout(output):
                exec(BOOTSTRAP, {})
        finally:
            # Also on failure paths (FAIL lines): never print credentials.
            self.assertNotIn('synthetic-secret', output.getvalue())
            self.assertNotIn('synthetic-token', output.getvalue())
        return executed, fetched, output.getvalue()

    def test_table_list_matches_the_procedure_grant(self):
        # D-MAINT-2: the DAG list and the maintainers' exact table allowlist are the same list.
        resources = (ROOT / 'policies/resources.yaml').read_text()
        granted = re.findall(r'(?m)^\s+tables: \[([^\]]*)\]\n\s+procedures: \[optimize, expire_snapshots\]\n\s+roles: \[maintainers\]$',
                             resources)
        self.assertEqual(len(granted), 1)
        self.assertEqual(tuple(item.strip() for item in granted[0].split(',')), TABLES)

    def test_all_tables_and_procedures_fetch_results(self):
        executed, fetched, output = self.run_bootstrap()
        expected = [f'ALTER TABLE iceberg.{table} EXECUTE {procedure}' for table in TABLES
                    for procedure in ('optimize', "expire_snapshots(retention_threshold => '7d')")]
        self.assertEqual(executed, expected)
        self.assertEqual(fetched, expected)
        self.assertEqual(output, '')

    def test_missing_table_skips_only_that_table(self):
        for table in TABLES:
            for fail_fetch in (False, True):
                executed, fetched, output = self.run_bootstrap('TABLE_NOT_FOUND', table, fail_fetch)
                self.assertIn(f'SKIP: iceberg.{table}: TABLE_NOT_FOUND', output)
                self.assertEqual(len(executed), 11)
                self.assertEqual(len(fetched), 10)
                self.assertIn('iceberg.gold_shop.dbt_run_audit', executed[-1])

    def test_other_errors_fail_task(self):
        # trino 0.340.0 raises TrinoUserError for USER_ERROR, TrinoExternalError for EXTERNAL and
        # the base TrinoQueryError otherwise (e.g. INTERNAL_ERROR); each fails the task after the
        # remaining tables ran.
        for name, error_class in (('PERMISSION_DENIED', UserError), ('SCHEMA_NOT_FOUND', UserError),
                                  ('ICEBERG_COMMIT_ERROR', ExternalError),
                                  ('GENERIC_INTERNAL_ERROR', QueryError)):
            for fail_fetch in (False, True):
                with self.assertRaises(error_class):
                    self.run_bootstrap(name, fail_fetch=fail_fetch, error_class=error_class)
                self.assertIn('iceberg.gold_shop.dbt_run_audit', self.last_executed[-1])
                self.assertIn(f'FAIL: iceberg.silver_shop.orders: {name}', self.last_output.getvalue())

    def test_one_failing_table_does_not_skip_the_others(self):
        # D-MAINT-7: e.g. optimize on lake.orders fails validation; the other tables still run,
        # then the task fails with the first error.
        for fail_fetch in (False, True):
            with self.assertRaises(ExternalError):
                self.run_bootstrap('ICEBERG_COMMIT_ERROR', 'lake.orders', fail_fetch, ExternalError)
            self.assertIn('iceberg.gold_shop.dbt_run_audit', self.last_executed[-1])
            self.assertEqual(len(self.last_executed), 11)  # 1 failed statement + 5 tables x 2
            self.assertIn('FAIL: iceberg.lake.orders: ICEBERG_COMMIT_ERROR', self.last_output.getvalue())

    def test_both_kpo_resource_bounds(self):
        for name in ('dbt_shop_medallion.py', 'iceberg_maintenance.py'):
            tree = ast.parse((DAGS / name).read_text())
            pod = next(n for n in ast.walk(tree) if isinstance(n, ast.Call)
                       and isinstance(n.func, ast.Name) and n.func.id == 'KubernetesPodOperator')
            resources = next(k.value for k in pod.keywords if k.arg == 'container_resources')
            self.assertIsInstance(resources.func, ast.Attribute)
            self.assertEqual(resources.func.value.id, 'k8s')
            self.assertEqual(resources.func.attr, 'V1ResourceRequirements')
            values = {k.arg: ast.literal_eval(k.value) for k in resources.keywords}
            for section in ('requests', 'limits'):
                # Only the ephemeral bound is set: CPU/memory of these runs are unmeasured (#408).
                self.assertEqual(set(values[section]), {'ephemeral-storage'})
                self.assertTrue(all(values[section].values()))
            # These pods mount only a CA ConfigMap; no scratch volume is being hidden.
            self.assertFalse(any(isinstance(n, ast.Attribute) and n.attr == 'V1EmptyDirVolumeSource'
                                 for n in ast.walk(pod)))
            # #125 T-012: Pod Security `restricted`, as the image's own dbt user (UID 10001 owns the
            # writable project dir), so no read-only root and no other UID that would lose that dir.
            kw = {k.arg: k.value for k in pod.keywords}
            pod_sc = {k.arg: k.value for k in kw['security_context'].keywords}
            self.assertEqual(kw['security_context'].func.attr, 'V1PodSecurityContext')
            self.assertEqual({k: ast.literal_eval(v) for k, v in pod_sc.items() if k != 'seccomp_profile'},
                             {'run_as_non_root': True, 'run_as_user': 10001, 'run_as_group': 10001,
                              'fs_group': 10001})
            self.assertEqual([ast.literal_eval(k.value) for k in pod_sc['seccomp_profile'].keywords
                              if k.arg == 'type'], ['RuntimeDefault'])
            c_sc = {k.arg: k.value for k in kw['container_security_context'].keywords}
            self.assertEqual(set(c_sc), {'allow_privilege_escalation', 'capabilities'})
            self.assertIs(ast.literal_eval(c_sc['allow_privilege_escalation']), False)
            self.assertEqual([ast.literal_eval(k.value) for k in c_sc['capabilities'].keywords
                              if k.arg == 'drop'], [['ALL']])
        image = (ROOT / 'images/dbt/Dockerfile').read_text()
        self.assertIn('useradd --create-home --user-group --uid 10001 dbt', image)
        self.assertIn('install -d -o dbt -g dbt /opt/beluga/dbt', image)
        self.assertIn('COPY --chown=dbt:dbt dbt/ /opt/beluga/dbt/', image)
        self.assertIn('USER dbt', image)

    def test_operator_contract_and_bootstrap_credential_isolation(self):
        def kwargs(tree, name):
            return next({k.arg: k.value for k in n.keywords} for n in ast.walk(tree)
                        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == name)
        dag = kwargs(TREE, 'DAG')
        for key, value in {'schedule': '30 * * * *', 'catchup': False,
                           'is_paused_upon_creation': False, 'max_active_runs': 1}.items():
            self.assertEqual(ast.literal_eval(dag[key]), value)
        pod = kwargs(TREE, 'KubernetesPodOperator')
        dbt_tree = ast.parse((DAGS / 'dbt_shop_medallion.py').read_text())
        dbt_pod = kwargs(dbt_tree, 'KubernetesPodOperator')
        # D-DBT-18: daily, unpaused on creation; maintenance stays off its 00:00 start.
        dbt_dag = kwargs(dbt_tree, 'DAG')
        for key, value in {'schedule': '@daily', 'catchup': False,
                           'is_paused_upon_creation': False, 'max_active_runs': 1}.items():
            self.assertEqual(ast.literal_eval(dbt_dag[key]), value)
        # D-DBT-19: two retries, 10 minutes apart (fast failures finish before maintenance at :30).
        defaults = {ast.literal_eval(k): v for k, v in zip(dbt_dag['default_args'].keys, dbt_dag['default_args'].values)}
        self.assertEqual(ast.literal_eval(defaults['retries']), 2)
        self.assertEqual(ast.unparse(defaults['retry_delay']), 'timedelta(minutes=10)')
        self.assertEqual(ast.literal_eval(pod['image']), ast.literal_eval(dbt_pod['image']))
        for key, value in {'namespace': 'analytics', 'log_pod_spec_on_failure': False,
                           'on_finish_action': 'delete_pod', 'cmds': ['python', '-c']}.items():
            self.assertEqual(ast.literal_eval(pod[key]), value)
        self.assertIn('name="keycloak-maintenance-client-secret", key="maintenance"', SOURCE)
        self.assertIn('name="internal-ca", mount_path="/etc/internal-ca", read_only=True', SOURCE)
        self.assertIn('name="beluga-internal-ca"', SOURCE)
        bootstrap = (ROOT / 'scripts/gitops/01-argocd-bootstrap.sh').read_text()
        self.assertIn('ensure_cred client-secret-maintenance', bootstrap)
        self.assertIn('CLIENT_SECRET_MAINTENANCE="$(get_cred client-secret-maintenance)"', bootstrap)
        loops = bootstrap.split('for ns in ')
        dedicated = next(b for b in loops if 'create secret generic keycloak-maintenance-client-secret ' in b)
        self.assertTrue(dedicated.startswith('iam analytics; do\n'))
        self.assertIn("--from-file=maintenance=<(printf '%s' \"${CLIENT_SECRET_MAINTENANCE}\")", dedicated.split('done', 1)[0])
        shared = next(b for b in loops if b.startswith('iam analytics orchestration governance platform-system; do'))
        self.assertNotIn('--from-file=maintenance=', shared.split('done', 1)[0])


if __name__ == '__main__':
    unittest.main()
