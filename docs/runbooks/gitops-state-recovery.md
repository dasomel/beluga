# GitOps state recovery (kubeconfig, ArgoCD, credentials)

English | [한국어](gitops-state-recovery-ko.md)

Part of the recovery scenarios of [issue #32](https://github.com/dasomel/beluga/issues/32); results go to
[dr-exercise-log](../dr-exercise-log.md). **Status: written from the scripts, the chart and read-only live reads on 2026-12-19.
No GitOps-state loss has been exercised.** The one path with evidence is the bootstrap on an empty cluster, which ran twice in
the whole-platform rebuild of 2026-12-18/19. Every step says whether it was observed or is only a procedure.

## What holds the state

| State | Where | In Git? | Survives losing the cluster? |
|---|---|---|---|
| Desired state (charts, values, Applications) | this repository; ArgoCD reads `https://github.com/dasomel/beluga.git` (`gitops/apps/*.yaml`) | yes | yes, if GitHub and the working copy survive |
| ArgoCD and the three Applications (`beluga-root`, `beluga-platform`, `beluga-data`, all `selfHeal: true`) | namespace `argocd`, created by `scripts/gitops/01-argocd-bootstrap.sh` | the Applications yes, the installation by script | rebuilt by the script |
| Platform credentials | Secret `beluga-credentials` in `platform-system` (47 keys on 2026-12-19: passwords, client secrets, S3 keys, signing keys) and the Secrets derived from it | **no** | **no** |
| Host kubeconfig | `.kube/config` in the working copy (gitignored), written by `scripts/kubeconfig.sh` from the k3s admin kubeconfig on `master-1` | no | regenerated from the cluster |
| Persistent data | `local-path` volumes on the VM disks of one host | no | **no**; the off-node copy of the PostgreSQL backups is on another node of the same cluster, so it does not survive losing the cluster or the host either |

Live on 2026-12-19: `beluga-root`, `beluga-platform` and `beluga-data` were `Synced` and `Healthy`.

## Scenarios

| # | Failure | Status |
|---|---|---|
| A | the host loses `.kube/config` (cluster alive) | procedure; not exercised |
| B | ArgoCD or its Applications are deleted or broken (cluster alive) | procedure; the bootstrap on an empty cluster ran twice in the 2026-12-18/19 rebuild, a re-run on a live cluster was not exercised |
| C | the Secret `beluga-credentials` is lost (cluster alive) | **not exercised**; do not improvise |
| D | the whole cluster or host is lost | rebuild from Git works (observed 2026-12-18/19); **all data and all credentials are lost**, because nothing is copied off the host |

## A. The host loses its kubeconfig

Run `bash scripts/kubeconfig.sh` from the working copy: it fetches `/etc/rancher/k3s/k3s.yaml` from `master-1` over
`vagrant ssh`, points it at the node IP and writes `.kube/config` (mode 600). This needs the Vagrant state of the VMs; if that
is gone too, copy the file from `master-1` by other means. On Colima the repository-local file does not point at the cluster:
see [colima-single-node](../colima-single-node.md). Then isolate it as `AGENTS.md` says
(`kubectl --kubeconfig .kube/config config view --minify --flatten > /tmp/beluga-kubeconfig.yaml`). Not exercised; the script is
the documented path.

## B. ArgoCD or its Applications lost, cluster alive

Do not delete anything first. Read what is left:

```bash
kubectl -n argocd get pods,applications.argoproj.io
kubectl -n platform-system get secret beluga-credentials -o name     # must still exist
```

Re-run `bash scripts/gitops/01-argocd-bootstrap.sh`. By its code the credentials are created only if `beluga-credentials` is
missing, and `ensure_cred` only adds a key that is missing, so existing values are not regenerated; the namespaces and
derived Secrets are applied with `--dry-run=client -o yaml | kubectl apply`. ArgoCD then reconciles every chart from Git, and
`selfHeal` reverts manual edits. Unverified: a re-run of the whole script against a live, populated cluster (only the empty-cluster
run was observed), including whether any step reapplies a Secret over a value the running workloads already use. Check
with `tests/26` (the bootstrap pre-render equals the Application render) and `kubectl -n argocd get applications`.

## C. `beluga-credentials` lost, cluster alive

**Do not run the bootstrap to "fix" it.** It would generate new random values for every key (`openssl rand`), while the data
that depends on the old ones keeps the old ones: the PostgreSQL role `beluga_admin` keeps its password inside the database,
Keycloak keeps its client secrets in its database, SeaweedFS keeps its data under identities rendered from the Secret. Whether
the workloads then reconcile (CNPG sets role passwords from Secrets, the Keycloak Jobs rewrite client secrets) or lock
themselves out is **unverified**; treat it as a credential rotation of the whole platform and plan it with the owner. Read
what remains first: the derived Secrets in each namespace (`iam`, `database`, `storage`, ...) still hold the old values and are
the only copy.

## D. The whole cluster or host is lost

Rebuild from Git with `make up` (observed 2026-12-18/19: two runs from a destroyed VM state; the first needed the corrective
changes of [dr-exercise-log](../dr-exercise-log.md) section 3). The new cluster gets new random credentials and **empty
volumes**: the PostgreSQL data, the Iceberg tables, the Kafka topics and the directory are gone, and the backups in
SeaweedFS went with the host. Restoring PostgreSQL from a backup that survived elsewhere would bring back role passwords
that differ from the regenerated `pg-password`; how CNPG's recovery bootstrap sets the owner password was not checked here.

## Open questions

- Nothing leaves the host: no copy of the backups, of `beluga-credentials` or of the volumes exists off the cluster
  ([ha-dr-objectives](../ha-dr-objectives.md) lists off-cluster copies as not covered). Whether the lab needs one, and what
  (an encrypted export of the credentials Secret is the smallest candidate), is an owner decision with a secret-handling
  cost, so it is only reported here.
- A drill of C or D destroys the shared lab's credentials or cluster and needs owner approval.
