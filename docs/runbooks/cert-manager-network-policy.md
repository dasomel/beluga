# cert-manager namespace network policy

English | [한국어](cert-manager-network-policy-ko.md)

Decision: D-NP-CM-1 (namespace-wide default-deny for `cert-manager` with explicit allows for the API server path in
both directions and the metrics scrape), #125 T-011/T-015. Source:
[`cert-manager-network-policy.yaml`](../../gitops/charts/beluga-platform/templates/cert-manager-network-policy.yaml).

Status: static and render-verified (`tests/test_cert_manager_netpol.py`, `make validate`). The allow-list was checked
against live Hubble flows and the live objects before the change (below). **Not yet applied or verified on a live
cluster under the deny**: restart the three Deployments after the sync and run `tests/43-cert-manager-netpol.sh`.

## Ownership

The bootstrap (`scripts/gitops/01-argocd-bootstrap.sh`) creates the namespace and installs cert-manager v1.21.1 from
the pinned upstream `cert-manager.yaml` (`VERSIONS.md`, `configs/upstream-artifacts.sha256`) before ArgoCD exists.
`beluga-platform` already declares the `cert-manager` Namespace (`platform-services.yaml`, Pod Security labels) and
owns the `beluga-internal-ca` Certificate in it (`cert-manager-issuer.yaml`), so the namespace's policies live in the
same chart behind the same `certManager.enabled` switch. The workloads stay bootstrap-owned; only the policies are
GitOps-managed (selfHeal applies). The gate that pinned this gap was `EXTRA_DEFAULT_DENY_BASELINE` in
`check-k8s-security-baseline.py` (not G7: the chart renders no workload here); `cert-manager` is removed from it.

## Workloads and their start-up paths

The pinned static manifest has three Deployments and nothing else that runs: no init containers, no `hostNetwork`,
no Job (the Helm-only `startupapicheck` is not in the static manifest). All three pods carry
`app.kubernetes.io/instance=cert-manager`.

| Pod | Start-up | Steady state |
|---|---|---|
| controller (`component=controller`) | API: leader-election Lease `kube-system/cert-manager-controller`, informers, the CA Secret of `beluga-internal-ca-issuer` | API watches and writes (Certificates, CertificateRequests, Secrets, Lease renewals); metrics 9402 |
| cainjector (`component=cainjector`) | API: Lease `kube-system/cert-manager-cainjector-leader-election`, first injection of `caBundle` into the webhook configurations | API watches and patches; metrics 9402 |
| webhook (`component=webhook`) | API: creates or reads its serving CA Secret `cert-manager-webhook-ca` (dynamic serving, `--secure-port=10250`) | serves admission on 10250 for every `cert-manager.io`/`acme.cert-manager.io` object in the cluster (`failurePolicy: Fail`); API reads; metrics 9402 |

Every start-up dependency is the API server, which is the lesson of D-NP-STREAM-API-1 (a steady-state capture
misses start-up reads): the API rule covers all three pods, not only the ones seen calling the API.

## Live inventory (2026-12-03/04, before the change)

Objects: the three Deployments above (1 replica each; controller and webhook on `master-1`, cainjector on a
worker); no NetworkPolicy in the namespace; ClusterIssuers `selfsigned-bootstrap` (selfSigned) and
`beluga-internal-ca-issuer` (CA); one namespaced Issuer `cnpg-system/selfsigned-issuer` (selfSigned, from the Barman
Cloud plugin manifest); no ACME Order/Challenge. Validating and mutating webhook `webhook.cert-manager.io`,
`sideEffects: None`, `failurePolicy: Fail`, Service `cert-manager-webhook` 443 -> `https` (10250). CRD conversion
strategy `None` (no conversion webhook).

Hubble: `hubble observe --namespace cert-manager` on all four Cilium agents, ring buffers from about 23:50 UTC plus a
follow capture 23:53-00:05 UTC. No drops.

| Source | Destination | Port | Covered by |
|---|---|---|---|
| controller (`master-1`) | API server 192.168.77.10 (`host`, carries `reserved:kube-apiserver`) | 6443 | `cert-manager-kube-apiserver-egress` |
| cainjector (worker) | API server 192.168.77.10 (`kube-apiserver`) | 6443 | `cert-manager-kube-apiserver-egress` |
| webhook (`master-1`) | API server 192.168.77.10 (`host`) | 6443 | `cert-manager-kube-apiserver-egress` |
| `platform-system/victoria-metrics-0` | controller, cainjector, webhook | 9402 | `cert-manager-metrics-ingress` |
| node (`host`, kubelet probes) | webhook 6080, controller 9403 | | not subject to policy |
| API server, from `master-1`'s `cilium_host` 10.42.0.193 (identity 1: `reserved:host` + `reserved:kube-apiserver`) | webhook (`master-1`) | 10250 | `cert-manager-webhook-apiserver-ingress` |

The admission row was not in the passive capture (admission happens only on a write of a cert-manager object). It
was observed live by the independent review (Hubble, 2026-12-04) during a `kubectl apply --dry-run=server` of a
Certificate: FORWARDED from 10.42.0.193 as identity 1. For a webhook scheduled on a worker the same review used a
stand-in, the API server calling `metrics-server` on `worker-1` at 10250: the source was again 10.42.0.193, there as
identity 6 (`reserved:remote-node` only). Not seen and kept from configuration: DNS (the pods use the API server IP
from the in-cluster environment; the rule is the mandatory first exception of every covered namespace).

Identities checked with `cilium identity get` and `cilium ip list`: on the API server's own node the API server is
identity 1 (`reserved:host` + `reserved:kube-apiserver`); on other nodes 192.168.77.10 is
`reserved:kube-apiserver` + `reserved:remote-node`, but `master-1`'s `cilium_host` address (10.42.0.193) is
`reserved:remote-node` only.

## What is allowed

| Pod (label) | Flow | Rule | Why |
|---|---|---|---|
| any | -> `kube-system` `kube-dns` UDP/TCP 53 | `allow-cluster-dns` | name resolution |
| all three (`app.kubernetes.io/instance=cert-manager`) | `platform-system` `app=victoria-metrics` -> 9402 | `cert-manager-metrics-ingress` | `files/observability/scrape.yml` job `cert-manager`; `victoria-metrics-egress` already names cert-manager 9402 |
| all three | -> Kubernetes API (6443/443) | `CiliumNetworkPolicy` `cert-manager-kube-apiserver-egress` (`toEntities: kube-apiserver`) | start-up and steady-state API use above |
| webhook (`component=webhook`) | `kube-apiserver`, `host`, `remote-node` entities -> 10250 | `CiliumNetworkPolicy` `cert-manager-webhook-apiserver-ingress` (`fromEntities`) | admission calls |

Why `fromEntities` for the webhook: admission calls come from the API server, not from a pod, so a NetworkPolicy
`podSelector`/`namespaceSelector` cannot admit them. Observed live (above): the API server dials the webhook from its
node's `cilium_host` address. With the webhook on the API server's node that source is identity 1 (`host` +
`kube-apiserver`); with the webhook on a worker it is `remote-node` only, with no `kube-apiserver` label. An API
server outside the cluster would be `kube-apiserver`. All three are listed so the webhook works wherever it is
scheduled and on every supported environment.

The whole policy set, the default-deny included, is gated by `certManager.ciliumEntityPolicies` (default `true`).
Set it to `false` only on a cluster without Cilium: without the two CiliumNetworkPolicies the deny would cut
cert-manager off the API and the webhook off admission, so `false` renders no cert-manager policy at all (the
namespace is unrestricted, as before D-NP-CM-1). `tests/43` requires the full set.

Not allowed on purpose: any pod (including other cert-manager pods) to 10250, 9402, 9403 or 6080; any egress except
DNS and the API server. The controller needs no external egress because every issuer is `selfSigned` or `ca`; an
ACME, Vault or Venafi issuer would need an explicit allow here first (`tests/test_cert_manager_netpol.py` fails on
one). Kubelet probes come from the node and are not affected.

Order: the allows are ArgoCD sync-wave -3 (the same wave as the `beluga-internal-ca` Certificate, which the webhook
admits before the deny exists), `default-deny-all` -2, the `internal-ca-distribution` Job -1. The namespace exists
before ArgoCD (bootstrap `ensure_infra_namespace cert-manager`).

Residual risk: `remote-node` also covers host-network processes on other nodes, which can therefore open a TLS
connection to the webhook's admission port (no client authentication; it only answers admission reviews). Pods that
started before the deny keep their established connections (Cilium conntrack), so the deny is only proven once the
three Deployments restart under it.

## Diagnosing a dropped flow

Symptoms: a timeout, not a refusal.

- Webhook path: any `kubectl apply` or ArgoCD sync of a Certificate, Issuer or ClusterIssuer fails with
  `failed calling webhook "webhook.cert-manager.io" ... context deadline exceeded` (30 s timeout). This blocks
  `beluga-platform` and `beluga-data` syncs that touch such an object.
- API path: Certificates stop renewing or a new one stays `Issuing`; the Leases in `kube-system` stop renewing; the
  webhook configurations lose their `caBundle` after a cainjector restart; pod logs show API timeouts.
- Metrics: the VictoriaMetrics `cert-manager` targets go down.

1. Isolate the kubeconfig first (`AGENTS.md`), then confirm what is deployed:
   `kubectl -n cert-manager get networkpolicy,ciliumnetworkpolicy`.
2. Watch drops on the node that runs the pod (for the webhook, any node can be the source):

   ```bash
   NODE="$(kubectl -n cert-manager get pod -l app.kubernetes.io/component=webhook -o jsonpath='{.items[0].spec.nodeName}')"
   AGENT="$(kubectl -n kube-system get pod -l k8s-app=cilium --field-selector "spec.nodeName=${NODE}" -o name)"
   kubectl -n kube-system exec "${AGENT}" -c cilium-agent -- hubble observe --namespace cert-manager --verdict DROPPED -f
   ```

   A drop on 10250 names the source identity; if it is not one of `kube-apiserver`/`host`/`remote-node`, that is the
   missing entity.
3. Webhook check without writing anything: `kubectl apply --dry-run=server -f <a Certificate manifest>`.
4. Fix forward by adding the missing allow (with its evidence) to the template and the render test, commit, push
   and let ArgoCD sync. `kubectl apply`/`delete` of a policy is reverted by selfHeal.

## Rollback

Preferred: add the missing allow (above). Otherwise revert the commit, push, and let ArgoCD sync `beluga-platform`
(`prune: true` removes the five policies). Re-add `cert-manager` to `EXTRA_DEFAULT_DENY_BASELINE` in the same revert.

If the webhook path is what broke, the revert sync can itself fail: ArgoCD applies the `beluga-internal-ca`
Certificate (wave -3) before it prunes, and that update needs the webhook. Break-glass: disable auto-sync on the
parent `beluga-root` first, then on `beluga-platform` (`argocd app set beluga-root --sync-policy none`,
`argocd app set beluga-platform --sync-policy none`), then
`kubectl -n cert-manager delete networkpolicy,ciliumnetworkpolicy --all`, and fix forward. Deleting only
`default-deny-all` is not enough: every remaining policy that selects a pod keeps that pod isolated in its direction
(the webhook's ingress through `cert-manager-webhook-apiserver-ingress` and `cert-manager-metrics-ingress`, every pod's
egress through `allow-cluster-dns` and `cert-manager-kube-apiserver-egress`), so the namespace is open again only when
all five are gone.
Once the fix is in git, re-enable both (`argocd app set beluga-platform --sync-policy automated --auto-prune
--self-heal`, then the same for `beluga-root`) and check `argocd app get <app> -o json | jq '.spec.syncPolicy.automated'`. (The `kubectl patch` equivalent, verified live, and the field-manager cleanup afterwards are in the [GitOps break-glass runbook](gitops-break-glass.md).)

Policies select pods only: k3s, sshd and the API server stay reachable, so the cluster is always recoverable with
`kubectl`. Removing the policies needs no restart.

## Verification

- Static: `python3 tests/test_cert_manager_netpol.py`, `python3 scripts/ci/check-k8s-security-baseline.py`,
  `python3 tests/15-k8s-security-baseline-inventory.py`, `python3 scripts/ci/check-networkpolicy-coverage.py`,
  `python3 scripts/ci/check-alerting-pipeline.py` (alerting network contract: both CiliumNetworkPolicies and the
  VictoriaMetrics-only 9402 rule).
- Live, after the `beluga-platform` sync:
  1. Restart under the deny, webhook last (a 1-replica Deployment surges a new pod before the old one stops):
     `kubectl -n cert-manager rollout restart deployment/cert-manager-cainjector deployment/cert-manager`, wait for
     both rollouts, then `kubectl -n cert-manager rollout restart deployment/cert-manager-webhook` and wait.
     Scripted form, still webhook last but one workload at a time (controller, cainjector, webhook; single source `scripts/common/deny-restart.sh`, also read by
     tests/43), restarting only workloads with a pod older than `default-deny-all`; a re-run restarts nothing:
     `KUBECONFIG=/tmp/beluga-kubeconfig.yaml bash scripts/gitops/restart-predating-deny.sh cert-manager`. A clean
     bootstrap runs it after the `beluga-platform` apply (#737).
     Readiness comes from kubelet probes and does not prove admission; step 2 does.
  2. `bash tests/43-cert-manager-netpol.sh`: pods newer than the deny, both Leases held by the new pods and renewed,
     `caBundle` injected, a server-side dry-run admitted and an invalid one rejected by the webhook itself, a
     throwaway Certificate issued, every Certificate Ready, the VictoriaMetrics scrape up, ingress from unlisted
     pods dropped, egress limited to DNS and the API server.
  3. End to end: `tests/10-tls-identity-boundary.sh` (issued TLS Secrets in use), `tests/31-alerting-pipeline.sh`
     (cert-manager series), and an ArgoCD sync of `beluga-platform` and `beluga-data` that applies their
     Certificates.
