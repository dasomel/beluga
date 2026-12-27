# Flink HA Broken Checkpoint Handle Runbook

English | [한국어](flink-ha-broken-checkpoint-ko.md)

## Scope and incident context

This runbook covers the failure mode recorded in [issue #412](https://github.com/dasomel/beluga/issues/412) (measured on the Colima single-node lab on 2026-11-14 KST after a hard host power loss on 2026-11-13 ~01:43 KST) and the alerts declared in [ADR-0011](../adr/0011-alerting-vmalert-alertmanager.md) (`D-ALERT-21`).

When the host or storage layer loses power mid-write, SeaweedFS filer metadata can record a Flink HA checkpoint state handle whose backing volume chunk was not durable on disk (**inferred**: consistent with writes acknowledged before volume needle flush at the power cut). On restart, the Flink JobManager attempts to read the broken `completedCheckpoint*` handle from `s3a://beluga-lake/flink-system/ha/flink-cluster/`, fails with an `IOException` / `ConnectionClosedException`, and enters an indefinite `CrashLoopBackOff` with 0 `RUNNING` jobs.

A second way was seen in the lab power cut of 2026-12-27: storage kept its data, but the handle in the ConfigMap pointed at an older checkpoint that Flink had already deleted (**inferred**: the k3s datastore lost its last commits, [#872](https://github.com/dasomel/beluga/issues/872)). The symptom is the same. A newer `completedCheckpoint*` object and its `chk-<n>` directory may then still exist; `repair` does not use them.

## Symptoms and alerts

### Alerts (`gitops/charts/beluga-platform/files/observability/rules/pipeline.yml`)

| Alert | Expression | Window / Severity | Meaning |
|---|---|---|---|
| `FlinkNoRunningJobs` | `up{job="flink"} == 0 or absent(flink_jobmanager_numRunningJobs{job="flink"}) or flink_jobmanager_numRunningJobs{job="flink"} < 1` | `5m` / `critical` | JobManager Prometheus endpoint (`:9249` via `Service/flink-cluster-metrics`) is unreachable/down or reports 0 `RUNNING` jobs |
| `FlinkJobManagerRestarting` | `changes(container_start_time_seconds{job="kubelet-resource",namespace="streaming",container="flink-main-container"}[15m]) >= 2 or resets(flink_jobmanager_Status_JVM_CPU_Time{job="flink"}[15m]) >= 2` | `5m` / `warning` | Flink container start timestamp changed or JobManager JVM uptime reset at least twice within 15 minutes |
| `FlinkCheckpointsStalled` | `changes(flink_jobmanager_job_numberOfCompletedCheckpoints{job="flink"}[10m]) == 0` | `5m` / `critical` | A reported job completed no checkpoint for 10m. Iceberg sinks commit only on checkpoints, so its table stops receiving data while the job still looks `RUNNING` (D-ALERT-29) |
| `FlinkCheckpointsFailing` | `changes(flink_jobmanager_job_numberOfFailedCheckpoints{job="flink"}[15m]) >= 3` | `5m` / `warning` | The job's failed-checkpoint counter changed at least 3 times in 15m; commits are delayed and a stall may follow. VictoriaMetrics counts a new series' first sample as a change, so within 15m of a resubmission or JobManager restart two real failures suffice |
| `FlinkJobMissing` | `absent(flink_jobmanager_job_numberOfCompletedCheckpoints{job="flink",job_name="<name>"})` for each expected SQL job, only while `up{job="flink"} == 1` | `10m` / `critical` | An expected SQL job has no per-job series (FAILED, CANCELED or never resubmitted) while the JobManager is scraped (D-ALERT-30) |

### Log signatures (measured in #412)

In `kubectl -n streaming logs -l app=flink-cluster,component=jobmanager`:

```text
org.apache.flink.util.FlinkException: Could not retrieve checkpoint 11593 from state handle under checkpointID-0000000000000011593. This indicates that the retrieved state handle is broken. Try cleaning the state handle store.
...
Caused by: org.apache.http.ConnectionClosedException: Premature end of Content-Length delimited message body (expected: 6,640; received: 0)
```

reading `s3a://beluga-lake/flink-system/ha/flink-cluster/completedCheckpoint7747805683f9`. In the 2026-11-13 incident, the JobManager crash-looped for ~18 hours (43 restarts) while no streaming job ran.

## Diagnosis (read-only first)

Isolate a kubeconfig before running any `kubectl` command (never mutate shared `~/.kube/config`; on Colima, use the isolated tunnel kubeconfig described in [colima-single-node.md](../colima-single-node.md)):

```bash
kubectl --kubeconfig .kube/config config view --minify --flatten > /tmp/beluga-kubeconfig.yaml
export KUBECONFIG=/tmp/beluga-kubeconfig.yaml
```

### 1. Inspect Flink pods and JobManager logs

```bash
kubectl -n streaming get flinkdeployment,pods -o wide
kubectl -n streaming logs -l app=flink-cluster,component=jobmanager --tail=200
kubectl -n streaming logs -l app=flink-cluster,component=jobmanager --previous --tail=200 || true
```

Note every `checkpointID-<19-digit-seq>` key and `s3://beluga-lake/flink-system/ha/flink-cluster/completedCheckpoint*` path reported as broken.

### 2. Inspect Kubernetes HA ConfigMaps in namespace `streaming`

With `high-availability.type: kubernetes` (`gitops/charts/beluga-data/templates/05-flink-operator.yaml:28-30`), Flink stores HA metadata in ConfigMaps in namespace `streaming`:

- `flink-cluster-cluster-config-map`: holds cluster-level leader election entries and `executionPlan-<jobid>` references pointing to `s3://beluga-lake/flink-system/ha/flink-cluster/submittedExecutionPlan*` (Flink 1.x: `jobGraph-<jobid>` and `submittedJobGraph*`).
- `flink-cluster-<jobid>-config-map` (one ConfigMap per submitted job — three in Beluga's session cluster: `beluga-events_sessionization`, `beluga-cdc_orders`, `beluga-cdc_customers`): holds `checkpointID-<19-digit-seq>` keys (serialized state handles pointing to `s3://beluga-lake/flink-system/ha/flink-cluster/completedCheckpoint*`), `counter`, and job-manager leader keys.

List the HA ConfigMaps and their keys (read-only):

```bash
for cm in $(kubectl -n streaming get configmap -o name | grep -E '^configmap/flink-cluster-'); do
  echo "=== ${cm} ==="
  kubectl -n streaming get "${cm}" -o jsonpath='{.data}' | python3 -c 'import json,sys; d=json.load(sys.stdin); print("\n".join(sorted(d.keys())))'
done
```

### 3. Verify SeaweedFS chunk integrity (`weed shell` `fs.verify`)

Verify whether the backing SeaweedFS volume chunks under `/buckets` (`beluga-lake/flink-system/ha/flink-cluster/` and `beluga-lake/flink-system/checkpoints/`) are readable:

```bash
kubectl -n storage exec seaweedfs-0 -- sh -c 'printf "fs.verify /buckets\n" | weed shell'
```

In the 2026-11-14 #412 measurement, `fs.verify /buckets` scanned 24,577 files and reported 4 files failing with `not found, at volume server`: three `flink-system/ha/flink-cluster/completedCheckpoint*` state handles (one per job) and one `flink-system/checkpoints/fa8ed8f8…/chk-11593/_metadata` file written at the moment of the power loss. No Iceberg data or metadata file failed verification in that incident.

### 4. Checkpoints stalled or failing (`FlinkCheckpointsStalled` / `FlinkCheckpointsFailing`, D-ALERT-29)

The job can still be `RUNNING`; its Iceberg table simply stops receiving commits. Read-only checks:
list the jobs, read the checkpoint counts and the failure message of non-completed attempts (the
REST history keeps only the last 10 attempts, about 5 minutes at the 30s interval),
check backpressure on each vertex, then look for checkpoint, S3 or Iceberg commit warnings and
errors in the TaskManager logs (routine INFO commit lines are filtered out):

```bash
B=/api/v1/namespaces/streaming/services/flink-cluster-rest:8081/proxy
kubectl get --raw "$B/jobs/overview" | python3 -c 'import json,sys; [print(j["jid"], j["name"], j["state"]) for j in json.load(sys.stdin)["jobs"]]'
J=<jid of the alerted job_name>
kubectl get --raw "$B/jobs/$J/checkpoints" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["counts"]); f = (d.get("latest") or {}).get("failed"); print("latest failed:", f and (f["id"], (f.get("failure_message") or "")[:200])); [print(h["id"], h["status"], h.get("failure_message", "")[:200]) for h in d["history"] if h["status"] != "COMPLETED"]'
for V in $(kubectl get --raw "$B/jobs/$J" | python3 -c 'import json,sys; print(" ".join(v["id"] for v in json.load(sys.stdin)["vertices"]))'); do
  kubectl get --raw "$B/jobs/$J/vertices/$V/backpressure" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d.get("status"), d.get("backpressureLevel"))'
done
kubectl -n streaming logs -l component=taskmanager --prefix --tail=5000 | grep -E " (WARN|ERROR) " \
  | grep -iE "checkpoint|S3|Commit|Iceberg|timeout|refresh|ExpiredSignature" | grep -v "Not authorized: invalid_client" | tail -40
# Token-refresh noise (see below) is counted separately:
kubectl -n streaming logs -l component=taskmanager --prefix --since=15m --tail=-1 | grep -c " WARN .*Not authorized: invalid_client"
# The JobManager logs checkpoint trigger, expiry and decline messages:
kubectl -n streaming logs deploy/flink-cluster --tail=5000 | grep -iE "(fail|expired|declin)[a-z]* .*checkpoint|checkpoint.*(fail|expired|declin)" | tail -20
```

Known noise while it keeps its rhythm: `WARN org.apache.iceberg.util.Tasks - Retrying task after
failure: Not authorized: invalid_client`, with `OAuth2Util.refreshToken` in the stack. The Iceberg
1.7.1 client refreshes its Lakekeeper/signer token (client credentials, `expires_in=300`) by an
RFC 8693 token exchange shortly before expiry. The first attempt carries only the current bearer
token, so Keycloak answers `invalid_client`, and Iceberg retries it five times (five WARN lines).
It then repeats the token exchange with the client's Basic credentials, which succeeds only while
Keycloak client `flink` has `standard.token.exchange.enabled=true`. Measured 2026-11-28: one
five-line burst per auth session every 4-5 minutes (about 25 lines per cycle across both
TaskManagers; the count command above returns 75-100 for 15 minutes, i.e. three
to four cycles; it scales with the number of auth sessions, so with TaskManagers and jobs), no
`Failed to clean up on failure` ERROR, every checkpoint completing.

Treat it as the cause, together with failing or stalled checkpoints, when any of these holds: an
`ERROR org.apache.iceberg.util.Tasks - Failed to clean up on failure` appears (the Basic-credential
exchange was rejected too, e.g. `Standard token exchange is not enabled`; Iceberg then schedules
no further refresh); the regular bursts stop; Lakekeeper or the S3 signer
returns 401/`ExpiredSignature`; or client `flink` lacks `standard.token.exchange.enabled`. That
is the recorded incident in [`keycloak-clients.yaml` step 5b](../../gitops/charts/beluga-platform/templates/keycloak-clients.yaml), where a
client-credentials token request still succeeds, so a working client-credentials request does
not rule this out.

Typical causes and where they lead: a failure message about S3/SeaweedFS (check `storage`
pods and diagnosis step 3, `fs.verify`); Lakekeeper/Iceberg commit conflicts (check `lakehouse`
logs; a concurrent `iceberg_table_maintenance` run can conflict briefly); checkpoint timeouts with
`high` backpressure, as the REST API reports levels `ok`/`low`/`high` (slow sink or Kafka
catch-up); or a job stuck restarting (see the HA steps above). Data is not lost while Kafka still
retains the uncommitted offsets: the sources resume from their committed group offsets, and the
topics they read (`cdc.shop.public.orders`, `cdc.shop.public.customers`, `events.clickstream`)
keep 7 days (declared KafkaTopics with `retention.ms` 604800000, D-KT-1). Past that, the `earliest`
reset leaves a silent gap, so escalate well within 7 days or if the cause is unclear. Recovery
that discards state needs approval as below.

## Automatic check: the `ha-handle-guard` init container (D-FHA-1, #412)

The JobManager pod runs an init container (`ha-handle-guard`, script
`gitops/charts/beluga-data/files/flink-ha-handle-guard.py`) before Flink starts. It reads every
`checkpointID-*` handle in the `flink-cluster-<jobid>-config-map` ConfigMaps and fully reads the
`completedCheckpoint*` object each one points at.

A handle is **confirmed broken** only when all of these hold:

- the handle parses to an object directly under `s3://<bucket>/<systemPrefix>/ha/flink-cluster/`;
- every read of that object fails the same way (HTTP 404, an empty body, or a body shorter than
  `Content-Length`: the two shapes measured in #412) for the whole grace period
  (`flink.haHandleGuard.graceSeconds`, default 300, minimum 60, probed every 15s, at least two
  rounds);
- on every round a control read of a job reference object (`executionPlan-*`; `jobGraph-*` in Flink
  1.x) in the same HA directory succeeds, so
  storage is serving data and this is not a storage start-up race.

Auth errors (403), 5xx, network errors, unparsable handles and a missing control object are logged
and left alone. The guard never touches job references, `counter` or leader keys, has an overall
deadline (`startupWaitSeconds` + `graceSeconds` + 300s) and always exits 0.

What happens next depends on `flink.haHandleGuard.mode`:

| Mode | Behaviour |
|---|---|
| `report` | Logs the confirmed-broken handle and the exact `kubectl patch` / pod-delete command. Changes nothing: the JobManager still crash-loops, with every job of the session cluster down, until an operator runs the recovery below. |
| `repair` (default, D-FHA-2) | Saves the original value to ConfigMap `flink-cluster-ha-guard-backup` (key `<UTC time>.<jobid>.<checkpointID key>`, newest 30 kept), then removes the key with a JSON patch that first tests the value it examined. If the backup fails, or the API rejects the patch (the handle changed, 409/422/403), the handle stays and the guard moves on to the next one. |
| `off` | The init container and its script ConfigMap are not rendered. |

`repair` is the state-discarding recovery below, done without a person: the affected job restarts
without that checkpoint's state, with the data guarantees described in the next sections. The
owner approved it as the default on 2026-11-30 after the live test below (D-FHA-2); set
`flink.haHandleGuard.mode: report` to keep a person in the loop.

### Cold boot

After a host or VM reboot the JobManager pod can start before SeaweedFS, cluster DNS or the API
server answer. Init containers do not run again when the main container restarts, so a guard that
gave up immediately would never look at the handles. The guard therefore first waits up to
`flink.haHandleGuard.startupWaitSeconds` (default 600, 0-3600) for the HA ConfigMap list and a
control read to succeed, then classifies. If the wait runs out it logs
`gave up after waiting ...`, changes nothing and lets Flink start. In that case, once storage is
up, delete the JobManager pod so the guard runs again, or follow the manual procedure.

### Limits

- `no checkpoint handles to check (N ConfigMaps listed, M job references)` is normal only before
  the first checkpoint. If a job has completed a checkpoint, Flink probably renamed something, whatever the counts are.
- Init containers run when the pod is created, not when the main container restarts. A handle
  that breaks under a running pod (storage loses data without the pod being recreated) is not
  looked at until the pod is deleted: `kubectl -n streaming delete pod -l app=flink-cluster,component=jobmanager`.
- The control read proves that storage serves *some* HA object. On a deployment with several
  volume servers, an object on a server that stays down longer than the grace period looks lost.
  Such deployments should stay on `report`, or raise `graceSeconds` well above the longest
  expected volume-server outage. The lab runs one volume server.
- A broken `executionPlan-*` handle is not handled (it is the control object).
- The guard's pod needs the `app=flink-cluster` label to reach storage through the NetworkPolicy;
  a copy run without it sees every object as `unknown` and changes nothing.

### What to look at

```bash
kubectl -n streaming logs -l app=flink-cluster,component=jobmanager -c ha-handle-guard
kubectl -n streaming get configmap flink-cluster-ha-guard-backup -o yaml   # only exists after a repair-mode removal
```

To put a removed handle back (only useful if its object became readable again), stop the
JobManager, copy the saved value into the original `checkpointID-*` key of the job's ConfigMap,
and start it again.

**Evidence grade:** unit tests (`tests/test_flink_ha_handle_guard.py`: decisions, cold-boot wait,
real HTTP reads of the 404 and truncated-body shapes, the Kubernetes write path against a fake
API server, a real handle value as a parsing fixture, render contract) run in `make validate`.
Measured live on 2026-11-30 (report mode, one-off pod with the `flink` ServiceAccount and the
`app=flink-cluster` label): S3 request signing against SeaweedFS and handle parsing, with all
three current handles `readable (N bytes)`; without the label the storage NetworkPolicy blocked
the reads, every handle was `unknown (URLError)` and nothing was removed. The operator's merge of
`jobManager.podTemplate` was confirmed on the same day (init container present, main container
unchanged). An end-to-end break and repair is recorded below.

### Live repair test (2026-11-30, Vagrant lab; D-FHA-2)

One handle was broken on purpose and both modes were run against it. Times are UTC.

| Time | Step | Observed |
|---|---|---|
| 13:00:06 | Baseline | 3 jobs RUNNING; `lake.orders` 1001 rows, 1001 distinct `order_id`, 0 duplicated ids; Postgres `shop.orders` 1001 |
| 13:00:38 | Break | Right after `beluga-cdc_orders` (`8f4cf3a7…`) rotated to `checkpointID-…8685`, its object `completedCheckpointfe64e87f2447` was deleted with a signed S3 DELETE (204; probe then 404) |
| 13:00:39 | JobManager pod deleted | Old container terminated 13:00:45; the key was still `…8685` |
| 13:00:43 | Init container, `report` (the chart default at the time) | Two handles `readable`, the broken one `broken (HTTP 404)` |
| 13:05:44 | Grace over (300s) | `confirmed broken (HTTP 404); report mode, left alone … Command: kubectl -n streaming patch configmap …`. Key still present, no backup ConfigMap |
| 13:05:58 | Main container Running | Restarted once by 13:06:18. The container that ran 13:06:04-13:06:27 logged at 13:06:22 `Could not retrieve checkpoint 8685 from state handle under checkpointID-0000000000000008685` / `FileNotFoundException` and `Fatal error occurred in the cluster entrypoint`, and exited 239. The **whole JobManager** crash-looped (6 restarts in total), so all three jobs of the session cluster were down, not only the affected one |
| 13:07:02 | Same script, `GUARD_MODE=repair`, grace 300s, as a one-off pod (`flink` ServiceAccount, `app=flink-cluster` label, the init container's securityContext and env) | Same three verdicts |
| 13:12:03 | Repair | `confirmed broken (HTTP 404); removed. Original value saved in ConfigMap flink-cluster-ha-guard-backup`. Backup key `20261130T131203Z.8f4cf3a7….checkpointID-0000000000000008685` (952 bytes); the job ConfigMap kept only `counter` |
| 13:12:56 | Next CrashLoopBackOff restart of the same pod (container start; no pod delete) | At 13:13:06 `Successfully recovered 3 persisted job graphs`; at 13:13:07 `Found 0 checkpoints` for `cdc_orders`, 1 each for the other two |
| 13:13:10 | Recovered | 3 jobs RUNNING with their original job ids and HA ConfigMaps. `cdc_customers` restored from checkpoint 8681 and `events_sessionization` from 8683; `cdc_orders` started with `restored: 0` |

- **Outage:** 12m31s (13:00:39 to 13:13:10) for all three jobs, because the grace period ran twice
  (report, then repair). With `repair` in the init container it is one grace period plus start-up.
- **Data effect:** four counts were compared before and after, and all were unchanged:
  `lake.orders` row count 1001, distinct `order_id` 1001, ids occurring more than once 0, and
  Postgres `shop.orders` row count 1001. The id sets and the row contents were not compared, so
  this does not show that no order is missing or stale. The result is consistent with the upsert
  sink replaying from the committed Kafka group offset, as inferred above. `lake.customers` and `lake.events_enriched` were not broken and were
  not measured; the append-only `events_enriched` duplicate risk stays inferred.
- **Checkpoints afterwards:** about four hours later the three jobs had 474-475 completed
  checkpoints and 1-2 failed each (when they failed was not looked at).
- **GitOps side effect:** an ArgoCD sync that started during the crash loop waited on the
  `flink-sql-submit` hook ("Flink REST API not ready yet") until the JobManager came back, then
  skipped all three jobs as already RUNNING and the sync succeeded. Nothing was resubmitted.
- `tests/03-stream-iceberg.sh` and `tests/29-cdc-slot-wal-retention.sh` passed afterwards (re-run
  at about 17:15Z with the outputs kept alongside the other test evidence).
- **Evidence notes:** the backup-then-remove *order* was not observed live; both end states were
  (backup entry present, key gone), and the order comes from the code and the fake-API-server
  test. The 13:06:22 Flink log lines were read from the previous container's log during the test
  and that log was not saved; the other times come from saved outputs, the pod status and the
  current container's log.
- **Not measured:**
  - the repair running *inside the init container* (it ran as a one-off pod with the same script
    and identity while the default was still `report`);
  - the cold-boot wait (`startupWaitSeconds`): storage and the API server were up throughout;
  - the first incident's shape, an object whose body is truncated or whose needle is missing.
    Only a clean 404 was injected. If SeaweedFS answers such an object with a 5xx or a connection
    reset, the guard classifies it `unknown` and does not repair, so the default would not help;
  - two handles broken at once, and a real storage loss.

Because report mode leaves every job down until a person acts and the repair behaved as designed,
the chart default is `repair` from D-FHA-2 on. `report` remains for storage with several volume
servers (see Limits).

## Recovery procedure (state-discarding; requires owner/operator approval)

> [!WARNING]
> Removing `checkpointID-*` keys from `flink-cluster-<jobid>-config-map` is a **state-discarding recovery** when no older readable checkpoint handle remains in the ConfigMap. Obtain explicit operator/owner approval before mutating cluster ConfigMaps, retain all ConfigMap YAML backups, and never delete `executionPlan-*` (`jobGraph-*` in Flink 1.x), `counter`, or arbitrary keys.

Execute the exact steps performed in [issue #412](https://github.com/dasomel/beluga/issues/412):

### Step 1: Back up all three `flink-cluster-<jobid>-config-map` ConfigMaps

```bash
BACKUP_DIR="/tmp/flink-ha-backup-$(date +%Y%m%d-%H%M%S)"
mkdir -p "${BACKUP_DIR}"
for cm in $(kubectl -n streaming get configmap -o name | grep -E '^configmap/flink-cluster-[0-9a-f]{32}-config-map$'); do
  name="${cm#configmap/}"
  kubectl -n streaming get configmap "${name}" -o yaml > "${BACKUP_DIR}/${name}.yaml"
  echo "Backed up ${BACKUP_DIR}/${name}.yaml"
done
```

### Step 2: Remove the broken `checkpointID-…` key from each affected ConfigMap

For each `flink-cluster-<jobid>-config-map` whose `checkpointID-<seq>` key points to an unreadable `completedCheckpoint*` object (confirmed via the JobManager exception log and/or `fs.verify /buckets`), remove only that `checkpointID-<seq>` key while preserving all other entries:

```bash
# Replace <jobid> and checkpointID-0000000000000011593 with the exact job ID and key from diagnosis:
kubectl -n streaming patch configmap "flink-cluster-<jobid>-config-map" \
  --type=json -p='[{"op":"remove","path":"/data/checkpointID-0000000000000011593"}]'
```

### Step 3: Delete the JobManager pod so it is recreated cleanly

```bash
kubectl -n streaming delete pod -l app=flink-cluster,component=jobmanager
kubectl -n streaming rollout status deployment/flink-cluster --timeout=180s
```

## Data guarantees lost when restarting without state

When the broken `checkpointID-…` handle is removed and no readable retained checkpoint remains, the JobManager logs `restored: 0` and restarts each job from its saved `executionPlan` without Flink state:

1. **Kafka source offset resumption (measured in repo and #350/#412 live runs)**:
   - All three SQL pipelines (`gitops/charts/beluga-data/files/flink-sql/{cdc_customers,cdc_orders,events_sessionization}.sql`) configure `'scan.startup.mode' = 'group-offsets'`, `'properties.auto.offset.reset' = 'earliest'`, and fixed per-job consumer groups (`flink-cdc-customers-group`, `flink-cdc-orders-group`, `flink-events-sessionization-group`; enforced by `tests/13-flink-sql-idempotent.sh:91-98`).
   - When a job restarts with no Flink checkpoint state (`restored: 0`), the Flink Kafka source resumes from the last offset committed to Kafka for that consumer group (committed on prior completed checkpoints) rather than re-reading the topic from `earliest-offset`.
2. **End-to-end Iceberg delivery across the recovery gap (inferred)**:
   - **Inferred** (not directly measured by an automated fault-injection test in this repo): **exactly-once delivery to Iceberg is not guaranteed across a state-discarding recovery gap.**
   - **Inferred**: Any Kafka records after the last consumer-group offset committed to Kafka (including records that were processed or committed in a two-phase Iceberg transaction whose HA checkpoint handle was lost, or buffered in in-memory operator state) are re-read from the Kafka group offset, while any un-checkpointed in-memory state is lost:
     - `lakekeeper.lake.customers` (`cdc_customers.sql:46-56`) and `lakekeeper.lake.orders` (`cdc_orders.sql:47-58`) declare `PRIMARY KEY (...) NOT ENFORCED` with `'write.upsert.enabled' = 'true'`. **Inferred**: replaying tail CDC events from the last committed Kafka group offset overwrites existing primary keys idempotently.
     - `lakekeeper.lake.events_enriched` (`events_sessionization.sql:52-61`) declares `PRIMARY KEY (user_id, window_start) NOT ENFORCED` **without** `'write.upsert.enabled' = 'true'` (append-only sink). **Inferred**: replaying tail clickstream events between the last Kafka-committed group offset and an already-committed Iceberg snapshot can produce duplicate rows across the gap, and any in-flight operator state from the discarded checkpoint is lost.

## Post-recovery verification

1. **Verify JobManager, TaskManagers, and all 3 `RUNNING` jobs**:
   ```bash
   kubectl -n streaming get pods -l app=flink-cluster
   JM_POD="$(kubectl -n streaming get pod -l app=flink-cluster,component=jobmanager -o jsonpath='{.items[0].metadata.name}')"
   kubectl -n streaming exec "${JM_POD}" -- curl -sf http://localhost:8081/jobs/overview
   ```
   Confirm `beluga-events_sessionization`, `beluga-cdc_orders`, and `beluga-cdc_customers` all report `"state":"RUNNING"`.

2. **Verify new checkpoints are completing (`counts.completed > 0`)**:
   checkpoint interval is `30s` (`05-flink-operator.yaml:13`). Wait at least 30–60s and inspect `/jobs/<jid>/checkpoints`:
   ```bash
   for jid in $(kubectl -n streaming exec "${JM_POD}" -- curl -sf http://localhost:8081/jobs | python3 -c 'import json,sys; print(" ".join(j["id"] for j in json.load(sys.stdin)["jobs"]))'); do
     echo "=== job ${jid} ==="
     kubectl -n streaming exec "${JM_POD}" -- curl -sf "http://localhost:8081/jobs/${jid}/checkpoints" | python3 -c 'import json,sys; c=json.load(sys.stdin)["counts"]; print(c)'
   done
   ```

3. **Run the streaming-to-Iceberg and alerting verification scripts**:
   ```bash
   KUBECONFIG=/tmp/beluga-kubeconfig.yaml bash tests/03-stream-iceberg.sh
   KUBECONFIG=/tmp/beluga-kubeconfig.yaml bash tests/31-alerting-pipeline.sh
   ```

## Why raising `state.checkpoints.num-retained` alone does not help

In Apache Flink 1.20 (`org.apache.flink.runtime.checkpoint.DefaultCompletedCheckpointStore.recover()`), HA recovery reads **every** `checkpointID-*` state handle stored in `flink-cluster-<jobid>-config-map` and invokes `retrieveCompletedCheckpoint(checkpointStateHandle)` on each handle to reconstruct the in-memory `completedCheckpoints` queue before picking the latest checkpoint.

If **any** retained `checkpointID-*` entry points to a truncated or missing S3 object in `s3://beluga-lake/flink-system/ha/flink-cluster/completedCheckpoint*`, `retrieveCompletedCheckpoint` throws an exception and aborts recovery immediately — Flink does **not** ignore a corrupt newest handle and fall back to `checkpointID-(N-1)`. Consequently, raising `state.checkpoints.num-retained` alone leaves the broken newest handle in the ConfigMap and still crash-loops the JobManager until the broken handle is cleaned or custom/upstream recovery tolerance is introduced.

## Per-path fsync rule for Flink storage (#412; not effective for S3 PUTs on 4.41)

**Measured (repository/render):** `01a-seaweedfs-flink-fsync.yaml` runs an idempotent
`fs.configure -locationPrefix=... -fsync -apply` Sync hook at wave 1, after wave-0
`lakekeeper-bootstrap` has created the lake bucket. The default location is
`/buckets/beluga-lake/flink-system/`, derived from the same `flink.storage.bucket`
and `flink.storage.systemPrefix` values as HA and checkpoint paths. It prints
`fs.configure` and fails unless that exact location has `fsync: true`.
FlinkDeployment remains wave 0, so this is independent of Flink recovery and has
an initial-install window before the hook succeeds; it does not fix an existing
broken handle. The hook completing only means the rule is configured; it does not make
Flink's S3 writes durable (see the scratch crash test below).

**Inferred (durability effect) — refuted for S3 PUTs on SeaweedFS 4.41 on 2026-11-30, see
"Scratch crash test of the rule" below; kept for the record:** fsync makes each matching PUT wait for a disk
sync, narrowing the acknowledged-but-not-durable volume-write window. It does
not guarantee survival of filesystem/device/VM failure, atomicity between filer
metadata and volume data, or repair existing missing needles. It does not make
Flink tolerate a broken HA handle; use the recovery steps above if one remains.
`D-FSYNC-1` limits the default to Flink control state to avoid forcing disk syncs
on Iceberg data PUTs. Escape hatch: add templated absolute bucket locations to
`seaweedfs.fsyncPrefixes`; the Flink location is mandatory. Removing a list entry
does not delete its already-applied SeaweedFS rule; review explicit removal
separately. This rule introduces no cluster-wide fsync; D-FSYNC-4 below does, by a different
mechanism.

**Measured (repository inspection):** SeaweedFS runs `weed server -dir=/data` with
`seaweedfs-data` PVC mounted at `/data`; the chart supplies no `filer.toml` or
explicit filer-store path. **Inferred, not verified offline:** `fs.configure`
stores its configuration as the filer entry `/etc/seaweedfs/filer.conf` (not a
container-local config file), and the embedded filer store should persist on
the PVC. The actual embedded-store directory and persistence must be confirmed
on the deployed 4.41 instance; the PVC mount alone does not prove either.

**To confirm live (not run by this change):** verify the hook completes and its
logs show the exact location with `fsync: true`; run
`KUBECONFIG=<isolated-config> bash tests/09-seaweedfs-authz-live.sh`. After an
operator-approved SeaweedFS pod restart, rerun that assertion **before another
ArgoCD sync can reapply the rule**, and inspect the filer store location. Check
new Flink checkpoints and recovery separately; static gates do not prove
power-loss durability. The hook reuses the repository's SeaweedFS 4.41 image tag;
a verified digest is absent locally and still needs to be supplied.

### Scratch crash test of the rule (measured 2026-11-30: the rule does not prevent the loss)

`scripts/ops/seaweedfs-fsync-crash-test.sh` answers "is an object still readable after SeaweedFS
acknowledged the S3 PUT and the page cache is then lost?" without touching the platform's
SeaweedFS. Each cycle builds a throwaway SeaweedFS (same image) on a fresh XFS filesystem over a
loop file behind a device-mapper device, writes 20 objects of 6,640 bytes, switches the device to
`flakey ... drop_writes`, SIGKILLs SeaweedFS, unmounts, switches back, remounts and reads every
object again. Two plain files written just before the crash check the harness itself: the fsynced
one must survive and the other must not.

```bash
# on one lab node, as root (worker-3 has the image; it does not host SeaweedFS or postgres-main)
vagrant ssh worker-3 -c 'sudo FSYNC_TEST_CYCLES="control fsync syncattr fsync-syncattr" bash -s' \
  < scripts/ops/seaweedfs-fsync-crash-test.sh
# leftovers after an aborted run
vagrant ssh worker-3 -c 'sudo bash -s -- --cleanup' < scripts/ops/seaweedfs-fsync-crash-test.sh
```

Since D-UPS-17 the harness image defaults to the deployed SeaweedFS pin, fully qualified for ctr
(`docker.io/chrislusf/seaweedfs:4.41@sha256:43b7...`, recorded in `VERSIONS.md`). ctr finds an image only under the
exact name it was pulled with, and pods pulled by digest are not stored under that name, so if the preflight reports the
image missing, pull it with the name it prints (`k3s ctr -n k8s.io images pull <that name>`).

Cycles: `control` (no rule), `fsync` (`fs.configure -fsync` on the prefix, the #429 rule),
`syncattr` (no rule, `chattr +S` on the data directory so new files are written synchronously),
`fsync-syncattr` (both). Exit 0 = every non-control cycle kept everything and the control lost
something; 1 = a non-control cycle lost an acknowledged object; 2 = inconclusive (control lost
nothing or the harness self-check failed); 3 = setup error. With the results below, the default
cycles (`control fsync`) exit 1 by design. `FSYNC_TEST_STRACE=1` also counts the `fsync`/`fdatasync`
calls SeaweedFS makes during each batch.

**Measured on 2026-11-30** (worker-3, kernel 7.0.0-44-generic, XFS, `chrislusf/seaweedfs:4.41`;
the plain-file self-check was added part-way and passed in all 26 cycles that ran it;
the scratch filesystem is XFS, the same as the platform SeaweedFS PVC's node filesystem on worker-2):

| Cycle | Runs | With self-check | Result |
| --- | --- | --- | --- |
| `control` | 14 | 9 | all 20 objects lost in every run (filer entry and needle both gone) |
| `fsync` (the merged rule) | 16 | 8 | all 20 objects lost in every run (entry and needle both gone) |
| `syncattr` | 8 | 4 | 6 runs kept 20/20; 2 runs lost all 20 and the earlier synced object |
| `fsync-syncattr` | 9 | 5 | 8 runs kept 20/20; 1 run lost all 20 and the earlier synced object |

The object written and `sync`ed before the batch (`earlier_synced_ok`) was still readable in 11
of 14 `control` runs and 11 of 16 `fsync` runs; in the others it was unreadable after the
restart although the plain-file self-check passed.

What this shows:

- The per-path fsync rule does not make an acknowledged S3 PUT survive a page-cache loss. After
  the crash the volume `.dat` files were back at their pre-batch size, the `.idx` files were not
  written, and the filer's leveldb2 store had no entry. The PUT latency with and without the rule
  was the same (2–14 ms per object). With `FSYNC_TEST_STRACE=1` (3 runs) the scratch SeaweedFS
  made 0 `fsync`/`fdatasync` calls during the batch in both cycles, while the tracer did see its
  `pwrite64` calls.
- Why, from reading the source at tag 4.41 (a source read, not a runtime trace): the S3 gateway's
  `putToFiler` (`weed/s3api/s3api_object_handlers_put.go`) uploads straight to the volume server
  through `AssignVolume` and `operation.UploadReaderInChunks`; `weed/operation/upload_chunked.go`
  has no fsync reference and `AssignVolumeResponse` carries no fsync field. The path rule turns
  into `?fsync=true` only in the filer's HTTP write path
  (`weed/server/filer_server_handlers_write.go`). So an S3 PUT never asks the volume server to
  fsync, whatever `fs.configure` says. That rules out a rule-propagation race and carries over to
  the platform, which runs the same embedded `-s3` gateway in `weed server`. `volume_write.go`
  also syncs only the data backend (`.dat`), not `.idx`.
- With an explicit `?fsync=true` on a filer upload (a single diagnostic run with a modified copy
  of the script; the committed script cannot reproduce it) the `.dat` data did reach
  disk, but the `.idx` file and the filer entry did not, so the object was still unreadable. The
  filer's leveldb2 store has no sync option in `weed scaffold -config=filer`, and this image has
  no sqlite store.
- `chattr +S` on the data directory looked unreliable in the first runs (3 of 17 cycles lost
  everything). Those runs read the objects as soon as the S3 port answered, before the volume
  server had re-registered its volumes, and a read in that window fails although the data is on
  disk. The script now waits up to 60 seconds for the earlier synced object before judging
  (`settle_s` in the RESULT line); with that, the attribute kept every acknowledged object (below).

### Fix: synchronous SeaweedFS writes through the filesystem sync attribute (D-FSYNC-4)

**Measured 2026-12-01 (scratch, worker-3, XFS, dm-flakey).** The `latesyncattr` cycle reproduces
the platform case: SeaweedFS runs as uid 1000 on a root-owned data directory, writes an object,
stops; the attribute is then applied with exactly the chart's two init container commands and
identities (below); SeaweedFS starts again and the batch is written and crashed.

| Run set | Runs | `latesyncattr` result | Control in the same runs | Write time per object |
|---|---|---|---|---|
| A: one root step (FOWNER + DAC_OVERRIDE), `chattr -R +S /data` | 10 | 200/200 kept | 200/200 lost | 4–9 ms vs 2–6 ms |
| A, batch in a bucket created after the attribute (new volume files) | 3 | 60/60 kept | 60/60 lost | 13–15 ms vs 14 ms |
| A, 8 MiB objects | 1 | 8/8 kept | 8/8 lost | 83 ms vs 79 ms |
| B: two steps (root + FOWNER, then uid 1000), no result checks | 10 | 200/200 kept | 200/200 lost | 4–7 ms vs 2–7 ms |
| **Shipped: two steps (root, no capability; then uid 1000) with result checks** | 5 | 100/100 kept (each run: 77/77 entries flagged) | 100/100 lost | 4–6 ms vs 2–6 ms |

All variants set the same flag on the same entries; A and B differ from what ships only in the
identities and in the result checks the shipped commands add. The harness self-check passed in
every run, and the earlier synced object was readable after every `latesyncattr` crash. In one
control cycle (run 7 of variant A) the earlier synced object was unreadable even after the 60 s
wait; read timing does not explain it and it was not investigated (it is a cycle without the
attribute). The original `syncattr` cycle (attribute set before any data) was not re-run with the
60 s wait, so the explanation for its 3 failures above is supported by the short settle times in
the new runs (1–4 s) rather than confirmed directly.

**What ships.** `seaweedfs.syncWrites: true` (default) adds two init containers to the SeaweedFS
StatefulSet that run before SeaweedFS on every start:

- `sync-data-dir`: root with no capability (all dropped, read-only root filesystem, RuntimeDefault
  seccomp), `chattr +S /data`. local-path creates `/data` root-owned (0777), and the owner may set
  the flag without `CAP_FOWNER` (measured in the image). Running as root is the one runtime-security
  exception, pinned in `scripts/ci/check-k8s-security-baseline.py`.
- `sync-data-files`: uid 1000, no capabilities, sets the flag on every file and directory inside
  (the SeaweedFS user owns all of them). New files inherit the flag from their directory.
- BusyBox `chattr` and `lsattr` exit 0 even when they fail, so each step checks its result and
  fails the pod start otherwise: the flag must show on `/data` (an empty `lsattr` output, as on a
  filesystem without file flags, fails too), every entry inside must be owned by uid 1000, and
  every entry must show the flag. ext4's root-owned `lost+found` at a volume root is skipped. These
  failure paths were checked in the 4.41 image: tmpfs, `/proc`, a root-owned file inside, and a
  `lost+found` directory.

**Cost.** Every SeaweedFS write is synchronous: Flink HA and checkpoint objects, Iceberg data and
metadata files, PostgreSQL backups, and also volume vacuum/compaction and the master's state
files. Measured on scratch: about 5% slower for 8 MiB objects and roughly twice as slow for 6.6 KB
objects (median about 5.5 ms against 3 ms per PUT). Not measured: the platform's real write load,
and vacuum or compaction of volumes with many small needles, which may take much longer. A
failed check in either step blocks SeaweedFS from starting (fail closed).

**Rollback.** `seaweedfs.syncWrites: false` renders the same two steps with `chattr -S`, so the
next start clears the flag.

**Not covered.** A real power cut (a hypervisor or host that ignores flushes defeats any sync),
the #412 incident shape exactly (see Limits), and the platform's write throughput.

Limits. The scratch result is "entry and needle both gone", while the #412 incidents were "filer
entry present, needle missing or truncated" (and a 404 on the object): the test shows that
acknowledged PUTs are not durable, it does not reproduce the incidents' exact shape. Also not
covered: a real power cut of the VM or host (a hypervisor that ignores flushes
defeats any fsync), Flink's own write timing, and object sizes other than 6,640 bytes and
8 MiB. A
whole-node power-off of the SeaweedFS node would exercise the full chain, but that node also
holds the single-instance `postgres-main`, its backups (in the same SeaweedFS) and a Kafka broker
with replication-factor-1 topics; it needs explicit owner approval and is not part of this
procedure.
