#!/usr/bin/env bash
# LIVE: Airflow remote task logging to SeaweedFS S3 (D-AIRFLOW-RLOG-1, #408).
# Triggers one run of the manual-only probe DAG `beluga_remote_log_probe` (no data access; its task prints
# a marker with the run id), waits for success, then lists the run's log prefix through the SeaweedFS S3 API
# from inside the Airflow pod with the bucket-scoped credential the pod already holds, and asserts that a log
# object for this run exists and carries the marker. It also asserts the same credential is denied on
# beluga-lake (scope). Bucket and prefix come from the deployed AIRFLOW__LOGGING__REMOTE_BASE_LOG_FOLDER.
# Writes: one DAG run and its log object (remote logs are not pruned). Credentials are never printed.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/logging.sh"
SOURCE_KUBECONFIG="${KUBECONFIG:-${SCRIPT_DIR}/../.kube/config}"
if [[ ! -f "${SOURCE_KUBECONFIG}" ]]; then log_error "kubeconfig not found: ${SOURCE_KUBECONFIG}"; exit 2; fi
# Isolate the kubeconfig before touching shared infrastructure (same as tests/28, tests/37).
CHECK_DIR="$(mktemp -d)"
chmod 700 "${CHECK_DIR}"
trap 'rm -rf "${CHECK_DIR}"' EXIT
kubectl --kubeconfig "${SOURCE_KUBECONFIG}" config view --minify --flatten > "${CHECK_DIR}/kubeconfig"
export KUBECONFIG="${CHECK_DIR}/kubeconfig"
log_info "[TEST 38] Airflow remote task logging to SeaweedFS S3..."
# exec deployment/... can land on an old pod during a rollout (no remote-log env, no probe DAG): wait first.
kubectl -n orchestration rollout status deployment/airflow-webserver --timeout=600s >/dev/null

rc=0
python3 - <<'PY' || rc=$?
import json
import os
import re
import subprocess
import sys
import time

DAG_ID = "beluga_remote_log_probe"
TASK_ID = "write_marker"


def kubectl(*args, stdin=None):
    return subprocess.run(["kubectl", *args], input=stdin, text=True, check=True,
                          capture_output=True).stdout


def airflow(*args):
    out = kubectl("-n", "orchestration", "exec", "deployment/airflow-webserver", "-c", "airflow", "--",
                  "airflow", *args)
    # Airflow 3 CLI also writes structlog lines ("<ISO>Z [info] ...") to stdout.
    return "\n".join(l for l in out.splitlines() if not re.match(r"^\d{4}-\d{2}-\d{2}T\S+Z \[", l)).strip()


dep = json.loads(kubectl("-n", "orchestration", "get", "deployment", "airflow-webserver", "-o", "json"))
container = next(c for c in dep["spec"]["template"]["spec"]["containers"] if c["name"] == "airflow")
env = {e["name"]: e.get("value") for e in container.get("env", [])}
if env.get("AIRFLOW__LOGGING__REMOTE_LOGGING") != "True":
    print("SKIP: airflow.remoteLogging.enabled is off on this cluster (AIRFLOW__LOGGING__REMOTE_LOGGING not True)")
    sys.exit(77)
base = env.get("AIRFLOW__LOGGING__REMOTE_BASE_LOG_FOLDER") or ""
m = re.fullmatch(r"s3://([a-z0-9][a-z0-9-]{1,61}[a-z0-9])/(.+)", base)
if not m:
    raise SystemExit(f"FAIL: unexpected AIRFLOW__LOGGING__REMOTE_BASE_LOG_FOLDER {base!r}")
bucket, prefix = m.group(1), m.group(2).strip("/")
print(f"PASS: remote logging on, base s3://{bucket}/{prefix}")

dags = json.loads(airflow("dags", "list", "-o", "json"))
dag = next((d for d in dags if d["dag_id"] == DAG_ID), None)
if dag is None:
    raise SystemExit(f"FAIL: {DAG_ID} absent; check Airflow import errors and the airflow-dags ConfigMap")
if str(dag["is_paused"]).lower() != "false":
    raise SystemExit(f"FAIL: {DAG_ID} is paused (is_paused_upon_creation=False expected); unpause it")

run_id = f"beluga_rlog_{int(time.time())}_{os.getpid()}"
airflow("dags", "trigger", DAG_ID, "--run-id", run_id)
print(f"PASS: triggered {DAG_ID} run {run_id}")
deadline = time.monotonic() + 300
while True:
    state = airflow("dags", "state", DAG_ID, run_id).splitlines()[-1].strip()
    if state == "success":
        break
    if state == "failed":
        raise SystemExit(f"FAIL: probe run {run_id} failed; inspect its task log")
    if time.monotonic() >= deadline:
        raise SystemExit(f"FAIL: probe run {run_id} did not succeed within 300 seconds (state {state})")
    time.sleep(5)
print(f"PASS: run {run_id} succeeded")

# Runs inside the Airflow pod: the pod's own bucket-scoped credential (env from airflow-s3-log-credential),
# the in-cluster S3 endpoint, path-style like the connection. Prints key names and verdicts only.
PROBE = r'''
import os, sys, time
import boto3, botocore
bucket, prefix, run_id, task_id = sys.argv[1:5]
s3 = boto3.client("s3", endpoint_url=os.environ["BELUGA_S3_LOG_ENDPOINT"], region_name="us-east-1",
                  aws_access_key_id=os.environ["BELUGA_S3_LOG_ACCESS_KEY"],
                  aws_secret_access_key=os.environ["BELUGA_S3_LOG_SECRET_KEY"],
                  config=botocore.config.Config(s3={"addressing_style": "path"}))
run_prefix = f"{prefix}/dag_id=beluga_remote_log_probe/run_id={run_id}/task_id={task_id}/"
marker = f"BELUGA_REMOTE_LOG_PROBE run_id={run_id}"
keys = []
deadline = time.monotonic() + 90
while time.monotonic() < deadline:
    keys = [o["Key"] for o in s3.list_objects_v2(Bucket=bucket, Prefix=run_prefix).get("Contents", [])]
    if keys:
        break
    time.sleep(5)
if not keys:
    sys.exit(f"FAIL: no log object under s3://{bucket}/{run_prefix} within 90s")
print("objects:", keys)
body = s3.get_object(Bucket=bucket, Key=keys[0])["Body"].read().decode("utf-8", "replace")
if marker not in body:
    sys.exit(f"FAIL: {keys[0]} does not contain the run marker")
print(f"PASS: {keys[0]} contains the run marker")
try:
    s3.list_objects_v2(Bucket="beluga-lake", MaxKeys=1)
    sys.exit("FAIL: the Airflow log credential can list beluga-lake (scope too wide)")
except botocore.exceptions.ClientError as error:
    code = error.response["Error"]["Code"]
    if code != "AccessDenied":
        sys.exit(f"FAIL: expected AccessDenied on beluga-lake, got {code}")
print("PASS: the Airflow log credential is denied on beluga-lake")
'''
try:
    out = kubectl("-n", "orchestration", "exec", "-i", "deployment/airflow-webserver", "-c", "airflow", "--",
                  "python3", "-", bucket, prefix, run_id, TASK_ID, stdin=PROBE)
except subprocess.CalledProcessError as error:
    sys.stdout.write(error.stdout or "")
    raise SystemExit(f"FAIL: remote log probe failed: {(error.stderr or '').strip().splitlines()[-1:]}")
sys.stdout.write(out)
PY
if [[ "${rc}" -eq 77 ]]; then
  log_warn "[TEST 38] SKIPPED: remote logging is off on this cluster."
  exit 0
fi
[[ "${rc}" -eq 0 ]] || exit "${rc}"
log_success "Airflow remote task logging live checks passed."
