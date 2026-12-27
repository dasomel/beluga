# Control-plane node loss (master-1)

English | [한국어](control-plane-loss-ko.md)

Part of the recovery scenarios of [issue #32](https://github.com/dasomel/beluga/issues/32); results go to
[dr-exercise-log](../dr-exercise-log.md). **Status: written from the install script and read-only reads on 2026-12-19;
the datastore rows and scenario A were updated on 2026-12-28 (#872). The loss of the disk (B) has not been exercised.** Every step says whether it was observed or is only a procedure.

## What the control plane is

Read on 2026-12-19, the datastore and snapshot rows on 2026-12-28 (the volume and pod rows predate that rebuild):

| Fact | Value | Source |
|---|---|---|
| Control-plane nodes | one, `master-1` (`192.168.77.10`, k3s v1.36.7+k3s1); three agents | `kubectl get nodes` |
| Datastore | k3s embedded **etcd** (`--cluster-init`) in `/var/lib/rancher/k3s/server/db/etcd`, one member, since the rebuild of 2026-12-28 ([ADR-0017](../adr/0017-k3s-embedded-etcd.md)). Clusters created before that, or with `K3S_DATASTORE=sqlite`, use SQLite (`server/db/state.db`) | `k3s.io/node-args` annotation, `ls` on `master-1` |
| Snapshots | k3s default schedule: 00:00 and 12:00, five kept, in `server/db/snapshots` on the **same disk**; nothing in the repository copies them off `master-1` | [k3s documentation](https://docs.k3s.io/cli/etcd-snapshot), search of `scripts/` and `gitops/` |
| What is in it | every Kubernetes object: Secrets (including `beluga-credentials`), PV and PVC objects, ArgoCD and its Applications, CRs | k3s design |
| Join token | `/var/lib/rancher/k3s/server/token`, copied to the host at `.kube/node-token` (gitignored) by `scripts/cluster/02-k8s-init.sh`; on Vagrant the script writes that file without restricting its mode (its `/vagrant` branch skips `umask 077`), so it is probably readable by other users of the host (mode not checked) | that script |
| Volumes on `master-1` | none: all 13 PVs are on worker-1 (6), worker-2 (2), worker-3 (5) | `kubectl get pv` |
| Pods on `master-1` | `trino-coordinator`, plus the Cilium, MetalLB DaemonSet pods | `kubectl get pods -A -o wide` |

So losing `master-1`'s disk loses the whole API state at once, with **no copy of it elsewhere**. The data volumes stay on the worker
disks, but nothing that describes them survives.

## Scenarios

| # | Failure | Status |
|---|---|---|
| A | `master-1` is down but its disk is intact (VM stopped, crash, reboot) | procedure; the host-reboot case is expected (the owner shuts the laptop), no dedicated measurement |
| B | `master-1`'s disk or VM is lost, workers intact | **not exercised** |
| C | `master-1` and workers lost (host loss) | see [gitops-state-recovery](gitops-state-recovery.md) scenario D |

## A. `master-1` down, disk intact

The workers keep running their pods while the API server is away (`trino-coordinator` runs on `master-1`, so Trino is down with it); nothing can be scheduled, changed or healed (ArgoCD
`selfHeal` and the controllers are down with it). Bring `master-1` back (`vagrant up master-1`); the etcd data is on its disk and
k3s resumes from it. Check `kubectl get nodes` and `kubectl -n argocd get applications`, then the tests that matter for what
ran in the meantime (`tests/02`, `tests/03`). On 2026-12-28 the API answered
17 to 21 s after a hard power-off and immediate start of `master-1`, with no acknowledged write lost (four runs, ADR-0017); the
time until every workload is Ready was not measured. On SQLite the last 0.7 to 1.6 s of writes were lost each time.

## B. `master-1`'s disk or VM lost

**Procedure only, not exercised.** Two facts decide the outcome and neither is verified:

1. A new `master-1` installed with `scripts/cluster/02-k8s-init.sh` starts with an **empty** datastore. Without
   a snapshot it has no Secrets, no PV or PVC objects and no ArgoCD. It generates a new cluster CA and a new join token, so
   the existing agents still hold the old CA, node password and agent state, so they no longer match: the workers must be reset
   and re-joined (on the new master the script overwrites `.kube/node-token` with the new token, which the worker join then reads;
   not tried).
2. The `local-path` data still sits in the workers' directories, but the PVs and PVCs that bind pods to it are gone. When
   ArgoCD recreates the workloads from Git, new PVCs get new directories; the old data is not picked up by itself. Whether it can
   be re-attached by hand (recreating the PV objects with the old paths) was not tried.

What this means in practice, inferred: a control-plane loss behaves like the loss of the whole cluster
([gitops-state-recovery](gitops-state-recovery.md) scenario D) with the data left behind on the workers' disks. The credentials
in `beluga-credentials` are gone too, so even re-attached volumes (PostgreSQL, the directory, SeaweedFS identities) would
face the password mismatch described there.

## What would change the picture (not implemented)

- Copying the etcd snapshots off `master-1`, together with the server token (`/var/lib/rancher/k3s/server/token`), would give a
  recovery point for the API state. Restoring one onto a new `master-1` (`k3s server --cluster-reset
  --cluster-reset-restore-path=<file> --token=<token>`) is a documented k3s procedure that was not tested here. The copy contains every Secret, so it needs the same protection as the credentials.
- Three server nodes would give an HA control plane, at a cost the 32 GB host most likely cannot carry (an estimate, not measured).

Both are owner decisions; this runbook only reports them.

## Open questions

- Neither the API state nor the join token and CA is copied off `master-1`. Whether the lab needs a recovery point for them is an
  owner decision with a secret-handling cost.
- A drill (delete `master-1`'s VM disk) destroys the cluster state of the shared lab and needs owner approval.
