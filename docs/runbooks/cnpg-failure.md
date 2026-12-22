# CNPG (PostgreSQL) failure: `postgres-main` and `manager-db`

English | [한국어](cnpg-failure-ko.md)

For [issue #14](https://github.com/dasomel/beluga/issues/14). Applies to CNPG 1.30.2, PostgreSQL 18.7 and the Barman
Cloud Plugin v0.16.0 (pins in [VERSIONS.md](../../VERSIONS.md)).
**Status: written from the repository. This procedure as a whole has not been exercised on a live cluster.** Each
section has an Evidence line that says what past live evidence exists. Response targets, incident owners and on-call are
not decided (owner decisions D2-D5 in [monitoring coverage](../monitoring-alerting-coverage.md)).

## What runs

| | `postgres-main` | `manager-db` |
|---|---|---|
| Namespace / first pod | `database` / `postgres-main-1` | `platform-system` / `manager-db-1` |
| Instances | 1, no failover | 1, no failover |
| Memory limit / volume | 2Gi / 5Gi `local-path` | 512Mi / 1Gi `local-path` |
| Service | `postgres-main-rw.database.svc.cluster.local:5432` | `manager-db-rw.platform-system.svc.cluster.local:5432` |
| Databases | `shop`, `beluga_meta`, `lakekeeper`, `openfga`, `keycloak`, `openmetadata`, `superset` | `manager` |
| Base backup (UTC) / retention | daily 02:00 / 30d | daily 02:30 / 30d |
| ScheduledBackup | `postgres-main-backup` | `manager-db-backup` |
| ObjectStore / bucket | `postgres-main-backups` / `beluga-postgres-backups` | `manager-db-backups` / `beluga-manager-db-backups` |
| Backup Secret | `postgres-backup-s3-credential` | `manager-db-backup-s3-credential` |
| Declared in | `beluga-data` chart, `02-cnpg.yaml` | `beluga-platform` chart, `manager-db.yaml`, `manager-db-backup.yaml` |

The CNPG operator is `cnpg-system/cnpg-controller-manager`; the backup plugin is `cnpg-system/barman-cloud` plus a
`plugin-barman-cloud` sidecar in each instance pod. Both buckets are on the in-cluster SeaweedFS (`storage`), with a
followed off-node copy ([HA/DR objectives](../ha-dr-objectives.md) 2.5) that also follows deletes. A recreated instance
may have another number than `-1`; select pods with `-l cnpg.io/cluster=<name>`.

## What depends on it

- `postgres-main` down: Keycloak (so new SSO logins, including to Trino), Lakekeeper (the Iceberg catalog used by Trino
  and Flink) and its OpenFGA store, Airflow metadata, Superset, OpenMetadata, the shop source and the Debezium slot.
  Which symptom appears first is not measured.
- `manager-db` down: Manager (domain-api) write routes return 503, and the Manager alert intake cannot store alerts
  ([portal receiver](alertmanager-portal-receiver.md)). Do not rely on the portal to show alerts about this database.

## Alerts that exist, and what has none

Rules are in `gitops/charts/beluga-platform/files/observability/rules/`.

| Alert | What it tells you here |
|---|---|
| `WalArchiveBacklog` | more than 20 WAL files waiting for archiving for 15m: plugin, object store or credentials |
| `PgWalDirectoryLarge` | `pg_wal` above 2 GiB |
| `ReplicationSlotRetainedWALHigh`, `ReplicationSlotInactive` | a lagging or idle slot holds WAL; see [CDC slot WAL](cdc-slot-wal-retention.md) |
| `DataFilesystemLow`, `NodeRootFilesystemLow`, `KubeletPodEvictions`, `NodeMemoryLow` | node or volume pressure around the instance |
| `CNPGDatabaseDown` | critical: PostgreSQL reported down, or no series for the cluster (pod gone) for 10m |
| `CNPGBackupFailed` | warning: the last failed base backup is newer than the last completed one |
| `CNPGBackupStale` | critical: no completed base backup for 26h, held 1h (after the VM was off, the missed run should clear it first) |
| `CNPGBackupNeverSucceeded` | critical: no completed base backup at all, held 1h |
| `CNPGBackupMetricsMissing` | warning: database up, plugin backup series absent for 15m, so backup alerts cannot evaluate |
| `BackupCopySyncStalled` | the off-node copy is behind; says nothing about whether backups are made |
| `ScrapeTargetDown` | a discovered, `Running` CNPG pod fails its scrape |
| `ArgoCDAppUnhealthy`, `ArgoCDAppOutOfSync` | only if ArgoCD marks the Application so; not verified for a failed CNPG Cluster |

There is **no alert** for:

- `ContinuousArchiving=False` as such (only the backlog threshold);
- CNPG container restarts (`ContainerRestartingFrequently` does not include CNPG pods);
- failed logins or connection exhaustion.

## Diagnose first (read-only)

Run every command in this runbook in a shell that has the isolated kubeconfig
([AGENTS.md](../../AGENTS.md)); never use the shared current-context.

Set the isolated kubeconfig first:

```bash
kubectl --kubeconfig .kube/config config view --minify --flatten > /tmp/beluga-kubeconfig.yaml
export KUBECONFIG=/tmp/beluga-kubeconfig.yaml
```

Then pick **one** of the two clusters. For `postgres-main`:

```bash
NS=database
C=postgres-main
```

For `manager-db`:

```bash
NS=platform-system
C=manager-db
```

Confirm the choice, then look at the cluster, pod, volume and events:

```bash
echo "$NS/$C"
kubectl -n $NS get cluster.postgresql.cnpg.io $C -o jsonpath='{.status.phase}{"\n"}{range .status.conditions[*]}{.type}={.status} {.message}{"\n"}{end}'
kubectl -n $NS get pod -l cnpg.io/cluster=$C -o wide
kubectl -n $NS get pvc -l cnpg.io/cluster=$C
kubectl -n $NS describe pod -l cnpg.io/cluster=$C
kubectl -n $NS get events --sort-by=.lastTimestamp | tail -30
kubectl top nodes
kubectl -n $NS top pod -l cnpg.io/cluster=$C --containers
```

Logs:

```bash
kubectl -n $NS logs -l cnpg.io/cluster=$C -c postgres --tail=200
kubectl -n $NS logs -l cnpg.io/cluster=$C -c plugin-barman-cloud --tail=200
kubectl -n cnpg-system get deploy cnpg-controller-manager barman-cloud
kubectl -n cnpg-system logs deploy/cnpg-controller-manager --tail=100
```

Backups (listed without a label selector, so manual backups appear too):

```bash
kubectl -n $NS get scheduledbackup.postgresql.cnpg.io
kubectl -n $NS get backup.postgresql.cnpg.io
kubectl -n $NS get objectstore.barmancloud.cnpg.io $C-backups -o jsonpath='{.status.serverRecoveryWindow}{"\n"}'
```

Read the recovery window from the ObjectStore: with the plugin the Cluster's `firstRecoverabilityPoint` stays empty.
The backup alerts read the plugin's last completed and last failed times
([D-ALERT-37](../monitoring-alerting-coverage.md#cnpg-backup-and-database-alerts-2026-12-23-5); not yet verified live).
Check the Backup objects for a phase other than `completed`, including a backup that hangs, or one marked `failed`
after an instance-manager restart: neither updates the failed time, so they show only as `CNPGBackupStale`.

If the instance answers, short queries only (do not start heavy tools inside the pod; `manager-db` has a 512Mi limit and
`postgres-main` has been OOM-killed under load before):

```bash
P=$(kubectl -n $NS get pod -l cnpg.io/cluster=$C,cnpg.io/instanceRole=primary -o jsonpath='{.items[0].metadata.name}')
kubectl -n $NS exec $P -c postgres -- psql -U postgres -AtXc "select archived_count, last_archived_wal, last_archived_time, failed_count, last_failed_time from pg_stat_archiver"
kubectl -n $NS exec $P -c postgres -- psql -U postgres -AtXc "select slot_name, active, wal_status, pg_size_pretty(pg_wal_lsn_diff(pg_current_wal_lsn(), restart_lsn)) from pg_replication_slots"
kubectl -n $NS exec $P -c postgres -- psql -U postgres -AtXc "select pg_size_pretty(sum(size)) from pg_ls_waldir()"
```

Evidence: backup state, `ContinuousArchiving` and these archiver fields were read live on 2026-12-01/03
([HA/DR objectives](../ha-dr-objectives.md) 2.4, 2.6); the command set as written was not run.

## Recover by cause

`beluga-data` and `beluga-platform` have `selfHeal: true`: a manual change to an object declared in Git is reverted.
Lasting changes (resources, storage, backup settings) go through a commit and ArgoCD sync. To hold a manual change
during an incident, follow [GitOps break-glass](gitops-break-glass.md) first.

### A. Pod crashed, OOM-killed or stuck, volume intact

1. CNPG restarts or recreates the pod by itself. Check `describe pod` for `OOMKilled`, eviction or `Pending`.
2. `Pending` usually means the node that holds the `local-path` volume is down or full. Fix the node; do not delete the PVC.
3. If it is stuck and the operator is healthy, restarting the instance is **disruptive** (all clients disconnect) and
   needs owner approval: `kubectl -n $NS delete pod $P`. This keeps the PVC. A PDB blocks eviction-based node drain.
4. Recurring OOM: change the limit in Git. See the `postgres-main` memory notes in `02-cnpg.yaml`.

Evidence: a `postgres-main` OOM kill was observed on 2026-12-01 (D-PGMEM-1) and planned restarts on 2026-12-03
(about 3 min 40 s); a crash recovery drill has not been run.

### B. Volume or node filesystem full, WAL backlog

`local-path` does not enforce the declared size: the space is the node's filesystem, shared with other volumes.

1. **Never delete or move files in `pg_wal` by hand**, and do not run `pg_resetwal`. That destroys recoverability.
2. Find why WAL is kept: archiving failing (go to C), a lagging slot
   ([CDC slot WAL](cdc-slot-wal-retention.md); do not drop the slot without a reviewed recovery plan:
   losing the slot means a CDC re-snapshot), or real data growth.
3. Free unrelated space on the node or enlarge the node disk (operator action). Do not expect a larger `storage.size`
   to add disk space; that change is untested.

Evidence: the CDC WAL incident of 2026-11-12 is recorded in the CDC runbook; a full PostgreSQL volume was not exercised.

### C. Plugin, operator or object store down

While archiving fails, the database keeps serving and WAL accumulates in `pg_wal`, so this becomes B if left. The
recovery point stops advancing.

1. Object store: check `kubectl -n storage get pod` and follow [SeaweedFS recovery](seaweedfs-recovery.md). If the
   primary SeaweedFS is damaged, stop: the copy follows deletes, so do not clean up buckets.
2. Plugin: `kubectl -n cnpg-system get pod -l app=barman-cloud`. It is installed by the bootstrap, not ArgoCD. Reinstall
   (a cluster change, idempotent): `bash scripts/gitops/install-barman-cloud-plugin.sh`
   ([plugin runbook](cnpg-barman-cloud-plugin.md)).
3. Credentials: check only that the Secrets exist (`kubectl -n $NS get secret`); never print values.
4. Network: [database](database-network-policy.md) and [platform-system](platform-system-network-policy.md) policies.
5. Verify: `ContinuousArchiving=True`, the backlog falls, then take a backup if the last one is stale (writes to the cluster
   and the bucket):

   ```bash
   kubectl -n $NS create -f - <<EOF
   apiVersion: postgresql.cnpg.io/v1
   kind: Backup
   metadata:
     generateName: $C-manual-
     labels:
       cnpg.io/cluster: $C
   spec:
     cluster: {name: $C}
     method: plugin
     pluginConfiguration: {name: barman-cloud.cloudnative-pg.io}
   EOF
   ```

Evidence: an archiving failure (missing bucket) was diagnosed live in October 2026 (HA/DR objectives 2.2); plugin or
object-store outage recovery has not been exercised.

### D. Data corrupt, volume or cluster lost: restore

**Every step here needs owner approval.** There is **no written or exercised procedure for restoring over the live
cluster.** What is exercised is the drill: [`tests/34`](../../tests/34-postgres-restore-verify.sh) restores into a
throwaway namespace and deletes it. Evidence: passed live 2026-12-01, 2026-12-03 and 2026-12-19
([exercise log](../dr-exercise-log.md)); same cluster only, no point-in-time target, never from the off-node copy.

1. **Make a safe copy before anything destructive.**
   - Do not delete the Cluster, a PVC, a PV or anything in the backup buckets. The PV reclaim policy is `Delete`:
     deleting the PVC deletes the data.
   - If the instance still answers, dump each needed database to the operator host, one at a time, after checking memory
     headroom (`pg_dump` runs in the database pod; not exercised here). The file holds sensitive data: store it securely.

     Set the database name (`manager` for `manager-db`), dump it, and read the whole file back with a PostgreSQL 18 `pg_restore` on the operator host. Every command must print `0`; `pg_restore --list` alone does not detect a truncated data section:

     ```bash
     DB=shop
     ```

     ```bash
     kubectl -n ${NS:?} exec ${P:?} -c postgres -- pg_dump -U postgres -Fc ${DB:?} > ${DB:?}.dump
     echo $?
     pg_restore --list ${DB:?}.dump > /dev/null
     echo $?
     pg_restore -f /dev/null ${DB:?}.dump
     echo $?
     ```

     Roles and their passwords are **not** in a database dump. Save them separately (the file holds password hashes):

     ```bash
     kubectl -n ${NS:?} exec ${P:?} -c postgres -- pg_dumpall -U postgres --globals-only > globals.sql
     echo $?
     ```

   - If it does not answer, copy the volume directory from its node. Find node and path with
     `kubectl get pv <name> -o yaml`. Not exercised.
   - Note that retention (30d) keeps running: old backups age out while you investigate.
2. **Prove the backup restores** (creates and deletes a scratch cluster; needs a worker node with memory headroom):

   Drill for `postgres-main`:

   ```bash
   RESTORE_DRILL=1 bash tests/34-postgres-restore-verify.sh
   ```

   Drill for `manager-db`:

   ```bash
   RESTORE_DRILL=1 RESTORE_SOURCE=platform-system/manager-db bash tests/34-postgres-restore-verify.sh
   ```

   The script reads the running source primary. It refuses to start when the source is down, when
   `ContinuousArchiving` is not `True`, or when any worker node is above 80% memory (`MAX_NODE_MEM_PERCENT`).
3. If the primary object store is lost too, restore the buckets first: [HA/DR objectives](../ha-dr-objectives.md) 2.5
   "Restore from the copy" (not exercised; it covers only the `postgres-main` bucket).
4. **Restore for real (not written down; plan it with the owner).** CNPG recovery creates a new cluster from
   `bootstrap.recovery`; the drill's generated objects in `tests/34` are the only working example. Settle these first:
   - Pause auto-sync ([GitOps break-glass](gitops-break-glass.md)). If the Cluster is deleted while sync is on, ArgoCD
     recreates it from Git with `initdb`, which is an **empty** database.
   - The recovery declaration must end up in Git, or selfHeal fights it afterwards.
   - A new name means repointing every client of `*-rw`; reusing the name means deleting the old Cluster first, which
     destroys its volume.
   - Barman refuses to archive into a non-empty archive. A recovered cluster needs a decision on its new server name or
     destination before it can archive again.
   - Restored roles carry the backed-up passwords; they must still match the current credential Secrets.
5. **Afterwards** (not exercised): check the Debezium slot and publication ([CDC slot WAL](cdc-slot-wal-retention.md);
   a physical restore is not expected to bring replication slots), run `tests/02`, and check Keycloak logins and
   Lakekeeper/Trino reads. A catalog restored to an earlier time may not match newer Iceberg files in object storage.

## Escalate and record

Escalate to the repository owner for anything in D, any data loss, or a full disk. Record the incident in
[mistakes-log](../mistakes-log.md) and, for a restore or drill, in [dr-exercise-log](../dr-exercise-log.md).
