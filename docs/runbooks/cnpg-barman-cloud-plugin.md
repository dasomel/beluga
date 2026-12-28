# CNPG Barman Cloud Plugin: install, manager-db backups, postgres-main migration

English | [한국어](cnpg-barman-cloud-plugin-ko.md)

Applies to CNPG 1.30.2, the CloudNativePG Barman Cloud Plugin v0.16.0 and SeaweedFS 4.57 (pins in
[VERSIONS.md](../../VERSIONS.md)). Issue #5; owner approved the recommended options on 2026-12-01 and the
postgres-main migration (D-BCP-3) on 2026-12-03.

CNPG 1.30 deprecates its in-tree Barman Cloud support (`spec.backup.barmanObjectStore`,
`externalClusters[].barmanObjectStore`). The 1.30.0 admission warning said it is removed in 1.31.0; the
v1.30.2 release notes (#11725) move the removal to 1.32. The replacement is the
Barman Cloud Plugin (CNPG-I): an operator in `cnpg-system` plus a sidecar that CNPG injects into every
instance pod of a Cluster that uses it.

| ID | Decision | Status |
|---|---|---|
| D-BCP-1 | Install the plugin with the bootstrap, like the CNPG operator: SHA-256-locked upstream manifest, a kustomize overlay that pins the plugin and sidecar images by digest, bounds the plugin pod and prefers a non-control-plane node | implemented |
| D-BCP-2 | Back up `platform-system/manager-db` through the plugin, into its own bucket `beluga-manager-db-backups` with its own SeaweedFS identity `manager-db-backup-service` (Read/Write/List/Tagging on that bucket only); daily base backup at 02:30 (postgres-main is at 02:00), 30-day retention, WAL archiving | live (first plugin Backup completed 2026-12-02T14:05Z, `ContinuousArchiving=True`) |
| D-BCP-3 | Migrate `postgres-main` to the plugin in its own change: same destination, credentials, retention and server name, one atomic Cluster change, ObjectStore ordered first | implemented, not yet live |
| D-BCP-4 | Extend the off-node copy (D-DR-2) to `beluga-manager-db-backups`: a second `weed filer.sync` container in the `seaweedfs-backup-sync` pod (`seaweedfs.backupCopy.extraPaths`), because 4.41 takes one `-a.path`/`-b.path` per process; checkpoints are keyed by path, so the two followers are independent | live (both follower containers running, 2026-12-03) |
| D-BCP-5 | Spell out `enabled: true` on every `spec.plugins` entry: CNPG defaults it and the list is atomic, so leaving it out keeps ArgoCD OutOfSync | implemented (manager-db live, postgres-main with D-BCP-3) |
| D-BCP-6 | `tests/34` restores from the source as declared: a plugin source through a drill-namespace ObjectStore copy and `externalClusters[].plugin`, recovery point from `ObjectStore.status.serverRecoveryWindow`; in-tree still supported for a rollback; `RESTORE_SOURCE=platform-system/manager-db` drills manager-db (T8) | implemented, not run live |
| D-BCP-7 | The bootstrap's own `kubectl apply` leaves both ScheduledBackups out (`cnpg.scheduledBackup=false`, `managerDb.backup.scheduled=false`) and waits for `storage/job/postgres-backup-bucket`; ArgoCD then creates them, so the `immediate` first backup finds its bucket (#5) | implemented, not yet run on a clean install |

Why separate buckets, not one bucket with a prefix per cluster: SeaweedFS 4.41 can scope an action to an
object-key prefix, but bucket-level requests (an empty key, e.g. `ListObjects`, `HeadBucket`) do not match
a prefix rule, and barman needs them. A separate bucket keeps each backup credential unable to read or
delete the other cluster's backups.

Why postgres-main was migrated in a separate, later change (D-BCP-3): adding a plugin to a Cluster injects
the sidecar, so the instance pod restarts. postgres-main serves every platform database and the CDC slot, the restore
drill (`tests/34`) and `scripts/ci/check-postgres-backup-config.py` assume in-tree, and a change of the WAL
archiver must not leave a gap. Doing manager-db first proves the plugin, the network path and the sidecar
sizing on a 1 Gi audit database.

## Existing cluster: rollout order

The chart change needs two things that ArgoCD does not create. Do both **before** the merge reaches
ArgoCD (both are idempotent and safe to run before the merge):

```bash
kubectl --kubeconfig .kube/config config view --minify --flatten > /tmp/beluga-kubeconfig.yaml
export KUBECONFIG=/tmp/beluga-kubeconfig.yaml
# 1. Plugin + ObjectStore CRD in cnpg-system (checks CNPG >= 1.30 and cert-manager first)
bash scripts/gitops/install-barman-cloud-plugin.sh
# 2. Credentials: platform-system/manager-db-backup-s3-credential, plus the two new keys in
#    storage/seaweedfs-s3-credentials. Run where 01-argocd-bootstrap.sh normally runs (needs
#    platform-system/beluga-credentials); on Vagrant: vagrant ssh master-1, then sudo bash /vagrant/...
bash scripts/gitops/01-argocd-bootstrap.sh --manager-db-secrets-only
```

If the merge syncs first: the SeaweedFS init container cannot start (required `secretKeyRef` to the new
keys), and the `ObjectStore` is rejected as an unknown kind, so the beluga-platform sync fails. Running the
two steps afterwards recovers both; nothing is lost on postgres-main (its archiving does not depend on
either).

## What the sync changes

| Object | Effect |
|---|---|
| `storage/seaweedfs` (StatefulSet, the **primary**) | the identities ConfigMap and the `render-s3-identities` init container env change (two new `secretKeyRef`s), so the single primary SeaweedFS pod restarts (rolling, one replica). All S3 clients, including postgres-main WAL archiving, get errors for the restart (about a minute; measured restarts in this repository are not recorded) and retry; CNPG keeps unarchived WAL in `pg_wal` and archives it once S3 answers, so no WAL is lost |
| `storage/postgres-backup-bucket` (hook Job) | also creates `beluga-manager-db-backups` |
| `storage/seaweedfs-backup-sync` (Deployment, follower) | a second container is added, so the follower pod is replaced (`maxSurge: 0`: the old one stops first). The postgres-main follower resumes from its checkpoint in the copy's filer; the new manager-db follower has no checkpoint and replays the primary filer's metadata log (filtered to its path) from the log start. The copy StatefulSet `seaweedfs-backup-copy` is unchanged and does not restart |
| `storage/seaweedfs-data-plane-restrict` | one more ingress rule: `platform-system` pods `cnpg.io/cluster: manager-db`, S3 port 8333 only |
| `platform-system/manager-db` (Cluster) | `spec.plugins` added: CNPG rolls the single instance pod to inject the sidecar. The audit DB is unavailable for the restart; domain-api write routes return 503 meanwhile (D-MSSO-11e) |
| `platform-system/manager-db-backups` (ObjectStore), `manager-db-backup` (ScheduledBackup) | new; `immediate: true` takes the first base backup right away |
| `cnpg-system/barman-cloud` | already running from the pre-sync step |

Memory: the sidecar requests 128 Mi (limit 512 Mi) on the manager-db pod's node; the plugin pod requests
64 Mi (limit 512 Mi) and prefers a worker node. Neither is placed on the control-plane node by this change
(manager-db is on a worker; the plugin's preference keeps it off `master-1` unless nothing else fits). All
sizes are unmeasured.

## Post-merge live verification

Read-only, with the isolated kubeconfig:

```bash
kubectl -n cnpg-system get deploy barman-cloud -o wide
kubectl -n cnpg-system get pod -l app=barman-cloud -o wide          # node is not master-1
kubectl -n platform-system get pod manager-db-1 -o jsonpath='{.spec.initContainers[*].name} {.spec.containers[*].name}{"\n"}'
#   expect the plugin-barman-cloud sidecar next to postgres
kubectl -n platform-system get cluster manager-db -o jsonpath='{range .status.conditions[*]}{.type}={.status}{"\n"}{end}'
#   expect ContinuousArchiving=True
kubectl -n platform-system get backup -l cnpg.io/cluster=manager-db
#   expect the immediate backup in phase completed
kubectl -n platform-system get objectstore manager-db-backups -o jsonpath='{.status.serverRecoveryWindow}{"\n"}'
#   expect a firstRecoverabilityPoint for server manager-db
kubectl -n database get cluster postgres-main -o jsonpath='{range .status.conditions[*]}{.type}={.status}{"\n"}{end}'
#   postgres-main must still show ContinuousArchiving=True after the SeaweedFS restart
kubectl -n storage get pod -l app=seaweedfs-backup-sync -o jsonpath='{.items[0].spec.containers[*].name}{"\n"}'
#   filer-sync filer-sync-beluga-manager-db-backups
bash tests/35-postgres-backup-copy-verify.sh
#   both buckets compared; once the first manager-db backup is older than 300 s it is checked too
kubectl top nodes
```

Gateway and authentication are not touched by this change. A restore drill against manager-db is
`RESTORE_DRILL=1 RESTORE_SOURCE=platform-system/manager-db bash tests/34-postgres-restore-verify.sh` (D-BCP-6).

## D-BCP-3: postgres-main migration (implemented, not yet live)

Owner approved on 2026-12-03. It follows the plugin's own migration guide for v0.16.0
(`web/docs/migration.md` at tag v0.16.0): translate `spec.backup.barmanObjectStore` into an ObjectStore,
switch the Cluster in one atomic change, switch the ScheduledBackup, update the metrics.

### What the chart now declares

| Object | Before | After |
|---|---|---|
| `database/postgres-main-backups` (ObjectStore, wave -1) | — | `configuration` = the former `barmanObjectStore` field for field (`s3://beluga-postgres-backups/`, same endpoint, `postgres-backup-s3-credential`, `wal`/`data` gzip); `retentionPolicy: "30d"` moved here; no `serverName` (the plugin rejects it there); sidecar requests 50m CPU, 128 Mi memory, 64 Mi ephemeral; limits 512 Mi memory, 1 Gi ephemeral |
| `database/postgres-main` (Cluster, wave 0) | `spec.backup.barmanObjectStore` + `spec.backup.retentionPolicy` | no `spec.backup`; `spec.plugins: [{name: barman-cloud.cloudnative-pg.io, enabled: true, isWALArchiver: true, parameters: {barmanObjectName: postgres-main-backups, serverName: postgres-main}}]` |
| `database/postgres-main-backup` (ScheduledBackup) | `method: barmanObjectStore` | `method: plugin`, `pluginConfiguration: {name: barman-cloud.cloudnative-pg.io}`, `immediate: true` (only acts on a new ScheduledBackup) |

Why continuity holds: barman keys the catalogue by bucket and server name. In-tree wrote under
`s3://beluga-postgres-backups/postgres-main/` (server name defaults to the Cluster name); the plugin parameter
`serverName: postgres-main` writes to the same place, so the existing base backups and WAL stay one catalogue,
the timeline continues and the plugin's 30-day retention covers the in-tree backups as well. The plugin's
"WAL archive must be empty" check runs only when PGDATA holds `.check-empty-wal-archive` (created at
initdb or restore, removed after the first archived WAL); the live `postgres-main-1` has none (read on
2026-12-03), so the switch does not trip it. The CNPG admission warning ("Native support for Barman Cloud
backups and recovery is deprecated ... Found usage in: spec.backup.barmanObjectStore") appears on a server
dry run of the old manifest and not on the new one.

Not changed: the bucket, the SeaweedFS identity `postgres-backup-service` and its Secret, the off-node copy
path (`seaweedfs.backupCopy.path`, `tests/35`), the 02:00 schedule, the alert rules. No NetworkPolicy change is
needed: `database` has no NetworkPolicy (egress to S3 and the API server is open), and the sidecar runs in the
instance pod, so `seaweedfs-data-plane-restrict` already admits it through the `cnpg.io/cluster: postgres-main`
rule. The plugin pod in `cnpg-system` is reached by the CNPG operator, not by the instance pod (the sidecar
talks to the instance manager over a socket in the pod).

Alerts and metrics: `WalArchiveBacklog` and `PgWalDirectoryLarge` read `cnpg_collector_pg_wal_archive_status`
and `cnpg_collector_pg_wal`, which the instance manager computes from `pg_wal`; they do not depend on the
archiver. Live evidence: `manager-db`, already on the plugin, reports both (2026-12-03, `ready=0`,
`done=34`). The plugin renames only the backup metrics (`cnpg_collector_last_available_backup_timestamp`,
`..._last_failed_backup_timestamp`, `..._first_recoverability_point` become
`barman_cloud_cloudnative_pg_io_*`); no rule or scrape filter here uses them. The Cluster conditions
`ContinuousArchiving` and `LastBackupSucceeded` stay (manager-db shows both `True`), but the plugin leaves
`status.firstRecoverabilityPoint` and `status.lastSuccessfulBackup` of the Cluster empty: read
`ObjectStore.status.serverRecoveryWindow.<server>` instead. `tests/34` does so (D-BCP-6).

### Before the merge reaches ArgoCD

Read-only, with the isolated kubeconfig:

```bash
kubectl -n cnpg-system get deploy barman-cloud                                   # 1/1
kubectl -n platform-system get cluster manager-db -o jsonpath='{range .status.conditions[*]}{.type}={.status}{"\n"}{end}'
kubectl -n database get cluster postgres-main -o jsonpath='{range .status.conditions[*]}{.type}={.status}{"\n"}{end}'
kubectl -n database get backup -l cnpg.io/cluster=postgres-main                   # a recent completed one
kubectl -n database exec postgres-main-1 -c postgres -- ls -a /var/lib/postgresql/data/pgdata | grep -c check-empty-wal-archive   # 0
kubectl -n database exec postgres-main-1 -c postgres -- psql -AtXc "select archived_count, last_archived_wal, failed_count from pg_stat_archiver"
kubectl top nodes                                                                 # room for +128 Mi on the postgres-main node
```

Pick a window: avoid 02:00 UTC (the base backup) and the Iceberg maintenance runs. If the plugin
(and its CRD) is missing, the sync fails on the unknown kind `ObjectStore` before the Cluster changes, so
postgres-main keeps archiving in-tree; install it (`scripts/gitops/install-barman-cloud-plugin.sh`) and re-sync.

### Expected disruption

- **postgres-main restarts once.** Adding the plugin changes the pod (sidecar injection), and with one
  instance CNPG deletes and recreates the pod. Every platform database (shop, Airflow, Keycloak, Lakekeeper,
  OpenFGA, Superset, OpenMetadata) and the Debezium slot see one PostgreSQL restart. Estimate **about 30 s to
  4 min** of refused connections: the new pod became Ready 11 s after creation on 2026-12-02, scrape gaps
  around earlier restarts were at most 60 s; `worker-2` has not pulled the sidecar image yet (about 98 MiB,
  cached only on `worker-3`), which adds the pull time; the upper bound is `smartShutdownTimeout` (180 s,
  default): during the smart phase new connections are refused while pooled clients keep theirs, then CNPG
  forces a fast shutdown. Not measured for this change.
- **Archiving gap = the restart.** While the pod is down nothing is written, so no WAL is produced. WAL
  written before the shutdown that is not yet archived stays in `pg_wal` as `.ready` files on the PVC; the new
  sidecar archives them first, to the same place. No WAL is lost and the archive has no hole. Clients
  reconnect on their own; Debezium resumes from its slot.
- **First plugin base backup**: the next 02:00 UTC run (the ScheduledBackup already ran, so `immediate`
  does not fire on this cluster), or an on-demand one right after the switch (owner action):

  ```bash
  kubectl apply -f - <<'EOF'
  apiVersion: postgresql.cnpg.io/v1
  kind: Backup
  metadata:
    name: postgres-main-plugin-first
    namespace: database
  spec:
    cluster:
      name: postgres-main
    method: plugin
    pluginConfiguration:
      name: barman-cloud.cloudnative-pg.io
  EOF
  ```

  Until then the newest base backup is the last in-tree one; it stays valid because the WAL after it
  continues in the same catalogue.

### Post-merge live verification

```bash
kubectl -n argocd get application beluga-data -o jsonpath='{.status.sync.status} {.status.health.status}{"\n"}'
#   Synced Healthy, and it stays Synced (no D-BCP-5 loop)
kubectl -n database get pod postgres-main-1 -o jsonpath='{.spec.initContainers[*].name} {.spec.containers[*].name}{"\n"}'
#   plugin-barman-cloud next to postgres
kubectl -n database get cluster postgres-main -o jsonpath='{range .status.conditions[*]}{.type}={.status}{"\n"}{end}'
#   ContinuousArchiving=True
kubectl -n database exec postgres-main-1 -c postgres -- psql -AtXc "select archived_count, last_archived_wal, last_archived_time, failed_count from pg_stat_archiver"
#   failed_count does not grow (PostgreSQL 17 keeps these counters across a clean shutdown), and
#   last_archived_wal advances past the pre-merge value within 5 min (archive_timeout)
kubectl -n database get backup -l cnpg.io/cluster=postgres-main
#   after 02:00 (or the on-demand Backup): a method=plugin Backup in phase completed
kubectl -n database get objectstore postgres-main-backups -o jsonpath='{.status.serverRecoveryWindow.postgres-main}{"\n"}'
#   firstRecoverabilityPoint at or before the oldest in-tree base backup still inside 30 days (lineage kept)
kubectl -n database get scheduledbackup postgres-main-backup -o jsonpath='{.spec.method}{"\n"}'   # plugin
RESTORE_DRILL=1 bash tests/34-postgres-restore-verify.sh                      # plugin path, postgres-main
RESTORE_DRILL=1 RESTORE_SOURCE=platform-system/manager-db bash tests/34-postgres-restore-verify.sh   # T8
bash tests/35-postgres-backup-copy-verify.sh
kubectl -n database top pod postgres-main-1 --containers                     # sidecar usage; again during 02:00
```

### Rollback

Revert the commit. The Cluster gets `spec.backup.barmanObjectStore` back (same destination and server name),
CNPG removes the sidecar, so the pod restarts once more, and the in-tree archiver continues from `pg_wal`.
ArgoCD prunes the ObjectStore (the bucket and its objects stay). Backups the plugin took in between use the
same barman layout under the same server name and stay readable by in-tree recovery; `tests/34` follows the
in-tree source again. The empty-archive check does not run on rollback either (no marker file). Do not
re-introduce a different `serverName` on either path: that starts a second catalogue.

After this change is live and verified, the CNPG upgrade past 1.30 is no longer blocked by Barman Cloud
(the CNPG 1.30.0 admission warning said removal in 1.31.0; the plugin's v0.16.0 docs and the CNPG v1.30.2
release notes say 1.32).

## Escape hatches

- manager-db backups: `managerDb.backup.enabled: false` removes the plugin entry, the ObjectStore and the
  ScheduledBackup (manager-db rolls once more to drop the sidecar). The bucket and its objects stay.
  **Re-enabling** needs either a new destination (a different `destinationPath` in the ObjectStore or a
  different `serverName` in the Cluster's plugin parameters) or a cleared prefix: barman refuses to archive
  into a non-empty WAL archive, so with the old `s3://beluga-manager-db-backups/manager-db/` still populated,
  archiving stays failed (`ContinuousArchiving=False`). Clearing the prefix deletes those recovery points,
  and the delete also reaches the off-node copy (D-DR-2 follows deletes).
- Plugin: `kubectl -n cnpg-system delete deploy barman-cloud` stops it; Clusters that use it stop
  archiving (WAL accumulates in `pg_wal`) until it is back. The plugin is bootstrap-owned, so ArgoCD does
  not restore it; re-run `scripts/gitops/install-barman-cloud-plugin.sh`.
- Version bump: change `BARMAN_CLOUD_PLUGIN_VERSION`, the lock entry, both digests in the overlay, the
  generated sidecar Secret name in `sidecar-image.yaml` (it is generated per release) and the VERSIONS.md
  row; `tests/test_cnpg_barman_plugin.py` and `check-version-consistency.py` fail until they agree.
