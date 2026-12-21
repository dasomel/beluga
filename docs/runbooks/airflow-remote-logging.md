# Airflow remote task logging to SeaweedFS S3

English | [한국어](airflow-remote-logging-ko.md)

Decision: D-AIRFLOW-RLOG-1 (#408). Before it, Airflow task logs lived only on the pod's `airflow-state` emptyDir
(3-day `/clean-logs` retention, D-ES-AIRFLOW-RETENTION, see
[ephemeral storage bounds](../ephemeral-storage-bounds.md#airflow-log-retention-and-the-2gib-observation)): they
were lost whenever the single LocalExecutor pod was evicted or restarted, and older logs could not be viewed in
the UI.

Status: static and render-verified, plus a local run of the then-pinned Airflow 3.3.0 image (the pin moved to 3.4.0 in #757; this evidence predates it and the S3 remote-log path must be re-verified on 3.4.0, `tests/38-*`) against a local SeaweedFS
4.41 (see Verification). **Not yet applied or verified on a live cluster.**

| Piece | Where |
|---|---|
| Toggle | `airflow.remoteLogging` in `gitops/charts/beluga-data/values.yaml` (`enabled: true`, `bucket: airflow-logs`, `connId: beluga_s3_logs`). Every shipped profile (Vagrant, full, Kakao) inherits it |
| Airflow config | `AIRFLOW__LOGGING__REMOTE_LOGGING=True`, `REMOTE_BASE_LOG_FOLDER=s3://airflow-logs/logs`, `REMOTE_LOG_CONN_ID=beluga_s3_logs` (`07-airflow.yaml`) |
| Connection | `AIRFLOW_CONN_BELUGA_S3_LOGS`, built by the container command at start from the Secret keys: `conn_type` `aws`, `extra.endpoint_url` `http://seaweedfs-s3.storage.svc.cluster.local:8333`, `region_name` `us-east-1`, path-style addressing. Never rendered, stored or printed |
| Secret | `orchestration/airflow-s3-log-credential` (`access-key`, `secret-key`), created by the bootstrap (`ensure_airflow_log_secrets`); the pair is kept as `seaweedfs-airflow-log-*` in `beluga-credentials` and merged into `storage/seaweedfs-s3-credentials` |
| SeaweedFS identity | `airflow-log-service`: `Read`, `Write`, `List` on `airflow-logs` only (no Tagging, no Admin) |
| Bucket | `airflow-logs`, created by the existing `postgres-backup-bucket` Sync hook (the provisioner identity gets `Admin:airflow-logs`) |
| Network | `seaweedfs-data-plane-restrict` admits `orchestration/app=airflow` on the S3 port only (not the unauthenticated filer port). The matching egress is `orchestration/airflow-egress` under the namespace default-deny ([orchestration network policy](orchestration-network-policy.md), D-NP-ORCH-1) |
| Probe | DAG `beluga_remote_log_probe` (manual only, prints a marker, no data access) and `tests/38-airflow-remote-logging.sh` |

## How the logs flow

- While a task runs, its log is written locally under `/opt/airflow/logs` and the UI reads it from there.
- When the task ends, the task supervisor uploads the file to `s3://airflow-logs/logs/dag_id=.../run_id=.../task_id=.../attempt=N.log`
  (appending if the object exists) and then **empties** the local file (`delete_local_logs` stays `False`, so the
  file is kept but truncated). From then on the UI reads the log from S3.
- `/clean-logs` still removes local `*.log` files older than 3 days. It no longer loses history, because finished
  logs are already in S3.
- An upload failure does not fail the task; the provider logs `Could not write logs to ...` and the local file keeps
  its content until `/clean-logs` removes it.

## Known limits

- **DAG code can read the log credential.** `AIRFLOW_CONN_BELUGA_S3_LOGS` is in the environment of every Airflow
  process, including in-process `@task`/PythonOperator code. Anyone who can ship a DAG can therefore read, overwrite
  or delete objects in `airflow-logs` (SeaweedFS `Write` includes DeleteObject). The blast radius is that one bucket
  (the credential is denied elsewhere, checked by `tests/38`), but remote logs are not tamper-evident. Accepted
  because DAGs come only from this repository (ConfigMap-mounted, reviewed PRs); revisit if DAG authoring opens up.
- **Renaming the bucket needs a SeaweedFS restart.** The SeaweedFS StatefulSet has no checksum of the identities
  ConfigMap, so changing only `airflow.remoteLogging.bucket` does not reload the identities: run
  `kubectl -n storage rollout restart statefulset/seaweedfs` after the sync. `tests/09` and
  `scripts/ci/check-postgres-backup-config.py` also expect `airflow-logs` by name and must change with it.

## Retention

Remote log objects are **not pruned**. The repository has no SeaweedFS bucket lifecycle rule for any bucket yet, so
none was added here. Follow-up: an S3 lifecycle `Expiration` rule on `airflow-logs` (SeaweedFS 4.41 supports it;
see the [data lifecycle policy](../data-lifecycle-policy.md)), or a periodic prune, once a retention period is decided.
Until then, watch the SeaweedFS PVC and host disk.

## Enable on an existing cluster (once)

1. Before the sync that carries this change, create the credential (idempotent, prints no secret; needs
   `beluga-credentials`):

   ```bash
   KUBECONFIG=/tmp/beluga-kubeconfig.yaml scripts/gitops/01-argocd-bootstrap.sh --airflow-log-secrets-only
   ```

   A full bootstrap does the same.
2. Merge and sync. The sync restarts the SeaweedFS pod once (new identity) and rolls `airflow-webserver` once, and
   the bucket hook creates `airflow-logs`.
3. Verify:

   ```bash
   KUBECONFIG=/tmp/beluga-kubeconfig.yaml tests/38-airflow-remote-logging.sh
   ```

   Expect `PASS: ... contains the run marker` and `PASS: the Airflow log credential is denied on beluga-lake`.
   Then open the probe run in the Airflow UI after the task finished: the log header lists the `s3://airflow-logs/...` key.

If step 1 was skipped:

- SeaweedFS still starts. Its init container logs `WARN: airflow-log keys missing ...` and gives
  `airflow-log-service` a random key nobody holds, so only Airflow's S3 access fails. Run step 1, then
  `kubectl -n storage rollout restart statefulset/seaweedfs` so SeaweedFS loads the real key.
- The new Airflow pod stays in `CreateContainerConfigError` (the Secret reference is not optional) while the old pod
  keeps serving. Step 1 lets it start.

## Disable

Set `airflow.remoteLogging.enabled: false`. This removes the Airflow config, the probe DAG, the SeaweedFS identity,
the bucket creation and the ingress rule; SeaweedFS and Airflow restart once. The bucket and its objects are kept.

## Verification so far (2026-12-03, local, not live)

- Render of every profile, `tests/test_airflow_remote_logging.py`, `make validate`.
- In the then-pinned `apache/airflow:3.3.0-python3.11` image (amazon provider 9.31.0, boto3 1.43.0), against a local
  `chrislusf/seaweedfs:4.41` started with the rendered identities and the bucket hook script: the logging config
  selects `S3RemoteLogIO`; the connection survives the supervisor's `get_uri()` round trip with the endpoint, region
  and path style intact; upload, append and read-back work; the local file is emptied after upload; the log
  credential gets `AccessDenied` on `beluga-lake`, on `beluga-postgres-backups` and for `DeleteBucket airflow-logs`.
- Not run: a real task through the scheduler and supervisor, the UI read path, the live network policy.
