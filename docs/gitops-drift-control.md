# GitOps Configuration Drift Control (Proposal)

English | [한국어](gitops-drift-control-ko.md)

Refs [Issue #39](https://github.com/dasomel/beluga/issues/39) ("Detect and enforce GitOps configuration drift").

> **Status: PROPOSAL. Documentation only.** No script, Application, policy or CI workflow is changed. This document builds on
> what already exists: [Authoritative Configuration Sources](configuration-sources.md) (criterion 1) and the read-only
> `make drift-live` check. Repository statements carry a `file:line` read at the commit this document was written against.
> Live statements come from read-only commands run on 2026-10-07 (~14:07 UTC), labelled **L#**; unmeasured items are **not
> verified live**. External statements cite an official page `[S#]` (accessed 2026-10-07) or say **no official recommendation**.
> Items marked **Proposed** or **Owner decision** have no basis in the repository.
>
> **Update (2026-12-20, #39 slice, T1/T5 partial):** `check-live-drift.py` now emits `expected` and checks the presence of
> untracked Service/NetworkPolicy/Role/RoleBinding objects (sections 2.2, 3, 7). The repository facts below are updated;
> the 2026-10-07 live measurements (2.3) are not, and the new check is **not verified live** in this document.
>
> **Update (2026-12-20, #39 slice, T7):** `make release-preflight RELEASE_REV=<sha>` implements the release preflight (4.5,
> T7: deployed SHA before promotion, release SHA after promotion); `drift-live` adds the live-only `syncpolicy` rule and treats a kubectl permission error as exit 2 that
> `--skip-if-unreachable` cannot skip (2.2). Offline unit tests only: both are **not verified live** in this document.
>
> **Update (2026-12-20, #39 slice, T6):** the break-glass procedure is the runbook
> [`runbooks/gitops-break-glass.md`](runbooks/gitops-break-glass.md) (4.3, G6, T6). Its `kubectl` pause/restore commands, the
> field-manager cleanup and the `syncpolicy` findings while paused were dry-run on the Vagrant lab on 2026-12-20 (live
> cluster evidence, summarised in the runbook); committing the change to Git, `beluga-data` and `argocd app set` were not
> exercised. Approver and maximum duration remain owner decision D2.

---

## 1. Purpose and issue mapping

| Issue #39 acceptance criterion | State today | Where addressed here |
|---|---|---|
| Authoritative configuration sources documented | Done: [`configuration-sources.md` section 1](configuration-sources.md) | not repeated |
| Material drift detected and reported | Partly: on demand, for the covered scope (2.2) | sections 3, 4.2, 4.4 |
| Unauthorized live changes distinguished from expected generated state | Partly: classification exists for the covered scope | sections 3, 4.1 |
| Reconciliation procedure repeatable | Partly: break-glass [runbook](runbooks/gitops-break-glass.md) dry-run 2026-12-20; enforcement mode and approver/duration (D1/D2) open | section 4.3 |
| Drift evidence retained for operational review | Artifact only (manual) | section 4.4 |

---

## 2. Current state (verified)

### 2.1 Enforcement by ArgoCD

| Fact | Evidence |
|---|---|
| Both workload Applications have `automated: {prune: true, selfHeal: true}` plus `ServerSideApply=true`; `beluga-data` adds `RespectIgnoreDifferences=true` and one `ignoreDifferences` rule (StatefulSet `volumeClaimTemplates` API-defaulted fields) | [`beluga-data.yaml:20-26`](../gitops/apps/beluga-data.yaml#L20-L26), [`:30-37`](../gitops/apps/beluga-data.yaml#L30-L37); `ignoreDifferences` semantics [S4] |
| ArgoCD documents the automatic sync interval as the `timeout.reconciliation` ConfigMap value, default 120 s plus 60 s jitter, and that `selfHeal` retries after the self-heal timeout (5 s default) [S1]. The live `argocd-cm` does not override `timeout.reconciliation` (L2), so the default applies | [S1], L2 |
| Self-heal reverts out-of-band edits quietly, including fixes that were committed but not pushed; this has already cost debugging time | [`mistakes-log.md:49`](mistakes-log.md#L49), [`:63`](mistakes-log.md#L63) |
| ArgoCD only automates one sync per unique (commit, parameters) pair and does not retry a failed attempt on the same commit [S1]; a stuck hook can pin an Application | [S1], [`mistakes-log.md:53`](mistakes-log.md#L53), [`:86`](mistakes-log.md#L86) |

### 2.2 `make drift-live` (existing)

| Fact | Evidence |
|---|---|
| Read-only (`kubectl get` only); exit 0 clean, 1 unauthorized, 2 unreachable/unverifiable revision/permission denied; **not** part of `make validate` (its offline unit tests are). A kubectl permission or credential error (Forbidden, Unauthorized, "provide credentials", exec-plugin/getting-credentials failure) is a plain exit 2 ("permission denied, NOT a drift verdict") that `--skip-if-unreachable` does **not** skip; only connection failures count as unreachable | [`Makefile:294-302`](../Makefile#L294-L302), [`Makefile:197-198`](../Makefile#L197-L198), [`check-live-drift.py:103-105`](../scripts/ops/check-live-drift.py#L103-L105) |
| Classes: `expected`, `tolerated`, `unauthorized`; checks: sync revision, tracked-resource OutOfSync, per-container image vs chart render, missing/undeclared workloads, health reported as tolerated, `untracked` objects, stale `baseline` entries and `syncpolicy`. `expected` is emitted only by the `untracked` check (objects generated by a controller or by an Argo-tracked owner) | [`check-live-drift.py:7-35`](../scripts/ops/check-live-drift.py#L7-L35) |
| `syncpolicy` rule (live-only property, #39 T7 slice): for each expected Application present live, if the committed `gitops/apps/*.yaml` Application declares `spec.syncPolicy.automated.prune` or `.selfHeal` true and the live value is not true (`automated` absent, the flag false or absent, or `automated.enabled: false`), the finding is `unauthorized` (sync paused or the policy edited out of band: record a break-glass exception and restore). Applications without a committed `automated` flag are not compared; the committed set is always `gitops/apps` (the Kakao and full-profile Applications declare the same `automated` values). An unreadable committed Application is exit 2. Consequence: the break-glass pause in 4.3 (`--sync-policy none`) is reported as unauthorized drift until sync is re-enabled | [`check-live-drift.py:29-32`](../scripts/ops/check-live-drift.py#L29-L32), [`:343`](../scripts/ops/check-live-drift.py#L343), [`:371`](../scripts/ops/check-live-drift.py#L371) |
| `untracked` check (#39 slice): lists every live Service, NetworkPolicy, Role and RoleBinding in each namespace that holds at least one Argo-tracked namespaced resource of the expected Applications (scope read from live `status.resources`, never hardcoded) and matches it to Argo-tracked resources by group/kind/namespace/name. Not Argo-tracked: `expected` with a controller ownerReference (owner existence **not** verified) or an ownerReference to an Argo-tracked owner in the same namespace (Strimzi sets `controller: false` on what it generates from the `Kafka` CR); `tolerated` on an exact kind/namespace/name match in the reviewed baseline `scripts/ops/drift-untracked-baseline.yaml`, whose `source` must be a locked artifact `url:` of `scripts/ci/bootstrap-upstream-images.yaml` (content of tolerated objects **not** checked); otherwise `unauthorized`. A baseline entry that tolerates nothing is a `tolerated` `baseline` finding. Live mode adds one read-only `kubectl get services,networkpolicies,roles,rolebindings`; in file modes without the objects input the report says `untracked_checked: false` and prints that the check was NOT performed. Limits: an object carrying a controller ownerReference, or any ownerReference naming an Argo-tracked owner (e.g. a forged reference to the real owner's UID), is classed `expected`, so deliberate tampering can evade the check; it detects accidental/unauthorized drift, not an adversarial actor. Bumping the ArgoCD, cert-manager, Strimzi or Flink operator `url:` in `scripts/ci/bootstrap-upstream-images.yaml` fails `test_committed_baseline_loads_with_locked_sources` and `make drift-live` (exit 2) until the baseline `source` URLs are updated and the entries re-checked against a live bootstrap | [`check-live-drift.py:22-28`](../scripts/ops/check-live-drift.py#L22-L28), [`:412`](../scripts/ops/check-live-drift.py#L412), [`:467`](../scripts/ops/check-live-drift.py#L467), [`drift-untracked-baseline.yaml`](../scripts/ops/drift-untracked-baseline.yaml) |
| Stated coverage limit: Applications (sync status/revision, automated prune/selfHeal vs Git), tracked-resource sync status, workload images, and the **presence** of Service/NetworkPolicy/Role/RoleBinding objects in GitOps-managed namespaces; their **content** is not compared beyond Argo sync status; **not** ClusterRole/ClusterRoleBinding, ConfigMap/Secret contents, or namespaces without Argo-tracked resources (e.g. `kube-system`, `metallb-system`, `cnpg-system`, `cilium-secrets`, `default`, `kube-public`); workloads neither chart-rendered nor Argo-tracked (operators, upstream manifests, add-ons) are `skipped` and their images are not checked | [`check-live-drift.py:37-47`](../scripts/ops/check-live-drift.py#L37-L47) |
| Evidence artifact: `--out <file>` writes deterministic JSON; storage and review are manual, no scheduler and no retention | [`configuration-sources.md` section 4](configuration-sources.md#L101), [`Makefile:294-302`](../Makefile#L294-L302) |
| Expected generated state is documented (credentials, operator-generated Secrets/Certificates, API-server defaults, sync-hook Jobs) | [`configuration-sources.md` section 2](configuration-sources.md#L34) |
| Static gates already prevent several prohibited changes before merge (image pinning, NetworkPolicy coverage, security baseline, plaintext identity endpoints, Kafka listener security); see [security gates](security-gates.md) | [`Makefile:64-120`](../Makefile#L64-L120) |

### 2.3 Live measurements (read-only, 2026-10-07)

| # | Command | Result |
|---|---|---|
| L1 | `kubectl -n argocd get applications` and `-o json` | 3 Applications (`beluga-root`, `beluga-platform`, `beluga-data`), all Synced/Healthy at `9f74c2be...` **as of the measurement (2026-10-07 ~14:07 UTC)**, equal to `origin/main` at that time (it has moved since); `selfHeal`, `prune` true on all three; only `beluga-data` has `ignoreDifferences` (the StatefulSet rule above); no `retry` block |
| L2 | `kubectl -n argocd get cm argocd-cm -o json` (keys) | only `resource.customizations.ignoreResourceUpdates.*` and `resource.exclusions`; no `timeout.reconciliation` |
| L3 | `kubectl -n argocd get cm argocd-notifications-cm` | `DATA 0`: no notification triggers or services; no alerting stack exists (see [monitoring coverage](monitoring-alerting-coverage.md) L1) |
| L4 | `make drift-live DRIFT_ARGS="--expect-revision 9f74c2be... --out <scratch>"` (revision as of the measurement, ~14:07 UTC) | `RESULT: PASS (no unauthorized drift)`; summary `expected 0 / tolerated 15 / unauthorized 0`; all 15 findings are `resource` with "no sync status reported (sync-hook / untracked)", e.g. `ConfigMap/streaming/flink-sql-files`; 14 workload images checked of 42 live workloads, 28 skipped |
| L5 | `kubectl get networkpolicy -A --no-headers \| wc -l`; `kubectl get clusterrolebinding` count | 25 NetworkPolicies, 83 ClusterRoleBindings exist; whether each is Argo-tracked or upstream was **not verified** |

---

## 3. Gaps against the acceptance criteria

| # | Gap | Why it matters |
|---|---|---|
| G1 | **Transient drift is invisible.** `selfHeal` corrects tracked resources within the reconciliation window, and `drift-live` is a point-in-time snapshot with no history; an unauthorized edit that was healed leaves no retained record | criterion 2 and 5: "material drift detected" is only true if someone runs the check during the window |
| G2 | **No alerting or schedule.** No CronJob/CI job runs `drift-live` (the Makefile is the only caller); `argocd-notifications-cm` is empty (L3) | criterion 2 |
| G3 | **Untracked additions are not detected.** `prune` and `OutOfSync` only concern resources that belong to an Application; a resource created by hand in a workload namespace is an "orphaned resource", which ArgoCD can warn about only if the AppProject enables `orphanedResources` [S3]; the live AppProject setting was **not verified**. **Partially addressed (#39 slice):** `drift-live` now reports untracked Service/NetworkPolicy/Role/RoleBinding objects in namespaces that hold Argo-tracked resources (2.2). Remaining: other kinds (ConfigMap, Secret, workloads, CRs), cluster-scoped objects, namespaces without Argo-tracked resources, and transient additions between runs (G1) | criteria 2/3 |
| G4 | **Scope limits.** RBAC, NetworkPolicy, Service exposure and ConfigMap/Secret content are outside `drift-live` coverage (2.2); 28 of 42 live workloads, including every operator, ArgoCD and the base add-ons installed by the bootstrap script, are skipped (L4). **Partially addressed (#39 slice):** presence of Service/NetworkPolicy/Role/RoleBinding in GitOps-managed namespaces is checked (2.2). Remaining: their content (ports/type, policy rules, role rules, binding subjects) beyond Argo sync status and for bootstrap-installed objects, ClusterRole/ClusterRoleBinding, ConfigMap/Secret content, skipped workloads | the issue names exactly these (Helm values, manifests, RBAC, NetworkPolicy, service exposure, critical runtime settings) |
| G5 | **Generated state is only partly distinguishable.** Credentials and derived Secrets are never compared (by design); `expected` was reserved but never emitted, so generated and unauthorized changes of unchecked kinds were not told apart. **Partially addressed (#39 slice):** the `untracked` check emits `expected` for controller/owner-generated objects (2.2). Remaining: `expected` for the documented exception list (derived Secrets, Certificates, API-server defaults) and for kinds outside the `untracked` check; ownerReferences are trusted, the owner's existence is not verified unless it is Argo-tracked | criterion 3 |
| G6 | **No reconciliation / break-glass procedure.** Whether unauthorized drift is alerted only, healed by `selfHeal` (already on) or needs a recorded exception is undecided; the pause commands are now documented in the [network-policy runbooks](runbooks/database-network-policy.md) (disable `beluga-root` first, then the child), but the general decision is still open. **Changed (#39 T7 slice):** `drift-live` now reports a paused or weakened automated sync (`syncpolicy`, 2.2) as `unauthorized`, so a pause without restore is visible on the next run; **Partially addressed (#39 T6 slice):** the break-glass procedure and record template are the [break-glass runbook](runbooks/gitops-break-glass.md), dry-run on the lab on 2026-12-20 (pause, change, restore, field-manager cleanup, clean `drift-live`); the Git-commit step, `beluga-data` and `argocd app set` were not exercised, and approver/maximum duration (D2) and the enforcement mode (D1) are still open | criterion 4 |
| G7 | **Release preflight covers Git, not the cluster.** The static gates stop prohibited changes in Git; nothing compares the cluster to the release before or after a promotion. **Partly addressed (#39 T7 slice):** `make release-preflight RELEASE_REV=<sha>` (4.5) runs `make validate` on exactly that tree and then compares the cluster to that commit with `drift-live`: before promotion on the currently deployed SHA, after promotion and ArgoCD sync on the release SHA. Remaining: it is run by hand (no scheduler, no CI job can reach the cluster), and apart from the certificate and CA trust check (#47, 4.5 step 8) it covers only the `drift-live` scope (2.2) | the last requirement of the issue |
| G8 | **Operators and bootstrap-installed components sit outside GitOps** (see [upgrade procedures](upgrade-rollback-procedures.md) 2.1): their drift cannot be detected by ArgoCD at all | scope of "authoritative sources" |

---

## 4. Proposal (all **Proposed**)

### 4.1 Drift classification

| Class | Definition | Examples | Response |
|---|---|---|---|
| expected | generated or defaulted by design | derived Secrets, cert-manager/CNPG-generated Secrets, API-server defaults on the ignored StatefulSet fields | none; the exception list stays in `configuration-sources.md` |
| tolerated | operationally accepted, bounded | hook Jobs without sync status (L4), Progressing/Degraded health | report only |
| unauthorized | anything else that differs from Git | edited Deployment image, extra Service/RoleBinding/NetworkPolicy change, deleted policy | alert, then reconcile or record a break-glass exception |

Proposal: make `expected` real by emitting it for the documented exception list, so reviewers can tell generated from unauthorized without reading prose.

### 4.2 Detection layers

1. **Continuous (ArgoCD):** export `argocd_app_info{sync_status,health_status}` [S2] and alert when an Application is not `Synced` for longer than a few reconcile periods; requires the metrics stack (see [monitoring coverage](monitoring-alerting-coverage.md) T1). **Implemented (#14, D-ALERT-36):** `ArgoCDAppOutOfSync` (not `Synced` for 30m) and `ArgoCDAppUnhealthy` (`Degraded`/`Missing`/`Unknown` for 15m), both warning, for every Application without naming any ([monitoring coverage](monitoring-alerting-coverage.md#argocd-application-alerts-2026-12-21-14), [runbook](runbooks/gitops-state-recovery.md#symptoms-and-alerts)). An authorised break-glass pause over 30m fires it by design; a down application controller removes the series and is covered only by `ScrapeTargetDown`. Loaded after the `beluga-platform` sync; firing not verified.
2. **Event record:** ArgoCD notifications (trigger on sync status change) to a log or channel, so healed drift leaves a record (G1). Service/channel is an **Owner decision**.
3. **Scheduled snapshot:** run `drift-live --out` from a scheduler with read-only RBAC (in-cluster CronJob or an operator host), keep the JSON artifacts.
4. **Orphan detection:** enable `orphanedResources: {warn: true}` on the AppProject [S3], then include "orphaned" in the report (G3).
5. **Coverage extension (small steps):** add NetworkPolicy, Service type/ports, RoleBinding/ClusterRoleBinding subjects, and selected ConfigMap keys (never Secret values) to `drift-live`; operators compared against `VERSIONS.md` pins (G4, G8).

### 4.3 Reconciliation and break-glass

| Situation | Procedure (**Proposed**) |
|---|---|
| Unauthorized drift found | default is `selfHeal` reverting; the operator confirms with `make drift-live`, then records the finding |
| Deliberate emergency live change | open a break-glass record first (who, what, why, expiry), pause automated sync on `beluga-root` and then that Application (`argocd app set <app> --sync-policy none`; `beluga-root` selfHeal otherwise restores the child's auto-sync, as in the [network-policy runbooks](runbooks/database-network-policy.md)), make the change, **commit the same change to Git**, re-enable sync on the Application and then `beluga-root`, run `drift-live`. **Runbook:** [`runbooks/gitops-break-glass.md`](runbooks/gitops-break-glass.md); its equivalent `kubectl patch` form (remove `spec.syncPolicy.automated`, restore it by merge patch, then remove the `kubectl-patch` field manager) was verified live on 2026-12-20, the `argocd app set` form was not (CLI not installed on the operator host) |
| Fix committed but not pushed | treated as drift on the next sync (known failure, `mistakes-log.md:63`); the runbook checks `git ls-remote` equals the expected revision, as `drift-live` already requires |
| Rollback | revert in Git; ArgoCD does not allow its `rollback` command on an Application with automated sync [S1] |

### 4.4 Evidence retention

Keep every scheduled JSON report plus the break-glass records for a period chosen by the owner, as CI artifacts or in an operations repository; the schema is already deterministic. Link the retention rule to the data-lifecycle and release-evidence practices. Period: **Owner decision**.

### 4.5 Release preflight

**Implemented (#39 T7 slice):** `make release-preflight RELEASE_REV=<40-hex sha> [PREFLIGHT_OUT=<dir>]`
([`scripts/release/preflight.py`](../scripts/release/preflight.py)). `RELEASE_REV` is the commit the cluster must be
synced at, and the tree that is validated is exactly that commit.

**When to run it, and on which SHA.** The Applications track `targetRevision: HEAD`
([`beluga-data.yaml:10`](../gitops/apps/beluga-data.yaml#L10)), and `drift-live` reports a synced revision other than the
expected one as an unauthorized `sync` finding. Before promotion the cluster is still at the previous commit, so a run
against the release SHA can never pass. Therefore:

- **Before promotion:** run it on a clean checkout of the currently deployed/synced SHA (the revision the Applications
  report in `status.sync.revision`). A pass shows the cluster matches Git as it stands now, so the promotion neither
  starts from nor hides existing drift.
- **After promotion, once ArgoCD has synced:** run it on the release SHA. A pass shows the release landed and nothing
  drifted from it.

Steps, failing closed at the first failed step:

1. `RELEASE_REV` must be a full 40-hex lowercase SHA (no prefix, no ref name), else exit 2.
2. `KUBECONFIG` must be set and non-empty, else exit 2: the shared `~/.kube/config` current-context changes often
   (AGENTS.md), so the cluster must be named explicitly.
3. The working tree must be clean (untracked files included) and `HEAD` must equal `RELEASE_REV`, else exit 2, so the
   static gates and the chart render of the drift check run on exactly that tree (re-checked after step 4).
4. `make validate`; non-zero is exit 1 ("static gates failed") and the drift check is not run.
5. Cluster identity from local kubeconfig reads only (`kubectl config current-context` and
   `kubectl config view --minify -o jsonpath={.clusters[0].cluster.server}`; `$KUBECTL` is honoured as in the drift
   script); unreadable or empty is exit 2.
6. `check-live-drift.py --expect-revision RELEASE_REV --out <PREFLIGHT_OUT>/drift-<sha12>-<UTC timestamp>.json`;
   `--skip-if-unreachable` is never passed and the wrapper accepts no passthrough arguments. Drift exit 1 with a readable
   report showing `unauthorized > 0` is exit 1 (unauthorized drift); exit 1 without a readable report, or with a report
   showing `unauthorized: 0`, is exit 2 (not a drift verdict); exit 2 or any other non-zero is exit 2 (cluster/revision
   unverifiable, preflight NOT passed).
7. The report must say `untracked_checked: true`, name `RELEASE_REV` and show `unauthorized: 0`, else exit 2.
8. [`certificate_check.py`](../scripts/release/certificate_check.py) (#47, `kubectl get` only; scope in
   [certificate lifecycle](certificate-lifecycle.md) 3.3): a certificate or CA trust finding is exit 1, any other
   non-zero result is exit 2. Then `PREFLIGHT PASS <sha>` with the evidence and meta paths, exit 0.

Once step 6 has run, a sidecar `<evidence>.meta.json` is written next to the drift report and printed: `release_rev`,
`kubeconfig`, `context`, `server`, UTC timestamps (start, drift start, finish), the validate result, the drift exit code,
`certificate_check_exit` (null when step 8 did not run), the preflight exit code and result. The default evidence directory `dist/preflight/` is gitignored (`dist/`); retention is
still manual (4.4). Through `make` every failure is make's exit 2; the script's own code is printed
(`PREFLIGHT FAIL (exit N)`). Prohibited-change rules stay in the static gates; rules are added only where a live-only
property exists: the first is `syncpolicy` (2.2), automated prune/selfHeal disabled on an Application. Offline tests:
`tests/test_release_preflight.py` (part of `make validate`); **not verified live** here.

---

## 5. Verification and test ideas

| Test | Acceptance signal |
|---|---|
| Image drift: set a Deployment image by hand with `selfHeal` paused in the lab | `drift-live` exit 1 with an `image` finding; healing removes it |
| Unauthorized NetworkPolicy edit | once coverage is extended, an `unauthorized` finding; before that, the missing coverage is documented as the test's expected failure |
| Orphan: create a Service by hand | AppProject warning appears [S3] and is reported |
| Healed-drift record | an event/notification exists after `selfHeal` reverts a manual edit |
| Break-glass dry run | record, pause, change, commit, resume, clean `drift-live` |
| Report determinism | two runs on an unchanged cluster produce byte-identical JSON apart from the timestamp field (check the existing schema) |

---

## 6. Owner decisions remaining

| # | Decision | Recommendation (basis) |
|---|---|---|
| D1 | Enforcement mode: alert only vs `selfHeal` (current) | Keep `selfHeal` on; add alerts and records so healing is not silent (G1) |
| D2 | Break-glass: who may approve, maximum duration | Single owner approval, short expiry, mandatory Git commit afterwards |
| D3 | Scheduler location (in-cluster CronJob vs operator host) | In-cluster read-only CronJob with a minimal ServiceAccount; the lab CI cannot reach the cluster (not verified) |
| D4 | Retention period for drift evidence | Align with the release-evidence retention |
| D5 | Notification channel | needs owner input (L3) |
| D6 | Bring operators/bootstrap components under drift checks | Pin comparison against `VERSIONS.md` first (G8) |

---

## 7. Follow-up implementation tasks (ordered, small)

| # | Task | Acceptance test idea |
|---|---|---|
| T1 | Emit `expected` for the documented exception list in `check-live-drift.py`. **Status: partially implemented (#39 slice):** `expected` is emitted for untracked Service/NetworkPolicy/Role/RoleBinding objects with a controller ownerReference or an Argo-tracked owner; not yet for derived Secrets, Certificates or other documented exceptions | unit test with a derived Secret fixture (open); controller-owned and Argo-tracked-owner fixtures exist in `tests/test_live_drift.py` |
| T2 | Scheduled `drift-live --out` with read-only RBAC | two timestamped reports exist |
| T3 | Enable `orphanedResources.warn` and surface it | hand-made Service appears in the report |
| T4 | ArgoCD notification on sync-status change | a manual edit leaves a notification record |
| T5 | Extend coverage: NetworkPolicy, Service, RoleBindings. **Status: partially implemented (#39 slice):** presence of untracked Service/NetworkPolicy/Role/RoleBinding in namespaces holding Argo-tracked resources, with the reviewed bootstrap baseline `scripts/ops/drift-untracked-baseline.yaml`; not yet content comparison (Service type/ports, policy rules, binding subjects) or ClusterRoleBindings | unit tests per kind exist in `tests/test_live_drift.py` (offline); live run showing 0 unauthorized is **not verified live** here |
| T6 | Break-glass runbook (after confirming the documented ArgoCD pause command). **Status: implemented (#39 slice):** [`runbooks/gitops-break-glass.md`](runbooks/gitops-break-glass.md) with the record template and the verified `kubectl` pause/restore/field-manager commands; approver/duration are still D2 (**Proposed** default stated) | dry run recorded in the runbook (live cluster, 2026-12-20: pause, out-of-band change held for 240 s, restore reverted it, `drift-live` PASS); not exercised: the Git-commit step, `beluga-data`, `argocd app set` |
| T7 | Release-preflight wrapper (`validate` + `drift-live`, plus the certificate check of #47). **Status: implemented (#39 slice):** `make release-preflight RELEASE_REV=<sha>` (4.5: deployed SHA before promotion, release SHA after promotion and sync; requires `KUBECONFIG`, records the cluster identity in a `.meta.json` sidecar), with the live-only `syncpolicy` rule in `drift-live` | fails on exit 1/2: covered offline by `tests/test_release_preflight.py` (fake git/validate/drift); a live run is **not verified live** here |

---

## Sources

All accessed 2026-10-07.

| ID | Source |
|---|---|
| S1 | ArgoCD automated sync policy: https://argo-cd.readthedocs.io/en/stable/user-guide/auto_sync/ |
| S2 | ArgoCD metrics (`argocd_app_info`): https://argo-cd.readthedocs.io/en/stable/operator-manual/metrics/ |
| S3 | ArgoCD orphaned resources monitoring: https://argo-cd.readthedocs.io/en/stable/user-guide/orphaned-resources/ |
| S4 | ArgoCD diffing customization (`ignoreDifferences`): https://argo-cd.readthedocs.io/en/stable/user-guide/diffing/ |
