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
| Pod `fsGroup` | none | 1000, `OnRootMismatch` (the image runs as UID/GID 1000) |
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

The first sync starts OpenSearch on a **new, empty** volume. Search in OpenMetadata is empty until
step 4 completes. Entities, lineage and settings are in PostgreSQL and are not affected.

1. Merge and let ArgoCD sync `beluga-data`. Expect:
   - PVC `opensearch-data` created; it stays `Pending` until the pod is scheduled
     (`WaitForFirstConsumer`), then `Bound`.
   - The old OpenSearch pod terminates and one new pod starts. Search is down for this window
     (tens of seconds plus OpenSearch start-up).
   - The `openmetadata-migration` Sync hook runs `migrate`, which creates missing indexes with
     their mappings. It retries (`restartPolicy: OnFailure`) while OpenSearch restarts.
   - The OpenMetadata pod does not restart.
2. Check the volume and the pod:

   ```bash
   kubectl -n governance get pvc opensearch-data
   kubectl -n governance rollout status deploy/opensearch --timeout=300s
   kubectl -n governance get pod -l app=opensearch \
     -o jsonpath='{.items[0].spec.volumes[?(@.name=="opensearch-data")].persistentVolumeClaim.claimName}{"\n"}'
   ```

3. Check that the indexes exist (a count of zero documents is expected at this point):

   ```bash
   kubectl -n governance exec deploy/opensearch -c opensearch -- \
     curl -s 'localhost:9200/_cat/indices/*search_index*?h=index,docs.count' | sort | head
   ```

4. Rebuild the documents from the database. Either:
   - **CLI** (no UI token needed). It starts a second JVM inside the server container, which has a
     2Gi memory limit; run it when the server is idle:

     ```bash
     kubectl -n governance exec deploy/openmetadata -c openmetadata -- \
       /opt/openmetadata/bootstrap/openmetadata-ops.sh reindex
     ```

   - **UI**: sign in to `https://metadata.<baseDomain>` as an admin, open
     Settings → Applications → Search Indexing, and choose Run now.

   In OpenMetadata 1.13.3 `reindex` builds staged `<name>_rebuild_<timestamp>` indexes and moves
   the aliases, so it also repairs missing indexes or mappings.
5. Confirm documents are back and search works through the gateway:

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

`local-path` volumes are bound to one node. If that node is gone for good, the pod stays
`Pending`. Recover with an explicit, destructive step (the index is derived data):

```bash
kubectl -n governance scale deploy/opensearch --replicas=0   # ArgoCD self-heal restores 1
kubectl -n governance delete pvc opensearch-data
```

ArgoCD recreates the PVC on the next sync and the pod schedules on another node. Then run
steps 3–5 above. `Prune=false,Delete=false` only stops ArgoCD from deleting the PVC; it does not
block this manual delete.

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
  `reindex` command, and the last `openmetadata-migration` log shows `migrate` updating index
  mappings.
- **Not measured live:** the rollout itself, the `migrate` hook against an empty OpenSearch, a
  `reindex` run and its memory use in the server container, and the node-loss procedure.
