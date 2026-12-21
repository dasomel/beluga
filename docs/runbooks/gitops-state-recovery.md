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

## Symptoms and alerts

Two vmalert rules (D-ALERT-36, [monitoring coverage](../monitoring-alerting-coverage.md#argocd-application-alerts-2026-12-21-14))
watch every ArgoCD Application through `argocd_app_info` (job `argocd-application-controller`), without naming any, so the
Kakao Applications are covered too. Both are `warning` and link here.

| Alert | Fires when | First reading |
|---|---|---|
| `ArgoCDAppOutOfSync` | an Application is `OutOfSync` or `Unknown` for 30m | the cluster no longer matches Git, or ArgoCD cannot compare |
| `ArgoCDAppUnhealthy` | its health is `Degraded`, `Missing` or `Unknown` for 15m (`Progressing` and `Suspended` do not count) | a resource of the Application is failing or absent |

Read first, read-only:

```bash
kubectl -n argocd get applications.argoproj.io
kubectl -n argocd get application <name> -o jsonpath='{.status.sync.status} {.status.health.status} {.status.operationState.phase}{"\n"}{.status.conditions}{"\n"}'
kubectl -n argocd get application <name> -o jsonpath='{range .status.resources[*]}{.health.status} {.kind}/{.namespace}/{.name}{"\n"}{end}' | grep -E '^(Degraded|Missing|Unknown|Progressing) '
make drift-live
```

- **Expected during an authorised break-glass.** While auto-sync is paused ([break-glass runbook](gitops-break-glass.md)),
  `beluga-root` is `OutOfSync` because the live child Application no longer matches Git, and the paused child is too once
  the out-of-band change lands. A pause longer than 30m therefore fires `ArgoCDAppOutOfSync`; that is expected. Note the
  alert in the break-glass record and, if wanted, silence it in Alertmanager until the record's expiry. It resolves within
  a scrape after step 6 of that runbook (all Applications `Synced`). Without an open break-glass record, treat it as
  unauthorized drift or a failing sync.
- **`Unknown` sync** means ArgoCD could not compare: look for a `ComparisonError` in `.status.conditions`. The usual cause is
  the repo-server failing to reach `https://github.com/dasomel/beluga.git` (DNS or egress), not a change in the cluster.
- **`OutOfSync` with auto-sync on** means the sync keeps failing or retrying: read `.status.operationState.message`.
- **`Degraded`/`Missing`** name a resource in `.status.resources`; the component's own alert (for example the Flink or
  certificate alerts) usually says more and carries the critical severity. `Missing` after a sync usually means a failed
  or pruned apply.
- **ArgoCD itself down.** If the application controller is not running or not scraped, the `argocd_app_info` series
  disappear and **neither alert can fire** (there is deliberately no `absent()` rule). Only `ScrapeTargetDown`
  (`up{job="argocd-application-controller"} == 0` for 10m) covers it; continue with scenario B below.
- A deleted Application loses its series as well and raises no alert; compare `kubectl -n argocd get applications`
  with `gitops/apps/` (scenario B).

Evidence: static contracts and a read-only query of the live series on 2026-12-21 (labels as above; no episode in the
previous two days would have fired). The alerts were not seen firing.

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

Re-run the bootstrap the way `scripts/up.sh` runs it: `vagrant ssh master-1 -c "sudo ENABLE_OPENMETADATA=<same> TRINO_WORKER_ENABLED=<same> bash /vagrant/scripts/gitops/01-argocd-bootstrap.sh"`.
The two variables select the profile and the root Application path, so pass the values the cluster was built with (`beluga-root`
currently has path `gitops/apps`); wrong values would select another profile. By its code the credentials are created only if
`beluga-credentials` is missing, and `ensure_cred` only adds a key that is missing, so existing values are not regenerated. The
script does reapply every derived Secret (for example `seaweedfs-s3-credentials`) with `--dry-run=client -o yaml | kubectl apply`,
taking the values from `beluga-credentials`, and re-applies the ArgoCD manifests with `--force-conflicts`. The values should be
unchanged, but a reapply happens. ArgoCD then reconciles every chart from Git, and `selfHeal` reverts manual edits. Unverified: the
behaviour of the whole script against a live, populated cluster (only the empty-cluster run was observed). `tests/26` is static
evidence only (it runs with `KUBECONFIG=/dev/null` and checks that the bootstrap pre-render equals the Application render); it
cannot show that a re-run is safe. Check `kubectl -n argocd get applications` afterwards.

## C. `beluga-credentials` lost, cluster alive

**Do not run the bootstrap to "fix" it.** It would generate new random values for every key (`openssl rand`), while the data
that depends on the old ones keeps the old ones. In the chart, `beluga_admin` is created only by the `initdb` bootstrap
(`managed.roles` holds only `shop_generator`), so CNPG does not reconcile its password afterwards: the old password stays in
the database while the Secret and the workloads get a new one, which most likely locks them out (inferred from the chart, not
observed). Keycloak keeps its client secrets in its database (the Keycloak Jobs may rewrite them). SeaweedFS renders its S3
identities from the Secret at pod start, so clients holding stale keys fail until the Secrets and pods agree. Whether the
platform recovers by itself is **unverified**; treat it as a credential rotation of the whole platform and plan it with the owner. Read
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
