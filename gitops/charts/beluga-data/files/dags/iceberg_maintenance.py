"""Run scoped Iceberg table procedures with a dedicated service identity."""

from datetime import datetime, timedelta, timezone

from airflow import DAG
from airflow.providers.cncf.kubernetes.operators.pod import KubernetesPodOperator
from kubernetes.client import models as k8s

# D-MAINT-3: mint once per pod and verify Trino TLS; never print credentials.
# Cost: token must outlive this run; escape hatch: reviewed token refresh.
BOOTSTRAP = """
import os
import requests
from trino.auth import JWTAuthentication
from trino.dbapi import connect
from trino.exceptions import TrinoQueryError

response = requests.post(
    'http://keycloak.iam.svc.cluster.local:8080/realms/beluga/protocol/openid-connect/token',
    data={'grant_type': 'client_credentials', 'client_id': 'maintenance', 'scope': 'openid',
          'client_secret': os.environ.pop('MAINTENANCE_CLIENT_SECRET')},
    timeout=30,
)
response.raise_for_status()
connection = connect(
    host='trino.analytics.svc.cluster.local', port=8443, http_scheme='https',
    user='svc-maintenance', auth=JWTAuthentication(response.json()['access_token']),
    verify='/etc/internal-ca/ca.crt',
)
# D-MAINT-2: keep this exact list aligned with policies/resources.yaml.
# Cost: explicit inventory; escape hatch: reviewed table additions.
# D-MAINT-7: a Trino query error on one table no longer skips the remaining tables; the task
# still fails at the end. TrinoQueryError covers user, external and internal errors: Trino 483
# reports optimize failing validation against a concurrent Flink upsert as ICEBERG_COMMIT_ERROR
# (EXTERNAL, so TrinoExternalError). HTTP/auth/connection errors still abort the run.
failures = []
for table in ('lake.orders', 'lake.customers', 'lake.events_enriched',
              'silver_shop.orders', 'gold_shop.daily_revenue', 'gold_shop.dbt_run_audit'):
    cursor = connection.cursor()
    try:
        for procedure in ('optimize', "expire_snapshots(retention_threshold => '7d')"):
            cursor.execute(f'ALTER TABLE iceberg.{table} EXECUTE {procedure}')
            cursor.fetchall()
    except TrinoQueryError as error:
        # D-MAINT-4: fresh clusters may not have dbt outputs yet.
        # Cost: missing tables wait for the next run; escape hatch: require them after adoption.
        if error.error_name != 'TABLE_NOT_FOUND':
            print(f'FAIL: iceberg.{table}: {error.error_name}')
            failures.append(error)
        else:
            print(f'SKIP: iceberg.{table}: TABLE_NOT_FOUND')
    finally:
        cursor.close()
connection.close()
if failures:
    raise failures[0]
"""

with DAG(
    "iceberg_table_maintenance",
    description="Compact Iceberg tables and expire snapshots with scoped procedures",
    start_date=datetime(2026, 8, 1, tzinfo=timezone.utc),
    # D-MAINT-7: half past the hour, so it never starts together with the @daily dbt build.
    schedule="30 * * * *",
    catchup=False,
    # D-MAINT-7: streaming sinks commit every 30s, so compaction and snapshot expiry must run
    # without a manual unpause (the paused default left them never run). Cost: hourly
    # Trino load; optimize may fail validation against concurrent Flink upserts (Airflow
    # retries once, no data loss); 7-day time travel. Escape hatch: pause the DAG.
    is_paused_upon_creation=False,
    max_active_runs=1,
    default_args={"owner": "beluga", "retries": 1, "retry_delay": timedelta(minutes=5)},
) as dag:
    maintenance = KubernetesPodOperator(
        task_id="iceberg_maintenance",
        name="iceberg-maintenance",
        namespace="analytics",
        # D-NP-ANA-1 (#125): the analytics NetworkPolicies (08b-analytics-network-policy.yaml) select this
        # label to let the task pod reach Keycloak and Trino; without it the pod is fully denied.
        labels={"app": "airflow-trino-task"},
        # Deployment image: ghcr.io/dasomel/beluga-dbt:sha-4e267748046918a3d5219940f3517e9403591874
        image="ghcr.io/dasomel/beluga-dbt:sha-4e267748046918a3d5219940f3517e9403591874@sha256:5a4df6fd1142b8c7489e11925e3ecaeb863e3f1b51a411eceefb8f30f5c37307",
        cmds=["python", "-c"],
        arguments=[BOOTSTRAP],
        # D-ES-KPO-1: bounded short client run; dbt target/logs use the writable
        # image-owned project dir, maintenance only uses client scratch/stdout.
        # Cost: excess evicts this task pod; escape hatch: measure and raise its budget.
        container_resources=k8s.V1ResourceRequirements(
            requests={"ephemeral-storage": "16Mi"},
            limits={"ephemeral-storage": "256Mi"},
        ),
        env_vars=[k8s.V1EnvVar(
            name="MAINTENANCE_CLIENT_SECRET", value_from=k8s.V1EnvVarSource(
                secret_key_ref=k8s.V1SecretKeySelector(
                    name="keycloak-maintenance-client-secret", key="maintenance",
                ),
            ),
        )],
        volumes=[k8s.V1Volume(name="internal-ca", config_map=k8s.V1ConfigMapVolumeSource(
            name="beluga-internal-ca",
        ))],
        volume_mounts=[k8s.V1VolumeMount(
            name="internal-ca", mount_path="/etc/internal-ca", read_only=True,
        )],
        # #125 T-012/T-013: Pod Security `restricted` (analytics warns at restricted). 10001 is the
        # beluga-dbt image's `dbt` user (images/dbt/Dockerfile), which owns the writable project dir.
        security_context=k8s.V1PodSecurityContext(
            run_as_non_root=True, run_as_user=10001, run_as_group=10001, fs_group=10001,
            seccomp_profile=k8s.V1SeccompProfile(type="RuntimeDefault"),
        ),
        container_security_context=k8s.V1SecurityContext(
            allow_privilege_escalation=False,
            capabilities=k8s.V1Capabilities(drop=["ALL"]),
        ),
        in_cluster=True,
        get_logs=True,
        log_pod_spec_on_failure=False,
        on_finish_action="delete_pod",
        startup_timeout_seconds=300,
        execution_timeout=timedelta(minutes=30),
    )
