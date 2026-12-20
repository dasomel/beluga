# argocd namespace network policy

English | [한국어](argocd-network-policy-ko.md)

Decision: D-NP-ARGO-1 (namespace-wide default-deny for `argocd` with explicit allows for the GitOps paths, the
gateway, SSO and the metrics scrape), #125 T-011/T-015. Source:
[`argocd-network-policy.yaml`](../../gitops/charts/beluga-platform/templates/argocd-network-policy.yaml).

Status: static and render-verified (`tests/test_argocd_netpol.py`, `make validate`). The allow-list was checked
against live Hubble flows, the live objects and the pod logs before the change (below). **Not yet applied or
verified on a live cluster under the deny**: after the sync, check a refresh first, then restart the workloads in
the order below and run `tests/44-argocd-netpol.sh`.

This namespace is critical: it runs the ArgoCD that syncs this policy. A missing flow on the repo-server or the
application-controller path stops every sync, including the sync of a revert. Read
[Recovery](#recovery-without-argocd) before rolling out.

## Ownership and coexistence

The bootstrap (`scripts/gitops/01-argocd-bootstrap.sh`) creates the namespace and installs ArgoCD v3.5.0 from the
pinned upstream `install.yaml` (`VERSIONS.md`, `configs/upstream-artifacts.sha256`). `beluga-platform` already
renders the manager's get-only Role/RoleBinding in it (`manager.yaml`, D-MSSO-16), so the namespace's Beluga
policies live in that chart behind `argocd.ciliumPolicies` (default `true`). The workloads stay bootstrap-owned;
only the policies are GitOps-managed (selfHeal applies). The gate that pinned this gap was
`EXTRA_DEFAULT_DENY_BASELINE` in `check-k8s-security-baseline.py` (SE-012); `argocd` is removed from it.

Every Beluga policy carries the label `beluga.internal/policy-set=argocd-default-deny`. The upstream install ships
seven NetworkPolicies of its own, untracked by any Application:

| Upstream policy | Selects | Ingress it allows |
|---|---|---|
| `argocd-application-controller-network-policy` | controller | 8082 from any namespace |
| `argocd-applicationset-controller-network-policy` | appset controller | 7000, 8080 from any namespace |
| `argocd-dex-server-network-policy` | dex | 5556, 5557 from `argocd-server`; 5558 from any namespace |
| `argocd-notifications-controller-network-policy` | notifications controller | 9001 from any namespace |
| `argocd-redis-network-policy` | redis | 6379 from server, repo-server, controller |
| `argocd-repo-server-network-policy` | repo-server | 8081 from server, controller, notifications, appset; 8084 from any namespace |
| `argocd-server-network-policy` | server | everything (`ingress: [{}]`) |

All seven are Ingress-only. NetworkPolicies are additive, so they stay in force next to the Beluga set: every ArgoCD
pod was already isolated for ingress before this change, and their wider allows (the server from anywhere, the
metrics, appset and dex-metrics ports from any namespace) cannot be narrowed by the Beluga set. The Beluga ingress
rules restate what Beluga needs so the set stands on its own if the upstream policies are ever gone. What the
Beluga set adds is egress isolation for every pod in the namespace. **Never delete with `--all` in `argocd`**: only
the bootstrap re-creates the upstream policies.

## Workloads and their start-up paths

The pinned `install.yaml` has six Deployments and one StatefulSet; each pod is labeled only
`app.kubernetes.io/name=<name>`, none uses `hostNetwork`. There is no CMP sidecar, no commit-server (hydrator off),
and dex runs but is not configured (`argocd-cm` has `oidc.config`, no `dex.config`; dex logs "dex is not
configured").

| Pod | Start-up | Steady state |
|---|---|---|
| `argocd-application-controller` (StatefulSet) | API informers | API watches and applies; redis 6379; repo-server 8081; metrics 8082 |
| `argocd-repo-server` | init `copyutil` copies a binary (no network) | git `ls-remote`/fetch over HTTPS from `github.com`; redis 6379; serves 8081; metrics 8084. No API use |
| `argocd-server` | API (settings), redis | API; redis; repo-server 8081 (manifests, app details); OIDC issuer `https://sso.<baseDomain>` (discovery at the first `/auth/login`, token exchange at `/auth/callback`, JWKS for every ID token); serves 8080; metrics 8083 |
| `argocd-applicationset-controller` | API informers | API; repo-server 8081 for git generators (no ApplicationSet exists) |
| `argocd-notifications-controller` | API informers | API; repo-server 8081 (template functions); `argocd-notifications-cm` is empty, so no service or webhook egress; metrics 9001 |
| `argocd-dex-server` | API (reads `argocd-cm`/`argocd-secret` to build its config) | API watches only |
| `argocd-redis` | init `secret-init` runs `argocd admin redis-initial-password`: an API read or create of Secret `argocd-redis` at every start | none (serves 6379) |

The redis row is the D-NP-STREAM-API-1 lesson: `secret-init` calls the API only at pod start, so no steady-state
capture shows it (its log, "Argo CD Redis secret state confirmed", does). The API rule covers redis for that reason.

Remote content: every Application (`gitops/apps`, the `full` profile, `csp/kakao-cloud/gitops`) uses
`https://github.com/dasomel/beluga.git` with path sources (the Kakao app-of-apps has two, both on that repository).
No Helm repository chart, OCI source, source on another host, chart dependency, remote kustomize resource or
submodule exists, so `github.com` is the only host the
repo-server fetches from (`tests/test_argocd_netpol.py` fails if one is added).

## Live inventory (2026-12-04, before the change)

Objects: the seven pods above (1 replica each, on `worker-1`..`worker-3`); the seven upstream NetworkPolicies; no
CiliumNetworkPolicy; Applications `beluga-root`, `beluga-platform`, `beluga-data`, all Synced/Healthy at `eef6902`;
one AppProject `default`; no ApplicationSet; repository Secrets none (public repository).

Hubble: `hubble observe --namespace argocd` on all four Cilium agents (ring buffers 00:38-00:43 UTC plus a follow
capture 00:44-00:51 UTC), with read-only GETs through the gateway (`/`, `/api/v1/settings`, `/auth/login`,
`/api/version`) during the capture. No drops.

| Source | Destination | Port | Seen | Covered by |
|---|---|---|---|---|
| controller | API server 192.168.77.10 (`kube-apiserver` + `remote-node`) | 6443 | live | `beluga-argocd-kube-apiserver-egress` |
| controller | redis | 6379 | live | `beluga-argocd-application-controller-egress`, `beluga-argocd-redis-ingress` |
| controller | repo-server | 8081 | live | `beluga-argocd-application-controller-egress`, `beluga-argocd-repo-server-ingress` |
| server | API server | 6443 | live | `beluga-argocd-kube-apiserver-egress` |
| server | redis | 6379 | live | `beluga-argocd-server-egress`, `beluga-argocd-redis-ingress` |
| server | repo-server | 8081 | config (UI manifest views) | `beluga-argocd-server-egress`, `beluga-argocd-repo-server-ingress` |
| server | `sso.<baseDomain>` = gateway pod `platform-system/app=apisix` | 443 | config + logs ("Web login successful" 2026-12-03 20:31Z; `getent` in the pod resolves the name to the VIP 192.168.77.200) | `beluga-argocd-server-egress` |
| repo-server | `github.com` (20.200.245.247, `world`) | 443 | live | `beluga-argocd-repo-server-github-egress` |
| repo-server | redis | 6379 | live | `beluga-argocd-repo-server-egress`, `beluga-argocd-redis-ingress` |
| appset controller | API server | 6443 | live | `beluga-argocd-kube-apiserver-egress` |
| appset, notifications | repo-server | 8081 | config | `beluga-argocd-repo-client-egress` |
| notifications controller | API server | 6443 | live | `beluga-argocd-kube-apiserver-egress` |
| dex | API server | 6443 | live | `beluga-argocd-kube-apiserver-egress` |
| redis (`secret-init`) | API server | 6443 | start-up only (log) | `beluga-argocd-kube-apiserver-egress` |
| every pod | `kube-system/coredns` | 53 | live | `allow-cluster-dns` (+ the DNS proxy rule for the repo-server) |
| `platform-system/apisix` | server | 8080 | live | `beluga-argocd-server-ingress` |
| `platform-system/victoria-metrics-0` | controller 8082, server 8083, repo-server 8084, notifications 9001 | | live | the four `beluga-argocd-*-ingress` rules |
| node (`host`, kubelet probes) | server 8080, repo-server 8084, controller 8082, notifications 9001 | | live | not subject to policy |

Not observed and not allowed: the server to dex (dex is not configured), anything to the appset webhook 7000, any
internet egress other than `github.com` from the repo-server, any API call from the repo-server. The manager reads
the two Applications through the Kubernetes API (`manager-argocd-app-reader`), not the ArgoCD API.

## What is allowed

| Pod | Flow | Rule |
|---|---|---|
| any | -> `kube-system` `kube-dns` UDP/TCP 53 | `allow-cluster-dns` |
| server | `platform-system` `app=apisix` -> 8080; `app=victoria-metrics` -> 8083 | `beluga-argocd-server-ingress` |
| repo-server | controller, server, appset, notifications -> 8081; VictoriaMetrics -> 8084 | `beluga-argocd-repo-server-ingress` |
| redis | controller, server, repo-server -> 6379 | `beluga-argocd-redis-ingress` |
| controller | VictoriaMetrics -> 8082 | `beluga-argocd-application-controller-ingress` |
| notifications | VictoriaMetrics -> 9001 | `beluga-argocd-notifications-controller-ingress` |
| server | -> redis 6379, repo-server 8081, `platform-system` `app=apisix` 443 | `beluga-argocd-server-egress` |
| controller | -> redis 6379, repo-server 8081 | `beluga-argocd-application-controller-egress` |
| repo-server | -> redis 6379 | `beluga-argocd-repo-server-egress` |
| appset, notifications | -> repo-server 8081 | `beluga-argocd-repo-client-egress` |
| controller, server, appset, notifications, dex, redis | -> Kubernetes API (6443/443) | `CiliumNetworkPolicy` `beluga-argocd-kube-apiserver-egress` (`toEntities: kube-apiserver`) |
| repo-server | DNS through the Cilium DNS proxy; -> `github.com` 443 | `CiliumNetworkPolicy` `beluga-argocd-repo-server-github-egress` (`toFQDNs`) |
| none | everything else | `default-deny-all` |

Why `toFQDNs` for GitHub: an `ipBlock` on 443 is rejected by D-ALERT-14 and the `world` entity by D-ALERT-19, and
GitHub's address ranges change. DNS-proxy implications: only the repo-server's lookups go through the proxy (the
other pods keep plain `allow-cluster-dns`). The resolver path behind CoreDNS (master dnsmasq, D-POD-DNS-1) is
unchanged by the policy, but the proxy parses and re-packs every answer, so a malformed upstream answer such as the
bogus EDNS OPT record of 2026-12-02 could reach the repo-server cleaned up or as a different error: the
repo-server's own lookups (`tests/44` steps 3 and 4) are not evidence about that failure. `tests/36` therefore runs
its Go (EDNS) lookups of `github.com`, `ghcr.io` and `quay.io` from `argocd-server`, whose DNS is not proxied (the
test fails if a CiliumNetworkPolicy DNS rule ever selects it); it proves that CoreDNS's unmodified answers work for
Go clients, not how the proxy would handle a malformed answer. A Cilium agent restart on the repo-server's node
briefly delays its lookups; the FQDN allow learns addresses only from lookups made after the policy exists.
`codeload.github.com`, `api.github.com` and LFS hosts are not needed for git over HTTPS and are not allowed.
Residual risk: everything hosted on `github.com` is reachable from the repo-server, not only this repository. On
Kakao the nodes have no NAT (egress through the bastion squid, D1); if the repo-server is ever given
`HTTPS_PROXY`, replace this rule with an egress to the proxy first.

The gateway hairpin: `sso.<baseDomain>` resolves to the gateway (Vagrant: the LB VIP; Kakao: the fixed
`apisix-gateway` ClusterIP, D-KAKAO-2), which Cilium translates to the `apisix` pod on 443 before policy; the same
rule as `trino-egress` and `lakekeeper-egress`. Residual risk (as there): the server reaches every gateway route on
443, each behind its own auth.

The whole set, the default-deny included, is gated by `argocd.ciliumPolicies` (default `true`). Set it to `false`
only on a cluster without Cilium: without the two CiliumNetworkPolicies the deny would cut ArgoCD off the API and
GitHub, so `false` renders no argocd policy at all.

Order: the allows are ArgoCD sync-wave -3, `default-deny-all` -2. The bootstrap applies the rendered chart with
`kubectl apply` (no waves) after `install.yaml`, so on a new cluster all policies land together. ArgoCD is already
running by then, so the bootstrap next restarts the workloads whose pods predate `default-deny-all`, in the order
below, before it applies the root Application (#737, `restart_predating_deny` in `scripts/common/deny-restart.sh`);
a failure is listed at the end of the bootstrap and fails `make up`.

## Rollout and restart order

1. Merge, let ArgoCD sync `beluga-platform`. Steady-state flows are enforced at once for new connections (the
   repo-server opens a new connection to GitHub for each fetch), so check this first, within minutes:
   `kubectl -n argocd annotate application beluga-root argocd.argoproj.io/refresh=normal --overwrite`, then
   `kubectl -n argocd get applications` until all three show `Synced` at the new revision with a fresh
   `status.reconciledAt`. If that fails, go to [Recovery](#recovery-without-argocd) now.
2. Restart one workload at a time, waiting for each rollout, non-critical first and the GitOps path last, so a
   missing start-up flow is found while the sync path still works. Scripted form (restarts only workloads with a
   pod older than `default-deny-all`, waits for each rollout, stops at the first failure; a re-run restarts
   nothing): `KUBECONFIG=/tmp/beluga-kubeconfig.yaml bash scripts/gitops/restart-predating-deny.sh argocd`. It does
   not run the refresh below. The order (single source `scripts/common/deny-restart.sh`, also read by tests/44):
   `deployment/argocd-dex-server`, `deployment/argocd-notifications-controller`,
   `deployment/argocd-applicationset-controller`, `deployment/argocd-server` (then log in through
   `https://argocd.<baseDomain>`), `deployment/argocd-redis` (cache loss only; proves `secret-init`),
   `deployment/argocd-repo-server`, and last `statefulset/argocd-application-controller`.
   Each: `kubectl -n argocd rollout restart <workload> && kubectl -n argocd rollout status <workload> --timeout=180s`,
   then a refresh as in step 1.
3. `bash tests/44-argocd-netpol.sh` (with `BELUGA_GATEWAY_IP` set), then `tests/36`, `tests/20`, `tests/22`,
   `tests/31`.

## Diagnosing a dropped flow

Symptoms: a timeout, not a refusal. Applications show `ComparisonError` with `dial tcp ... i/o timeout` or
`context deadline exceeded` (repo-server to GitHub, controller to repo-server), `Unknown` sync status, the UI
returns 504 through the gateway, the SSO login fails at `/auth/callback`, or a restarted pod never becomes Ready
(redis `secret-init`, dex).

1. Isolate the kubeconfig first (`AGENTS.md`), then confirm what is deployed:
   `kubectl -n argocd get networkpolicy,ciliumnetworkpolicy --show-labels`.
2. Watch drops on the node that runs the pod:

   ```bash
   NODE="$(kubectl -n argocd get pod -l app.kubernetes.io/name=argocd-repo-server -o jsonpath='{.items[0].spec.nodeName}')"
   AGENT="$(kubectl -n kube-system get pod -l k8s-app=cilium --field-selector "spec.nodeName=${NODE}" -o name)"
   kubectl -n kube-system exec "${AGENT}" -c cilium-agent -- hubble observe --namespace argocd --verdict DROPPED -f
   ```

3. FQDN path: `kubectl -n kube-system exec "${AGENT}" -c cilium-agent -- cilium fqdn cache list | grep github`
   shows the learned addresses; an empty list means the repo-server's lookups did not pass the DNS proxy.
4. Fix forward by adding the missing allow (with its evidence) to the template and the render test, commit, push
   and let ArgoCD sync, if ArgoCD can still sync. If it cannot, use the recovery below; `kubectl apply` of a
   policy alone is reverted by selfHeal.

## Recovery without ArgoCD

If ArgoCD cannot sync (repo-server cannot fetch, controller cannot reach the repo-server or the API), it cannot
sync the revert either. The `argocd` CLI and UI may be down too, so **pausing auto-sync through `argocd app set` is
not available**. Everything below uses only `kubectl` against the API server, which the policies never block (they
select pods only):

```bash
# 1. Pause auto-sync on the Application CRs with kubectl, parent first (beluga-root's selfHeal would
#    otherwise restore the child's syncPolicy). If the controller is running it honours this at once.
kubectl -n argocd patch application beluga-root --type json -p '[{"op":"remove","path":"/spec/syncPolicy/automated"}]'
kubectl -n argocd patch application beluga-platform --type json -p '[{"op":"remove","path":"/spec/syncPolicy/automated"}]'
# 1b. Removing `automated` does not cancel a sync already in flight or its retries, which can re-apply the policies
#     after step 2. Clear the pending operation; an error that the path does not exist means none was in flight.
kubectl -n argocd patch application beluga-root --type json -p '[{"op":"remove","path":"/operation"}]' || true
kubectl -n argocd patch application beluga-platform --type json -p '[{"op":"remove","path":"/operation"}]' || true
# 2. Delete exactly the Beluga policies, by label (never --all: that also destroys the upstream policies).
kubectl -n argocd delete networkpolicy,ciliumnetworkpolicy -l beluga.internal/policy-set=argocd-default-deny
# 3. Confirm only the seven upstream argocd-*-network-policy objects remain.
kubectl -n argocd get networkpolicy,ciliumnetworkpolicy
```

Deleting only `default-deny-all` is not enough: every remaining Beluga policy that selects a pod keeps that pod
isolated in its direction (for example `allow-cluster-dns` selects every pod for egress), so egress is open again
only when the whole labelled set is gone. No restart is needed. If step 1 cannot run (the Application CRs are not
the issue but you need ArgoCD to stop reconciling immediately), `kubectl -n argocd scale statefulset
argocd-application-controller --replicas=0` stops every reconciliation, selfHeal included; scale it back to 1 after
the fix.

Then fix in git (add the missing allow, or `git revert` the D-NP-ARGO-1 commit and re-add `argocd` to
`EXTRA_DEFAULT_DENY_BASELINE`), push, and re-enable auto-sync, child first:

```bash
kubectl -n argocd patch application beluga-platform --type merge -p '{"spec":{"syncPolicy":{"automated":{"prune":true,"selfHeal":true}}}}'
kubectl -n argocd patch application beluga-root --type merge -p '{"spec":{"syncPolicy":{"automated":{"prune":true,"selfHeal":true}}}}'
kubectl -n argocd get application beluga-root beluga-platform -o jsonpath='{range .items[*]}{.metadata.name} {.spec.syncPolicy.automated}{"\n"}{end}'
```

(`beluga-root` re-applies the committed `beluga-platform` Application anyway, so its syncPolicy returns to the
git state once the root syncs.)

### Restoring the upstream policies

If the seven upstream policies were deleted (for example by a `delete --all`), re-apply them from the same pinned
manifest the bootstrap installs, after checking its checksum against `configs/upstream-artifacts.sha256`:

```bash
URL=https://raw.githubusercontent.com/argoproj/argo-cd/v3.5.0/manifests/install.yaml
curl -fsSL "${URL}" -o /tmp/argocd-install.yaml
grep -F "${URL}" configs/upstream-artifacts.sha256   # compare with: shasum -a 256 /tmp/argocd-install.yaml
python3 -c 'import sys; d=open(sys.argv[1]).read().split("\n---\n"); print("\n---\n".join(x for x in d if "\nkind: NetworkPolicy\n" in "\n"+x+"\n"))' \
  /tmp/argocd-install.yaml | kubectl apply --server-side --force-conflicts -n argocd -f -
```

Re-running the bootstrap's install step (`kubectl apply --server-side --force-conflicts -n argocd -f` of the whole
verified manifest, as `01-argocd-bootstrap.sh` does) also restores them; it re-applies every upstream object.

## Verification

- Static: `python3 tests/test_argocd_netpol.py`, `python3 scripts/ci/check-k8s-security-baseline.py`,
  `python3 tests/15-k8s-security-baseline-inventory.py`, `python3 scripts/ci/check-networkpolicy-coverage.py`,
  `python3 scripts/ci/check-alerting-pipeline.py` (alerting network contract: both CiliumNetworkPolicies and the
  VictoriaMetrics-only metrics rules).
- Live, after the `beluga-platform` sync and the restarts above: `bash tests/44-argocd-netpol.sh` (policies and
  upstream set present, pods newer than the deny with clean logs, repo-server `git ls-remote` and a Go fetch from
  GitHub, a refresh of all three Applications reaching Synced/Healthy at HEAD, UI/API through the gateway, issuer
  discovery, `/auth/login` redirect and a full SSO login, egress probes from the real pods, ingress from unlisted
  pods dropped, the VictoriaMetrics argocd jobs up). Then `tests/36` (Go DNS from the unproxied `argocd-server`,
  `github.com`, `ghcr.io`, `quay.io`),
  `tests/20` and `tests/22` (gateway SSO), `tests/31` (alerting series).
