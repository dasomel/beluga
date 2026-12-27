# HA and Disaster-Recovery Objectives (Proposal)

English | [한국어](ha-dr-objectives-ko.md)

Refs [Issue #5](https://github.com/dasomel/beluga/issues/5) ("Establish HA and disaster-recovery objectives for the data platform").

> **Update 2026-12-01 (D-DR-1):** section 2.4 records the current backup posture and a live restore drill
> (`tests/34-postgres-restore-verify.sh`), and 4.2a the measured learning-profile PostgreSQL baseline. The rest of
> this document is the 2026-10-07 proposal and is unchanged. That update adds a test, a chart NetworkPolicy and
> chart values (`cnpg.restoreDrill`); the backup schedule is unchanged.
>
> **Update 2026-12-01 (D-DR-2):** section 2.5 records owner decision D4 and the off-node copy of the PostgreSQL
> backups it adds (`seaweedfs.backupCopy`, `tests/35-postgres-backup-copy-verify.sh`).
>
> **Status (2026-10-07 text): PROPOSAL. Documentation only.** No manifest, values file, script or backup schedule is changed. Repository
> statements carry a `file:line` read at the commit this document was written against. Live statements come from read-only
> `kubectl` commands run on 2026-10-07 (~14:07 UTC) and are labelled **L#**; unmeasured items are **not verified live**. External
> statements cite an official page `[S#]` (accessed 2026-10-07) or say **no official recommendation**. **RPO, RTO and
> availability targets are Owner decisions**: this document gives options and the basis for each, never a target as a fact.

Related: [environment profiles](environment-profiles.md) (the production-style profile that would carry the HA settings),
[data lifecycle policy](data-lifecycle-policy.md) (retention of the data being protected).

---

## 1. Purpose and issue mapping

| Issue #5 acceptance criterion | Where addressed |
|---|---|
| RPO/RTO targets documented | Section 4.2 (options per tier, **Owner decision**) |
| Production profile has no unintended single-instance critical datastore | Sections 2, 4.3 |
| PostgreSQL failover demonstrated | Section 5 (not executed here) |
| Kafka keeps operating after loss of an eligible broker | Sections 4.3, 5 (not executed here) |
| Backup and restore demonstrated from a clean cluster | Sections 4.4, 5 (not executed here) |
| Recovery verification repeatable in `tests/` or documented | Section 5, task T4 |

The README states the project is personal/learning-scale and does not claim production readiness ([`README.md:7`](../README.md#L7), [`:16`](../README.md#L16)); the current layout is therefore the **non-production profile** the issue asks to keep.

---

## 2. Current state (verified)

### 2.1 Repository and live, side by side

| Component | Repository | Live (L1, read-only) | Failure domain observed |
|---|---|---|---|
| PostgreSQL (CNPG 1.30.2, PG 18.7) | `instances: 1`, 5Gi ([`02-cnpg.yaml:7`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L7), [`:17`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L17)) | 1 pod on `worker-2`; PVC `local-path` on `worker-2`; PDB min 1 / allowed disruptions 0 | one node |
| SeaweedFS (S3) | `replicas: 1`, 5Gi ([`01-seaweedfs.yaml:61`](../gitops/charts/beluga-data/templates/01-seaweedfs.yaml#L61), [`:239-246`](../gitops/charts/beluga-data/templates/01-seaweedfs.yaml#L239-L246)) | 1 pod; PV on `master-1` (the control-plane node); volume limits (Proposed, issue #5): `-volume.max=48` x `-master.volumeSizeLimitMB=1024` = 48GiB nominal (PVC request not enforced; see 2.1a), see [`01-seaweedfs.yaml:175-205`](../gitops/charts/beluga-data/templates/01-seaweedfs.yaml#L175-L205) | one node |
| Kafka (Strimzi, Kafka 4.3.2, KRaft) | `KafkaNodePool` replicas from values (`strimzi.replicas: 3`), roles controller+broker, 5Gi JBOD, `deleteClaim: false`; offsets/transaction/default replication factor 1, transaction min ISR 1, no `min.insync.replicas` ([`values.yaml:25`](../gitops/charts/beluga-data/values.yaml#L25), [`03-strimzi-kafka.yaml:25-31`](../gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml#L25-L31), [`:101-104`](../gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml#L101-L104)) | 3 nodes; PVs: broker 0 and 2 on `worker-3`, broker 1 on `master-1`; PDB min 2 / allowed 1; `KafkaTopic` objects for the two CDC heartbeat topics (D-WAL-4) and the three Flink source topics (D-KT-1, RF 1, 7-day retention, matched to the live topics on 2026-11-28); Strimzi `Warning KafkaMinInsyncReplicas` | broker 0 and 2 share one node |
| Flink (operator 1.15.0 observed live, 1.16.1 and Flink 2.3.1 pinned and not yet observed live; the observations below are from Flink 1.20.0) | session cluster, one JobManager, no HA or checkpoint-directory keys ([`05-flink-operator.yaml:10-20`](../gitops/charts/beluga-data/templates/05-flink-operator.yaml#L10-L20)) | live config shows only `execution.checkpointing.mode/interval`; 3 jobs running, started 10:19 UTC today | JobManager pod |
| Trino | coordinator `replicas: 1`; worker `replicas: 1` only when `trino.workerEnabled` (default `false`) ([`06-trino.yaml:235`](../gitops/charts/beluga-data/templates/06-trino.yaml#L235), [`:413`](../gitops/charts/beluga-data/templates/06-trino.yaml#L413), [`:436`](../gitops/charts/beluga-data/templates/06-trino.yaml#L436), [`values.yaml:74`](../gitops/charts/beluga-data/values.yaml#L74)) | coordinator 1/1 and worker 1/1 both present (differs from the chart default; why was not investigated) | single coordinator |
| Others | Lakekeeper, Keycloak, OpenFGA, OPA, OpenLDAP, APISIX, ArgoCD, Superset, Airflow, OpenMetadata | all 1 replica (L1); OpenLDAP PVs on `master-1`; APISIX has no etcd since #757 (standalone, config re-pushed by the Ingress Controller after a restart) | per component |
| Control plane | one server node `master-1` | 1 control-plane node (L2); k3s datastore: embedded etcd, one member, verified live 2026-12-28 ([ADR-0017](adr/0017-k3s-embedded-etcd.md)), see [control-plane-loss](runbooks/control-plane-loss.md) | single control plane |
| Storage class | `local-path` only, reclaim `Delete` | PV node affinity pins every volume to one node (L3) | node loss = volume loss |

### 2.1a SeaweedFS volume slots (runbook; numbers **Proposed**, issue #5)

Volume slots are one pool shared by every bucket: when `weed server -volume.max` is exhausted, new volume allocation fails for **all** collections, so CNPG backups and `beluga-lake` (Iceberg/Flink) writes fail together (`PutObject InternalError`; master log `created 0: Not enough data nodes found!`).

- Proposed limits: `-volume.max=48`, `-master.volumeSizeLimitMB=1024` (48 GiB nominal), `WEED_MASTER_VOLUME_GROWTH_COPY_1=1`. Model and arithmetic: comment in [`01-seaweedfs.yaml`](../gitops/charts/beluga-data/templates/01-seaweedfs.yaml) and `scripts/ci/check-seaweedfs-volume-limits.py` (30d retention x ~97 MB/day + 445-segment WAL backlog ~ 3.1 GB ~ 4 volumes; 8 legacy volumes, 7 of them pinned by the default collection; demand 17 with the growth env honoured, 43 if it is ignored: 8 + 7 + 7 + 3 x 7).
- Read it: `weed shell` -> `volume.list`; each DataNode line shows `hdd(volume:N/M ...)`, N = volumes in use, M = `-volume.max`.
- Verify the growth env is honoured (success criteria): after the first backup write expect `volume:9/48` and exactly 1 volume in the backup collection; if 7 more volumes appear, the env is ignored.
- Proposed alert threshold: N >= 36 of 48 (75%) - investigate/raise `-volume.max` before N reaches M.
- The 5Gi PVC request is not enforced (`local-path`; `volumeClaimTemplates` are immutable), so nominal capacity above 5Gi is an accepted decision. Owner decision pending: monitor host disk usage or set a real quota.
- Rollback: reverting the args restarts the pod; volumes above a lower `-volume.max` are expected to still be served (**not verified**).

### 2.2 Backup state

| Fact | Evidence |
|---|---|
| CNPG backs up with in-tree `barmanObjectStore` to `s3://beluga-postgres-backups/` on the **same cluster's SeaweedFS** (itself a single replica on `master-1`), WAL gzip, `retentionPolicy: 30d`, daily 02:00 UTC | [`02-cnpg.yaml:57-71`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L57-L71), [`:81`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L81) |
| **Live: neither scheduled backup completed.** `postgres-main-backup-20261005020000` started 2026-10-05T02:00:00Z and was marked `failed` at 2026-10-07T02:08:09Z; the second `Backup` object was created 2026-10-07T02:09:09Z (its name still says 20261006) and was marked `failed` at 09:58:43Z. Both carry the error "instance manager was restarted during backup", have no `startedAt`/`stoppedAt`, and sat unfinished for about 2 days and about 7h50m: the backups **hung**, and the restart only ended them (the restarts, probably VM restarts, were not investigated). `lastSuccessfulBackup` and `firstRecoverabilityPoint` are empty (L4). **Verified cause of the broken recovery chain:** the cluster condition `ContinuousArchiving` is `False` since 2026-10-04T07:19:43Z ("unexpected failure invoking barman-cloud-wal-archive: exit status 4"), and the instance log repeats `barman-cloud-check-wal-archive ... ERROR ... An error occurred (AccessDenied) when calling the CreateBucket operation: Access Denied` (766 matching lines in the last 5000 log lines). WAL archiving has therefore failed since bootstrap. CNPG states object-store backups always require WAL archiving [S1]. That the hang is caused by the failing archive is a **hypothesis** (not confirmed read-only) | `kubectl -n database get backup.postgresql.cnpg.io -o yaml`; `kubectl -n database get cluster postgres-main -o json` (status.conditions); `kubectl -n database logs postgres-main-1 --tail=5000 \| grep -c AccessDenied` |
| The repository never creates the bucket `beluga-postgres-backups` (the only references are the destination path and the S3 identity `postgres-backup-service`, whose actions are `Read/Write/List/Tagging` on that bucket, with no bucket-level create right). The comment claiming these rights suffice for barman-cloud is contradicted by the live `CreateBucket` AccessDenied; whether the bucket exists was **not verified** (the error is consistent with it not existing, an inference about barman-cloud behaviour) | [`01-seaweedfs.yaml:5-7`](../gitops/charts/beluga-data/templates/01-seaweedfs.yaml#L5-L7), [`:35-37`](../gitops/charts/beluga-data/templates/01-seaweedfs.yaml#L35-L37), [`02-cnpg.yaml:57-59`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L57-L59) |
| CNPG needs a physical base backup for recovery; a WAL archive alone is not recoverable [S1]. So no recovery point exists today | [S1] |
| **Verified from [S1]:** the in-tree `barmanObjectStore` backup is "deprecated from 1.26 in favor of the Barman Cloud Plugin, but still the default for backward compatibility", and native backup/recovery is being progressively phased out of the core operator in favour of CNPG-I plugins; `spec.backup.retentionPolicy` is deprecated as well. The repository uses both (CNPG 1.30.0) | [`02-cnpg.yaml:57`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L57), [`:71`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L71) |
| No Kubernetes-resource backup tool exists ("no Velero in Beluga"); declarative state is in Git, but bootstrap-generated credentials are not (random per bootstrap) | [`portfolio-integration-matrix.md:80`](portfolio-integration-matrix.md#L80), [`01-argocd-bootstrap.sh:52`](../scripts/gitops/01-argocd-bootstrap.sh#L52) |
| Kafka, SeaweedFS (Iceberg data), OpenLDAP, Keycloak realm (via DB) have no backup declared in the repository | search of `gitops/`: only the CNPG backup resources |

### 2.3 Live measurements (read-only, 2026-10-07)

| # | Command | Result |
|---|---|---|
| L1 | `kubectl get deploy,sts -A`; `kubectl get pdb -A` | all Beluga workloads 1 replica; PDBs: `postgres-main-primary` (min 1, allowed 0), `beluga-kafka-kafka` (min 2, allowed 1), entity operator (allowed 1) |
| L2 | `kubectl get nodes` | 4 nodes, one control-plane |
| L3 | `kubectl get pv -o json`, `kubectl get sc` | node affinity per PV: Postgres `worker-2`; SeaweedFS, Kafka-1, OpenLDAP data/config `master-1`; Kafka-0 and Kafka-2 `worker-3`; APISIX etcd `worker-2` (pre-refresh observation; no etcd since #757); reclaim `Delete` |
| L4 | `kubectl -n database get backup.postgresql.cnpg.io -o yaml`; `get scheduledbackups`; cluster `status.conditions`; `logs postgres-main-1` | 2 `Backup` objects, both `failed` after hanging (see 2.2); `ContinuousArchiving=False` since 2026-10-04T07:19:43Z with `AccessDenied ... CreateBucket`; `ScheduledBackup` `0 0 2 * * *`, last scheduled 2026-10-06T02:00Z |
| L5 | `kubectl -n streaming get kafka`, `kafkanodepool` | 3 nodes `[controller, broker]`; Warning `KafkaMinInsyncReplicas`; config RF 1 |
| L6 | Flink REST via API-server proxy (GET) | no HA/checkpoint-directory keys |

### 2.4 Update 2026-12-01: backups work, restore demonstrated (D-DR-1)

Sections 2.2 and 2.3 describe the cluster on 2026-10-07. The cluster was rebuilt on 2026-11-27 and the
PostgreSQL backup path now works. Live, read-only unless stated:

| # | Fact | Evidence |
|---|---|---|
| U1 | `postgres-main`: 4 completed daily base backups (2026-11-28 to 2026-12-01, 02:00 UTC, each 15–38 s), `ContinuousArchiving=True` since 2026-11-27T12:20Z, `LastBackupSucceeded=True`, `firstRecoverabilityPoint` 2026-11-28T02:00:15Z, `archive_timeout` 5 min, last archived WAL 2026-12-01T05:10:30Z | `kubectl -n database get cluster postgres-main -o json`, `get backup.postgresql.cnpg.io`, `pg_stat_archiver` |
| U2 | Data size: 7 application databases, 8–30 MB each (shop 8 MB) | `pg_database_size` |
| U3 | **Restore drill passed 4 of 4 runs** (`tests/34-postgres-restore-verify.sh`, 2026-12-01 05:16–05:34 UTC): a throwaway Cluster in namespace `beluga-restore-drill` recovered from the object store (base backup + archived WAL) on `worker-3`; every table of all 7 databases present (beluga_meta 71, keycloak 100, lakekeeper 47, openfga 6, openmetadata 176, shop 3, superset 53); then deleted with its volume. Restore time 51 / 51 / 41 / 51 s | `scratchpad/restore-drill/run-1.log` to `run-4.log` (session scratchpad, not in the repository) |
| U3a | What is compared: table presence per database (not row counts, which move on the live primary); `shop.orders` non-empty and reaching the source's newest write already covered by archived WAL (60 s tolerance, since `updated_at` is the transaction start); and an exact count of `shop.customers` created before the recovered point (insert-only table; 100 on both sides in run 4). Runs 1–3 used the first version of the test (presence, shop non-empty, lag against the newest row) | `run-4.log` |
| U4 | Recovery-point evidence (run 4): last archived WAL 144 s old at the start, 1 segment behind the current one, newest restored write 147 s before the start. Runs 1–3 reported 55 / 126 / 190 s against the newest row; the growth between runs a minute apart matches WAL being archived at most every `archive_timeout` (5 min) | `run-1.log` to `run-4.log` |
| U5 | **Not covered:** the backups and the primary still share one SeaweedFS instance on one node (`worker-2` holds both the PostgreSQL PV and SeaweedFS), so a node or disk loss takes both (**node/disk part addressed by D-DR-2, 2.5**); the restore ran in the same cluster, not a clean one; a point-in-time target was not exercised | `kubectl get pv`, pod placement |
| U6 | `platform-system/manager-db` (CNPG, Manager database) has **no backup section and no ScheduledBackup**, so it has no recovery point | `kubectl -n platform-system get cluster manager-db -o json`, `get scheduledbackup -A` |
| U7 | CNPG 1.30 warns on apply: "Native support for Barman Cloud backups and recovery is deprecated and will be completely removed in CloudNativePG 1.31.0. Found usage in: spec.externalClusters.0.barmanObjectStore". The drill and `postgres-main` both use it (T3 becomes a blocker for the next CNPG upgrade) | admission warning, saved in `run-1.log` and `run-4.log` |
| U8 | The drill copies the read/write backup credential (`postgres-backup-service`): the repository has no read-only S3 identity for `beluga-postgres-backups`. The restore target has no `backup` section, so it does not write; a read-only identity is follow-up T9 | `01-seaweedfs.yaml` identities |

The drill needs its recovery pods to read the backup bucket, so the chart adds one ingress allowance to SeaweedFS for the
drill namespace and cluster label only (`seaweedfs-restore-drill-ingress`, S3 port; toggle `cnpg.restoreDrill.enabled`).

### 2.5 Update 2026-12-01: off-node copy of the backups (D-DR-2, decides D4)

**Decision D4 (owner, 2026-12-01, the recommended option):** keep a continuously followed copy of the PostgreSQL backup
bucket on a second node inside the cluster. It closes the node/disk part of U5; it is not an off-cluster backup.

Options compared:

| Option | What | Cost | Risk and limits |
|---|---|---|---|
| (a) Copy job | a CronJob mirroring the bucket to storage on another node (`rclone`/`mc mirror` between two S3 endpoints) | a new image (new component: digest, VERSIONS, license, NOTICE) **and** a second S3 endpoint anyway; a full listing every run | RPO is the schedule interval (minutes to hours); needs S3 read on the primary, which today means the read/write backup identity (no read-only one, T9), plus write on the target |
| **(b) SeaweedFS follower (chosen)** | a second small SeaweedFS (master + volume + filer, no S3 gateway) on another node, and one `weed filer.sync -isActivePassive` follower for the backup bucket path only | no new component (same pinned SeaweedFS image); 256Mi + 32Mi memory requests; disk about the bucket size (~0.7 GB on 2026-12-01) | continuous (seconds behind); talks filer to filer, so **no S3 credential at all**; deletes propagate (retention, but also mistakes); still inside the cluster; the copy has no S3 endpoint, so a restore needs a copy-back step |
| (c) External store or host path | an S3 bucket outside the cluster, or a `hostPath` on another node | needs an owner-provided endpoint, credential and egress rule (external change); `hostPath` needs a privileged mount and still binds to one node | the strongest separation (survives a cluster loss) but it is an external/credential change, so not done without a separate approval |

Why (b): one template file and one values block; rollback is `seaweedfs.backupCopy.enabled: false`; nothing new to
license or pin; least privilege holds because the follower uses no S3 identity.

What runs (`templates/01b-seaweedfs-backup-copy.yaml`, values `seaweedfs.backupCopy`):

- StatefulSet `storage/seaweedfs-backup-copy`: `weed server -filer`, 5Gi `local-path` volume, the same D-FSYNC-4 init
  containers as the primary (shared template `_seaweedfs-sync.tpl`). **Required** anti-affinity against the primary
  SeaweedFS pod and every `postgres-main` pod, and off the control-plane node (D-GOV-NODE-1 pattern). `local-path` binds the
  volume on first scheduling, so the copy then stays on that node.
- Deployment `storage/seaweedfs-backup-sync`: one follower (never two: `maxSurge: 0`) running
  `weed filer.sync -isActivePassive -a.path=/buckets/beluga-postgres-backups -b.path=<same>` through both filers. It keeps
  its checkpoint in the copy's filer, so a restart resumes; a fresh follower replays the primary filer's metadata log, which
  goes back to the bucket's creation (2026-11-27), so existing backups are copied too.
- NetworkPolicies: the follower may reach only the two filers' HTTP and gRPC ports (8888/18888); the copy admits only the
  follower; the primary admits the follower on those two ports in addition to its existing rules.
- Monitoring: both pods are in the `ContainerRestartingFrequently` allowlist (a crash-looping follower means the copy
  falls behind). A follower that stalls without restarting (it retries forever) is caught by `BackupCopySyncStalled`
  (D-ALERT-33, 2026-12-02), per followed path (label `backup_path`; each filer.sync container serves its own
  `SeaweedFS_filerSync_sync_offset` on `metricsPort` + i): lag over 15 min for 10m, or no offset at all. `tests/35` is the
  on-demand freshness and content check.
- If `BackupCopySyncStalled` fires: `kubectl -n storage logs deploy/seaweedfs-backup-sync -c <container> --tail=100`
  (`filer-sync` for `/buckets/beluga-postgres-backups`, `filer-sync-<bucket>` for an extra path; repeated
  errors name the filer or chunk); check that `seaweedfs-0` and `seaweedfs-backup-copy-0` are Ready; a restart
  (`kubectl -n storage rollout restart deploy/seaweedfs-backup-sync`) resumes from the checkpoint. Then run `tests/35`.
- **What the alert does not see: dropped events.** It only sees the follower stop receiving (for example the copy's
  filer is down). In SeaweedFS 4.41 a single event whose write fails is retried for 6 s, logged
  (`process ...: holding sync offset at ... so this event is replayed on restart`) and then skipped; the saved offset
  stays at the oldest failure, so the next restart replays it. While the follower is caught up, the filer's 5 s
  heartbeat keeps `SeaweedFS_filerSync_sync_offset` current, so the alert stays quiet. Copy-side volume slot
  exhaustion (`volumeMax: 16`, "no free volumes") or a failed chunk read therefore skips WAL or backup files
  silently. A filling copy disk is covered by `DataFilesystemLow` (PVC stats); slot exhaustion is not covered by any
  alert. Such drops are found only by `tests/35` (missing or different objects) and by `ERROR`/`holding sync offset`
  lines in the follower logs; fix the cause, then restart the follower to replay.

Mechanism proof (scratch, 2026-12-01, two throwaway SeaweedFS 4.41 servers): objects written before the follower started
were replayed, later writes followed, another bucket was not copied, a delete propagated, and a restarted follower resumed
from its checkpoint with equal MD5s.

Recovery objectives with the copy (learning profile; adds to 4.2a):

| Loss | RPO | RTO |
|---|---|---|
| `postgres-main` alone (backups intact) | unchanged: <= 15 min, about 5 min (4.2a) | unchanged: <= 20 min, measured under 1 min |
| The node holding `postgres-main` **and** the primary SeaweedFS (`worker-2` today) | WAL archive delay (<= `archive_timeout`, 5 min) plus follower lag (seconds; `tests/35` tolerates 300 s): **<= 15 min** stays the baseline | rebuild the primary SeaweedFS, copy the bucket back, then the 4.2a restore. **Not measured**; at today's size (~0.7 GB) expected to be minutes, inside the 20 min baseline but unproven |
| The node holding the copy | no loss (the primary is intact); the copy rebuilds from the metadata log on a new node | — |
| The whole cluster, or a deliberate delete of backups | **not covered** (deletes propagate; option (c) or object versioning would be needed) | — |

Verification:

- `tests/test_seaweedfs_backup_copy.py` (in `make validate`, render only): placement terms, the exact follower command,
  shared init containers, NetworkPolicy ports, hardening, `enabled: false` renders nothing, a bad path fails the render.
- `tests/35-postgres-backup-copy-verify.sh` (live, read-only, in `tests/run-all.sh`; skips when disabled): both workloads
  ready; the copy is on a different node than the primary SeaweedFS and `postgres-main` and not on the control plane;
  every object older than `COPY_LAG_MAX_SECONDS` (300) on the primary exists on the copy with the same size and MD5
  (freshness); the largest file of the oldest base backup streams with an identical MD5 from both (restorability of the
  bytes). The walker and the MD5 step were rehearsed read-only against the live primary on 2026-12-01; the copy itself is
  not live until this change is synced.

Restore from the copy (procedure, **not exercised**, follow-up T10):

1. Keep `seaweedfs.backupCopy.enabled: true` (disabling it removes the follower, the only pod the copy admits).
   **If the primary is only partly alive** (its filer still answers), stop the follower first
   (`kubectl -n storage scale deploy/seaweedfs-backup-sync --replicas=0`, and pause ArgoCD auto-sync on `beluga-root` and then
   `beluga-data` so it is not scaled back; with only `beluga-data` paused, `beluga-root` selfHeal restores its
   auto-sync, see the [network-policy runbooks](runbooks/database-network-policy.md) for the commands): deletes propagate, so deleting and recreating the bucket on the old primary, or any
   cleanup there, would wipe the copy.
2. If the old primary's node is dead, delete its `local-path` PVC first (`kubectl -n storage delete pvc
   seaweedfs-data-seaweedfs-0 --wait=false`, since the delete otherwise blocks on the pvc-protection finalizer, then the
   `seaweedfs-0` pod, whether it shows Terminating, Running or Unknown. No kubelet on a dead node confirms the delete,
   so, after confirming the node is really down (otherwise two `seaweedfs-0` pods could run), use
   `kubectl -n storage delete pod seaweedfs-0 --force --grace-period=0`; the PVC stays Terminating until that pod is
   gone): the PV is bound to the dead node, so the StatefulSet cannot start anywhere else until the claim is gone. The StatefulSet controller then recreates
   the primary on a surviving node (with or without auto-sync). The `postgres-backup-bucket` Sync hook (02a) recreates
   the empty bucket only when ArgoCD runs a sync, so run `argocd app sync beluga-data`. If step 1 paused auto-sync,
   that sync also brings the follower back to 1 replica; step 3 needs that pod anyway, so the forward follower runs
   during the copy-back. A fresh primary has no delete events to replay, but this is not exercised (T10).
3. Copy back from the follower pod with the roles reversed, until the `tests/35` comparison passes, then stop it:
   `kubectl -n storage exec deploy/seaweedfs-backup-sync -c filer-sync -- weed filer.sync -isActivePassive
   -a=seaweedfs-backup-copy:8888 -b=seaweedfs-admin:8888 -a.path=/buckets/beluga-postgres-backups
   -b.path=/buckets/beluga-postgres-backups -a.filerProxy -b.filerProxy`. Whether the running forward follower then
   re-sends these objects to the copy (harmless, same content) is not verified.
4. Recover `postgres-main` from the primary object store as in `tests/34` (`bootstrap.recovery`).
5. If step 1 paused auto-sync, re-enable it on `beluga-data` and then `beluga-root` (commands in the runbook linked in
   step 1).

Not covered here: off-cluster copies and deletion protection (above); a read-only S3 identity (T9, unchanged: the follower
needs none); `manager-db` backups (T8): when they exist, or when the Barman Cloud Plugin migration (T3) changes the bucket
or path, `seaweedfs.backupCopy.path` must follow (manager-db: done by D-BCP-4, see 2.6). A single-node cluster (Colima) cannot place the copy and must set
`seaweedfs.backupCopy.enabled: false`.

### 2.6 Update 2026-12-01/03: Barman Cloud Plugin, manager-db and postgres-main backups (D-BCP-1..6)

The owner approved the recommended options on 2026-12-01. The repository now installs the CloudNativePG Barman Cloud
Plugin v0.16.0 with the bootstrap (D-BCP-1) and backs up `manager-db` through it into its own bucket
`beluga-manager-db-backups` with its own bucket-scoped identity, daily at 02:30, 30-day retention, WAL archiving
(D-BCP-2; addresses U6 once synced). `postgres-main` stays on in-tree Barman Cloud for now; its migration is a separate
change with the procedure in [runbooks/cnpg-barman-cloud-plugin.md](runbooks/cnpg-barman-cloud-plugin.md) (D-BCP-3).
Evidence so far is static and render tests plus a server-side dry run against the live API; nothing is synced, so U6
stays true on the live cluster until the post-merge checks in the runbook pass.

D-BCP-4: the off-node copy (2.5) also follows `/buckets/beluga-manager-db-backups`. `weed filer.sync` in 4.41 takes one
`-a.path`/`-b.path` per process and keys its checkpoint by path, so the follower pod gets a second container
(`filer-sync-beluga-manager-db-backups`, values `seaweedfs.backupCopy.extraPaths`) with the same flags, policies and
one-writer guarantee. `tests/35` compares every followed bucket; an extra bucket with no backup yet is reported and
skipped. The D-BCP-3 migration keeps postgres-main's bucket, so `seaweedfs.backupCopy.path` does not change with it.

Live since 2026-12-02 (read 2026-12-03): manager-db shows `ContinuousArchiving=True` and `LastBackupSucceeded=True`, its
first plugin Backup completed at 14:05:08Z (ObjectStore recovery window starts there), so U6 is resolved; the follower
runs both containers.

D-BCP-3 (2026-12-03, owner approved; **repository only, not yet live**): `postgres-main` now backs up through the
plugin as well. The chart declares ObjectStore `database/postgres-main-backups` with the former in-tree
configuration field for field (same bucket, endpoint, credential Secret, gzip, retention 30d) and the Cluster lists the
plugin as WAL archiver with `serverName: postgres-main`, the name in-tree used implicitly, so the existing base backups
and WAL archive stay one catalogue; `spec.backup` is gone and the ScheduledBackup uses `method: plugin`. The sync
restarts postgres-main once (sidecar injection; estimated 30 s to 4 min of refused connections, not measured); WAL
written meanwhile waits in `pg_wal` and is archived to the same place, so there is no hole. Alerts keep working
(`cnpg_collector_pg_wal*` come from the instance manager; live on manager-db). D-BCP-6: `tests/34` now restores from a
plugin ObjectStore (and still from in-tree, for a rollback) and takes `RESTORE_SOURCE=platform-system/manager-db`,
which closes the drill half of T8 once run. Evidence: render and unit tests, `check-postgres-backup-config.py`, and a
server-side dry run (`--field-manager=argocd-controller`) of the Cluster, ObjectStore and ScheduledBackup and of the
drill's generated objects against the live API; the CNPG deprecation warning appears for the old manifest and not
for the new one. Disruption, post-merge checks and rollback:
[runbooks/cnpg-barman-cloud-plugin.md](runbooks/cnpg-barman-cloud-plugin.md#d-bcp-3-postgres-main-migration-implemented-not-yet-live).

Live since 2026-12-03 (#536, #538): the sync restarted postgres-main once (about 3 min 40 s including a 35 s sidecar
image pull); the WAL archive stayed continuous across the switch, an on-demand plugin Backup completed and the
ObjectStore recovery window for `postgres-main` spans the old in-tree base backups and the new one (one catalogue).
`RESTORE_DRILL=1 tests/34` passed on 2026-12-03 against both plugin ObjectStores, on `worker-3`:
`database/postgres-main` restored in 61 s (last archived WAL 136 s old at T0, 7 databases, `shop` data checks passed)
and `platform-system/manager-db` restored in 62 s (schema and archive checks; it has no `shop` data). This closes the
drill half of T8. manager-db's last archived WAL was about 10 h old at T0. That reflects idleness, not exposure: with
`archive_timeout` 5 min (CNPG default, live) PostgreSQL switches and archives a segment within 5 min of any write, and
skips the switch only when nothing was written, so manager-db's RPO is the same 5-minute bound as postgres-main's.

---

## 3. Gaps against the acceptance criteria

| Criterion | Status | Gap |
|---|---|---|
| RPO/RTO documented | **Partly done (2026-12-01)** | learning-profile PostgreSQL baseline measured and recorded (4.2a); other tiers and the production profile still open |
| No unintended single-instance critical datastore in a production profile | **Open** | no production-style HA values exist; every datastore is one instance (2.1) |
| PostgreSQL failover demonstrated | **Open** | `instances: 1`; no failover possible |
| Kafka survives loss of an eligible broker | **Open** | 3 brokers but RF 1: any broker loss makes its partitions unavailable; brokers 0 and 2 shared a node on 2026-10-07 (L3), so one node loss removed two of three controllers/brokers. On 2026-12-19 the brokers were one per node, but nothing enforces it ([kafka-broker-loss](runbooks/kafka-broker-loss.md)) |
| Backup/restore from a clean cluster | **Partly done (2026-12-01)** | PostgreSQL restore from the object store demonstrated in the same cluster (U3); an off-node copy of the backups is in place (D-DR-2, 2.5; restore from it not exercised); a clean-cluster rebuild and an off-cluster target remain (`manager-db` backups, U6, live since 2026-12-02) |
| Repeatable recovery verification | **Done for PostgreSQL (2026-12-01)** | `tests/34-postgres-restore-verify.sh` (U3); other datastores open |

---

## 4. Proposal (all **Proposed**)

### 4.1 Two profiles

Keep the current layout as the **learning profile** (no HA, documented RPO "best effort"). Add a **production-style HA profile** as a Helm values layer (mechanism and file name follow the environment-profiles proposal). It must not be required on laptops.

### 4.2 RPO/RTO and availability options (**Owner decision**)

**No official recommendation** exists for numeric targets; they follow business need. Options by tier:

| Tier | Stores | Option A (learning) | Option B (HA profile) | Basis |
|---|---|---|---|---|
| T1 relational | PostgreSQL (shop, `beluga_meta`, Keycloak/Lakekeeper/Airflow/OpenFGA/Superset metadata) | RPO = last successful backup (daily), RTO = manual restore | RPO near WAL-archive interval, RTO = automated failover | CNPG states an out-of-the-box RPO <= 5 minutes with WAL archiving, even across regions [S1]; failover is immediate by default (`failoverDelay` 0) and may impact RTO/RPO [S2]. Both hold only after a base backup exists (L4) |
| T2 event log | Kafka | RPO = unreplicated data may be lost | RPO 0 for acknowledged writes (`acks=all`, RF 3, `min.insync.replicas` 2) | Kafka's documented durability pattern: RF 3, min ISR 2, `acks=all` [S3]; note [S3] is the Kafka **4.1** page while the deployed version is 4.3.2 ([`VERSIONS.md:28`](../VERSIONS.md#L28)), so confirm the text on the 4.3 page before adopting |
| T3 lake data | SeaweedFS (Iceberg files, backup target) | single copy | replicated volumes or an external S2 target | replication modes of the pinned SeaweedFS version were **not verified** in this lane |
| T4 processing state | Flink jobs | rebuild from Kafka offsets | Kubernetes HA + checkpoint/savepoint directory on durable storage | Flink: without HA a JobManager failure fails running programs; HA persists JobGraphs and completed checkpoints [S4] |
| T5 control/identity | ArgoCD, Keycloak, OpenLDAP, APISIX, Lakekeeper | restore from Git + DB | 2+ replicas where the component supports it | per-component support **not verified** |

### 4.2a Learning-profile PostgreSQL baseline (measured 2026-12-01, D-DR-1)

Following the D1 recommendation (Option A for the learning profile), the measured values become the baseline the restore
drill enforces. They are not a production commitment.

| Measure | Baseline | Enforced by | Basis |
|---|---|---|---|
| RPO (writes lost on a total primary loss, backups intact) | <= 15 min, expected about 5 min | `tests/34` fails when the source has writes newer than a last archived WAL older than `RPO_MAX_SECONDS` (900), or when archiving is more than one segment behind | `archive_timeout` 5 min; measured 144 s archive age (U4) |
| RTO (restore from the object store until the new cluster is healthy) | <= 20 min, measured under 1 min | `RESTORE_TIMEOUT_SECONDS` (1200) in `tests/34` | measured 41–51 s over 4 runs at 8–30 MB per database (U3); grows with data size and WAL since the last base backup |
| Detection and cut-over | not included | — | the drill restores into a new cluster; repointing clients is manual and unmeasured |

A production profile needs, at least: `instances: 3` with synchronous replication for failover (RTO in seconds, T5); a backup
target outside the primary's failure domain (D4, U5); backups for `manager-db` (U6); and the Barman Cloud Plugin before CNPG
1.31 (T3, U7).

### 4.3 HA profile content (what must change; none done here)

| Component | Proposed setting | Note |
|---|---|---|
| CNPG | `instances` 2 or 3, anti-affinity across nodes, backup target outside the failure domain | instance count: **no official recommendation** retrieved; owner chooses by cost |
| Kafka | RF 3 for offsets/transaction/default topics, transaction min ISR 2, `min.insync.replicas` 2; spread brokers across nodes (today two share `worker-3`); explicit `KafkaTopic` with RF | requires >= 3 brokers (present); controller-quorum arithmetic **not verified in official docs here** |
| SeaweedFS | replicated or multi-instance topology | needs a version-specific doc read first |
| Trino | enable the worker by default in this profile; coordinator single pod stays a known SPOF unless a second is verified | not verified |
| Flink | `high-availability.type` kubernetes and `high-availability.storageDir`; checkpoint directory on S2 [S4] | enables `last-state`/`savepoint` upgrades [S5] |
| Control plane | 3 server nodes (HA k3s) or accept SPOF | k3s HA mode **not verified here** |
| Storage | node-pinned `local-path` cannot survive node loss; replicated storage class or application-level replication | owner decision |

### 4.4 Backups and restore

1. Fix the failing backup first (T1); then verify a recoverability point.
2. Put the backup target outside the primary failure domain (second S3 endpoint or off-cluster), because today a SeaweedFS-node loss takes primary data and backups together (2.2).
3. Restore model: CNPG recovery creates a **new** cluster from `bootstrap.recovery`, optionally to a `targetTime` [S6]; it is not in-place.
4. Kubernetes resources: Git is the backup for declared state. Generated credentials are not in Git, so the DR design needs a secret-escrow or regeneration policy (**Owner decision**; ADR-0002 documents the random bootstrap generation).
5. Kafka/Iceberg data: backup approach not defined; decide whether Kafka is a replayable source (CDC re-snapshot) or needs MirrorMaker/backup.
6. DR runbook `docs/runbooks/disaster-recovery.md`: order = control plane, ArgoCD + secrets, CNPG restore, SeaweedFS, Kafka, Lakekeeper catalog, Flink resubmit, verification.

---

## 5. Verification and test ideas

| Test | Acceptance signal |
|---|---|
| Backup freshness probe (read-only) | exits non-zero when the last successful backup is missing or older than the chosen RPO: ObjectStore `status.serverRecoveryWindow.<server>.lastSuccessfulBackupTime` for plugin clusters (D-BCP-3; the Cluster field stays empty), Cluster `status.lastSuccessfulBackup` for in-tree |
| Restore drill `tests/34-postgres-restore-verify.sh` (lab, **implemented 2026-12-01**) | opt-in `RESTORE_DRILL=1`; recover into a scratch namespace from the object store; checks as in U3a; recovery point and restore time within the 4.2a baseline. Needs a worker node (not on single-node Colima) |
| PostgreSQL failover (HA profile) | delete the primary pod; a replica is promoted; measured outage recorded as RTO evidence |
| Kafka broker loss (HA profile) | stop one broker; produce and consume with `acks=all` still succeed |
| Flink JobManager loss (HA profile) | job resumes from the last checkpoint without resubmission |
| Clean-cluster DR | rebuild from Git plus restored credentials and the CNPG backup, then `tests/run-all.sh` |

Drills run on a rehearsal cluster only; none was run here.

---

## 6. Owner decisions remaining

| # | Decision | Recommendation (basis) |
|---|---|---|
| D1 | RPO/RTO per tier | Start with Option A for the learning profile and write Option B as the production target once D2 is set |
| D2 | Required availability (planned hours, single-site vs multi-site) | Single site first; no official numeric recommendation |
| D3 | PostgreSQL instance count (2 vs 3) | 3 gives a replica while one is rebuilt; confirm against capacity |
| D4 | Backup target location | **Decided 2026-12-01 (D-DR-2, 2.5):** a continuously followed copy on another node inside the cluster; an off-cluster target stays open |
| D5 | Credential escrow vs regeneration | Escrow the root credentials secret; regeneration breaks restored DB roles (inference, test in the drill) |
| D6 | Kafka as replayable source vs backed-up store | Replayable for CDC, back up only non-replayable topics |
| D7 | HA control plane | Defer; document as accepted risk |

---

## 7. Follow-up implementation tasks (ordered, small)

| # | Task | Acceptance test idea |
|---|---|---|
| T1 | Diagnose and fix the hanging CNPG backups and failing WAL archiving. Diagnosis order (read-only first): (1) does bucket `beluga-postgres-backups` exist and which S3 identity may create it; (2) is the `postgres-backup-s3-credential` Secret present and does its key pair match the `postgres-backup-service` identity (check presence and key names only, never read values); (3) network path: the `AccessDenied` reply shows the endpoint is reachable and answering, so this is unlikely the cause (the `database` namespace has no NetworkPolicy; `storage` has `default-deny-all`, `allow-cluster-dns` and `seaweedfs-data-plane-restrict`, effect not verified); (4) SeaweedFS S3 endpoint health and its identity configuration; (5) why a base backup hangs instead of failing | a `completed` Backup, `ContinuousArchiving=True` and a set `firstRecoverabilityPoint` — **met as of 2026-12-01 (U1)**; the October cause was not re-investigated |
| T2 | Read-only backup-freshness check in `scripts/ops/` | fails in the current state (L4) |
| T3 | Migrate from in-tree `barmanObjectStore`/`retentionPolicy`, deprecated since 1.26 [S1], to the Barman Cloud Plugin (or record an owner decision to stay), and update `check-postgres-backup-config.py` — **step 1 done in the repository** (plugin installed by the bootstrap, D-BCP-1); step 2, `postgres-main`, is **live since 2026-12-03** (D-BCP-3, #536; checker updated) | the static check and a restore drill pass with the new mechanism (**met 2026-12-03**: `RESTORE_DRILL=1 tests/34` from both plugin ObjectStores, 2.6) |
| T4 | Restore drill script (scratch namespace) — **done 2026-12-01** (`tests/34`, D-DR-1) | 4 of 4 live runs passed (U3) |
| T8 | Backups for `platform-system/manager-db` (U6) — **live since 2026-12-02** (D-BCP-2, plugin ObjectStore + ScheduledBackup) | a completed Backup (**met live 2026-12-02**) and the drill pointed at it: `tests/34` restores from a plugin ObjectStore (`RESTORE_SOURCE=platform-system/manager-db`, D-BCP-6), **passed live 2026-12-03** (62 s, 2.6) |
| T9 | Read-only S3 identity for the restore drill (U8) | the drill restores with it; a write attempt is denied |
| T10 | Restore drill from the off-node copy (2.5): copy back into a rebuilt primary SeaweedFS, then recover | `tests/35` passes reversed and `tests/34` restores; the time is recorded as the node-loss RTO |
| T5 | HA values layer for CNPG and Kafka (RF 3, min ISR 2, anti-affinity) | `helm template` renders; failover/broker-loss drills pass |
| T6 | Flink HA and checkpoint directory | JobManager deletion keeps the jobs |
| T7 | DR runbook and secrets decision (D5) | clean-cluster rebuild evidence |

---

## Sources

All accessed 2026-10-07.

| ID | Source |
|---|---|
| S1 | CloudNativePG 1.30 backup: https://cloudnative-pg.io/docs/1.30/backup |
| S2 | CloudNativePG 1.30 failover: https://cloudnative-pg.io/docs/1.30/failover |
| S3 | Apache Kafka 4.1 topic configs (`min.insync.replicas`): https://kafka.apache.org/41/configuration/topic-configs/ |
| S4 | Flink 1.20 HA overview: https://nightlies.apache.org/flink/flink-docs-release-1.20/docs/deployment/ha/overview/ |
| S5 | Flink Kubernetes Operator 1.15 job management: https://nightlies.apache.org/flink/flink-kubernetes-operator-docs-release-1.15/docs/custom-resource/job-management/ |
| S6 | CloudNativePG 1.30 recovery: https://cloudnative-pg.io/docs/1.30/recovery |
