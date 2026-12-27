# Orchestration namespace network policy

English | [한국어](orchestration-network-policy-ko.md)

Decisions: D-NP-ORCH-1 (namespace-wide default-deny for `orchestration` with explicit allows) and D-NP-ORCH-2
(the Airflow start installs its Python lock offline with `--no-index`), #125 T-011/T-015. Source:
[`07b-orchestration-network-policy.yaml`](../../gitops/charts/beluga-data/templates/07b-orchestration-network-policy.yaml).

Status: static and render-verified (`tests/test_orchestration_netpol.py`, `make validate`), plus a local
`--network none` run of the pinned Airflow image for the offline install. **Not yet applied or verified on a live
cluster**: run `tests/39-orchestration-netpol.sh` after the sync.

## What is allowed

`orchestration` runs one pod, `airflow-webserver` (label `app=airflow`; scheduler, dag-processor and
API server in one LocalExecutor pod; the triggerer is off by default). Everything not listed is dropped.

| Flow | Rule | Why |
|---|---|---|
| any pod -> `kube-system` `kube-dns` UDP/TCP 53 | `allow-cluster-dns` | name resolution (same rule as storage, lakehouse, governance) |
| `platform-system` `app=apisix` -> airflow 8080 | `airflow-ingress` | `airflow.<baseDomain>` gateway route; nothing else calls Airflow over the network |
| airflow -> `database` `postgres-main` 5432 | `airflow-egress` | metadata DB (`SQL_ALCHEMY_CONN`, migrations at start) |
| airflow -> `platform-system` `app=apisix` 443 | `airflow-egress` | Keycloak OIDC through `sso.<baseDomain>` (token, userinfo, discovery, JWKS); the name resolves to the gateway, so this is the same hairpin as `lakekeeper-egress` |
| airflow -> `storage` `app=seaweedfs` S3 port | `airflow-egress` (only with `airflow.remoteLogging.enabled`) | remote task logs; the storage side is `seaweedfs-data-plane-restrict` |
| airflow -> kube-apiserver 6443/443 | `CiliumNetworkPolicy` `airflow-kube-apiserver-egress` (`toEntities`) | KubernetesPodOperator task pods in `analytics` |

The CiliumNetworkPolicy is gated by `airflow.ciliumEntityEgress` (default `true`, same switch as beluga-platform
`observability.ciliumEntityEgress`). Set it to `false` only on a cluster without Cilium: the chart then renders no
Cilium CRD here, but the KubernetesPodOperator DAGs lose their API-server path and fail until a separate egress
path is designed (a plain `ipBlock` to 443/6443 is rejected by D-ALERT-14). `tests/39-orchestration-netpol.sh` requires the
CiliumNetworkPolicy and fails while the switch is `false`.

Not allowed on purpose: Keycloak's in-cluster service, Trino, Lakekeeper, OpenFGA, the internet and the package
index. The DAG task pods call Keycloak and Trino from `analytics`, not from this pod (label `app=airflow-trino-task`, allowed there by [the analytics policy](analytics-network-policy.md)). The kubelet readiness
probe comes from the node and is not affected.

Order: the allows are ArgoCD sync-wave -3, `default-deny-all` -2, the Airflow Deployment 0, so the allows exist
before the deny and the pod restarts under both.

## Diagnosing a dropped flow

Symptoms: a timeout (not a refused connection) from Airflow, the UI login loop failing at the token exchange,
`airflow db check` hanging, KubernetesPodOperator tasks failing to create or watch pods, or the pod failing to
start (for example the offline install reporting a missing distribution, see below).

1. Isolate the kubeconfig first (`AGENTS.md`), then confirm what is deployed:
   `kubectl -n orchestration get networkpolicy,ciliumnetworkpolicy`.
2. Watch drops from the Cilium agent on the node that runs the Airflow pod. Hubble is not installed (T-018), so
   use the agent's monitor:

   ```bash
   NODE="$(kubectl -n orchestration get pod -l app=airflow -o jsonpath='{.items[0].spec.nodeName}')"
   AGENT="$(kubectl -n kube-system get pod -l k8s-app=cilium --field-selector "spec.nodeName=${NODE}" -o name)"
   # Endpoint id of the Airflow pod, then only its drops:
   kubectl -n kube-system exec "${AGENT}" -c cilium-agent -- cilium-dbg endpoint list | grep orchestration
   kubectl -n kube-system exec "${AGENT}" -c cilium-agent -- cilium-dbg monitor --type drop --related-to <endpoint-id>
   ```

   A `Policy denied` line names the destination identity and port. On images that still ship the old name,
   `cilium monitor --type drop` is the same command.
3. Check the computed policy for the endpoint:
   `kubectl -n kube-system exec "${AGENT}" -c cilium-agent -- cilium-dbg endpoint get <endpoint-id> -o json`
   (look at `status.policy.realized`), or `cilium-dbg policy get` for the whole repository.
4. Fix forward by adding the missing allow to `07b-orchestration-network-policy.yaml` (with its evidence), commit,
   push and let ArgoCD sync. `kubectl apply`/`delete` of a policy is reverted by selfHeal.

### Offline install failure

With D-NP-ORCH-2 the start command runs the lock install with `--no-index`. If a lock change adds a package
that the pinned image does not already carry, the container exits at once with "No matching distribution
found". CI checks this on every run (`ci.yml` job `validate`, step "Airflow lock offline install"); run it
locally before merging a lock or image change:

```bash
make airflow-lock-offline   # scripts/ci/check-airflow-offline-install.sh: pinned airflow.image, --network none, user 50000
```

`AIRFLOW_IMAGE=<repo:tag@sha256:...>` tests a candidate image before `airflow.image` changes.

Options: move to an image that carries the package, or drop `--no-index` and add a `toFQDNs` allow for the
package index (as `shop-gen-egress` does), which the D5 preflight in `check-k8s-security-baseline.py` then requires.

## Rollback

Preferred: add the missing allow (above). Otherwise:

1. `git revert` the commit that added this policy, push, and let ArgoCD sync `beluga-data`
   (`prune: true` removes the five policies). Re-add `orchestration` to
   `scripts/ci/networkpolicy-baseline.yaml` and `ACCEPTED_BASELINE_NAMESPACES` in the same revert (the revert does
   this when it is the whole commit).
2. Break-glass if the sync itself is blocked: disable auto-sync on the parent `beluga-root` first, then on
   `beluga-data` (`argocd app set beluga-root --sync-policy none`, `argocd app set beluga-data --sync-policy none`;
   with only `beluga-data` disabled, `beluga-root` selfHeal restores its auto-sync from git). Then
   `kubectl -n orchestration delete networkpolicy,ciliumnetworkpolicy --all` (every policy, not only the deny: a pod selected by any remaining allow stays isolated in that direction, so deleting `default-deny-all` alone does not restore a missed flow; ArgoCD recreates the chart's policies on re-enable) and fix forward. Once the fix is in git, re-enable both
   (`argocd app set beluga-data --sync-policy automated --auto-prune --self-heal`, then the same for `beluga-root`)
   and check `argocd app get <app> -o json | jq '.spec.syncPolicy.automated'`. (The `kubectl patch` equivalent, verified live, and the field-manager cleanup afterwards are in the [GitOps break-glass runbook](gitops-break-glass.md).) A plain delete without disabling
   auto-sync is re-applied by selfHeal.

Policies select pods only: k3s, sshd and the API server stay reachable, so the cluster is always recoverable
with `kubectl`.

## Verification

- Static: `python3 tests/test_orchestration_netpol.py`, `python3 scripts/ci/check-networkpolicy-coverage.py`,
  `python3 scripts/ci/check-k8s-security-baseline.py`.
- Live: `BASE_DOMAIN=<baseDomain> bash tests/39-orchestration-netpol.sh` (default `local.beluga.internal`; warns when the live
  `airflow` ApisixRoute host differs; required flows from the Airflow pod, denied flows, gateway path),
  then `tests/27-dbt-medallion.sh`, `tests/28-iceberg-maintenance.sh` (KubernetesPodOperator end to end),
  `tests/38-airflow-remote-logging.sh` (S3) and `tests/22-sso-login-e2e.sh` (Airflow SSO login through the gateway).
