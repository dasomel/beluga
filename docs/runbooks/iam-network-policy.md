# iam namespace network policy

English | [한국어](iam-network-policy-ko.md)

Decision: D-NP-IAM-1 (namespace-wide default-deny for `iam` with explicit allows for SSO, the LDAP directory, OPA,
OpenFGA, their databases and the metrics scrape), #125 T-011/T-015. Source:
[`iam-network-policy.yaml`](../../gitops/charts/beluga-platform/templates/iam-network-policy.yaml).

Status: static and render-verified (`tests/test_iam_netpol.py`, `make validate`). The allow-list was checked against
live Hubble flows, the OpenLDAP connection log and the Keycloak log before the change (below). **Not yet applied or
verified on a live cluster under the deny**: after the sync, restart in the order below and run
`tests/45-iam-netpol.sh`.

Why this namespace is critical: every SSO login on the platform goes through this Keycloak (the gateway route
`sso.<baseDomain>` and the in-cluster token endpoint), Trino authorization goes through OPA and Lakekeeper
authorization through OpenFGA. A missing allow shows up as timeouts and platform-wide login failures. Recovery does
not need SSO: the break-glass below uses `kubectl` only.

## Ownership

`beluga-platform` renders every workload in `iam` (`keycloak.yaml`, `openldap.yaml`, `opa.yaml`, `openfga.yaml` and
the `keycloak-*`/`openldap-init` Sync hooks), so the namespace's policies live in the same chart. Before this change
the only policy in the namespace was `openfga-ingress` (from `openfga.yaml`); it moved into
`iam-network-policy.yaml` unchanged except for the break-glass label and sync-wave -3. Live check before the change:
no other NetworkPolicy or CiliumNetworkPolicy in `iam` (nothing untracked, nothing from upstream). Every policy
carries `beluga.internal/policy-set=iam-default-deny`. `iam` left the coverage ceiling
(`scripts/ci/networkpolicy-baseline.yaml`, `ACCEPTED_BASELINE_NAMESPACES`) and may not return.

## Workloads and their start-up paths

No `hostNetwork`, no pod uses the Kubernetes API (every pod and hook runs on the `default` ServiceAccount and none
runs `kubectl` or a client library), so there is no API allow and no CiliumNetworkPolicy.

| Pod (label `app=`) | Start-up | Steady state |
|---|---|---|
| `keycloak` (Deployment, 1 replica, RollingUpdate) | `postgres-main-rw` 5432 (init `wait-for-database`, schema check, realm import, JDBC_PING discovery table); during a rolling update the new pod JOINs the old one over JGroups 7800 (TCP, mTLS) and 57800 (FD_SOCK2) | serves 8080; LDAPS to `openldap` 636 for every federated login and sync; database 5432; management 9000 (health only, kubelet probes) |
| `openldap` (Deployment, Recreate) | none (exec probes on localhost) | serves 389 and 636 |
| `opa` | none (no bundles, no decision-log or status upload) | serves 8181 (Trino authz API and `/metrics`) |
| `openfga` | init `wait-for-database` (`pg_isready`) and `migrate` to `postgres-main-rw` 5432 | serves 8081 (gRPC, Lakekeeper) and 8080 (HTTP, kubelet probes only); database 5432 |
| Sync hooks `keycloak-ldap-federation` (wave 3), `keycloak-group-mapper`, `keycloak-role-migration` (4), `keycloak-clients`, `keycloak-users` (5) | `keycloak` 8080 (admin REST); `keycloak-ldap-federation` also probes `openldap` 389 | - |
| Sync hook `openldap-init` (wave 2) | seeds the directory over `openldap` 389 | - |

The hook pods now carry `app: <job name>` so the policies can select them (`keycloak-group-mapper` already had it).

## Live inventory (2026-12-04, before the change)

Objects: Deployments `keycloak`, `openldap`, `opa`, `openfga` (1 replica each), the six hook Jobs above (Complete),
one NetworkPolicy (`openfga-ingress`), no CiliumNetworkPolicy.

Sources: `hubble observe --namespace iam` on all four Cilium agents (ring buffers from about 01:40 UTC plus a follow
capture 01:43-02:13 UTC), the OpenLDAP connection log (23:38-01:45 UTC, `ACCEPT from IP=`), the Keycloak log
(2026-12-03 06:19 rolling update). No drop involving an iam pod except the one noted.

| Source | Destination | Port | Evidence | Covered by |
|---|---|---|---|---|
| `analytics/trino` | keycloak | 8080 | Hubble | `keycloak-ingress` |
| `streaming/flink-cluster` | keycloak | 8080 | Hubble | `keycloak-ingress` |
| `platform-system/apisix` (route `sso.<baseDomain>`) | keycloak | 8080 | Hubble | `keycloak-ingress` |
| keycloak | `database/postgres-main` | 5432 | Hubble | `keycloak-egress` |
| keycloak | openldap | 636 | Hubble, OpenLDAP log | `keycloak-egress`, `openldap-ingress` |
| keycloak | `kube-system/kube-dns` | 53 | Hubble | `allow-cluster-dns` |
| keycloak (new pod) | keycloak (old pod) | 7800, 57800 | Keycloak log (rolling update) | `keycloak-ingress`, `keycloak-egress` |
| openfga | `database/postgres-main` | 5432 | Hubble | `openfga-egress` |
| `lakehouse/lakekeeper` | openfga | 8081 | Hubble | `openfga-ingress` |
| `platform-system/victoria-metrics` | opa | 8181 | Hubble | `opa-ingress` |
| `analytics/trino` (coordinator) | openldap | 389 | OpenLDAP log | `openldap-ingress` |
| `openldap-init`, `keycloak-ldap-federation` | openldap | 389 | OpenLDAP log | `openldap-hooks-egress`, `openldap-ingress` |
| node (kubelet probes) | keycloak 9000, opa 8181, openfga 8080 | | Hubble (`reserved:host`) | not subject to policy |
| `argocd/argocd-server` | keycloak | 8080 | Hubble DROPPED (`argocd` egress deny) | not a real flow: another session's `tests/44` blocked-path probe |

Kept from configuration (not in the capture window): `platform-system/manager-domain-api` -> keycloak 8080 (token
endpoints), `analytics/airflow-trino-task` (DAG task pods), `lakehouse/lakekeeper-bootstrap` and
`streaming/flink-sql-submit` -> keycloak 8080, `lakehouse/lakekeeper-migrate` and `lakekeeper-bootstrap` ->
openfga 8081, `analytics/trino` -> opa 8181 (only during queries) and openldap 636 (password authenticator),
`database/postgres-main` -> openldap 389 (`pg_hba` ldap for the `beluga-*` roles), the Keycloak hooks -> keycloak 8080.
Not seen and not allowed: any iam pod to the API server or the internet.

Every client that uses the public issuer (ArgoCD, Airflow, Superset, Grafana, OpenMetadata, the manager SPA, the
gateway `openid-connect` plugin, Kafka JWKS) reaches Keycloak through APISIX, so one APISIX rule covers them. Every
egress-to-iam allow in another namespace (`trino-egress`, `airflow-trino-task-egress`, `postgres-main-egress`,
`lakekeeper-egress`, `lakekeeper-bootstrap-egress`, `lakekeeper-migrate-egress`, `victoria-metrics-egress`,
`flink-cluster-egress`, `flink-sql-submit-egress`) has a matching ingress rule here on the same ports; the render test
enforces it.

## What is allowed

| Policy | Selects | Allows |
|---|---|---|
| `allow-cluster-dns` | every pod | egress to `kube-system` `k8s-app=kube-dns` UDP/TCP 53 |
| `keycloak-ingress` | `app=keycloak` | 8080 from `platform-system` `app in (apisix, manager-domain-api)`, `analytics` `app in (trino, airflow-trino-task)`, `lakehouse` `app in (lakekeeper, lakekeeper-bootstrap)`, `streaming` `app in (flink-cluster, flink-sql-submit)`, the five Keycloak hooks; 7800 and 57800 from `app=keycloak` |
| `keycloak-egress` | `app=keycloak` | `database` `cnpg.io/cluster=postgres-main` 5432; `app=openldap` 636; `app=keycloak` 7800, 57800 |
| `openldap-ingress` | `app=openldap` | 636 from `app=keycloak`; 389 from `openldap-init`, `keycloak-ldap-federation`; 389 and 636 from `analytics` `app=trino`; 389 from `database` `cnpg.io/cluster=postgres-main` |
| `opa-ingress` | `app=opa` | 8181 from `analytics` `app=trino` and `platform-system` `app=victoria-metrics` |
| `openfga-ingress` | `app=openfga` | 8081 from `lakehouse` `app in (lakekeeper, lakekeeper-migrate, lakekeeper-bootstrap)` (unchanged) |
| `openfga-egress` | `app=openfga` | `database` `cnpg.io/cluster=postgres-main` 5432 |
| `keycloak-hooks-egress` | the five Keycloak hooks | `app=keycloak` 8080 |
| `openldap-hooks-egress` | `openldap-init`, `keycloak-ldap-federation` | `app=openldap` 389 |
| `default-deny-all` | every pod | nothing (Ingress + Egress) |

Not allowed on purpose: any pod to Keycloak 9000 (management) or to any iam port not listed; Keycloak to OpenLDAP 389
(federation is LDAPS only); any iam egress to the API server or the internet. OPA's anonymous start-up version check
to the internet is dropped: OPA runs without `--skip-version-check`, so the check times out (non-fatal; no such call
was seen in the capture, which had no OPA start). Kubelet probes come from the node and are not affected.

Not allowed because no client uses it today: streaming Kafka brokers -> OPA. `strimzi.opaAuthorizer` (beluga-data,
default `false`) would make the brokers call OPA for every authorization decision; turning it on needs, in the same
change, the brokers (`strimzi.io/name=beluga-kafka-kafka`) -> iam `app=opa` 8181 in both the streaming `kafka-egress`
and this chart's `opa-ingress`. Without both, every Kafka authorization times out.

Order: the allows are sync-wave -3, `default-deny-all` -2; the Deployments are at the default wave and the hooks at
waves 2-5, so everything starts under the full set.

Residual risks: pods that started before the deny keep their established connections (Cilium conntrack), so the deny
is only proven once each Deployment restarts under it. The JGroups rule is exercised only during a Keycloak rolling
update (step 4 below proves it). Flows kept from configuration only (above) are proven by `tests/45` stand-ins, not by
a real Job run, until the next sync reruns the hooks and the next Lakekeeper/Flink rollout runs their Jobs.

## Rollout and restart order

After `beluga-platform` syncs the policies, restart one at a time, waiting for each rollout:

1. `kubectl -n iam rollout restart deployment/openldap` (Recreate: a short directory outage; Keycloak's LDAP logins
   and Trino's LDAP lookups fail for those seconds).
2. `kubectl -n iam rollout restart deployment/opa` (Trino authz on a new pod).
3. `kubectl -n iam rollout restart deployment/openfga` (init containers reach the database under the deny).
4. `kubectl -n iam rollout restart deployment/keycloak` last (rolling: the new pod reaches the database and JOINs
   the old pod over JGroups 7800/57800 under the deny; if it does not become Ready, see the diagnosis below).

Wait with `kubectl -n iam rollout status deployment/<name> --timeout=300s` after each. The hooks rerun on the next
sync of `beluga-platform` (they are Sync hooks); `tests/45` requires a run created after the deny.

## Diagnosing a dropped flow

Symptoms are timeouts, not refusals:

- SSO: login pages at `https://sso.<baseDomain>` hang or return 504 from the gateway; OIDC clients (ArgoCD, Airflow,
  Superset, Grafana) fail their callback; Trino's OAuth2/Iceberg REST token fetch times out.
- LDAP: a federated user's login fails while the admin login works; Trino group lookups or password authentication
  time out; PostgreSQL `beluga-*` logins (pg_hba ldap) hang.
- Keycloak start-up: the new pod stays in `Init` (`wait-for-database`), never becomes Ready or logs JGroups `JOIN` retries (7800/57800).
- OpenFGA: the pod stays in `Init` (`wait-for-database`); Lakekeeper authorization calls fail.
- Metrics: the VictoriaMetrics `opa` target goes down.

1. Isolate the kubeconfig first (`AGENTS.md`), then confirm what is deployed:
   `kubectl -n iam get networkpolicy,ciliumnetworkpolicy --show-labels`.
2. Watch drops on the node that runs the pod:

   ```bash
   NODE="$(kubectl -n iam get pod -l app=keycloak -o jsonpath='{.items[0].spec.nodeName}')"
   AGENT="$(kubectl -n kube-system get pod -l k8s-app=cilium --field-selector "spec.nodeName=${NODE}" -o name)"
   kubectl -n kube-system exec "${AGENT}" -c cilium-agent -- hubble observe --namespace iam --verdict DROPPED -f
   ```

3. Fix forward by adding the missing allow (with its evidence) to the template and the render test, commit, push and
   let ArgoCD sync. `kubectl apply`/`delete` of a policy is reverted by selfHeal.

## Recovery without SSO (break-glass)

Use this when logins are broken and a fix-forward cannot wait. It needs only `kubectl` and the isolated kubeconfig;
the ArgoCD UI and CLI need SSO or the ArgoCD admin password and are not required.

```bash
# 1. Pause auto-sync on the Application CRs, parent first (beluga-root's selfHeal would otherwise restore the
#    child's syncPolicy). A running controller honours this at once.
kubectl -n argocd patch application beluga-root --type json -p '[{"op":"remove","path":"/spec/syncPolicy/automated"}]'
kubectl -n argocd patch application beluga-platform --type json -p '[{"op":"remove","path":"/spec/syncPolicy/automated"}]'
# 2. Delete the iam policy set by its label.
kubectl -n iam delete networkpolicy,ciliumnetworkpolicy -l beluga.internal/policy-set=iam-default-deny
# 3. Confirm nothing is left in iam.
kubectl -n iam get networkpolicy,ciliumnetworkpolicy
```

Every policy in `iam` carries the label (checked live before the change: the namespace has no untracked or upstream
policy), so the label delete removes everything; `--all` would do the same today but would also remove anything
added later without the label, so use the label. Deleting only `default-deny-all` is not enough: every remaining
policy that selects a pod keeps that pod isolated in its direction (`allow-cluster-dns` selects every pod for egress),
so the namespace is open again only when the whole set is gone. Note that this also removes the pre-existing
`openfga-ingress` restriction until the next sync. No restart is needed. If step 1 cannot run,
`kubectl -n argocd scale statefulset argocd-application-controller --replicas=0` stops every reconciliation
(selfHeal included); scale it back to 1 after the fix.

Then fix forward (or revert the commit and put `iam` back into `networkpolicy-baseline.yaml` and
`ACCEPTED_BASELINE_NAMESPACES` in the same revert), push, and re-enable auto-sync, child first:

```bash
kubectl -n argocd patch application beluga-platform --type merge -p '{"spec":{"syncPolicy":{"automated":{"prune":true,"selfHeal":true}}}}'
kubectl -n argocd patch application beluga-root --type merge -p '{"spec":{"syncPolicy":{"automated":{"prune":true,"selfHeal":true}}}}'
kubectl -n argocd get application beluga-root beluga-platform -o jsonpath='{range .items[*]}{.metadata.name} {.spec.syncPolicy.automated}{"\n"}{end}'
```

(`beluga-root` re-applies the committed `beluga-platform` Application anyway, so its syncPolicy returns to the git
state once the root syncs.) Policies select pods only: k3s, sshd and the API server stay reachable, so the cluster is
always recoverable with `kubectl`.

## Verification

Order: static first, then live after the sync and the restarts, then end to end.

- Static: `python3 tests/test_iam_netpol.py`, `python3 scripts/ci/check-networkpolicy-coverage.py`,
  `python3 scripts/ci/check-alerting-pipeline.py` (OPA 8181 only from Trino and VictoriaMetrics),
  `python3 scripts/ci/check-k8s-security-baseline.py`, `make validate`.
- Live, after the `beluga-platform` sync:
  1. Restart in the order above, then sync `beluga-platform` once more if the hook Jobs predate the deny.
  2. `bash tests/45-iam-netpol.sh` (with `BELUGA_GATEWAY_IP` set on Vagrant): the ten labelled policies and nothing
     else, every pod and hook started after the deny, Keycloak's database and `/health/ready`, OpenFGA's init
     containers, discovery/JWKS and an LDAP-federated password grant through `https://sso.<baseDomain>` (and a wrong
     password rejected), every legitimate client directly or by a labelled stand-in, unlisted callers and unlisted
     egress dropped, the VictoriaMetrics `opa` scrape up.
     The started-under-the-deny log check uses `scripts/common/log-scan.sh` as `tests/46` (#125): every network
     failure fails, before or after Ready, except the helper's reviewed cold-start allowlist (only VictoriaMetrics
     scrape timeouts, so nothing in iam is downgraded); a failed `kubectl logs` now fails the run.
  3. End to end: `tests/20` and `tests/22` (gateway SSO and the federated login), `tests/07` (Trino OAuth2 and OPA),
     `tests/30` (manager and Lakekeeper, OpenFGA authorization) and `tests/31-alerting-pipeline.sh`; then a browser login to ArgoCD, Airflow,
     Superset and Grafana through the gateway.
