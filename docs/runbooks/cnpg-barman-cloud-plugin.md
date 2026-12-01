# CNPG Barman Cloud Plugin: install, manager-db backups, postgres-main migration

English | [한국어](cnpg-barman-cloud-plugin-ko.md)

Applies to CNPG 1.30.0, the CloudNativePG Barman Cloud Plugin v0.16.0 and SeaweedFS 4.41 (pins in
[VERSIONS.md](../../VERSIONS.md)). Issue #5; owner approved the recommended options on 2026-12-01.

CNPG 1.30 deprecates its in-tree Barman Cloud support (`spec.backup.barmanObjectStore`,
`externalClusters[].barmanObjectStore`) and warns that it is removed in 1.31.0. The replacement is the
Barman Cloud Plugin (CNPG-I): an operator in `cnpg-system` plus a sidecar that CNPG injects into every
instance pod of a Cluster that uses it.

| ID | Decision | Status |
|---|---|---|
| D-BCP-1 | Install the plugin with the bootstrap, like the CNPG operator: SHA-256-locked upstream manifest, a kustomize overlay that pins the plugin and sidecar images by digest, bounds the plugin pod and prefers a non-control-plane node | implemented |
| D-BCP-2 | Back up `platform-system/manager-db` through the plugin, into its own bucket `beluga-manager-db-backups` with its own SeaweedFS identity `manager-db-backup-service` (Read/Write/List/Tagging on that bucket only); daily base backup at 02:30 (postgres-main is at 02:00), 30-day retention, WAL archiving | implemented, not yet live |
| D-BCP-3 | Migrate `postgres-main` in a separate change, with the procedure below; until then it stays on in-tree Barman Cloud | procedure only |
| D-BCP-4 | Extend the off-node copy (D-DR-2) to `beluga-manager-db-backups`: a second `weed filer.sync` container in the `seaweedfs-backup-sync` pod (`seaweedfs.backupCopy.extraPaths`), because 4.41 takes one `-a.path`/`-b.path` per process; checkpoints are keyed by path, so the two followers are independent | implemented, not yet live |

Why separate buckets, not one bucket with a prefix per cluster: SeaweedFS 4.41 can scope an action to an
object-key prefix, but bucket-level requests (an empty key, e.g. `ListObjects`, `HeadBucket`) do not match
a prefix rule, and barman needs them. A separate bucket keeps each backup credential unable to read or
delete the other cluster's backups.

Why postgres-main is not migrated in the same change: adding a plugin to a Cluster injects the sidecar, so
the instance pod restarts. postgres-main serves every platform database and the CDC slot, the restore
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

Gateway and authentication are not touched by this change. A restore drill against manager-db is not
automated yet: `tests/34` reads only in-tree `barmanObjectStore` (see D-BCP-3 step 4).

## D-BCP-3: postgres-main migration procedure (not done)

Goal: same object store, same lineage, no WAL gap, restore drill still passing.

1. **Preconditions.** Plugin installed and healthy; manager-db backups verified (section above);
   postgres-main `ContinuousArchiving=True` and a recent completed Backup; no CNPG upgrade in the same
   change; a memory reading (`kubectl top nodes`) shows room on the postgres-main node for a 128 Mi sidecar.
2. **ObjectStore with the same destination.** Create `database/postgres-main-backups` (`barmancloud.cnpg.io/v1`)
   whose `configuration` is the current `spec.backup.barmanObjectStore` field for field: `destinationPath:
   s3://beluga-postgres-backups/`, the same `endpointURL`, `s3Credentials` from `postgres-backup-s3-credential`,
   `wal`/`data` gzip; move `retentionPolicy: "30d"` to `spec.retentionPolicy`. Do not set `serverName` in the
   ObjectStore. Same bucket and server name means barman sees the same catalogue: earlier base backups and
   WAL stay usable, the timeline continues.
3. **One atomic Cluster change** (one commit, one sync): remove `spec.backup.barmanObjectStore` and add
   `spec.plugins: [{name: barman-cloud.cloudnative-pg.io, isWALArchiver: true, parameters:
   {barmanObjectName: postgres-main-backups, serverName: postgres-main}}]`. Keep `spec.backup` absent rather
   than empty. Change ScheduledBackup `postgres-main-backup` to `method: plugin` with `pluginConfiguration:
   {name: barman-cloud.cloudnative-pg.io}`. CNPG rolls the instance pod to inject the sidecar; while the pod
   restarts, PostgreSQL keeps WAL in `pg_wal` and the new archiver ships it from where the old one stopped —
   the archive is continuous because the destination and server name are unchanged. Plan a short window:
   every platform database and the Debezium slot see one PostgreSQL restart.
4. **Restore drill.** In `tests/34`, read the source's plugin parameters instead of
   `spec.backup.barmanObjectStore`, and recover with `externalClusters: [{name: origin, plugin: {name:
   barman-cloud.cloudnative-pg.io, parameters: {barmanObjectName: <drill copy of the ObjectStore>,
   serverName: postgres-main}}}]` and `bootstrap.recovery.source: origin`. The drill namespace needs its own
   ObjectStore copy and credential copy (as today). Extend the drill to accept a source cluster argument so
   it can also target manager-db (T8 acceptance).
5. **Checks.** Update `scripts/ci/check-postgres-backup-config.py` (ObjectStore + plugin instead of
   `barmanObjectStore`), `check-seaweedfs-volume-limits.py` (retention now read from the ObjectStore) and
   `tests/test_cnpg_barman_plugin.py` (`PostgresMainUnchangedTest` inverts).
6. **Verification.** `ContinuousArchiving=True`, `pg_stat_archiver.failed_count` unchanged and
   `last_archived_wal` advancing across the restart; a new plugin Backup completes; the ObjectStore's
   recovery window starts at or before the last in-tree base backup (lineage kept); `RESTORE_DRILL=1
   tests/34-postgres-restore-verify.sh` passes; the CNPG admission warning about native Barman Cloud no
   longer appears.
7. **Rollback.** Revert the commit: the Cluster gets `barmanObjectStore` back (same destination), the pod
   rolls again and the in-tree archiver resumes from `pg_wal`. Backups taken by the plugin in between stay
   in the bucket and are readable by both mechanisms (same barman layout).

After step 6, the CNPG upgrade to 1.31 is no longer blocked by Barman Cloud.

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
