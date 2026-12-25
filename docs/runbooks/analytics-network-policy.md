# Analytics namespace network policy

English | [한국어](analytics-network-policy-ko.md)

Decisions: D-NP-ANA-1 (namespace-wide default-deny for `analytics` with explicit allows) and D-NP-ANA-2
(Superset's pod-start package install keeps reaching the package index through a Cilium `toFQDNs` allow),
#125 T-011/T-015. Source:
[`08b-analytics-network-policy.yaml`](../../gitops/charts/beluga-data/templates/08b-analytics-network-policy.yaml).

Status: static and render-verified (`tests/test_analytics_netpol.py`, `make validate`). **Not yet applied or
verified on a live cluster**: run `tests/40-analytics-netpol.sh` after the sync.

## Why analytics next

Of the five namespaces left in the baseline after `orchestration`, `analytics` has no operator-managed pods: every
pod is a chart Deployment/Job or an Airflow DAG task pod whose spec lives in this repository, so every flow can
be listed from source. `database` (CloudNativePG instance manager, operator and Barman plugin traffic, many
cross-namespace clients) and `streaming` (Strimzi and the Flink operator) are operator-driven; `iam` and
`platform-system` carry authentication and the gateway, where a missed flow cuts every user off. A missed flow
in `analytics` breaks queries and dashboards, while authentication, ingestion and storage keep running.

## What is allowed

| Pod (label) | Flow | Rule | Why |
|---|---|---|---|
| any | -> `kube-system` `kube-dns` UDP/TCP 53 | `allow-cluster-dns` | name resolution |
| Trino (`app=trino`) | `platform-system` `app=apisix` -> 8443 | `trino-ingress` | `trino.<baseDomain>` route, upstream https 8443 |
| Trino | `platform-system` `app=manager-domain-api` -> 8443 | `trino-ingress` | Manager query history (`BELUGA_TRINO_BASE_URL`, D-MQH-2) and dbt test results (`BELUGA_DBT_QUALITY_BASE_URL`, D-DQC-2) |
| Trino | `app=superset`, `app=airflow-trino-task` -> 8443 | `trino-ingress` | "Beluga Trino" database; dbt and maintenance DAG task pods |
| Trino | `app=trino` <-> `trino.port` (8080) | `trino-ingress`, `trino-egress` | discovery and coordinator/worker traffic (worker only with `trino.workerEnabled`) |
| Trino | -> `lakehouse` `app=lakekeeper` 8181 | `trino-egress` | Iceberg REST catalog |
| Trino | -> `storage` `app=seaweedfs` S3 port | `trino-egress` | table data |
| Trino | -> `iam` `app=opa` 8181 | `trino-egress` | access control, row filters, column masks |
| Trino | -> `iam` `app=openldap` 389, 636 | `trino-egress` | group provider (389), password authenticator for service accounts (636) |
| Trino | -> `iam` `app=keycloak` 8080 | `trino-egress` (only with `lakekeeper.openfga.enabled`) | client-credentials token for Lakekeeper |
| Trino | -> `platform-system` `app=apisix` 443 | `trino-egress` | OIDC issuer `https://sso.<baseDomain>`: discovery, JWKS (local JWT validation, D-TAUD-1), browser login token exchange |
| Superset (`app=superset`) | `platform-system` `app=apisix`, `app=superset-dashboard-import` -> 8088 | `superset-ingress` | `superset.<baseDomain>` route; dashboard import Job |
| Superset | -> `database` `postgres-main` 5432 | `superset-egress` | metadata DB `superset` |
| Superset | -> `app=trino` 8443 | `superset-egress` | SQL Lab, charts, dataset reflection |
| Superset | -> `platform-system` `app=apisix` 443 | `superset-egress` | Keycloak OAuth through `sso.<baseDomain>` |
| Superset | -> `pypi.org`, `files.pythonhosted.org` 443 | `CiliumNetworkPolicy` `superset-package-index-egress` (`toFQDNs` + DNS rule) | `install-authlib` init container installs the hash-pinned lock at every start |
| import Job (`app=superset-dashboard-import`) | -> `app=superset` 8088 | `superset-dashboard-import-egress` | REST provisioning |
| DAG task pods (`app=airflow-trino-task`) | -> `iam` `app=keycloak` 8080, `app=trino` 8443 | `airflow-trino-task-egress` | client-credentials token, then dbt or the maintenance procedures |

The CiliumNetworkPolicy is gated by `superset.ciliumFqdnEgress` (default `true`, the same kind of switch as
`airflow.ciliumEntityEgress`). Set it to `false` only on a cluster without Cilium: the chart then renders no Cilium
CRD here, but Superset's `install-authlib` init container has no path to the package index under the deny and
the pod stays in `Init`. The analytics default-deny is therefore effectively unsupported on such a cluster
(bake the lock into an image and install with `--no-index` first). `tests/40-analytics-netpol.sh` requires the
CiliumNetworkPolicy and fails while the switch is `false`.

Not allowed on purpose: Trino or Superset to PostgreSQL other than Superset's DB, the Kubernetes API, OpenFGA,
the internet (except the two index hosts for Superset), and any caller of Trino's plain HTTP port outside Trino.
The Airflow pod itself reaches Trino only through the gateway (`trino.<baseDomain>`, the `tests/33` harness, D-PIPE-9);
its direct path is blocked by orchestration's own default-deny (D-NP-ORCH-1). The DAG files reach the scheduler by
subPath, so the pod template hashes them (`checksum/dags`, D-NP-ANA-3) and this change rolls Airflow once.
No VictoriaMetrics job scrapes `analytics`; the Manager reads the Deployments through the Kubernetes API. Kubelet
probes come from the node and are not affected.

The DAG task pods get their label from `labels={"app": "airflow-trino-task"}` in
`files/dags/dbt_shop_medallion.py` and `files/dags/iceberg_maintenance.py`. A new KubernetesPodOperator DAG that
targets `analytics` must set the same label (or its own allow), or its pod has no network at all.

Order: the allows are ArgoCD sync-wave -3, `default-deny-all` -2, Trino and Superset 0, the import hook 1.

Residual risk: the gateway allow (443 to `app=apisix`) cannot be narrowed by host name, so Trino and Superset
reach every gateway route, each behind its own auth (same as Lakekeeper and Airflow). The FQDN allow selects the
whole Superset pod, so the main container can also reach the two index hosts.

## Diagnosing a dropped flow

Symptoms: a timeout (not a refused connection). Trino: queries hang or fail on catalog/S3/OPA access, service
accounts fail LDAP authentication, bearer tokens are rejected after a restart (JWKS). Superset: the pod stays in
`Init` (package install), the SSO login fails at the token exchange, or charts time out. DAG tasks: the token
request or the dbt connection times out.

1. Isolate the kubeconfig first (`AGENTS.md`), then confirm what is deployed:
   `kubectl -n analytics get networkpolicy,ciliumnetworkpolicy`.
2. Watch drops from the Cilium agent on the node that runs the pod (Hubble is not installed, T-018):

   ```bash
   NODE="$(kubectl -n analytics get pod -l app=trino,role=coordinator -o jsonpath='{.items[0].spec.nodeName}')"
   AGENT="$(kubectl -n kube-system get pod -l k8s-app=cilium --field-selector "spec.nodeName=${NODE}" -o name)"
   kubectl -n kube-system exec "${AGENT}" -c cilium-agent -- cilium-dbg endpoint list | grep analytics
   kubectl -n kube-system exec "${AGENT}" -c cilium-agent -- cilium-dbg monitor --type drop --related-to <endpoint-id>
   ```

   A `Policy denied` line names the destination identity and port.
3. Superset stuck in `Init`: `kubectl -n analytics logs deploy/superset -c install-authlib`. A timeout to the
   index means the FQDN allow did not apply. Check that the DNS proxy sees the lookups:
   `cilium-dbg fqdn cache list | grep -E 'pypi|pythonhosted'` on the agent; an empty cache with a
   `Policy denied` to `world` means the DNS rule is missing or the agent's L7 proxy is off.
4. Fix forward by adding the missing allow to `08b-analytics-network-policy.yaml` (with its evidence) and the
   render test, commit, push and let ArgoCD sync. `kubectl apply`/`delete` of a policy is reverted by selfHeal.

## Rollback

Preferred: add the missing allow (above). Otherwise:

1. Revert the commit that added this policy, push, and let ArgoCD sync `beluga-data` (`prune: true` removes the
   nine policies). Re-add `analytics` to `scripts/ci/networkpolicy-baseline.yaml` and
   `ACCEPTED_BASELINE_NAMESPACES` in the same revert (the revert does this when it is the whole commit). The
   DAG label is harmless without the policies.
2. Break-glass if the sync itself is blocked: disable auto-sync on the parent `beluga-root` first, then on
   `beluga-data` (`argocd app set beluga-root --sync-policy none`, `argocd app set beluga-data --sync-policy none`;
   with only `beluga-data` disabled, `beluga-root` selfHeal restores its auto-sync from git). Then
   `kubectl -n analytics delete networkpolicy,ciliumnetworkpolicy --all` (every policy, not only the deny: a pod selected by any remaining allow stays isolated in that direction, so deleting `default-deny-all` alone does not restore a missed flow; ArgoCD recreates the chart's policies on re-enable) and fix forward. Once the fix is in git, re-enable both
   (`argocd app set beluga-data --sync-policy automated --auto-prune --self-heal`, then the same for `beluga-root`)
   and check `argocd app get <app> -o json | jq '.spec.syncPolicy.automated'`. (The `kubectl patch` equivalent, verified live, and the field-manager cleanup afterwards are in the [GitOps break-glass runbook](gitops-break-glass.md).) A plain delete without disabling
   auto-sync is re-applied by selfHeal.

Policies select pods only: k3s, sshd and the API server stay reachable, so the cluster is always recoverable
with `kubectl`.

## Verification

- Static: `python3 tests/test_analytics_netpol.py`, `python3 scripts/ci/check-networkpolicy-coverage.py`,
  `python3 scripts/ci/check-k8s-security-baseline.py`, `python3 scripts/ci/check-alerting-pipeline.py` (alerting
  network contract).
- Live, after the sync: `kubectl -n analytics rollout restart deployment/trino-coordinator deployment/superset`
  (and `trino-worker` when enabled) so both start under the deny, then `bash tests/40-analytics-netpol.sh`
  (required flows from the Trino coordinator, the Trino worker when a `trino-worker` Deployment exists, Superset
  and a task-pod stand-in, denied flows, gateway path; it waits for the `airflow-webserver` rollout before
  checking the running DAG files' task-pod label). Data path and
  identity end to end: `tests/04-trino-query.sh`, `tests/07-trino-authz-live.sh` (Trino authorization through the gateway),
  `tests/22-sso-login-e2e.sh` (Superset SSO login), and a triggered `dbt_shop_medallion` and
  `iceberg_table_maintenance` run checked with `tests/27-dbt-medallion.sh` and `tests/28-iceberg-maintenance.sh`.
  A `SHOW TABLES` success does not prove the S3 path; tests 27/28 read table data.
