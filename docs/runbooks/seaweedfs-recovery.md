# SeaweedFS recovery (object storage)

English | [한국어](seaweedfs-recovery-ko.md)

Part of the recovery scenarios of [issue #32](https://github.com/dasomel/beluga/issues/32); results go to
[dr-exercise-log](../dr-exercise-log.md). **Status: written from the chart and read-only live reads on 2026-12-19. No
SeaweedFS loss has been exercised.** The restore of the PostgreSQL backups from the off-node copy is a documented procedure
that was never run (follow-up T10 in [ha-dr-objectives](../ha-dr-objectives.md)). Every step says whether it was observed or
is only a procedure.

## What is stored and what is copied

Read live on 2026-12-19 (`weed shell`, `s3.bucket.list`, read-only):

| Bucket | Size | Holds | Copy on another node? |
|---|---|---|---|
| `beluga-lake` | about 200 MB | Iceberg table data and metadata, Flink checkpoints and HA state (`flink-system/`) | **no** |
| `beluga-postgres-backups` | about 89 MB | `postgres-main` base backups and WAL | yes, `seaweedfs-backup-sync` filer-sync container |
| `beluga-manager-db-backups` | about 14 MB | `manager-db` base backups and WAL | yes, the second filer-sync container |
| `airflow-logs` | about 46 KB | Airflow task logs | **no** |

| Component | Where (2026-12-19) |
|---|---|
| primary `storage/seaweedfs-0`, 5Gi `local-path` PVC | worker-3 |
| copy `storage/seaweedfs-backup-copy-0`, 5Gi `local-path` PVC | worker-1 |
| follower `storage/seaweedfs-backup-sync` | worker-2 |

Anti-affinity keeps the copy off the primary's node and off the `postgres-main` nodes. The primary and `postgres-main` may
share a node: the 2026-12-19 off-node check (`tests/35`) found them on worker-3.

## Scenarios

| # | Failure | Lost | Status |
|---|---|---|---|
| A | primary pod restarts, volume intact | nothing | the primary showed 0 restarts at a pod age of 21 h on 2026-12-19; the follower pod showed 10 (5 per filer-sync container, last state `Completed`, exit 0), so the follower restarts on its own; not a drill |
| B | primary volume or node lost | `beluga-lake` (no copy), and the primary copy of both backup buckets | **not exercised** |
| C | copy volume or node lost | the second copy only; the primary is untouched | **not exercised**; alert `BackupCopySyncStalled` |

## Check the state (read-only)

```bash
kubectl -n storage get pods -o wide                      # seaweedfs-0, seaweedfs-backup-copy-0 Ready, on different nodes
tests/35-postgres-backup-copy-verify.sh                  # the copy matches the primary (sizes and base-backup MD5)
```

`tests/35` passed on 2026-12-19; see the [dr-exercise-log](../dr-exercise-log.md) row.

## B. Primary volume or node lost

### The two backup buckets

Restore from the copy is the procedure in [ha-dr-objectives](../ha-dr-objectives.md) section 2.5 ("Restore from the copy",
**not exercised**, T10): stop the follower first if the primary's filer still answers, delete the dead `local-path` claim so
the StatefulSet can start elsewhere, let the `postgres-backup-bucket` hook recreate the empty bucket on a sync, copy back with
the roles of `weed filer.sync` reversed until `tests/35` agrees, then restore PostgreSQL with `tests/34` (measured 82 s
against a healthy primary on 2026-12-19). Deleting or recreating a bucket on a live primary while the follower runs also
deletes it on the copy. The `manager-db-backups` bucket is copied by its own container, but section 2.5 does **not** cover it: its step 3
reverses only `/buckets/beluga-postgres-backups`, its step 2 describes the bucket-recreation hook for that bucket only, and its
step 4 restores `postgres-main` only. Copying `manager-db-backups` back needs a second reversed `weed filer.sync` for that path,
and the restore needs `RESTORE_SOURCE=platform-system/manager-db`; neither was written down or run.

### `beluga-lake` (Iceberg data and Flink state)

There is no copy, so the data in the bucket is lost with the volume. What is rebuilt, from the repository and history:

| Data | Rebuilt from | Basis |
|---|---|---|
| `orders`, `customers` tables | PostgreSQL `shop` through CDC | in August 2026 (the chart comment says 2026-08-25, the [mistakes-log](../mistakes-log.md) row 2026-08-26) the Iceberg data of `orders`, `customers` and `events_enriched` was deleted by a restart of a pod that had no volume, and the log says it was recovered by restarting the CDC to Flink mirroring; the source database was untouched |
| `events_enriched` and other clickstream-derived tables | the log lists `events_enriched` as recovered by the same restart but does not say from what; inferred: Kafka, within its retention only | `events.clickstream` keeps 7 days; the generator is synthetic and not replayable beyond that |
| Flink checkpoints and HA handles (`flink-system/`) | not recoverable | the JobManager reads them on start; with missing handles it can crash-loop like [flink-ha-broken-checkpoint](flink-ha-broken-checkpoint.md) (inferred from that runbook, not observed for a full bucket loss) |

The same incident exposed a second problem: Lakekeeper's warehouse registration kept stale storage credentials (the
"skip if it exists" bootstrap Job did not refresh them) and its storage-credential update API kept answering Access Denied, so
the warehouse had to be deleted and recreated by the bootstrap Job. Expect the same after a bucket loss.

Unverified: how Lakekeeper (its metadata is in the `lakekeeper` PostgreSQL database and points at files that no longer
exist) and Trino behave after a bucket loss on the current versions, whether the tables must be dropped and recreated first, and
whether CDC re-snapshots into new tables without duplicates. Run `tests/02`, `tests/03` and `tests/07` after any rebuild.

## C. Copy volume or node lost

The primary keeps serving and the backups stay valid, but the second copy is gone and the next primary loss is
unprotected. Let the StatefulSet recreate `seaweedfs-backup-copy-0` on another eligible node (it needs a node that is not the
primary's, not a `postgres-main` node and not the control plane) and let the follower copy again from the primary; check with
`tests/35`. Not exercised, so the time to catch up is unknown.

## Open questions

- `beluga-lake` has no copy and no backup. Whether it should be copied (the same `extraPaths` mechanism would do it, at the
  cost of more follower containers and volume slots on the copy) or stays reproducible from its sources is an owner decision.
- A drill deletes the primary's data on the shared lab and needs owner approval.
