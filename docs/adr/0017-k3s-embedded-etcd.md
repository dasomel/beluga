# ADR-0017: Embedded etcd as the k3s datastore

English | [한국어](0017-k3s-embedded-etcd-ko.md)

- Status: Accepted
- Date: 2026-12-28
- Owner: dasomel, issue #872 (owner decision 2026-12-28: measure on a rebuild, adopt if `master-1` has room)
- Change: one k3s server flag (`--cluster-init`) for new clusters; no new component, image or RBAC

## Context

The k3s default datastore is SQLite through kine, opened with `synchronous=NORMAL`. In WAL mode that stays consistent but
can lose the latest commits on a power loss. PostgreSQL, SeaweedFS and Kafka (since #869) keep what they acknowledged, so
after a power cut the API state can be older than the storage it points to. On 2026-12-27 this left a Flink HA ConfigMap
pointing at a deleted checkpoint and the JobManager crash-looped.

## Decision

- **D-CP-ETCD-1.** `scripts/cluster/02-k8s-init.sh` starts a new server with `--cluster-init`, so the API state is in embedded
  etcd, which syncs its log before it answers. There is still one server node: this is about durability, not availability.
- `K3S_DATASTORE=sqlite` in `configs/cluster.env` selects the old behaviour. The nodes read that file; a variable set for
  `make up` on the host does not reach them. Any other value stops the script.
- The script stops, before it installs anything, on a server that has a SQLite datastore and no etcd data.

## Measurements

Four-node Vagrant lab on VMware Fusion, k3s v1.36.7+k3s1, 2026-12-28. The probe patched one ConfigMap about 35 times per
second and logged every acknowledged write; `master-1` was then powered off hard (`vmrun stop hard`).

| | SQLite (before) | Embedded etcd (after) |
|---|---|---|
| Acknowledged writes lost, four power cuts of `master-1` | 51, 43, 25, 60 (the last 0.7 to 1.6 s) | 0, 0, 0, 0 |
| API write p50 / p95 / p99, median of 3 x 400 | 0.8 / 1.6 / 3.5 ms | 0.7 / 1.1 / 2.0 ms |
| API read p50 / p95, median of 3 x 400 | 1.4 / 2.4 ms | 1.4 / 2.2 ms |
| `k3s-server` RSS | 1588 MiB | 1749 MiB |
| `master-1` memory available | 1298 MiB | 1551 MiB |
| Disk written in 60 s (idle platform) | 1547 writes, 35 MB | 2103 writes, 15 MB |

With etcd, all four VMs were then powered off together three times, as in the 2026-12-27 incident. No acknowledged write was lost,
the HA guard could read the checkpoint handle of every job (3 of 3 each time, nothing repaired), and all three Flink jobs resumed
from those checkpoints. The JobManager reported them RUNNING 100 to 165 s after the cut; in the third run each job needed ten
restore attempts until the services it writes to were reachable. All three completed new checkpoints afterwards. The same test was not repeated on SQLite.

Limits of the comparison: the SQLite cluster had run for 9 hours and the etcd cluster for 25 minutes, so the memory and disk
rows are single samples of different ages. The latency is that of one sequential client. A `vmrun` power-off does not cut the
power of the host, so whether the host's disk keeps synced writes was not tested.

## Consequences

- About 160 MiB more memory for `k3s-server` on the tightest node. The kubelet reservation (D-NODE-RES-1) is unchanged.
- k3s takes a local etcd snapshot at 00:00 and 12:00 and keeps five ([k3s documentation](https://docs.k3s.io/cli/etcd-snapshot)).
  They are on the same disk and contain every Secret: they help against a bad change, not against losing `master-1`.
- etcd listens on TCP 2379 and 2380 of the node address (client certificates required by k3s) and on loopback 2379 to 2382.
- k3s documents no way back: it ignores the datastore flags once it finds etcd data on disk.

## Existing clusters

k3s documents that restarting a SQLite server with `--cluster-init` converts it. This repository did not test that; the lab was
rebuilt. In the k3s source the keys are copied after etcd has started, so an interrupted conversion may leave incomplete state
(read, not reproduced). `02-k8s-init.sh`, and so `make up`, therefore refuses to run on such a server until
`K3S_DATASTORE=sqlite` is set in `configs/cluster.env`. To move to etcd, rebuild the cluster, or convert it by hand with a copy
of `/var/lib/rancher/k3s/server` taken while k3s is stopped.

## Options considered

| Option | Result |
|---|---|
| Keep SQLite and rely on recovery (the Flink HA guard, #871) | Rejected: every power cut in the test lost writes, and other controllers see the state move back too |
| **Embedded etcd** | Chosen: documented by k3s, no loss measured, latency unchanged |
| SQLite with `synchronous=FULL` through `--datastore-endpoint` | Not measured: no k3s documentation for it was found, and it could break on an upgrade |
