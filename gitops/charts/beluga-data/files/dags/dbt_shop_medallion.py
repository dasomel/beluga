"""Build governed shop Silver/Gold tables with the dbt service identity."""

from datetime import datetime, timedelta, timezone

from airflow import DAG
from airflow.providers.cncf.kubernetes.operators.pod import KubernetesPodOperator
from kubernetes.client import models as k8s

# D-DBT-10: fetch once, then replace Python with dbt; never print credentials.
# Cost: a run must finish within the token lifetime; escape hatch: reviewed refresh.
# D-DBT-11: explicit openid enables default Trino UserInfo validation.
# Cost: UserInfo must be reachable; escape hatch: repair that path, retain validation.
BOOTSTRAP = """
import os
import requests

response = requests.post(
    'http://keycloak.iam.svc.cluster.local:8080/realms/beluga/protocol/openid-connect/token',
    data={'grant_type': 'client_credentials', 'client_id': 'dbt', 'scope': 'openid',
          'client_secret': os.environ.pop('DBT_CLIENT_SECRET')},
    timeout=30,
)
response.raise_for_status()
os.environ['DBT_ENV_SECRET_TRINO_JWT'] = response.json()['access_token']
os.execvp('dbt', ['dbt', 'build', '--target', 'trino', '--project-dir', '/opt/beluga/dbt'])
"""

with DAG(
    "dbt_shop_medallion",
    description="Build and test shop Silver/Gold tables on Trino/Iceberg",
    start_date=datetime(2026, 11, 10, tzinfo=timezone.utc),
    schedule="@daily",
    catchup=False,
    # D-DBT-18: the governed Silver/Gold tables are rebuilt daily without a manual unpause
    # (paused-on-creation left them missing on fresh clusters). Cost: one daily Trino build;
    # escape hatch: pause the DAG in Airflow.
    is_paused_upon_creation=False,
    max_active_runs=1,
    # D-DBT-19: on a fresh cluster the first scheduled run can start before Flink has created
    # lake.orders; two retries 10 minutes apart cover that window instead of leaving
    # Silver/Gold empty until the next day. Two (not three) keeps fast-failing attempts at
    # ~00:00/00:11/00:22, before maintenance touches the dbt outputs at :30 (D-MAINT-7).
    # Every attempt is a full, idempotent `table` rebuild with a fresh token; the audit table
    # keeps one invocation per attempt. Cost: a persistent failure reports at least ~20
    # minutes later (attempts that run into the 30-minute timeout can still reach :30).
    # Escape hatch: set retries to 0.
    default_args={"owner": "beluga", "retries": 2, "retry_delay": timedelta(minutes=10)},
) as dag:
    build = KubernetesPodOperator(
        task_id="dbt_build",
        name="dbt-shop-medallion",
        namespace="analytics",
        # D-NP-ANA-1 (#125): the analytics NetworkPolicies (08b-analytics-network-policy.yaml) select this
        # label to let the task pod reach Keycloak and Trino; without it the pod is fully denied.
        labels={"app": "airflow-trino-task"},
        # Deployment image: ghcr.io/dasomel/beluga-dbt:sha-2af38b5ed0f76a8f66e822ff1553b45671ad201a
        # Keep the inventory tag visible to the rendered VERSIONS.md checker.
        image="ghcr.io/dasomel/beluga-dbt:sha-2af38b5ed0f76a8f66e822ff1553b45671ad201a@sha256:09df094a8f83d3dc728607ad949c9ef6abdb1a030865eb0fcd681c3e9ec6d81a",
        cmds=["python", "-c"],
        arguments=[BOOTSTRAP],
        # D-ES-KPO-1: bounded short client run; dbt target/logs use the writable
        # image-owned project dir, maintenance only uses client scratch/stdout.
        # Cost: excess evicts this task pod; escape hatch: measure and raise its budget.
        container_resources=k8s.V1ResourceRequirements(
            requests={"ephemeral-storage": "64Mi"},
            limits={"ephemeral-storage": "1Gi"},
        ),
        env_vars=[
            k8s.V1EnvVar(name="DBT_TARGET", value="trino"),
            k8s.V1EnvVar(name="DBT_TRINO_HOST", value="trino.analytics.svc.cluster.local"),
            k8s.V1EnvVar(name="DBT_TRINO_PORT", value="8443"),
            k8s.V1EnvVar(name="DBT_TRINO_HTTP_SCHEME", value="https"),
            k8s.V1EnvVar(name="DBT_TRINO_USER", value="svc-dbt"),
            k8s.V1EnvVar(name="DBT_PROFILES_DIR", value="/opt/beluga/dbt"),
            k8s.V1EnvVar(name="DBT_SEND_ANONYMOUS_USAGE_STATS", value="False"),
            # D-DBT-16: KPO templates V1EnvVar.value; bind audit rows to this run.
            # Cost: Airflow run-id coupling; escape hatch: manual defaults outside KPO.
            k8s.V1EnvVar(name="BELUGA_ORCHESTRATOR_RUN_ID", value="{{ run_id }}"),
            k8s.V1EnvVar(name="DBT_CLIENT_SECRET", value_from=k8s.V1EnvVarSource(
                secret_key_ref=k8s.V1SecretKeySelector(name="keycloak-dbt-client-secret", key="dbt"),
            )),
            # D-DBT-10: requests (Trino transport) honors this without an image rebuild.
            # Cost: internal CA only; escape hatch: merge public roots if egress is added.
            k8s.V1EnvVar(name="REQUESTS_CA_BUNDLE", value="/etc/internal-ca/ca.crt"),
            k8s.V1EnvVar(name="SSL_CERT_FILE", value="/etc/internal-ca/ca.crt"),
            # D-DBT-14: dbt-trino verifies TLS only through its own `cert` setting.
            k8s.V1EnvVar(name="DBT_TRINO_CERT", value="/etc/internal-ca/ca.crt"),
        ],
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
