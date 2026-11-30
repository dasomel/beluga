# OpenSearch index on a PVC: rollout, reindex and rollback

English | [한국어](opensearch-index-pvc-ko.md)

## Scope

This runbook covers `Deployment/governance/opensearch` (full profile, the search engine behind
OpenMetadata) after decision **D-ES-OS-1** ([issue #408](https://github.com/dasomel/beluga/issues/408)).
The search index used to live on a 2Gi `emptyDir`. Every eviction, reschedule or node replacement
emptied it, and search stayed empty until someone reindexed. The index now lives on the
`governance/opensearch-data` PersistentVolumeClaim.

The index is **derived data**. OpenMetadata's PostgreSQL database (`postgres-main`, database
`openmetadata`) is the source, and the index can always be rebuilt from it. It is not backed up.

## What changed

| Item | Before | Now |
|---|---|---|
| Data volume | `emptyDir` 2Gi | PVC `opensearch-data`, 2Gi, `local-path`, ReadWriteOnce |
| PVC protection | n/a | `argocd.argoproj.io/sync-options: Prune=false,Delete=false` |
| Workload kind | Deployment | Deployment (unchanged) |
| Rollout strategy | RollingUpdate 25%/25% (default) | RollingUpdate `maxSurge: 0`, `maxUnavailable: 1` |
| Pod `fsGroup` | none | 1000, `OnRootMismatch` (the image runs as UID/GID 1000). The kubelet does not apply it to `local-path` (hostPath) volumes, whose directory is created 0777; it is there for other provisioners |
| Container ephemeral limit | 4Gi | 2Gi (config 64Mi + logs 1Gi + tmp 512Mi + writable layer) |

Sizing, measured on the Vagrant lab on 2026-11-30: data directory 12.7MiB (indices 477KB),
logs 3.4MiB, tmp 64KiB. 2Gi keeps the previous budget. `local-path` does not enforce the size;
the volume shares the node's backing filesystem, so 2Gi is a declared reservation, not a quota.

Why a Deployment with a standalone PVC and not a StatefulSet: changing the kind would need the
existing Deployment deleted in a separate migration step, and one search node gains nothing from
`volumeClaimTemplates`.

Why not `strategy: Recreate`: the existing Deployment carries the defaulted `rollingUpdate` block,
and ArgoCD's server-side apply cannot switch the type in place. A server dry-run on 2026-11-30
returned `spec.strategy.rollingUpdate: Forbidden: may not be specified when strategy type is
'Recreate'`, also with `rollingUpdate: null`. `maxSurge: 0` takes the old pod down first, which
OpenSearch needs because its `node.lock` allows one process per data directory.

## First rollout on an existing cluster

This applies to **every existing cluster that renders the full profile**, the Kakao cluster
included, not only the Vagrant lab. The first sync starts OpenSearch on a **new, empty** volume.
Search in OpenMetadata is empty until step 4 completes. Entities, lineage and settings are in
PostgreSQL and are not affected.

Run step 4 promptly after the sync. The OpenMetadata server does not restart, and it keeps
writing entity changes to the search engine; while indexes are missing those writes fail or
create indexes without the proper mappings. The reindex in step 4 rebuilds them either way.

1. Merge and let ArgoCD sync `beluga-data`. Expect:
   - PVC `opensearch-data` created; it stays `Pending` until the pod is scheduled
     (`WaitForFirstConsumer`), then `Bound`.
   - The old OpenSearch pod terminates and one new pod starts. Search is down for this window
     (tens of seconds plus OpenSearch start-up).
   - The `openmetadata-migration` Sync hook runs `migrate`, which creates missing indexes with
     their mappings. The hook and the OpenSearch Deployment are both in sync wave 0, so `migrate`
     can run against the old pod, or while OpenSearch is down. It retries
     (`restartPolicy: OnFailure`), but the indexes **may be absent** after the sync.
   - The OpenMetadata pod does not restart.
2. Check the volume and the pod:

   ```bash
   kubectl -n governance get pvc opensearch-data
   kubectl -n governance rollout status deploy/opensearch --timeout=300s
   kubectl -n governance get pod -l app=opensearch \
     -o jsonpath='{.items[0].spec.volumes[?(@.name=="opensearch-data")].persistentVolumeClaim.claimName}{"\n"}'
   ```

3. Look at the indexes. Zero documents is expected at this point. An empty list (no indexes at
   all) is also possible, for the reason in step 1; continue to step 4 in both cases. In the lab
   rollout on 2026-11-30 the indexes were present here (62 indexes, 1 document), so `migrate` did
   create them on the empty OpenSearch in that run:

   ```bash
   kubectl -n governance exec deploy/opensearch -c opensearch -- \
     curl -s 'localhost:9200/_cat/indices/*search_index*?h=index,docs.count' | sort | head
   ```

4. Rebuild the documents from the database. Either:
   - **CLI** (no UI token needed). Cap the CLI's heap as shown:

     ```bash
     kubectl -n governance exec deploy/openmetadata -c openmetadata -- \
       env JAVA_TOOL_OPTIONS="-Xmx384m -XX:+UseSerialGC" \
       /opt/openmetadata/bootstrap/openmetadata-ops.sh reindex --force
     ```

     **Do not run it without the heap cap.** The CLI starts a second JVM inside the server
     container (2Gi memory limit, server heap `-Xmx1G`) with no heap limit of its own. On
     2026-11-30 the uncapped command exited 137 and the OpenMetadata server container was
     OOMKilled and restarted once; nothing was reindexed. With the cap above the same command
     exited 0 ("Overall: 37/37 (100.0%) - Elapsed: 1m 41s") and the server did not restart. A
     larger catalog may need a larger cap or the UI route; that has not been measured.

     `--force` matters: the 1.13.3 usage text describes it as "Force reindexing even if no index
     mapping changes are detected", so a plain `reindex` can be a no-op when `migrate` already
     created the mappings. `--recreate-indexes` is listed as deprecated with no effect.

   - **UI**: sign in to `https://metadata.<baseDomain>` as an admin, open
     Settings → Applications → Search Indexing, and choose Run now.

   The reindex builds staged `<name>_rebuild_<timestamp>` indexes with mappings and promotes
   them (confirmed in the lab run on 2026-11-30). On that basis it is expected to repair absent
   indexes too, but that case did not occur in the run, because the indexes were already present
   at step 3. If step 5 still shows no indexes, trigger an ArgoCD sync of `beluga-data` so
   the `migrate` hook creates them against the running OpenSearch, then repeat step 4.
5. Confirm documents are back and search works through the gateway. If every count is still
   zero, the reindex did nothing: check that `--force` was passed and read its output:

   ```bash
   kubectl -n governance exec deploy/opensearch -c opensearch -- \
     curl -s 'localhost:9200/_cat/indices/*search_index*?h=index,docs.count' | awk '$2>0'
   ```

   Then search for a known entity in the OpenMetadata UI.

On a fresh cluster there is nothing to migrate: the PVC is created with the first sync and
OpenMetadata fills the index as entities are created.

## Later restarts

A pod restart, eviction or reschedule on the same node keeps the index; no reindex is needed.
During a rollout the new pod can restart once or twice with `failed to obtain node locks` while
the old pod is still terminating. That clears by itself within the termination grace period.

## Node loss

`local-path` volumes are bound to one node. The pod can only run there, so it stays `Pending`
whenever that node cannot take it:

- **Node cordoned or drained:** the pod is `Pending` until the node is uncordoned. Nothing is
  lost; do not delete the PVC.
- **Node `NotReady` but still registered:** the old pod stays `Terminating`, and PVC protection
  keeps the PVC until that pod is gone. If the node will come back, wait. If it will not,
  force-delete the stuck pod first:

  ```bash
  kubectl -n governance delete pod -l app=opensearch --force --grace-period=0
  ```

- **Node gone for good:** delete the PVC. This is an explicit, destructive step; the index is
  derived data:

  ```bash
  kubectl -n governance delete pvc opensearch-data
  ```

  A `Pending` pod has not mounted the volume, so it should not block the deletion (not tested
  here). ArgoCD recreates the PVC on the next sync and the pod schedules on another node. Then
  run steps 3–5 above.

`Prune=false,Delete=false` only stops ArgoCD from deleting the PVC; it does not block a manual
delete.

## Rollback

1. Revert the change in Git (data volume back to `emptyDir` with `sizeLimit: 2Gi`, default
   strategy, 4Gi container limit) and let ArgoCD sync. The pod restarts on an empty `emptyDir`.
2. Run steps 3–5 to rebuild the index.
3. The PVC stays because of `Prune=false`. Delete it by hand once it is no longer wanted:
   `kubectl -n governance delete pvc opensearch-data`.

## Evidence and limits

- **Static/render:** `tests/test_opensearch_pvc.py` (in `make validate`).
- **Live, non-mutating (Vagrant lab, 2026-11-30):** sizes above; image user `uid=1000 gid=1000`;
  a server-side dry-run of the rendered PVC and Deployment with ArgoCD's field manager was
  accepted; the `Recreate` variant was rejected as quoted above; `openmetadata-ops.sh` lists the
  `reindex` command with the `--force` option quoted in step 4, and the last
  `openmetadata-migration` log shows `migrate` updating index mappings.
- **Live rollout (Vagrant lab, 2026-11-30, after the #511 merge):**
  - ArgoCD auto-synced the merge. PVC `opensearch-data` is `Bound` (2Gi, `local-path`), the new
    pod runs on `worker-3` with the claim mounted, the rollout succeeded and the
    `openmetadata-migration` hook completed.
  - Index and document counts: 78 indexes / 77 documents before; 62 / 1 after the sync and
    before the reindex; 134 / 32 after the reindex (user 18, tag 9, classification 2, team 1,
    metadata_service 1, plus one plugin document).
  - The uncapped `reindex --force` exited 137 and OOMKilled the server container
    (`lastState.terminated.reason=OOMKilled` at 2026-11-30T01:59:36Z, restart count 1). The
    capped command in step 4 exited 0 with no further restart.
  - The data path reports the node filesystem (975G, 5% used), as expected for `local-path`.
- **Not explained:** the document total after the reindex (32) differs from the total before
  the change (77). The cause was not established; the earlier count may have included stale
  rebuild indexes or soft-deleted entities.
- **Not measured live:** search through the gateway UI after the reindex; a reindex against an
  OpenSearch with no indexes at all; the index surviving a later pod restart; every node-loss
  branch; the Kakao cluster; the heap cap needed for a larger catalog.
