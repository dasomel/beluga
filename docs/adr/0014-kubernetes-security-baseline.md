# ADR-0014: Kubernetes security baseline: per-namespace policy, Cilium CRDs and staging

English | [한국어](0014-kubernetes-security-baseline-ko.md)

- Status: Proposed (the #125 Change Package is still `Draft`; the decisions below are already applied on `main`
  and await the owner's acceptance)
- Date: 2026-12-04
- Owner: dasomel (#125 Change Package owner)
- Change Package: [`docs/change/125-k8s-security-baseline/`](../change/125-k8s-security-baseline/CHANGE.md)
  (`T-031`). Not to be confused with OpenForge's ADR-0014 (the portfolio baseline standard), which this ADR adopts.

## Context

Issue #125 adopts the OpenForge Kubernetes Zero Trust baseline at the `production` profile. The Change
Package (`CHANGE.md` "ADR threshold result") requires an ADR because the change crosses a security boundary and
brings in Cilium-specific policy CRDs, which cost portability. It names two choices to record: per-namespace
`NetworkPolicy` versus one cluster-wide `CiliumClusterwideNetworkPolicy`, and how default-deny is staged under
ArgoCD `selfHeal`.

Constraints that were already fixed before #125: k3s runs with `--disable-network-policy` and without kube-proxy,
so Cilium 1.20 (`kubeProxyReplacement=true`) is the only policy enforcer and already a hard dependency
(`T-003`, live check in
[`evidence-2026-12-04-live-sweep.md`](../change/125-k8s-security-baseline/evidence-2026-12-04-live-sweep.md)).
`beluga-platform` and `beluga-data` self-heal, so any manual policy change is reverted. `storage` and `governance`
already had a namespace-wide default-deny with a DNS allow.

The implementation PRs then applied default-deny to the other nine namespaces, one per PR, and verified each
live: `orchestration` #560, `analytics` #565, `database` #569, `streaming` #574/#576, `cert-manager` #580, `argocd`
#583, `iam` #585, `platform-system` #588 (`lakehouse` earlier, #212/#215). The decisions below are what those PRs
did. This ADR adds no decision that is not in that code.

## Options

- **(A) One cluster-wide `CiliumClusterwideNetworkPolicy` baseline.** Fewer objects, but every rule becomes a
  Cilium CRD, `make validate`'s portable checks (G7) would not see it, and a single object change affects every
  namespace at once.
- **(B) Per-namespace portable `NetworkPolicy`, with Cilium CRDs only where needed (chosen).** The pattern
  `storage`/`governance` already used. More objects, but each namespace is reviewed, rolled out and rolled back on
  its own, and G7 checks it statically.
- **Staging (S1) cluster-wide `policyAuditMode`.** Observable default-deny before enforcement, but it would turn
  off the already-enforced `apisix-admin-restrict` and `seaweedfs-data-plane-restrict` during the window
  (`tests/08` and `tests/09` would fail), and per-endpoint audit is not GitOps-declarable.
- **Staging (S2) per-namespace allows-first (chosen).** Inventory the namespace's real flows, ship the allows,
  then the deny, then verify required and denied flows live.

## Decisions

### D-K8SSEC-1: per-namespace default-deny with portable NetworkPolicy

Every namespace that runs Beluga workloads (`analytics`, `argocd`, `cert-manager`, `database`, `governance`, `iam`,
`lakehouse`, `orchestration`, `platform-system`, `storage`, `streaming`) has a namespace-wide `default-deny-all`
`NetworkPolicy` for Ingress and Egress plus a DNS allow and explicit allows. No `CiliumClusterwideNetworkPolicy`
is used for pod traffic. G7 (`check-networkpolicy-coverage.py`) fails on any workload namespace without both
directions; its baseline ceiling is empty.
Cost: about a dozen objects per namespace. Escape hatch: a namespace's PR is reverted on its own.

### D-K8SSEC-2: Cilium CRDs only for what NetworkPolicy cannot express

A `CiliumNetworkPolicy` is used only for:

- the Kubernetes API (`toEntities: [kube-apiserver]`), for pods that call it;
- API-server-initiated admission calls (`fromEntities: [kube-apiserver, host, remote-node]`, cert-manager webhook,
  D-NP-CM-1);
- named external hosts (`toFQDNs` with the DNS-proxy rule), such as Superset's and clickstream-gen's package index,
  `github.com` for `argocd-repo-server` and `api.github.com` for the manager. An `ipBlock` or `world` rule is not
  used for these (D-ALERT-14).

The gateway hairpin (`sso.<baseDomain>` from inside the cluster) is allowed by selecting the `platform-system`
`app=apisix` pods, not by an `ipBlock` on the VIP (#212/#215).
Cost: these rules are Cilium-only and do not port to another CNI. Cilium is already required for kube-proxy
replacement, so this adds no new dependency. Most of these policies sit behind a chart switch (for example
`certManager.ciliumEntityPolicies`, `argocd.ciliumPolicies`, `platformSystem.ciliumPolicies`), and the alerting
network contract (`scripts/ci/check-alerting-pipeline.py`) pins them.

### D-K8SSEC-3: allows first, then the deny, one namespace at a time

For each namespace: inventory its flows (repository plus live Hubble, including each workload's start-up path,
after the D-NP-STREAM-API-1 outage), ship the allows and `default-deny-all` in the same PR (in the #125 PRs from
#560 on, the allows at ArgoCD sync-wave -3 and the deny at -2; the earlier `lakehouse` policies, #212/#215, carry no
sync-wave), restart the long-lived pods under the deny, and run the namespace's live test (`tests/16`,
`tests/39`-`tests/46`). Order by blast radius, gateway (`platform-system`) last. No cluster-wide
`policyAuditMode`.
Cost: one PR and one live round per namespace. Escape hatch: `git revert` of the namespace PR.

### D-K8SSEC-4: label-scoped break-glass where the recovery path depends on the namespace

In `argocd`, `iam` and `platform-system`, the policies Beluga adds carry `beluga.internal/policy-set=<namespace>-default-deny`.
Break-glass pauses auto-sync by patching the Application CRs with `kubectl` (the ArgoCD UI, SSO or the gateway may be
what broke) and deletes only by that label, so upstream or older pod-scoped policies stay
(`CHANGE.md` "Rollback by enforcement type", the per-namespace runbooks).

## Not decided here

- Pod Security `enforce`: labels are `audit`/`warn` only (`T-010` phase 1); when to enforce is open.
- The `--strict` gate in `make validate` (`T-020`) and the SeaweedFS root init (`SE-009`).
- Cilium Host Firewall: `CHANGE.md` plans a host `CiliumClusterwideNetworkPolicy` in audit mode (`T-018`). It is
  not implemented, and this ADR does not decide it.

## Consequences

- A new workload namespace fails `make validate` until it has a default-deny with allows.
- A new external host or API caller needs a `CiliumNetworkPolicy` and a review of the alerting network contract.
- The live tests `tests/39`-`tests/46` are the regression check for each namespace's flows and run in `make test`.

## References

- [`CHANGE.md`](../change/125-k8s-security-baseline/CHANGE.md), [`TASKS.md`](../change/125-k8s-security-baseline/TASKS.md)
- [`docs/security-exceptions.md`](../security-exceptions.md), [`docs/security-gates.md`](../security-gates.md) (G6, G7)
- Runbooks: `docs/runbooks/*-network-policy.md`
- dasomel/openforge#77, OpenForge `docs/kubernetes-zero-trust-security-baseline.md`
