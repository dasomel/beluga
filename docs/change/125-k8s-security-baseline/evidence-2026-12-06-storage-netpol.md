# Evidence: #125 `storage` per-allow live probes, 2026-12-06

Linked Change Package: [`CHANGE.md`](CHANGE.md), tasks [`TASKS.md`](TASKS.md) (`T-011`, `T-021`). Follows the
`storage` gap recorded in [`evidence-2026-12-04-live-sweep.md`](evidence-2026-12-04-live-sweep.md).

- Environment: the Vagrant lab of the 2026-12-04 sweep (4 nodes, k3s `v1.36.6+k3s1`, Cilium `1.20.0`).
  `beluga-root`, `beluga-platform` and `beluga-data` were Synced/Healthy at `eafa47546aab32ced89ebec917ff7325b9b8029f`
  (main). The script was `tests/47-storage-netpol.sh` from the branch `chore/125-storage-netpol-probes`, not yet
  on main; it changes no chart or policy.
- Window: 2026-12-06 00:25:07-00:31:15 UTC, rc=0, 68 PASS lines, 0 SKIP.
- Access: isolated kubeconfig from the repository-local `.kube/config`. Writes: throwaway curl pods
  (`purpose=tmp-netpol-check`, Pod Security `restricted` fields) in `default`, `storage`, `streaming` and
  `lakehouse`, and the namespace `beluga-restore-drill` with two pods (it did not exist; created and deleted by
  the script, as `tests/34` does). No policy was applied or changed. After the run neither the namespace nor a
  `purpose=tmp-netpol-check` pod remained.
- Evidence grade: **live cluster**. Probes are TCP connects classified by curl's `%{num_connects}` (or bash
  `/dev/tcp` with in-pod timers where the image has no curl), as `tests/45`/`tests/46`: connected only with a
  completed handshake, blocked only on a timeout with no connection after a finished name lookup. No Hubble
  capture was taken in this run.

## Policies

Live in `storage` (and nothing else, no `CiliumNetworkPolicy`): `allow-cluster-dns`, `default-deny-all`
(since 2026-11-27T12:17:15Z), `postgres-backup-bucket-egress`, `seaweedfs-backup-copy-ingress`,
`seaweedfs-backup-sync-egress`, `seaweedfs-backup-sync-ingress`, `seaweedfs-backup-sync-metrics-ingress`,
`seaweedfs-data-plane-restrict`, `seaweedfs-flink-fsync-egress`, `seaweedfs-flink-fsync-ingress`,
`seaweedfs-restore-drill-ingress`. Sources: `gitops/charts/beluga-data/templates/01-seaweedfs.yaml`,
`01a-seaweedfs-flink-fsync.yaml`, `01b-seaweedfs-backup-copy.yaml`, `02a-postgres-backup-bucket.yaml`.

`seaweedfs-0`, `seaweedfs-backup-copy-0` and `seaweedfs-backup-sync-*` started after the deny (2026-12-03) and
are Ready; the Sync hook Jobs `postgres-backup-bucket` and `seaweedfs-flink-fsync` were created 2026-12-04 and
succeeded under it.

## Per-allow results

| Policy | Allowed (connected) | Denied (dropped) |
|---|---|---|
| `allow-cluster-dns` | unlabeled storage pod: cluster names resolve; CoreDNS pod 53/TCP | CoreDNS 9153; `1.1.1.1:53` |
| `default-deny-all` (egress) | — | unlabeled storage pod to S3 8333, master 9333, copy filer 8888, follower metrics 9327/9328, API 443, `1.1.1.1:443` |
| `default-deny-all` (ingress) | — | pod in `default` (no policies there) to `seaweedfs-0` 8333/8888/18888/9333/19333/8080/18080, `seaweedfs-backup-copy-0` 8888/18888, follower 9327/9328; a `default` pod labeled `app=trino` to 8333 (namespace selector enforced) |
| `seaweedfs-data-plane-restrict` | S3 8333 from Trino coordinator (and an HTTP 403 answer from the S3 gateway to an unsigned request), Flink JobManager, `postgres-main-1`, APISIX (also filer 8888), `manager-db-1`, Airflow; stand-ins for `flink-sql-submit`, `lakekeeper-bootstrap` and `lakekeeper` | `manager-db` and Airflow to filer 8888 (their own egress also allows only 8333, so these two show both sides together; the ingress side alone is the `default` row above). The other six clients' 8888 probes are in [Follow-up N1](#filer-8888-from-every-seaweedfs-data-plane-restrict-client-n1) |
| `postgres-backup-bucket-egress` | hook stand-in to S3 8333; signed `GET /beluga-postgres-backups?location` with the provisioner identity = 200 (data path, read-only) | filer 8888, master 9333, copy filer 8888, `1.1.1.1:443` |
| `seaweedfs-flink-fsync-egress`/`-ingress` | hook stand-in to `seaweedfs-admin` 9333, 19333, 8888, 18888; `GET :9333/cluster/status` = 200 | S3 8333, copy filer 8888, `1.1.1.1:443` |
| `seaweedfs-backup-sync-egress`/`-ingress`, `seaweedfs-backup-copy-ingress` | real follower to primary filer 8888/18888 and copy filer 8888/18888 | follower to S3 8333, master 9333, `1.1.1.1:443`; the two hook stand-ins to the copy filer |
| `seaweedfs-backup-sync-metrics-ingress` | real VictoriaMetrics pod reads `SeaweedFS_filerSync` series on 9327 and 9328; `min(up{job="seaweedfs-backup-sync"})` = 1 | unlabeled storage pod and `default` pod to 9327/9328 |
| `seaweedfs-restore-drill-ingress` | `beluga-restore-drill` pod `cnpg.io/cluster=restore-drill` to S3 8333 | same pod to filer 8888; a pod labeled `cnpg.io/cluster=restore-drill-other` to 8333 |

Stand-ins were used where the real source is a completed Job (the two hooks, `flink-sql-submit`,
`lakekeeper-bootstrap`) or has no shell (`lakekeeper` is distroless). Each carries only the selected label. The
`lakekeeper` stand-in's label is selected by the `lakekeeper` Service, so it ran with a readiness probe that always
fails, and the script checked it was not a ready endpoint before probing. The `seaweedfs-backup-sync` label is
also selected by a Service, so that path was probed from the real follower, not a stand-in.

## Notes

- The first attempt (00:20:24-00:24:01 UTC) stopped at the data-path step: a signed `HEAD
  /beluga-postgres-backups` returned 403. A manual re-check right after (same identity, same stand-in label)
  returned 200 for HEAD, GET, `GET ?location` and 409 `BucketAlreadyOwnedByYou` for PUT, so the request was
  switched to `GET ?location`, whose body names the S3 error on failure. The cause of that one 403 was not
  established. All network probes before it had passed. Follow-up investigation (read-only, 2026-12-06
  ~01:10 UTC, see below): cause still not found.
- Not covered: Hubble flow records for these probes, and the `governance` ingress denial from an unlisted
  caller (still unprobed, see the 2026-12-04 sweep).

## Follow-up (#594 review N1, N3), 2026-12-06

### Filer 8888 from every `seaweedfs-data-plane-restrict` client (N1)

`seaweedfs-data-plane-restrict` admits Trino, `flink-cluster`, `flink-sql-submit`, `lakekeeper`,
`lakekeeper-bootstrap`, `postgres-main`, storage itself and APISIX on both S3 8333 and the filer 8888, but the first
run probed 8888 only from APISIX. `tests/47` now probes 8888 from each of those clients. The expectations come from
the client namespaces' egress policies, read both from the chart sources and from the live objects (selector match
against the real pod labels): only APISIX's own egress lists 8888, so every other client is dropped on its
**egress** side, while the storage ingress side would admit it.

| Client (probe source) | 8888 expectation | Deciding policy (client namespace) |
|---|---|---|
| `analytics` Trino coordinator (real pod) | blocked | `trino-egress` (`08b-analytics-network-policy.yaml`): storage/seaweedfs 8333 only |
| `streaming` Flink JobManager (real pod) | blocked | `flink-cluster-egress` (`03b-streaming-network-policy.yaml`): 8333 only |
| `streaming` `flink-sql-submit` (stand-in) | blocked | `flink-sql-submit-egress` (`03b`): 8333 only |
| `lakehouse` `lakekeeper` (not-ready stand-in) | blocked | `lakekeeper-egress` (`04b-lakehouse-network-policy.yaml`): 8333 only |
| `lakehouse` `lakekeeper-bootstrap` (stand-in) | blocked | `lakekeeper-bootstrap-egress` (`04b`): 8333 only |
| `database` `postgres-main-1` (real pod) | blocked | `postgres-main-egress` (`02d-database-network-policy.yaml`): 8333 only |
| `platform-system` APISIX (real pod) | connected | `apisix-egress` (`beluga-platform` `platform-system-network-policy.yaml`): 8333 and 8888 |

Storage's own pods (the `podSelector: {}` peer) reach the filer through `seaweedfs-flink-fsync-egress` and
`seaweedfs-backup-sync-egress`, already probed (connected) in steps 7 and 8. No `CiliumClusterwideNetworkPolicy`
exists; the egress rules of the namespaced `CiliumNetworkPolicy` objects that select these pods allow only the
API server (`toEntities: kube-apiserver`), and `shop-gen-db-ingress`, which also selects `postgres-main`, is
ingress-only. No chart or policy changed.

Live run: 2026-12-06 01:13:35-01:20:16 UTC, rc=0, 74 PASS lines (the 68 of the first run plus the 6 new
blocked cases), 0 SKIP. Script: `tests/47-storage-netpol.sh` from the branch `chore/594-storage-probe-followups`
on main `ff3e2307413dc10b017535d65ca24f3ef6aeec82`, with `beluga-root`, `beluga-platform` and `beluga-data`
Synced/Healthy at that revision. `beluga-restore-drill` did not exist before the run (the script created and
deleted it); afterwards neither it nor a `purpose=tmp-netpol-check` pod remained. Evidence grade: live cluster.

### The one-off 403 at 00:20-00:24 UTC (N3)

Checked read-only, no credential printed:

- `seaweedfs-0` (single container `master-volume-s3`, `chrislusf/seaweedfs:4.41`) started 2026-12-03T14:29:08Z with
  0 restarts, so no restart or re-init happened in the window.
- The S3 identities are rendered once at pod start by the `render-s3-identities` init container into an emptyDir
  and passed as `-s3.config=/etc/seaweedfs/identities.json`; the filer holds no IAM store (`/etc` contains only
  `/etc/seaweedfs/filer.conf`, mtime 2026-12-04T05:46:15Z; no `/etc/iam`). The Secrets
  `postgres-backup-provisioner-credential` and `seaweedfs-s3-credentials` date from 2026-11-27 with no later
  managed-field update. The last `beluga-data` sync operation finished 2026-12-04T05:46:30Z. Nothing indicates an
  identity reload in the window.
- `kubectl logs --since-time=2026-12-06T00:10:00Z --timestamps` (glog times are UTC; the kubectl prefix is +09:00):
  00:17-00:28 UTC holds only S3 Put/Delete handlers for `beluga-lake` (Flink checkpoints, Iceberg metadata), the
  empty-folder cleaner, `master_client` "the cluster has 1 filer" and `filer.go:462 Context is done.` errors. The
  latter are background noise (about 300 per hour on 2026-12-05 14:00-21:00 UTC), not specific to the window. No
  line mentions auth, identities, `s3.configure`, a config reload, AccessDenied or a signature error, and no line
  mentions `beluga-postgres-backups` or a HEAD request. The later successful signed requests to that bucket
  (the 00:25 and 00:43 runs, and this follow-up run) are absent from the log too, so at the configured verbosity
  (no `-v` flag) these requests are not logged and the log cannot show why the one request was refused.
- Result: **cause not found**. The pod and identity configuration were stable, and the retry seconds later with the
  same identity returned 200. A per-request trace would need a higher SeaweedFS log verbosity (`-v`) during a
  reproduction; that was not done (it changes a live workload).

