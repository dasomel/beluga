# Database namespace network policy

English | [한국어](database-network-policy-ko.md)

Decision: D-NP-DB-1 (namespace-wide default-deny for `database` with explicit allows for `postgres-main`, its
operator, its backups and every PostgreSQL client), #125 T-011/T-015. Source:
[`02d-database-network-policy.yaml`](../../gitops/charts/beluga-data/templates/02d-database-network-policy.yaml).

Status: static and render-verified (`tests/test_database_netpol.py`, `make validate`). The allow-list was checked
against live Hubble flows before the change (below). **Not yet applied or verified on a live cluster under the
deny**: restart `postgres-main` and run `tests/41-database-netpol.sh` after the sync.

## Why database next

Of the four namespaces left in the baseline after `analytics`, `database` holds the platform's data (every
metadata store and the CDC source) yet has the smallest, best-known flow set: one CNPG Cluster, one optional
generator whose egress was already pinned (`shop-gen-egress`), and two hook Jobs. Its clients are named by their
DB URLs in this repository, and four of them already sit under their own namespace's default-deny with a
`postgres-main` 5432 egress rule. The operator traffic is the documented CNPG set (instance manager on 8000,
replication on 5432, the Kubernetes API) and has a reviewed precedent in `manager-db-ingress`. `streaming`
(Strimzi, the Flink operator, inter-broker traffic; the Flink operator runs without its webhook, `webhook.create=false`) has far more operator-driven flows; `iam` and
`platform-system` carry authentication and the gateway, where a missed flow cuts every user off.

The coverage gate (`check-networkpolicy-coverage.py`) only lets a namespace leave the baseline with a full
Ingress+Egress default-deny, so an ingress-only first step would not have tightened the ratchet. The egress side
here is small (S3, LDAP, the API server, DNS) and every item is checked by the live test.

## Live flow inventory (Hubble, 2026-12-03, before the change)

`hubble observe --namespace database` on all four Cilium agents (local Hubble in the agent), 19:40-19:51 UTC,
plus the agents' ring buffers from 19:37. No drops. New connections and established flows seen:

| Source | Destination | Port | Covered by |
|---|---|---|---|
| `iam/openfga` | `postgres-main-1` | 5432 | `postgres-main-ingress` |
| `governance/openmetadata` | `postgres-main-1` | 5432 | `postgres-main-ingress` (with `openmetadata.enabled`) |
| `orchestration/airflow-webserver` | `postgres-main-1` | 5432 | `postgres-main-ingress` |
| `streaming/debezium-connect` | `postgres-main-1` | 5432 | `postgres-main-ingress` |
| `lakehouse/lakekeeper` | `postgres-main-1` | 5432 | `postgres-main-ingress` |
| `iam/keycloak` | `postgres-main-1` | 5432 | `postgres-main-ingress` |
| `database/shop-gen` | `postgres-main-1` | 5432 | `shop-gen-db-ingress` / `shop-gen-egress` (unchanged) |
| `platform-system/victoria-metrics-0` | `postgres-main-1` | 9187 | `postgres-main-ingress` |
| node (`host`, kubelet probes) | `postgres-main-1` | 8000 | not subject to policy |
| `postgres-main-1` | `kube-apiserver` 192.168.77.10 | 6443 | `postgres-main-kube-apiserver-egress` |
| `postgres-main-1` | `kube-system/coredns` | 53 | `allow-cluster-dns` |
| `postgres-main-1` | `storage/seaweedfs-0` | 8333 | `postgres-main-egress` |

`pg_stat_activity` at the same time also held a pooled connection from `analytics/superset` (no packets in the
window). Not seen in the window but configured: the CNPG operator to 8000 (status polls happen on reconcile;
kept from the CNPG networking docs and `manager-db-ingress`), `postgres-main` to OpenLDAP 389 (only on a
`beluga-*` LDAP login; probed by hand: reachable), and the four Sync hook Jobs (ran at the last sync).

## What is allowed

| Pod (label) | Flow | Rule | Why |
|---|---|---|---|
| any | -> `kube-system` `kube-dns` UDP/TCP 53 | `allow-cluster-dns` | name resolution |
| `postgres-main` (`cnpg.io/cluster=postgres-main`) | `orchestration` `app=airflow`, `analytics` `app=superset`, `lakehouse` `app=lakekeeper`/`app=lakekeeper-migrate`, `iam` `app=keycloak`/`app=openfga`, `streaming` `app=debezium-connect`, `app=shop-seed`, `app=db-roles-setup` -> 5432 | `postgres-main-ingress` | each one's DB URL names `postgres-main-rw.database.svc.cluster.local` |
| `postgres-main` | `governance` `app=openmetadata`/`app=openmetadata-migration` -> 5432 | `postgres-main-ingress` (only with `openmetadata.enabled`) | OpenMetadata server and migration hook |
| `postgres-main` | `cnpg-system` (any pod) -> 5432, 8000 | `postgres-main-ingress` | CNPG operator: instance manager status/control, same as `manager-db-ingress` |
| `postgres-main` | `postgres-main` <-> 5432, 8000 | `postgres-main-ingress`, `postgres-main-egress` | replication and instance-to-instance status once `instances` > 1 |
| `postgres-main` | `platform-system` `app=victoria-metrics` -> 9187 | `postgres-main-ingress` | cnpg scrape job (pinned by the alerting network contract) |
| `postgres-main` | -> `storage` `app=seaweedfs` S3 port | `postgres-main-egress` | `plugin-barman-cloud` sidecar: WAL archive and base backups (ObjectStore `postgres-main-backups`) |
| `postgres-main` | -> `iam` `app=openldap` 389 | `postgres-main-egress` | `pg_hba` `ldap` method for `beluga-admin`/`beluga-engineer`/`beluga-analyst` |
| `postgres-main` | -> Kubernetes API (6443/443) | `CiliumNetworkPolicy` `postgres-main-kube-apiserver-egress` (`toEntities: kube-apiserver`) | instance manager and sidecar watch the Cluster, Secrets, ObjectStore, primary lease |
| hook Jobs (`app=shop-seed`, `app=db-roles-setup`) | -> `postgres-main` 5432 | `database-hooks-egress` | `psql -h postgres-main-rw` |
| `shop-gen` (`app=shop-gen`) | -> `postgres-main` 5432, DNS, `pypi.org`/`files.pythonhosted.org` 443 | existing `shop-gen-egress` / `shop-gen-db-ingress` | unchanged (D-SHOP-6) |

The CNPG initdb/join/recovery Job pods carry `cnpg.io/cluster=postgres-main` too, so a new Cluster bootstrap
or an in-place recovery gets the same rules.

The CiliumNetworkPolicy is gated by `cnpg.ciliumEntityEgress` (default `true`, the same kind of switch as
`airflow.ciliumEntityEgress`). Set it to `false` only on a cluster without Cilium: the instance manager then has
no API path under the deny, so the database default-deny is effectively unsupported there (revert the template
instead). `tests/41-database-netpol.sh` requires the CiliumNetworkPolicy.

Not allowed on purpose: any other pod to 5432/8000/9187; `postgres-main` to LDAPS 636, Keycloak, Lakekeeper, the
gateway or the internet; the hook Jobs to anything but 5432. Tests and ops scripts run `psql` through
`kubectl exec` on the local socket or 127.0.0.1 (`tests/02`, `06`, `29`, `34`, `scripts/ops/pipeline_e2e.py`),
which is not a network flow; `kubectl port-forward` enters the pod's own network namespace. The Manager does not
reach `database`. Kubelet probes come from the node and are not affected. The restore drill (`tests/34`) runs in
its own namespace and reads only the backups in SeaweedFS.

A new PostgreSQL client (a new app with a DB URL on `postgres-main-rw`) needs a peer here; the render test fails
until it is added (it scans every rendered pod in both charts for the Service name).

Order: the allows are ArgoCD sync-wave -3, `default-deny-all` -2, ObjectStore -1, the Cluster and the hook Jobs 0,
`shop-gen` 3.

Residual risk: `cnpg-system` is admitted as a whole namespace (operator and Barman Cloud plugin pods), as for
`manager-db`. Pods that started before the deny keep their established connections (Cilium conntrack), so the
deny is only proven once `postgres-main` restarts under it.

## Diagnosing a dropped flow

Symptoms: a timeout (not a refused connection). A client: its pool cannot open a connection (Keycloak login
errors, Airflow scheduler errors, Lakekeeper 5xx, Debezium task failed). `postgres-main`: `ContinuousArchiving`
turns `False` (S3), `beluga-*` logins fail with an LDAP error, the Cluster status stops updating (API), or the
VictoriaMetrics `cnpg` target goes down (9187).

1. Isolate the kubeconfig first (`AGENTS.md`), then confirm what is deployed:
   `kubectl -n database get networkpolicy,ciliumnetworkpolicy`.
2. Watch drops on the node that runs the pod:

   ```bash
   NODE="$(kubectl -n database get pod postgres-main-1 -o jsonpath='{.spec.nodeName}')"
   AGENT="$(kubectl -n kube-system get pod -l k8s-app=cilium --field-selector "spec.nodeName=${NODE}" -o name)"
   kubectl -n kube-system exec "${AGENT}" -c cilium-agent -- hubble observe --namespace database --verdict DROPPED -f
   ```

   A dropped line names the source identity, the destination and the port. For a client in another namespace,
   check that namespace's egress policy too (orchestration, analytics, lakehouse, governance are default-deny).
3. Archiving: `kubectl -n database exec postgres-main-1 -c postgres -- psql -U postgres -Atc
   "SELECT last_archived_time, failed_count, last_failed_time FROM pg_stat_archiver"` and the sidecar log
   `kubectl -n database logs postgres-main-1 -c plugin-barman-cloud`.
4. Fix forward by adding the missing allow to `02d-database-network-policy.yaml` (with its evidence) and the
   render test, commit, push and let ArgoCD sync. `kubectl apply`/`delete` of a policy is reverted by selfHeal.

## Rollback

Preferred: add the missing allow (above). Otherwise:

1. Revert the commit that added this policy, push, and let ArgoCD sync `beluga-data` (`prune: true` removes the
   six policies). Re-add `database` to `scripts/ci/networkpolicy-baseline.yaml` and `ACCEPTED_BASELINE_NAMESPACES`
   in the same revert (the revert does this when it is the whole commit).
2. Break-glass if the sync itself is blocked: disable auto-sync on the parent `beluga-root` first, then on
   `beluga-data` (`argocd app set beluga-root --sync-policy none`, `argocd app set beluga-data --sync-policy none`;
   with only `beluga-data` disabled, `beluga-root` selfHeal restores its auto-sync from git). Then
   `kubectl -n database delete networkpolicy,ciliumnetworkpolicy --all` (every policy, not only the deny: a pod selected by any remaining allow stays isolated in that direction, so deleting `default-deny-all` alone does not restore a missed flow; ArgoCD recreates the chart's policies on re-enable) and fix forward. Once the fix is in git, re-enable both
   (`argocd app set beluga-data --sync-policy automated --auto-prune --self-heal`, then the same for `beluga-root`)
   and check `argocd app get <app> -o json | jq '.spec.syncPolicy.automated'`. (The `kubectl patch` equivalent, verified live, and the field-manager cleanup afterwards are in the [GitOps break-glass runbook](gitops-break-glass.md).) A plain delete without disabling
   auto-sync is re-applied by selfHeal.

Policies select pods only: k3s, sshd and the API server stay reachable, so the cluster is always recoverable
with `kubectl`. Removing the deny does not need a PostgreSQL restart.

## Verification

- Static: `python3 tests/test_database_netpol.py`, `python3 scripts/ci/check-networkpolicy-coverage.py`,
  `python3 scripts/ci/check-k8s-security-baseline.py`, `python3 scripts/ci/check-alerting-pipeline.py` (alerting
  network contract).
- Live, after the sync (the hook Jobs run in the same sync, after the deny):
  1. Restart the instance so it starts under the deny (short PostgreSQL outage, single instance; CNPG recreates
     the pod on the same PVC): `kubectl -n database delete pod postgres-main-1`, then
     `kubectl -n database wait --for=condition=Ready cluster/postgres-main --timeout=600s`.
  2. `kubectl -n database rollout restart deployment/shop-gen` (when deployed).
  3. `bash tests/41-database-netpol.sh`: instance and shop-gen newer than the deny, Cluster Ready and
     `ContinuousArchiving`, a WAL archived after the restart (waits up to `ARCHIVE_WAIT_SECONDS`, default 420),
     postgres egress allowed/denied, every client Deployment connected again, Superset connects, the four hook
     Jobs succeeded after the deny, the VictoriaMetrics scrape up, and ingress from unlisted pods dropped.
  4. End to end: `tests/02-ingest-cdc.sh` (CDC slot active, Debezium), `tests/29-cdc-slot-wal-retention.sh`,
     `tests/22-sso-login-e2e.sh` (Keycloak DB), `tests/16-lakehouse-netpol.sh`, `tests/39-orchestration-netpol.sh`,
     `tests/40-analytics-netpol.sh`, `tests/31-alerting-pipeline.sh` (cnpg series). A manual base backup is
     optional (`tests/34` with `RESTORE_DRILL=1` reads the backups).
