# platform-system namespace network policy

English | [한국어](platform-system-network-policy-ko.md)

Decision: D-NP-PS-1 (namespace-wide default-deny for `platform-system` with explicit allows for the gateway, its
ingress controller (its etcd was removed in #757), the Beluga Manager, its audit DB and the internal CA hook), #125 T-011/T-015. Source:
[`platform-system-network-policy.yaml`](../../gitops/charts/beluga-platform/templates/platform-system-network-policy.yaml).
It is the last namespace of the coverage ceiling: `scripts/ci/networkpolicy-baseline.yaml` and
`ACCEPTED_BASELINE_NAMESPACES` are now empty.

Status: static and render-verified (`tests/test_platform_system_netpol.py`, `make validate`). The allow-list was
checked against live Hubble flows and Cilium conntrack before the change (below). **Not yet applied or verified on a
live cluster under the deny**: after the sync, restart in the order below and run `tests/46-platform-system-netpol.sh`.

Why this namespace is the most critical: APISIX is every `*.<baseDomain>` entry point (every web UI) and the
in-cluster hairpin for `sso.<baseDomain>`, which every public-issuer OIDC client uses. A missing allow shows up as
gateway 502/504s, hanging logins or 404s on every host. `kubectl` keeps working (policies select pods only; the API
server, k3s and sshd are not affected), so recovery is `kubectl` only.

## Ownership and coexistence

`beluga-platform` renders every workload in `platform-system` (`apisix-gateway.yaml`, `manager.yaml`, `manager-db.yaml`, `observability.yaml`, `observability-alerting.yaml` and the
`internal-ca-distribution` / `manager-db-migrate` Sync hooks); `beluga-data` renders no workload or policy here. No
DaemonSet, no `hostNetwork` pod.

Every new policy carries `beluga.internal/policy-set=platform-system-default-deny`. Besides the `victoria-logs` policy (ADR-0016), the namespace already had twelve
pod-scoped NetworkPolicies and one CiliumNetworkPolicy; they stay where they are, unchanged and **unlabelled**:
`apisix-admin-restrict` (data plane 9080/443 from anywhere, admin 9180 from the controller), `manager-ingress`,
`manager-db-ingress`, `manager-alert-intake-ingress`, `victoria-metrics-ingress`/`-egress`, `grafana-ingress`/`-egress`,
`vmalert-ingress`/`-egress`, `alertmanager-ingress`/`-egress` and the CNP `victoria-metrics-entity-egress`. They predate
the deny, so the label break-glass returns the namespace exactly to its pre-deny state. Never `delete --all` here: it
would also remove those (the APISIX admin API would then be open to every pod in the cluster). Live check before the
change: no other policy in the namespace (nothing untracked, nothing from upstream).

## Workloads and their paths

| Pod (`app=`) | Start-up | Steady state | API |
|---|---|---|---|
| `apisix` (data plane) | DNS for the upstream names; starts with an empty in-memory configuration (API-driven standalone, no etcd since #757) until the controller pushes it | serves 9080/443 to everyone (world via the MetalLB VIP or the Kakao NodePort, the kubelet probe, in-cluster hairpins), 9180 to the controller; egress to every ApisixUpstream target, and itself on 443 (the `openid-connect` plugin's discovery, token and JWKS calls to `https://sso.<baseDomain>`) | no |
| `apisix-ingress-controller` (controller + ADC sidecar) | API watches (CRDs, EndpointSlices, leases) | the ADC sidecar pushes the whole configuration to each APISIX pod's admin API 9180 (`PUT /apisix/admin/configs`) | yes |
| `manager-domain-api` | none | `manager-db-rw` 5432, Keycloak 8080 (token endpoint), Lakekeeper 8181, Trino 8443, Flink REST 8081, the gateway 443 (issuer JWKS), the API (Applications, live reader), `api.github.com` 443 | yes |
| `manager-web` (nginx, static SPA) | none | DNS only | no |
| `manager-db` (CNPG instance pod + `plugin-barman-cloud` sidecar; the operator's Job pods carry the same `cnpg.io/cluster` label) | API (instance manager), the ObjectStore | SeaweedFS S3 8333 (WAL archive, base backups), API, its peers on 5432/8000 | yes |
| `victoria-metrics`, `grafana`, `vmalert`, `alertmanager` | already isolated both ways by their own policies (unchanged) | | VM only (its own CNP) |
| hook `internal-ca-distribution` (wave -1) | API only (reads cert-manager's CA Secret, writes ConfigMaps) | - | yes |
| hook `manager-db-migrate` (wave 5) | `manager-db-rw` 5432 only | - | no |
| CronJob `cnpg-cert-expiry` (hourly, D-ALERT-39) | reads the two CNPG `Cluster` objects | pushes to VictoriaMetrics 8428 | yes |

The `internal-ca-distribution` hook pod now carries `app: internal-ca-distribution` so the API policy can select it.

## Live inventory (2026-12-04, before the change)

Sources: `hubble observe --namespace platform-system` with `--tcp-flags SYN` and `--protocol udp` on all four Cilium
agents, followed from 02:52 to 03:37 UTC (across the :00 and :30 DAG runs), and `cilium-dbg bpf ct list global` on
every agent (long-lived connections such as the etcd watch and the API informers open no new SYN in a short window).

| Source | Destination | Port | Evidence | Covered by |
|---|---|---|---|---|
| world (host 192.168.77.1 via the VIP), host/remote-node (node SNAT) | apisix | 443, 9080 | Hubble, conntrack | `apisix-admin-restrict` (unchanged) |
| in-cluster hairpins: trino, airflow, superset, lakekeeper, argocd-server, openmetadata, grafana, manager-domain-api | apisix | 443 | Hubble (trino, lakekeeper), conntrack (all) | `apisix-admin-restrict`; the callers' egress allows |
| apisix-ingress-controller | apisix | 9180 | Hubble | `apisix-ingress-controller-egress`, `apisix-admin-restrict` |
| apisix | keycloak, trino, superset, airflow, lakekeeper, seaweedfs 8333/8888, flink-cluster, openmetadata, argocd-server, grafana, manager-web | upstream ports | Hubble (keycloak, trino, superset, airflow, argocd-server, openmetadata, grafana, manager-web, seaweedfs 8333), conntrack (all, incl. lakekeeper, flink, seaweedfs 8888) | `apisix-egress` + each target's ingress |
| apisix-ingress-controller, manager-db, victoria-metrics | API server | 6443 | conntrack | the API CNPs |
| manager-domain-api | keycloak 8080, manager-db 5432, apisix 443, api.github.com (20.200.245.245) 443 | | Hubble, conntrack | `manager-domain-api-egress`, `manager-domain-api-github-egress` |
| manager-db (barman sidecar) | seaweedfs | 8333 | Hubble, conntrack | `manager-db-egress` |
| alertmanager | manager-domain-api | 8787 | Hubble | `alertmanager-egress`, `manager-alert-intake-ingress` (unchanged) |
| vmalert | victoria-metrics / alertmanager | 8428 / 9093 | Hubble | unchanged policies |
| victoria-metrics | cert-manager 9402, postgres-main 9187, manager-db 9187, opa 8181, argocd 8084, flink 9249, kubelets 10250 | | Hubble, conntrack | `victoria-metrics-egress`, `victoria-metrics-entity-egress` (unchanged) |
| every pod | kube-dns | 53 | Hubble (UDP, CoreDNS only) | `allow-cluster-dns` |
| cnpg-system operator | manager-db | 8000 | Hubble | `manager-db-ingress` (unchanged) |
| node (kubelet probes) | apisix 9080, grafana 3000, manager-* , victoria-metrics 8428, vmalert 8880, alertmanager 9093, manager-db 8000 | | Hubble (`reserved:host`) | not subject to policy |
| manager-domain-api | iam openldap 389, opa 8181, openfga 8081 | | Hubble (iam ingress DROPPED) | not a real flow: another session's `tests/45` blocked-path probes |
| iam keycloak, iam unlabelled pod | apisix | 443 | Hubble DROPPED (iam egress) | not a real flow: `tests/45` blocked-path probes |

Kept from configuration (not in the capture window): manager-domain-api to Lakekeeper 8181, Trino 8443, Flink
8081 and the API (on demand), the two hooks (they ran before the window), manager-db to the API on start-up, and the
`openid-connect` discovery hairpin (APISIX caches the discovery document). Not seen and not allowed: APISIX, etcd,
manager-web or the hooks to the internet; any platform-system pod to the internet other than `api.github.com`.

Every egress allow in another namespace that targets `platform-system` (the callers of `apisix:443`) and every
ingress allow elsewhere that admits a `platform-system` pod (APISIX to its upstreams, the manager to Keycloak,
Lakekeeper, Trino and Flink, VictoriaMetrics to its scrape targets, manager-db to SeaweedFS) has its counterpart
here on the same ports; the render test enforces both directions and resolves every ApisixUpstream to its pods.

## What is allowed (new, labelled)

| Policy | Selects | Allows |
|---|---|---|
| `allow-cluster-dns` | every pod | egress to `kube-system` `k8s-app=kube-dns` UDP/TCP 53 |
| `apisix-egress` | `app=apisix` | `apisix` 443 (hairpin); grafana 3000, manager-domain-api 8787, manager-web 80; `iam` keycloak 8080; `argocd` argocd-server 8080; `orchestration` airflow 8080; `analytics` trino 8443, superset 8088; `lakehouse` lakekeeper 8181; `storage` seaweedfs 8333/8888; `streaming` flink-cluster 8081; `governance` openmetadata 8585 |
| `apisix-ingress-controller-egress` | `app=apisix-ingress-controller` | `app=apisix` 9180 |
| `manager-domain-api-egress` | `app=manager-domain-api` | manager-db 5432; `apisix` 443; `streaming` flink-cluster 8081; with the catalog reader, query history or quality reader: `iam` keycloak 8080; catalog reader: `lakehouse` lakekeeper 8181; history or quality reader: `analytics` trino 8443 |
| `manager-db-egress` | `cnpg.io/cluster=manager-db` | its peers 5432/8000; with backups: `storage` seaweedfs 8333 |
| `manager-db-migrate-egress` | `app=manager-db-migrate` | manager-db 5432 |
| `cnpg-cert-expiry-egress` | `app=cnpg-cert-expiry` | `app=victoria-metrics` 8428 |
| `platform-system-kube-apiserver-egress` (CNP) | `app in (apisix-ingress-controller, cnpg-cert-expiry, internal-ca-distribution, manager-domain-api)` | `kube-apiserver` entity 6443/443 |
| `manager-db-kube-apiserver-egress` (CNP) | `cnpg.io/cluster=manager-db` | `kube-apiserver` entity 6443/443 |
| `manager-domain-api-github-egress` (CNP) | `app=manager-domain-api` | DNS through the Cilium DNS proxy; `api.github.com` 443 (toFQDNs) |
| `default-deny-all` | every pod | nothing (Ingress + Egress) |

Not allowed on purpose: any API use by APISIX, manager-web, `manager-db-migrate` or the observability pods
(other than VictoriaMetrics' own CNP); any internet egress except `api.github.com` from the manager. The data-plane ports stay open to every source because a NetworkPolicy cannot name the
world/host identity without an `ipBlock`; in-cluster callers are bounded by their own namespace's egress allow-lists
(every other Beluga namespace is egress-isolated). `platformSystem.ciliumPolicies=false` drops the whole labelled
set (non-Cilium clusters).

Order: the allows are sync-wave -3, `default-deny-all` -2; the ObjectStore (-2), the CNPG Cluster and
`internal-ca-distribution` (-1), the Deployments (0) and `manager-db-migrate` (5) come after both.

Residual risks: pods that started before the deny keep their established connections (Cilium conntrack): the API
informers and the gateway's upstream keep-alives, so the deny is only proven once each pod
restarts under it. The `openid-connect` discovery hairpin runs only when APISIX has no cached discovery document
(after its restart, step 9 below proves it). A NetworkPolicy cannot narrow by host name, so APISIX reaches every
route on its own 443 and the manager every route through the gateway, each behind its own auth.

## Rollout and restart order

After `beluga-platform` syncs the policies, restart one at a time, least critical first and the gateway last,
waiting for each rollout (`kubectl -n platform-system rollout status <workload> --timeout=300s`):

1. `kubectl -n platform-system rollout restart deployment/manager-web`
2. `kubectl -n platform-system rollout restart deployment/manager-domain-api`
3. `kubectl -n platform-system rollout restart deployment/grafana` (Recreate: a short Grafana outage)
4. `kubectl -n platform-system rollout restart deployment/alertmanager`
5. `kubectl -n platform-system rollout restart deployment/vmalert`
6. `kubectl -n platform-system rollout restart statefulset/victoria-metrics`
7. `kubectl -n platform-system rollout restart deployment/victoria-logs`
8. The audit DB (short manager-db outage; CNPG recreates the pod on the same PVC):
   `kubectl -n platform-system delete pod "$(kubectl -n platform-system get cluster manager-db -o jsonpath='{.status.currentPrimary}')"`,
   then `kubectl -n platform-system wait --for=condition=Ready cluster/manager-db --timeout=600s`.
9. `kubectl -n platform-system rollout restart deployment/apisix-ingress-controller`
10. `kubectl -n platform-system rollout restart deployment/apisix` last. The new data plane pod starts with an empty
   configuration and the controller pushes the whole configuration to it as soon as the `apisix-admin` EndpointSlice
   lists it (at most `sync_period`, 1m, later), so expect a short window of 404s. This restart also proves the
   controller-to-admin-API push and the discovery hairpin under the deny.

The two hooks rerun on the next sync of `beluga-platform` (they are Sync hooks); `tests/46` requires runs created
after the deny.

## Diagnosing a dropped flow

Symptoms are timeouts, not refusals:

- Gateway: every host answers 404 (a restarted APISIX pod has not received its configuration yet: the controller
  lost the admin API or the API server), or one
  host answers 502/504 (APISIX cannot reach that upstream).
- SSO: the `openid-connect` routes (catalog UI, filer, flink) answer 500 or hang before the redirect (discovery
  hairpin to `sso.<baseDomain>`); app-OIDC clients are covered by their own namespaces.
- Manager: `/api/v1/*` answers 503 (JWKS through the gateway, the audit DB or an upstream), the SSO change source
  fails (GitHub), or the applied state is unknown (API).
- Audit DB: the Cluster is not Ready (API) or `ContinuousArchiving` turns False (SeaweedFS S3).

1. Isolate the kubeconfig first (`AGENTS.md`), then confirm what is deployed:
   `kubectl -n platform-system get networkpolicy,ciliumnetworkpolicy --show-labels`.
2. Watch drops on the node that runs the pod:

   ```bash
   NODE="$(kubectl -n platform-system get pod -l app=apisix -o jsonpath='{.items[0].spec.nodeName}')"
   AGENT="$(kubectl -n kube-system get pod -l k8s-app=cilium --field-selector "spec.nodeName=${NODE}" -o name)"
   kubectl -n kube-system exec "${AGENT}" -c cilium-agent -- hubble observe --namespace platform-system --verdict DROPPED -f
   ```

3. FQDN path: `kubectl -n kube-system exec "${AGENT}" -c cilium-agent -- cilium-dbg fqdn cache list | grep github`
   shows the learned `api.github.com` addresses.
4. Fix forward by adding the missing allow (with its evidence) to the template and the render test, commit, push and
   let ArgoCD sync. `kubectl apply`/`delete` of a policy is reverted by selfHeal.

## Recovery without the gateway or SSO (break-glass)

Use this when the gateway or logins are broken and a fix-forward cannot wait. It needs only `kubectl` and the
isolated kubeconfig; the ArgoCD UI is behind this very gateway and is not required.

```bash
# 1. Pause auto-sync on the Application CRs, parent first (beluga-root's selfHeal would otherwise restore the
#    child's syncPolicy). A running controller honours this at once.
kubectl -n argocd patch application beluga-root --type json -p '[{"op":"remove","path":"/spec/syncPolicy/automated"}]'
kubectl -n argocd patch application beluga-platform --type json -p '[{"op":"remove","path":"/spec/syncPolicy/automated"}]'
# 1b. Removing `automated` does not cancel a sync already in flight or its retries, which can re-apply the policies
#     after step 2. Clear the pending operation; an error that the path does not exist means none was in flight.
kubectl -n argocd patch application beluga-root --type json -p '[{"op":"remove","path":"/operation"}]' || true
kubectl -n argocd patch application beluga-platform --type json -p '[{"op":"remove","path":"/operation"}]' || true
# 2. Delete exactly the new policy set, by label (never --all: the older pod-scoped policies must stay).
kubectl -n platform-system delete networkpolicy,ciliumnetworkpolicy -l beluga.internal/policy-set=platform-system-default-deny
# 3. Confirm only the thirteen unlabelled NetworkPolicies and victoria-metrics-entity-egress remain.
kubectl -n platform-system get networkpolicy,ciliumnetworkpolicy
```

Deleting only `default-deny-all` is not enough: every remaining labelled policy that selects a pod keeps that pod
isolated in its direction (`allow-cluster-dns` selects every pod for egress), so the namespace is back to its
pre-deny state only when the whole labelled set is gone. No restart is needed for new connections; if the gateway still
answers 404 for every host, restart `deployment/apisix-ingress-controller` to force a full push. If step 1 cannot take effect (ArgoCD keeps
re-applying), `kubectl -n argocd scale statefulset argocd-application-controller --replicas=0` stops every
reconciliation, selfHeal included; scale it back to 1 after the fix.

Then fix forward (or revert the commit and put `platform-system` back into `networkpolicy-baseline.yaml` and
`ACCEPTED_BASELINE_NAMESPACES` in the same revert), push, and re-enable auto-sync, child first:

```bash
kubectl -n argocd patch application beluga-platform --type merge -p '{"spec":{"syncPolicy":{"automated":{"prune":true,"selfHeal":true}}}}'
kubectl -n argocd patch application beluga-root --type merge -p '{"spec":{"syncPolicy":{"automated":{"prune":true,"selfHeal":true}}}}'
kubectl -n argocd get application beluga-root beluga-platform -o jsonpath='{range .items[*]}{.metadata.name} {.spec.syncPolicy.automated}{"\n"}{end}'
```

(`beluga-root` re-applies the committed `beluga-platform` Application anyway, so its syncPolicy returns to the git
state once the root syncs.)

## Verification

Order: static first, then live after the sync and the restarts, then end to end.

- Static: `python3 tests/test_platform_system_netpol.py`, `python3 scripts/ci/check-networkpolicy-coverage.py`
  (baseline empty), `python3 scripts/ci/check-alerting-pipeline.py` (the three platform-system CNPs pinned),
  `python3 scripts/ci/check-k8s-security-baseline.py`, `make validate`.
- Live, after the `beluga-platform` sync:
  1. Restart in the order above, then sync `beluga-platform` once more if the hook Jobs predate the deny.
  2. `BELUGA_GATEWAY_IP=192.168.77.200 bash tests/46-platform-system-netpol.sh` (Vagrant): the labelled and older
     policy sets and nothing else, every pod and both hooks newer than the deny with clean logs, manager-db Ready
     and archiving, every gateway host answering through APISIX (no 502/503/504, HTTP 301), the `openid-connect`
     routes redirecting to the issuer, discovery/JWKS, the manager health API, egress from the real APISIX,
     manager and manager-db pods (allowed and denied), labelled stand-ins for the controller and the hooks, an
     unlabelled pod limited to DNS, ingress from `default` limited to the data plane, and the VictoriaMetrics
     grafana/manager-db scrapes up.
     "Clean log" (`scripts/common/log-scan.sh`, #125): every network-failure line fails, before or after Ready,
     unless it is on the helper's reviewed cold-start allowlist. Today that is only VictoriaMetrics' scrape timeouts:
     before their container's `startedAt` + `BELUGA_LOG_READY_GRACE_SECONDS` (default 120, at most 600) they are a
     `WARN` with a count and up to three samples; after it, or after a restart, a readiness flap or on a pod that is
     not Ready, they fail. Do not restart a pod only to clear such a warning. Only allowlisted patterns are
     downgraded because of #690: Grafana's one-shot plugin-key fetch to grafana.com timed out at every start, before
     Ready, under a missing allow, and the probes only test declared paths, so the log is the only detector for an
     undeclared one. An allowlist entry needs review and evidence (the real line, why it can only be a cold start).
  3. End to end: `tests/08`, `tests/12`, `tests/20`, `tests/22` (gateway, routes, SSO and the federated login),
     `tests/23`-`25` and `tests/30` (manager, audit DB, GitHub source, Lakekeeper), `tests/31` (alerting pipeline
     and the Watchdog intake), `tests/45` (iam through the gateway); then a browser login to ArgoCD, Airflow,
     Superset, Grafana and the manager through the gateway.
