# OpenSearch index on a PVC: rollout, reindex and rollback

> Version note (#757): the measurements in this runbook were taken on OpenMetadata 1.13.3 / OpenSearch 2.18.0. The 2.1.1 `openmetadata-ops.sh` still has `reindex` and `--force` (strings checked in the image jar), but this procedure was not re-measured on 2.1.1 / 3.10.1.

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
   - The old OpenSearch pod terminates and one new pod starts. Search is down for this window.
     In the lab run it was more than two minutes: the old pod was killed at 01:48:57Z and the new
     container started at 01:51:11Z, because the new pod landed on a node that had to pull the
     image (2m04s).
   - The `openmetadata-migration` Sync hook runs `migrate`, which creates missing indexes with
     their mappings. The hook and the OpenSearch Deployment are both in sync wave 0, so `migrate`
     can run against the old pod, or while OpenSearch is down. It retries
     (`restartPolicy: OnFailure`), but the indexes **may be absent** after the sync. In the lab
     run the first hook pod exhausted its retries (`BackoffLimitExceeded`) and the sync succeeded
     only on ArgoCD's own retry, with a second hook pod on another node. Since D-GOV-NODE-1 the hook cannot land on the
     control-plane node; see "Governance JVMs stay off the control-plane node".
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

4. Rebuild the documents from the database.
   - **Preferred: in the server (UI).** Sign in to `https://metadata.<baseDomain>` as an admin,
     open Settings → Applications → Search Indexing, and choose Run now. This uses the server JVM
     that is already running and starts no extra process. **This route was not exercised in the
     lab run**; the path is from the OpenMetadata UI, not from a measurement here.
   - **Fallback: CLI.** It starts an additional JVM on the node that runs the OpenMetadata pod.
     Check that node's memory first, and do not run the CLI while it is short:

     ```bash
     NODE=$(kubectl -n governance get pod -l app=openmetadata -o jsonpath='{.items[0].spec.nodeName}')
     echo "$NODE"; kubectl top node "$NODE"
     kubectl get events -A --field-selector reason=SystemOOM
     ```

     ```bash
     kubectl -n governance exec deploy/openmetadata -c openmetadata -- \
       env JAVA_TOOL_OPTIONS="-Xmx384m -XX:+UseSerialGC" \
       /opt/openmetadata/bootstrap/openmetadata-ops.sh reindex --force
     ```

     **This command completed once but overlapped node OOM kills; it is not shown safe.** In the
     lab run the pod was on `master-1` (5.25Gi memory, about 75% used at rest), which was already
     in System OOM from the rollout. Without the heap cap the command exited 137 and the server
     container was killed. With the cap it exited 0 ("Overall: 37/37 (100.0%) - Elapsed:
     1m 41s"), while the node kept killing other processes. See "Evidence and limits".

     `--force` matters: the 1.13.3 usage text describes it as "Force reindexing even if no index
     mapping changes are detected", so a plain `reindex` can be a no-op when `migrate` already
     created the mappings. `--recreate-indexes` is listed as deprecated with no effect.

   The reindex builds staged `<name>_rebuild_<timestamp>` indexes. In the lab run only the entity
   types that had documents had their rebuild index promoted (4 rebuild indexes carry the
   aliases, against 56 original ones). Empty types keep both the original index and an
   unpromoted rebuild index, which is why the index count rose from 62 to 134. Whether the
   reindex repairs absent indexes was not observed, because the indexes were already present at
   step 3. If step 5 still shows no indexes, trigger an ArgoCD sync of `beluga-data` so the
   `migrate` hook creates them against the running OpenSearch, then repeat step 4.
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

## Governance JVMs stay off the control-plane node (D-GOV-NODE-1)

In the lab rollout on 2026-11-30 the OpenMetadata server (2Gi memory limit) and the first
`openmetadata-migration` hook pod ran on `master-1`, the 5.25Gi control-plane node that also runs
workloads, and that node went into System OOM; see "Evidence and limits".

Since [issue #516](https://github.com/dasomel/beluga/issues/516) the OpenMetadata server, the
migration hook Job and OpenSearch carry a required node affinity
(`node-role.kubernetes.io/control-plane` `DoesNotExist`), switched by
`openmetadata.avoidControlPlane` (chart default `true`).

- **What it guarantees:** the scheduler cannot place these three pods on a node with the
  control-plane role label. A `preferred` rule was rejected because it only ranks nodes; the
  scheduler could still pick the control-plane node.
- **What it does not do:** it does not move other workloads off the control-plane node, and it does
  not cap what these JVMs use on a worker. A worker can still run out of memory; check
  `kubectl top node` before a CLI reindex as described in step 4.
- **Running pods:** the rule is `IgnoredDuringExecution`. A pod already on the control-plane node
  moves only when it is recreated; the sync that introduces the rule changes the pod templates, so
  both Deployments roll once.
- **OpenSearch volume:** the `local-path` volume pins OpenSearch to the node that holds it. If that
  node is the control-plane node, the pod stays Pending with the rule on; delete the PVC and
  reindex (see "Node loss"). In the lab the volume is on `worker-3`, so the rule and the volume agree.
- **Single-node clusters:** with no worker, all three pods stay Pending (`FailedScheduling`:
  node affinity). Set `openmetadata.avoidControlPlane: false` in a values file for such a cluster.
- **Not measured live:** a sync with the rule, and a migration hook plus reindex with no
  `SystemOOM` event. That is the acceptance check of issue #516.

## Evidence and limits

- **Static/render:** `tests/test_opensearch_pvc.py` (in `make validate`).
- **Live, non-mutating (Vagrant lab, 2026-11-30):** sizes above; image user `uid=1000 gid=1000`;
  a server-side dry-run of the rendered PVC and Deployment with ArgoCD's field manager was
  accepted; the `Recreate` variant was rejected as quoted above; `openmetadata-ops.sh` lists the
  `reindex` command with the `--force` option quoted in step 4, and the last
  `openmetadata-migration` log shows `migrate` updating index mappings.
- **Live rollout (Vagrant lab, 2026-11-30, after the #511 merge). The storage change worked; the
  rollout exhausted memory on `master-1`.**
  - **Result:** PVC `opensearch-data` is `Bound` (2Gi, `local-path`); the new pod runs on
    `worker-3` with the claim mounted; the data path reports the node filesystem (975G, 5% used),
    as expected for `local-path`.
  - **Root cause of the disruption:** memory exhaustion of `master-1`, where the OpenMetadata
    server and the first migration hook pod ran. The node logged 9 `SystemOOM` events from
    01:49:13Z to 02:02:40Z: victim `java` seven times, then `frr-k8s`, then `bgpd`.
  - **Timeline (UTC):**
    - 01:48:39–01:57:24 ArgoCD sync.
    - 01:48:57 old OpenSearch pod killed; 01:51:11 new container started (image pull 2m04s).
    - 01:49:01–01:56:00 the first hook pod, on `master-1`, started 7 times and ended
      `BackoffLimitExceeded` at 01:56:09. Its start times line up with the seven `java` kills, so
      the hook JVM was most likely the victim; its logs were not captured.
    - 01:56:37 ArgoCD's retry started a second hook pod on `worker-1`; it finished in about 26s.
    - 01:57:58 `frr-k8s` killed on `master-1`, before any reindex was started.
    - About 01:58 the uncapped `reindex --force` started; it exited 137 at about 01:59:36, when
      the OpenMetadata server container was OOMKilled (restart count 1).
    - About 02:00–02:02 the capped run (1m 41s by its own output; wall-clock start and end were
      not recorded). Node OOM kills at 02:00:59 and 02:02:40–46 **overlapped it**.
  - **Blast radius on `master-1`:** manager-web, clickstream-gen, shop-gen and alertmanager
    (exit 137, 01:58:34–35); the metallb-frr-k8s reloader (01:58:35), openfga (01:58:54),
    openmetadata (01:59:36) and metallb-speaker (02:00:59), all OOMKilled; the metallb-frr-k8s
    controller, frr, frr-metrics and frr-status containers (02:02:46).
  - **Elsewhere at about 02:02:** both cilium-operator replicas (exit 255), the Strimzi cluster
    operator and the CNPG controller (exit 1) restarted on other nodes, consistent with briefly
    losing the API server or a leader lease. `worker-3` was `NotReady` for a few seconds at
    01:58:41.
  - **State at about 02:25:** all four nodes Ready, no pod not-ready, `master-1` at 4053Mi (75%).
  - **Index and document counts:** 78 indexes / 77 documents before the change; 62 / 1 after the
    sync and before the reindex; 134 / 32 right after the capped reindex (user 18, tag 9,
    classification 2, team 1, metadata_service 1, plus one plugin document); 134 / 38 at 02:11
    (tag 13, classification 4). The counts drift as the server keeps writing.
- **Not established:**
  - Whether the capped CLI command is safe. It exited 0 once, on a node that was killing
    processes at the same time.
  - How much each JVM contributed. The node was in System OOM before the first reindex; the
    uncapped CLI JVM inside the 2Gi container is a contributor, not the established cause.
  - Why the document total after the reindex (32–38) differs from the total before the change
    (77). The earlier count may have included stale rebuild indexes or soft-deleted entities.
- **Not measured live:** the UI reindex route; search through the gateway UI after the reindex;
  a reindex against an OpenSearch with no indexes at all; the index surviving a later pod
  restart; every node-loss branch; the Kakao cluster.
