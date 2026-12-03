"""Write one marker line so tests/38 can find this run's task log in the remote log bucket."""

from datetime import datetime, timezone

from airflow.sdk import DAG, task

# D-AIRFLOW-RLOG-1 (#408): manual-only probe for remote task logging. It touches no data and no
# other service; the task log is the only output. Cost: one more DAG in the UI; escape hatch:
# airflow.remoteLogging.enabled=false removes it together with the remote logging config.
with DAG(
    "beluga_remote_log_probe",
    description="Probe: the task log of a manual run must reach the remote log bucket (tests/38)",
    start_date=datetime(2026, 12, 1, tzinfo=timezone.utc),
    schedule=None,
    catchup=False,
    is_paused_upon_creation=False,
    max_active_runs=1,
    tags=["beluga", "probe"],
) as dag:

    @task(task_id="write_marker")
    def write_marker(**context):
        # The marker carries the run id, so the test matches this run's log and not an older one.
        print(f"BELUGA_REMOTE_LOG_PROBE run_id={context['run_id']}")

    write_marker()
