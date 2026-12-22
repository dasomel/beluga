# Tasks: Adopt the OpenForge Kubernetes Zero Trust security baseline (production profile)

Linked Change Package: `docs/change/125-k8s-security-baseline/CHANGE.md` (dasomel/beluga#125).
This checklist tracks the implementation PRs that follow acceptance of the Change Package; the
status section below records which tasks they have completed (T-010 phase 1 landed with the
reconciliation PR).

## Status 2026-12-03

Reconciled against `main` at `d58e60c` (static repository evidence only: git history,
templates, `scripts/ci` gates, tests, docs). A box is ticked only when the evidence covers the
whole task; partial work is described inline with what remains. Items that need a booted cluster
stay **live-pending** and are not ticked from static evidence. Nothing in this section was
measured on a cluster.

**Inventory now** (`python3 scripts/ci/check-k8s-security-baseline.py`, default render, run in
a `python:3.12-bookworm` container with Helm v3.16.4, 2026-12-03):
`8/11 namespaces missing full default-deny, 4/39 workloads have a runtime-security gap,
5 operator-managed workloads need manual review, 13 non-ClusterIP exposure(s), 6 candidate
external hostname(s)`, exit 0 (`PASS: rendered security baseline ratchet`). `--strict` exits 1
with `FAIL: --strict: 12 gap(s) remain` (8 namespaces + 4 workloads). Compared with `T-002`
(2026-09-24: 8/10, 6/28, 4): one more namespace is counted (`argocd`, referenced by a chart Role),
11 more workloads are scanned, and the gap count fell from 6 to 4. The "13 exposures" are 12
Ingress/ApisixRoute/ApisixTls host entries plus one Service; the only non-`ClusterIP` Service is
the documented gateway `platform-system/apisix-gateway` (`LoadBalancer`).

**After the T-012 Airflow/Superset change (2026-12-04, same container recipe, branch
`fix/analytics-nonroot-airflow-superset`):** `2/39 workloads have a runtime-security gap`, exit 0;
`--strict` exits 1 with `FAIL: --strict: 10 gap(s) remain` (8 namespaces + 2 workloads, both the
deliberate SeaweedFS `sync-data-dir` root init). The ratchet now also reports an explicit
`runAsUser: 0` (`runAsUser is 0`), which only those two init containers carry.

**After the orchestration default-deny (2026-12-04, branch `feat/gitops-netpol-default-deny-next`,
same container recipe):** `7/11 namespaces missing full default-deny, 2/39 workloads have a
runtime-security gap`, exit 0; `--strict` exits 1 with `FAIL: --strict: 9 gap(s) remain` (7 namespaces
+ 2 workloads). The same command on an export of `main` at `1e847be` reports `8/11` and 10 gaps. G7
reports 4 covered namespaces and 5 baselined.

**After the analytics default-deny (2026-12-04, branch `feat/gitops-netpol-default-deny-ns2`, same
container recipe):** `6/11 namespaces missing full default-deny, 2/39 workloads have a runtime-security
gap`, exit 0; `--strict` exits 1 with `FAIL: --strict: 8 gap(s) remain` (6 namespaces + 2 workloads). G7
reports 5 covered namespaces and 4 baselined.

**After the database default-deny (2026-12-04, branch `feat/gitops-netpol-default-deny-database`, same
container recipe):** `5/11 namespaces missing full default-deny, 2/39 workloads have a runtime-security
gap`, exit 0; `--strict` exits 1 with `FAIL: --strict: 7 gap(s) remain` (5 namespaces + 2 workloads). G7
reports 6 covered namespaces and 3 baselined.

**After the streaming default-deny (2026-12-04, branch `feat/gitops-netpol-default-deny-streaming`, same
container recipe):** `4/11 namespaces missing full default-deny, 2/39 workloads have a runtime-security
gap`, exit 0 (`--strict` then counts 6 gaps: 4 namespaces + 2 workloads). G7 reports 7 covered namespaces and
2 baselined.

**After the iam default-deny (2026-12-04, branch `feat/gitops-netpol-default-deny-iam`, same container recipe,
with `cert-manager` and `argocd` already covered on `main`):** `1/11 namespaces missing full default-deny, 2/39
workloads have a runtime-security gap`, exit 0 (`--strict` then counts 3 gaps: 1 namespace + 2 workloads). G7
reports 8 covered namespaces and 1 baselined (`platform-system`).

**After the platform-system default-deny (2026-12-04, branch `feat/gitops-netpol-default-deny-platform-system`, host Python 3.12 venv with PyYAML and Helm):** `0/11 namespaces missing full default-deny, 2/39 workloads have a runtime-security gap`, exit 0 (`--strict` then counts 2 gaps: 0 namespaces + 2 workloads). G7 reports 9 covered namespaces and 0 baselined; the ceiling is empty.

**Live merge record and evidence sweep (2026-12-04).** Every default-deny PR is merged and was verified on the
Vagrant lab after its ArgoCD sync (live cluster grade, #125 comments): `orchestration` #560 (`aa13cdd`, `tests/39`),
`analytics` #565 (`c9b7601`, `tests/40`), `database` #569 (`c0a14c0`, `tests/41`), `streaming` #574 (`ef53005`) with
the start-up fix #576 (`2e1d62d`) and the test fix #577 (`82c7456`, `tests/42`), `cert-manager` #580 (`eef6902`,
`tests/43`), `argocd` #583 (`4dbe7cb`) with #584 (`0212a8c`, `tests/44`, `tests/36`), `iam` #585 (`833bac8`) with the
test fixes #586 (`6650a07`) and #587 (`3b2db29`, `tests/45` rc=0 three times), `platform-system` #588 (`e8ecb2a`)
with #589 (`ecc695a`, `tests/46` rc=0 by author and reviewer). `T-013` #590 (`59e8882`) rolled Kafka and Flink to
restricted contexts live (`tests/02`, `03`, `29`, `31`, `42` rc=0; `tests/28` rc=0 on the 06:30 UTC scheduled
maintenance run). `check-k8s-security-baseline.py` on `main` at `ecc695a`: `0/11 namespaces missing default-deny,
2/39 runtime gaps` (both `SE-009`). A read-only live sweep at 09:11-09:14 UTC on `main` `403d56c` recorded the node
and Cilium baseline, the effective `securityContext` of every running container, the per-node AppArmor label, the
Pod Security dry-runs and the `governance` flows: [`evidence-2026-12-04-live-sweep.md`](evidence-2026-12-04-live-sweep.md). Nothing was changed on the cluster.

- Default-deny ingress+egress (2026-12-04): all 11 namespaces (`storage`, `governance`, `lakehouse`,
  `orchestration`, `analytics`, `database`, `streaming`, `cert-manager`, `argocd`, `iam`, `platform-system`), each
  verified live (see the merge record above; `governance` by the 2026-12-04 sweep; `storage` denied path by `tests/09`
  on 2026-12-04, its allows only indirectly). G7
  (`scripts/ci/check-networkpolicy-coverage.py`) has an empty baseline, so it is now full coverage for workload
  namespaces, and a covered namespace must also deny egress.
- Runtime gaps left: `storage/seaweedfs` / `storage/seaweedfs-backup-copy` (`sync-data-dir` init runs as root by
  design, D-FSYNC-4 #520 / D-DR-2 #529). Not in the default render and not ratcheted: with
  `openmetadata.enabled=true`, `governance/openmetadata`, `opensearch` and
  `openmetadata-migration` lack `runAsNonRoot` (found by rendering that combination for this
  reconciliation).
- Pod Security: phase 1 of `T-010` (this change) labels the ten chart-declared namespaces with
  `audit`/`warn` only; no namespace enforces.
- Related hardening that landed outside this package's task list but changes its context:
  ephemeral-storage bounds and namespace LimitRanges (#403/#408: e79150d, 6652d14, 2f773d3,
  9c72d7b), vmalert + Alertmanager with Cilium entity egress (#410 34a5ec6, #512, #537, #539),
  CoreDNS two replicas and soft control-plane avoidance (#550 1044c08), SeaweedFS per-identity
  authz and `seaweedfs-data-plane-restrict` (#7, `tests/09`), upstream artifact SHA-256 locks
  and pinned image digests (#103: D-UPS-7..11). None of these closes a `T-0xx` below on its own.

| ID | Status | Evidence / what remains |
|---|---|---|
| `T-001`..`T-003` | done | unchanged (2026-09-24) |
| `T-004` | partial | live securityContext and Cilium baseline recorded 2026-12-04 (evidence sweep); `aa-status` and host firewall state per node remain (`T-016`) |
| `T-010` | partial | phase 1 (audit/warn, chart namespaces) live; enforce dry-run 2026-12-04: 9 namespaces clean at `restricted`, `governance`/`storage`/`streaming` not; enforce and the bootstrap-owned system namespaces remain (owner) |
| `T-011` | done (2026-12-06) | all 11 namespaces have live-verified allows under their deny: tests 16, 39-46, `governance` by the 2026-12-04 sweep, `storage` by `tests/47` (one probe per allow; main `eafa475`, 2026-12-06 00:25:07-00:31:15Z, rc=0, [`evidence-2026-12-06-storage-netpol.md`](evidence-2026-12-06-storage-netpol.md)) |
| `T-012` | partial | all 6 original workloads fixed (airflow, superset in #557, live 2026-12-04: restricted dry-run clean, tests 05/20/22/27/28/38 pass); seaweedfs root init is a deliberate gap, registered as `SE-009` in `docs/security-exceptions.md`; governance (full profile) unratcheted |
| `T-013` | partial | #590 rolled out and verified live 2026-12-04: CNPG, Strimzi Kafka/entity operator, Flink JM/TM and KPO restricted; Flink read-only root residual awaits the owner's exception decision |
| `T-014` | partial | `grafana-external` removed (#368); Kafka `:30094` removed (owner decision 2026-12-23, #6); Flink/filer behind gateway OIDC (D-MSSO-14); no exception entries |
| `T-015` | done (2026-12-04) | all 8 namespaces merged and live-verified (#560, #565, #569, #574/#576, #580, #583, #585, #588; tests 39-46 rc=0); the G7 ceiling is empty |
| `T-016` | partial | per-node container AppArmor label `cri-containerd.apparmor.d (enforce)` recorded 2026-12-04; `aa-status` and ufw/nftables/firewalld need a node root shell (not run) |
| `T-017` | partial (static) | `docs/security-exceptions.md` (+ `-ko.md`) holds 14 entries (2026-12-04); open: owner confirmation of the 2027-03-31 dates, Kakao gateway-separation re-review, `T-013`/`T-014` entries; C18 `partial` since #50: `policies/security-exceptions.yaml` + `check-security-exceptions.py` (form only, no date confirmed) |
| `T-018` | not started (owner, maintenance window) | no Hubble/`hostFirewall` values in `scripts/cluster/03-cni-metallb.sh`; live: in-agent Hubble on (chart default), no Relay, `enable-host-firewall: false` |
| `T-020` | partial | 0/11 namespaces, 2/39 workloads (both `SE-009`); the `--strict` flip and how it treats `SE-009` are the owner's call |
| `T-021` | partial | required and denied flows probed directly in all 11 namespaces (`storage` by `tests/47`, 2026-12-06 00:25-00:31Z, and `tests/09`); transcripts are in test output, #125 comments and the evidence files, not as Hubble captures |
| `T-022` | done (2026-12-04) | live dumps before and after #590 |
| `T-023` | ongoing | per implementation commit; not closable |
| `T-024` | done (2026-12-04) | G7 + per-namespace render tests in `make validate`; live `tests/16`, `tests/39`-`tests/46` in `make test`, all run live |
| `T-025` | partial | `/proc/<pid>/attr/current` per node and `grep -r Unconfined gitops/` done 2026-12-04; `aa-status` and firewall state remain |
| `T-026`, `T-027` | not started (owner/scheduled) | 24 h host-firewall audit; rollback drill |
| `T-028` | partial | no namespace enforces, so no rejection possible; warnings and system-namespace label dry-runs recorded 2026-12-04 |
| `T-030` | ongoing | synced 2026-12-04: no new make target or CI stage; the #125 gates inside `make validate`/`make test` are now in `docs/development*.md`; stays open while `T-010`/`T-018` can add more |
| `T-031` | partial | ADR-0014 drafted as `Proposed` (2026-12-04); acceptance with the Change Package is the owner's |
| `T-032` | ongoing | SE-011/SE-012 and the operator-workload note synced to live 2026-12-04; no new entry |
| `T-033`, `T-034`, `T-036` | not started (owner) | OpenForge report, consumer notice, 2027-03-31 review |
| `T-035` | ongoing | synced 2026-12-04: `docs/development*.md` lists tests 35-46 and the #125 gates; no NodePort change |

Requirement and acceptance status:

| ID | Status | Evidence / what remains |
|---|---|---|
| `REQ-001` | partial | default-deny both ways in 11/11 namespaces, live-verified (2026-12-04); PSA `audit`/`warn` on all 10 chart namespaces, `enforce` on none |
| `REQ-002` | partial | DNS + dependency allows in all 11 namespaces, live-probed in 10; `storage` allows exercised only indirectly by data-path tests |
| `REQ-003` | partial | 37/39 default-render workloads clean; 2 gapped (`SE-009`); governance full-profile gaps unratcheted and present live (OpenMetadata, OpenSearch: `runAsNonRoot`) |
| `REQ-004` | partial | live posture recorded 2026-12-04 before and after #590; CNPG, Strimzi broker/entity operator, Flink JM/TM and KPO restricted live; Flink read-only root residual awaits an owner exception decision |
| `REQ-005` | done (static) | `grafana-external` removed (#368, `SERVICE_BASELINE` = gateway only); a new non-`ClusterIP` Service fails G6 |
| `REQ-006` | partial | external endpoint inventory/ratchet (#202, `check-external-endpoints.py`), Maven/PyPI egress preflight (D5; an install with `--no-index` on its own command counts as offline, D-NP-ORCH-2), first `toFQDNs` allow (shop-gen PyPI, #446) and the first one in a default-on workload (Superset PyPI, D-NP-ANA-2; verified live in #565: Superset restarted under the deny and installed through the host-name allow, `tests/40` rc=0); Airflow's pod-start install made offline instead of allowed; no per-namespace live confirmation |
| `REQ-007` | partial | static G6/G7 and render tests; live `tests/08`, `tests/09`, `tests/16`, `tests/39`-`tests/46`; `governance` has no durable live script |
| `REQ-008` | partial | AppArmor kept on; `01-node-prep.sh` sets `apparmor_restrict_unprivileged_unconfined=0` so containers keep the `cri-containerd.apparmor.d` profile (#449, mistakes-log 2026-11-27); G6 now rejects `Unconfined` seccomp/AppArmor in rendered pods (this change); live 2026-12-04: a container on every node runs `cri-containerd.apparmor.d (enforce)`; per-node `aa-status` missing |
| `REQ-009` | partial | register `docs/security-exceptions.md` records the three N/A controls, the host firewall exception and the system-namespace exceptions with rationale, owner and expiry or review trigger; the #138 dates/owner remain pending owner confirmation |
| `REQ-010` | partial | Kafka NodePort removed (owner decision 2026-12-23, #6); Flink and filer gateway OIDC + `allowedGroups` (D-MSSO-14, 5b6ea34); catalog UI gateway OIDC, catalog API relies on Lakekeeper authz (OpenFGA in all profiles, D-MCAT-3); no ownership record |
| `REQ-011`, `REQ-012` | not started | live/maintenance-window work |
| `REQ-013` | partial | `cert-manager` audit/warn=restricted via the chart (this change); `kube-system`, `metallb-system`, `argocd`, `cnpg-system` unlabeled |
| `REQ-014` | partial | rollback table in `CHANGE.md`; PSA phase 1 rollback = revert the label commit (non-blocking modes); no drill |
| `REQ-015` | partial | `toEntities: [kube-apiserver]` for VictoriaMetrics (#410) and Airflow's KubernetesPodOperator (D-NP-ORCH-1; verified live by `tests/39` after #560, Kubernetes API reached, and by the KPO runs that followed), `toFQDNs` for shop-gen (#446), gateway hairpin by selecting `platform-system` `app=apisix` (lakekeeper JWKS, #215, fixed after a live 401 on VM restart) |
| `AC-001` | partial | static 11/11; live required/denied runs for 10 namespaces (tests 16, 39-46, `governance` sweep); `storage`: denied path live (`tests/09`, 2026-12-04 09:40Z), required flows only indirectly |
| `AC-002` | not met | 2 workloads gapped (`SE-009`); no enforce, so the 2026-12-04 negative probe was admitted with warnings |
| `AC-003` | met (static) | only the gateway `LoadBalancer`; Kafka NodePort removed (2026-12-23, #6) |
| `AC-004`..`AC-012` | partial / not started | `AC-004`: met live per namespace (allowed and denied egress in tests 39-46 and the `governance` sweep); `AC-005`: partial (Flink read-only root exception pending); `AC-006`: register exists, documentation review pending; `AC-007`: container labels recorded, `aa-status` missing; `AC-009`: exception entry exists (`SE-004`), per-node firewall state not recorded; `AC-010`, `AC-011`: not started (owner/scheduled); `AC-012`: system-namespace label dry-runs recorded 2026-12-04, labels not applied |

## Inspect and establish evidence

- [x] `T-001` (`REQ-001`..`REQ-015`) Confirm source of truth: dasomel/openforge#77,
      ADR-0014, `docs/kubernetes-zero-trust-security-baseline.md`,
      `docs/kubernetes-zero-trust-adoption-2026-09.md` (Beluga = production, P1); reviewed
      Narwhal's bounded-slice precedent (dasomel/narwhal#190 / PR #200) for the control
      objectives, not cluster specifics.
- [x] `T-002` (`AC-001`..`AC-006`) Capture the pre-change baseline with
      `python3 scripts/ci/check-k8s-security-baseline.py` against the default `helm
      template` render of both charts: 8/10 namespaces missing full default-deny, 6/28
      workloads with a runtime-security gap, 4 operator-managed workloads needing live
      review, `grafana-external` NodePort exposure, 6 candidate external hostnames. Full
      JSON retained as this PR's evidence artifact.
- [x] `T-003` Reviewed dependencies/affected workflows: k3s with
      `--disable-network-policy` (Cilium owns enforcement), Cilium as CNI
      (`scripts/cluster/03-cni-metallb.sh`), Ubuntu 26.04 Vagrant nodes (AppArmor-native),
      cert-manager using only the internal CA issuer (no ACME/public-CA egress), single
      Unified Gateway (`apisix-gateway`, MetalLB `LoadBalancer`) fronting every
      `*.local.beluga.internal` host in `AGENTS.md`'s domain registry.
- [ ] `T-004` (`REQ-008`, `REQ-011`, `REQ-012`, `AC-007`, `AC-009`) Before any implementation,
      run the read-only node inventory (no mutation) from `T-016` and record the live
      effective securityContext / Cilium config baseline, so the render-based claims ported
      from #138 (not live facts) are confirmed or corrected.
      - 2026-12-03: **live-pending.** No live securityContext/Cilium baseline is recorded. Static
        context only: Cilium 1.20.0 is installed from a SHA-256-locked archive (D-UPS-9) with no
        Hubble and no `hostFirewall`.
      - 2026-12-04: **partial, live read-only.** Recorded in [`evidence-2026-12-04-live-sweep.md`](evidence-2026-12-04-live-sweep.md): node OS/kernel/k3s/containerd and k3s
        arguments (`--disable-network-policy`, `--disable-kube-proxy`, so Cilium is the only enforcer), the
        `cilium-config` keys and `cilium-dbg status` of all four agents (KPR true, VXLAN, `enable-host-firewall:
        false`, in-agent Hubble on with no Relay, `bpf-lb-sock: false`), and the effective `securityContext` of all
        157 running containers. This confirms the render-based claims for the chart namespaces; the live lab also runs
        OpenMetadata, whose 5 containers lack only `runAsNonRoot` (`T-012`). Remaining: the host-side part of
        `T-016` (`aa-status`, host firewall state), which needs a node root shell.

## Implement (follow-up PR(s), after acceptance)

Egress ordering (revised): `T-011` (egress/east-west allow-list) is a prerequisite of
`T-015` (default-deny), per namespace, never the reverse. IDs were swapped from the first
revision of this package (formerly `T-015` = allow-list, `T-011` = default-deny).

- [ ] `T-010` (`REQ-001`, `REQ-013`) Add `pod-security.kubernetes.io/enforce|audit|warn:
      restricted` labels to every Beluga namespace in `00-namespaces.yaml` (both charts),
      `audit`/`warn` first and `enforce` only at zero violations. System namespaces per
      `REQ-013`: `kube-system`/`metallb-system` `enforce=privileged` +
      `audit`/`warn=restricted` (permanent exception, annual review); `argocd`,
      `cert-manager`, `cnpg-system` `audit`/`warn=restricted`, enforce only at zero
      violations. Namespaces still depending on an operator stay at `baseline` enforce with
      an exception (operator-rendered pods are not fully controlled by Beluga).
      - 2026-12-03: **partial — phase 1 implemented in this change.** The ten Namespaces the
        charts declare carry exactly `pod-security.kubernetes.io/audit: restricted` and
        `pod-security.kubernetes.io/warn: <level>`, no `enforce`:
        `gitops/charts/beluga-platform/templates/00-namespaces.yaml` (`platform-system`, `iam`),
        `gitops/charts/beluga-data/templates/00-namespaces.yaml` (seven data namespaces) and the
        `cert-manager` Namespace in `platform-services.yaml` (REQ-013). `warn` is the level each
        namespace is planned to enforce: `baseline` for `storage` (D-FSYNC-4 root init by
        design) and `streaming` (Strimzi/Flink operator-rendered pods, `T-013`), `restricted`
        elsewhere. Levels and exclusions are pinned in
        `scripts/ci/check-k8s-security-baseline.py` (`PSA_AUDIT_WARN`, D3b), which also fails on
        any `enforce` label and on any rendered pod that violates Pod Security `baseline`; offline
        tests in `tests/15-k8s-security-baseline-inventory.py` and
        `tests/test_bootstrap_namespace_labels.py`, both now in `make validate`. Remaining:
        `enforce` per namespace after zero live warnings (`T-028`); `kube-system`,
        `metallb-system` (`enforce=privileged` + audit/warn per REQ-013), `argocd` and
        `cnpg-system` (bootstrap-owned, no chart Namespace) are not labeled. API audit logging is
        off on k3s (`docs/privileged-access-logging.md`), so `audit` records nothing until it is
        enabled; `warn` is the only live signal.
      - 2026-12-04: **live check, no label changed.** Live labels match phase 1 (no `enforce` anywhere;
        `argocd`, `cnpg-system`, `kube-system`, `metallb-system` unlabeled). `kubectl label --dry-run=server
        enforce=restricted`: no violation in `analytics`, `cert-manager`, `database`, `iam`, `lakehouse`,
        `orchestration`, `platform-system`, `argocd`, `cnpg-system`; violations in `governance` (OpenMetadata,
        OpenSearch, migration: `runAsNonRoot`), `storage` (`SE-009`) and `streaming` (only the bootstrap-installed
        Strimzi and Flink operators after #590). At `enforce=baseline` only `kube-system` and `metallb-system`
        violate, as `REQ-013` expects. Details: [`evidence-2026-12-04-live-sweep.md`](evidence-2026-12-04-live-sweep.md). Remaining (owner): when and where to add `enforce`, and the
        system-namespace labels.
- [x] `T-011` (`REQ-006`, `REQ-015`) Confirm and allow-list real egress and east-west
      dependencies per namespace, **before** that namespace's default-deny (`T-015`):
      start from `T-002`'s 6 candidate hostnames (expect most to be documentation-comment
      noise except the Flink JAR fetch from `repo1.maven.org`; verify each on a live cluster
      rather than trusting the static heuristic; #138 also lists PyPI for Airflow/Superset/
      clickstream-gen at pod start and `github.com` for `argocd-repo-server`); add `toFQDNs`
      allows (validate one workload first, since FQDN policy depends on the Cilium DNS
      proxy), `toEntities: [kube-apiserver]` where a pod needs the API server, and the
      `sso.local.beluga.internal` VIP-hairpin allow to `platform-system` `app=apisix`
      (not an `ipBlock`; unverified until live evidence). For `governance`, resolve whether
      OpenMetadata initiates internet egress before finalizing its allow set. Verify each
      allow with `kubectl exec`/`curl`/Hubble before `T-015`.
      - 2026-12-03: **partial.** Done: `lakehouse` allows incl. the gateway hairpin by selecting
        `platform-system` `app=apisix` (#212; #215 after a live 401 on VM restart); `storage`
        allows per SeaweedFS client (#7, #520, #529, #552); `platform-system` observability
        ingress/egress with a `CiliumNetworkPolicy` `toEntities: [kube-apiserver]` (#410); the
        first `toFQDNs` allow (shop-gen to PyPI, #446); the external endpoint inventory ratchet
        (#202, `scripts/ci/check-external-endpoints.py`) and the Maven/PyPI egress preflight (D5 in
        the baseline checker). Remaining: `iam`, `database`, `streaming`, `analytics`,
        `orchestration`, `cert-manager`, `argocd` and the rest of `platform-system`; no live
        Hubble/`curl` verification is recorded for any namespace.
      - 2026-12-04: **`orchestration` allows, static (live-pending).** Dependency inventory of the only
        pod, `airflow-webserver` (`07-airflow.yaml`, `files/dags/*.py`, `webserver_config.py`, env, init
        containers): DNS; `database` `postgres-main` 5432; Keycloak only through `sso.<baseDomain>`, i.e.
        `platform-system` `app=apisix` 443 (the lakekeeper hairpin); SeaweedFS S3 when remote logging is on
        (the storage side existed, D-AIRFLOW-RLOG-1); the Kubernetes API for the KubernetesPodOperator via
        `CiliumNetworkPolicy` `toEntities: [kube-apiserver]`; ingress only from `app=apisix` on 8080. The DAG
        task pods (not this pod) call Keycloak and Trino from `analytics`; no scrape, Manager HTTP call or
        Superset call reaches Airflow. The pod-start `pip install --require-hashes` needs no index: a
        `--network none` run of the pinned image installs the lock with 145 "already satisfied" (exit 0),
        so the install now runs with `--no-index` (D-NP-ORCH-2) instead of a PyPI `toFQDNs` allow; without
        it pip's self version check would still try the index (5 s timeout, non-fatal). D5 and the
        external endpoint inventory treat such an install as offline. Runbook:
        `docs/runbooks/orchestration-network-policy.md`. Remaining: run `tests/39` and the Airflow live
        tests after the sync.
      - 2026-12-04: **`analytics` allows, static (live-pending).** Chosen next because it has no
        operator-managed pods (unlike `database`/CNPG and `streaming`/Strimzi+Flink) and does not carry auth
        or the gateway (`iam`, `platform-system`). Inventory from `06-trino.yaml`, `08-superset.yaml`,
        `15-superset-import.yaml`, `10-apisix-route.yaml`, both DAGs, `manager.yaml` and `scrape.yml`: Trino
        8443 from `app=apisix`, `manager-domain-api`, Superset and the DAG task pods, Trino HTTP only between
        Trino pods; Trino to Lakekeeper, SeaweedFS S3, OPA, OpenLDAP 389/636, Keycloak 8080 (openfga only)
        and the gateway 443 (issuer/JWKS hairpin); Superset 8088 from `app=apisix` and the import Job;
        Superset to `postgres-main`, Trino 8443, the gateway 443 and PyPI through a `toFQDNs` allow
        (D-NP-ANA-2: trino, psycopg2 and authlib are not in the image, so the install cannot go offline);
        the import Job to Superset only; the DAG task pods, now labeled `app=airflow-trino-task` by both
        DAGs, to Keycloak 8080 and Trino 8443. The other side already admits analytics `app=trino`
        (`lakekeeper-ingress`, `seaweedfs-data-plane-restrict`); `iam` and `database` have no ingress deny.
        No scrape targets `analytics`. Runbook: `docs/runbooks/analytics-network-policy.md`. Remaining: run
        `tests/40` after restarting Trino and Superset under the deny, then tests 04/07/22/27/28.
      - 2026-12-04: **`database` allows, static (live-pending), inventory checked live.** Chosen next over
        `streaming` (Strimzi, Flink operator, inter-broker) and `iam`/`platform-system` (auth,
        gateway): one CNPG Cluster, a generator already egress-pinned, two hook Jobs, and the CNPG operator
        set already reviewed for `manager-db-ingress`. The G7 gate only drops a namespace from the baseline
        with a full Ingress+Egress deny, so an ingress-only step was not taken. Repo inventory: every pod in
        both charts whose env/command names `postgres-main-rw` (Airflow, Superset, Lakekeeper and its migrate
        hook, OpenMetadata and its migration hook, Keycloak, OpenFGA, the two database hooks; Debezium Connect
        through the register Job's connector config), the CNPG operator (`cnpg-system`) on 8000/5432,
        instance-to-instance 5432/8000, VictoriaMetrics 9187; egress from `postgres-main` to SeaweedFS S3 (the
        plugin-barman-cloud sidecar, ObjectStore endpoint), OpenLDAP 389 (`pg_hba` `ldap`), the Kubernetes API
        (`CiliumNetworkPolicy` `toEntities: [kube-apiserver]`). Live evidence (2026-12-03, before the change):
        `hubble observe --namespace database` on all four agents for about 11 minutes showed exactly these
        client identities plus kubelet probes from the node, `postgres-main` to kube-apiserver 6443, CoreDNS
        and `seaweedfs-0` 8333, no drops; `pg_stat_activity` added Superset's pooled connection. Not observed
        in the window and kept from configuration/docs: the operator to 8000 and the hook Jobs. Tests and ops
        scripts reach PostgreSQL only through `kubectl exec` on the local socket. Runbook:
        `docs/runbooks/database-network-policy.md`. Remaining: restart `postgres-main` (and `shop-gen`) under
        the deny and run `tests/41`, then tests 02/22/29/31.
      - 2026-12-04: **`streaming` allows, static (live-pending), inventory checked live.** Repo inventory:
        every rendered pod in both charts and the Flink SQL files that name the Kafka bootstrap Service
        (debezium-connect and flink-cluster on 9092, clickstream-gen on the SCRAM TLS port 9095), the Kafka CLI
        that `tests/02` and `scripts/ops/pipeline_e2e.py` run inside a broker pod (broker to broker 9092), the
        Strimzi internal set (9090 quorum, 9091 replication for the cluster and entity operators, 8443 agent;
        the same peers as Strimzi's generated policy), Connect REST 8083 (register hook, the worker itself),
        the existing `flink-cluster-ingress` (VM 9249, gateway/Manager/submit hook/operator 8081, JM/TM
        6121-6125), cross-namespace egress (Connect to `postgres-main` 5432; Flink and the submit hook to
        Lakekeeper 8181, SeaweedFS S3, Keycloak 8080), the Kubernetes API for both operators, the entity
        operator and the Flink JM/TMs (four `CiliumNetworkPolicy` `toEntities: [kube-apiserver]`), and
        clickstream-gen's package index (FQDN `CiliumNetworkPolicy`). The Strimzi cluster operator and the Flink
        operator are bootstrap-installed in this namespace (no webhook: `webhook.create=false`). Live evidence
        (2026-12-03, before the change): `hubble observe --namespace streaming` on all four agents, ring
        buffers plus a 15-minute follow capture, showed exactly these flows plus kubelet probes from the node,
        no Kafka broker API flow (running brokers only; start-up reads Secrets through the API, added after
        the live roll as D-NP-STREAM-API-1 / #576) and no drops. Not observed in the window and kept from configuration: the
        operator to 8443, broker to broker 9091/9092, JM/TM 6121/6122/6124/6125, the hook Jobs, the gateway and
        Manager to 8081, the package index. Every counterpart already admits its streaming caller
        (`postgres-main-ingress`, `lakekeeper-ingress`, `seaweedfs-data-plane-restrict`, VM egress; `iam` has no
        ingress policy on Keycloak). Residual: Strimzi's generated broker policy still admits any source on
        9092/9095 (follow-up: listener `networkPolicyPeers`). Runbook:
        `docs/runbooks/streaming-network-policy.md`. Remaining: restart the long-lived pods under the deny and
        run `tests/42`, then tests 02/03/29/31.
      - 2026-12-04: **`cert-manager` allows, static (live-pending), inventory checked live.** Ownership: the bootstrap
        installs cert-manager from the pinned upstream manifest, but `beluga-platform` already declares the Namespace
        and owns the `beluga-internal-ca` Certificate in it, so the policies live in that chart (behind
        `certManager.enabled`). Inventory of the three Deployments (no init containers, no `hostNetwork`, no Job; the
        Helm-only `startupapicheck` is not in the static manifest), start-up paths included (D-NP-STREAM-API-1): all
        three reach only the API server, at start-up too (leader-election Leases in `kube-system`, the webhook's serving
        CA Secret, the cainjector's first `caBundle` injection, the controller's CA issuer Secret), through a
        `CiliumNetworkPolicy` `toEntities: [kube-apiserver]`; VictoriaMetrics scrapes all three on 9402; the webhook
        (`failurePolicy: Fail`, Service 443 -> 10250) receives admission calls from the API server, which a pod selector
        cannot admit, so a second `CiliumNetworkPolicy` admits 10250 `fromEntities: [kube-apiserver, host,
        remote-node]` (the API server dials from its node's `cilium_host` address: identity 1, `host` +
        `kube-apiserver`, when the webhook is on that node; `remote-node` only, with no `kube-apiserver` label, when it
        is on a worker; checked with `cilium identity get`/`cilium ip list`). No ACME/Vault/Venafi issuer, so
        no external egress. Live evidence (2026-12-03/04, before the change): `hubble observe --namespace cert-manager`
        on all four agents, ring buffers plus a follow capture 23:53-00:05 UTC, showed exactly the three pods to the API
        server 6443, VictoriaMetrics to 9402 and kubelet probes, no drops. API server -> webhook 10250 was not in that
        passive window; the independent review observed it live (Hubble, 2026-12-04) during a server-side dry-run of a
        Certificate: from 10.42.0.193 as identity 1 to the webhook on `master-1`, FORWARDED; the worker case (identity
        6, `remote-node`) was seen on the API server -> `metrics-server` 10250 call. Not observed and kept from
        configuration: DNS. Runbook:
        `docs/runbooks/cert-manager-network-policy.md`. Remaining: restart the three Deployments under the deny and run
        `tests/43`.
      - 2026-12-04: **`argocd` allows, static (live-pending), inventory checked live.** Ownership: the bootstrap installs
        ArgoCD v3.5.0 from the pinned upstream `install.yaml`; `beluga-platform` already renders the manager's
        get-only Role there (D-MSSO-16), so the policies live in that chart behind `argocd.ciliumPolicies`. The
        namespace runs the ArgoCD that syncs the policy, so recovery is designed to need no ArgoCD: every Beluga policy
        carries `beluga.internal/policy-set=argocd-default-deny`, and the runbook's break-glass pauses auto-sync by
        patching the Application CRs with `kubectl` and deletes by that label (never `--all`: the upstream install
        ships seven untracked Ingress-only `argocd-*-network-policy` objects that stay in force and only the bootstrap
        re-creates). Inventory of the seven pods, start-up paths included (D-NP-STREAM-API-1): the API for the
        controller, server, appset and notifications controllers, dex and redis (its `secret-init` init container
        reads or creates the `argocd-redis` Secret at every start; seen in its log, never in a steady-state capture),
        through a `CiliumNetworkPolicy` `toEntities: [kube-apiserver]`; the repo-server's git fetches from
        `github.com` only (every Application uses `https://github.com/dasomel/beluga.git` with path sources; no Helm
        repository, OCI, other-host source, chart dependency, remote kustomize resource or submodule) through a
        `CiliumNetworkPolicy` `toFQDNs` with the DNS-proxy rule (an `ipBlock`/`world` rule is rejected by
        D-ALERT-14/19); redis from the server, controller and repo-server; the repo-server 8081 from the server,
        controller, appset and notifications; the server 8080 from `platform-system` `app=apisix`; the server to the
        gateway pod on 443 for the OIDC issuer `sso.<baseDomain>` (hairpin, as `trino-egress`); VictoriaMetrics to
        8082/8083/8084/9001. Not allowed: the server to dex (dex is not configured), notification webhooks
        (`argocd-notifications-cm` is empty), any other internet egress, the repo-server to the API. Live evidence
        (2026-12-04, before the change): `hubble observe --namespace argocd` on all four agents, ring buffers
        00:38-00:43 plus a follow capture 00:44-00:51 UTC with read-only gateway GETs, showed exactly the API, redis,
        repo-server, `github.com` 443, gateway -> server 8080, VictoriaMetrics and kubelet-probe flows, no drops;
        the server -> gateway 443 hairpin is from configuration and the server log (a successful SSO login on
        2026-12-03). Runbook: `docs/runbooks/argocd-network-policy.md`. Remaining: check a refresh right after the
        sync, restart the seven workloads in the runbook order and run `tests/44`.
      - 2026-12-04: **`iam` allows, static (live-pending), inventory checked live.** Ownership: `beluga-platform`
        renders every iam workload, so the policies live there, unconditional (no Cilium switch: no iam pod uses the
        API, so the set has no `CiliumNetworkPolicy`). Every policy carries
        `beluga.internal/policy-set=iam-default-deny`; the pre-existing `openfga-ingress` moved in unchanged, and the
        namespace has no other policy (checked live), so the runbook's SSO-free break-glass (pause `beluga-root`, then
        `beluga-platform`, by `kubectl patch`; delete by label) clears it. The Sync hooks now carry `app: <job name>`
        so they can be selected. Inventory, start-up paths included: Keycloak to `postgres-main` 5432 (schema, realm
        import, JDBC_PING), to OpenLDAP 636 (LDAPS federation) and to its own peers on 7800/57800 (JGroups join during
        a rolling update, Keycloak log 2026-12-03); OpenFGA's init containers and server to `postgres-main` 5432;
        ingress to Keycloak 8080 from APISIX (every public-issuer client), the manager, Trino, the Airflow DAG task
        pods, Lakekeeper and its bootstrap Job, the Flink cluster and `flink-sql-submit`, and the five Keycloak hooks;
        OpenLDAP 389/636 from Trino, 636 from Keycloak, 389 from `postgres-main` (`pg_hba` ldap) and from
        `openldap-init`/`keycloak-ldap-federation`; OPA 8181 from Trino and VictoriaMetrics; OpenFGA 8081 from
        Lakekeeper and its migrate/bootstrap Jobs. Every egress-to-iam allow in another namespace has its ingress
        counterpart (render-tested). Not allowed: the API, the internet (OPA's start-up version check is dropped,
        non-fatal), Keycloak 9000 from any pod, Keycloak to OpenLDAP 389. Live evidence (2026-12-04, before the
        change): `hubble observe --namespace iam` on all four agents, ring buffers from 01:40 plus a follow capture
        01:43-02:13 UTC, showed the Trino, Flink and APISIX -> Keycloak, Keycloak -> database/OpenLDAP 636/DNS,
        OpenFGA -> database, Lakekeeper -> OpenFGA, VictoriaMetrics -> OPA and kubelet-probe flows; no iam pod
        reached the API or the internet; the only drop (`argocd-server` -> Keycloak 8080) was another session's
        `tests/44` blocked-path probe. The OpenLDAP connection log (23:38-01:45 UTC) added Trino 389 and the two
        hooks on 389. Config only: the manager, the DAG task pods, the Lakekeeper/Flink Jobs, Trino -> OPA and
        OpenLDAP 636, `postgres-main` -> OpenLDAP 389. Runbook: `docs/runbooks/iam-network-policy.md`. Remaining:
        restart in the runbook order (OpenLDAP, OPA, OpenFGA, Keycloak last) and run `tests/45`.
      - 2026-12-04: **partial; stays open for `storage`.** Ten namespaces have allow-lists verified live under
        their deny: `lakehouse` (`tests/16`), `orchestration` #560 (`aa13cdd`, `tests/39`), `analytics`
        #565 (`c9b7601`, `tests/40`), `database` #569 (`c0a14c0`, `tests/41`), `streaming` #574/#576/#577
        (`ef53005`, `2e1d62d`, `82c7456`; `tests/42`), `cert-manager` #580 (`eef6902`, `tests/43`), `argocd` #583/#584
        (`4dbe7cb`, `0212a8c`; `tests/44`), `iam` #585/#586/#587 (`833bac8`, `6650a07`, `3b2db29`; `tests/45`),
        `platform-system` #588/#589 (`e8ecb2a`, `ecc695a`; `tests/46`), each rc=0 after the sync and restarts (#125
        comments 2026-12-03/04). Candidate hostnames from `T-002`: the Flink JAR fetch no longer exists (connectors
        baked into the image), PyPI is a `toFQDNs` allow for Superset and clickstream-gen and offline for Airflow,
        `github.com` is a `toFQDNs` allow for `argocd-repo-server`. `governance` (the question above): the
        OpenMetadata allow set has no internet egress, and the 2026-12-04 sweep showed the running server reaching
        only PostgreSQL, OpenSearch, DNS and the gateway hairpin, the gateway reaching it on 8585, and Keycloak,
        Trino, `1.1.1.1` and `pypi.org` dropped by policy ([`evidence-2026-12-04-live-sweep.md`](evidence-2026-12-04-live-sweep.md)). Remaining: `storage`: `tests/09` (main `403d56c`, 2026-12-04 09:40:11-09:40:34Z, rc=0, [#125 comment](https://github.com/dasomel/beluga/issues/125#issuecomment-7407666055)) proves the denied path and authz (unauthenticated and forged S3 requests 403, `default` blocked from the S3/filer ports, bucket-scoped identities, fsync on `flink-system`); the allow paths into SeaweedFS (Trino, Lakekeeper, Flink, manager-db backup) are exercised only indirectly by data-path tests (`tests/07`, `tests/27` Iceberg queries, Flink checkpoints completing after #590, manager-db's ObjectStore archiving); there is no dedicated per-allow probe for `storage`, so
        "verify each allow with `kubectl exec`/`curl`/Hubble" is not met for `storage`.
      - 2026-12-06: **done.** `storage` now has a per-allow live probe: `tests/47-storage-netpol.sh` (main
        `eafa47546aab32ced89ebec917ff7325b9b8029f` synced, 2026-12-06 00:25:07-00:31:15 UTC, rc=0, 68 PASS, 0 SKIP,
        [`evidence-2026-12-06-storage-netpol.md`](evidence-2026-12-06-storage-netpol.md)). Each of the 11 policies was probed from a real pod or a
        label-matched stand-in: DNS (CoreDNS 53 connected, 9153 and `1.1.1.1:53` dropped); the deny from an unlabeled
        storage pod and from `default` (every SeaweedFS, copy and follower port dropped, also with a borrowed
        `app=trino` label); S3 8333 from every `seaweedfs-data-plane-restrict` client (Trino, Flink JM, `postgres-main`,
        APISIX incl. filer 8888, `manager-db`, Airflow, stand-ins for `flink-sql-submit`, `lakekeeper-bootstrap` and
        the distroless `lakekeeper`); the backup-bucket hook path with a signed `GET ?location` = 200; the fsync hook's
        9333/19333/8888/18888; the real follower to both filers (8888/18888) and not S3 or the master; VictoriaMetrics
        reading 9327/9328; the restore-drill label in a throwaway `beluga-restore-drill`. With the ten namespaces above,
        every namespace has its allows verified live under its deny. Residual: no Hubble capture for the `storage`
        probes; `governance` ingress denial from an unlisted caller is still unprobed (a deny, not an allow).
- [ ] `T-012` (`REQ-003`) Fix the 6 workloads (and their init containers) with a runtime
      gap: `apisix`, `keycloak` (add `readOnlyRootFilesystem: true`); `airflow-webserver`,
      `superset`, `clickstream-gen`, `flink-sql-submit` (+ `build-ca-bundle`/
      `install-authlib` init containers) (full `restricted` set). Replace Superset's root
      (`runAsUser: 0`) `install-authlib` init container with a non-root equivalent. One
      workload per commit. Re-run the inventory with `openmetadata.enabled=true` and harden
      `governance` OpenSearch/OpenMetadata if it reports gaps (prove OpenSearch starts
      without a privileged sysctl init).
      - 2026-12-03: **partial.** Done: `apisix`, `keycloak` read-only root (#192, #206); `clickstream-gen`
        non-root + read-only root and seccomp/no-escalation/drop ALL elsewhere (#177);
        `flink-sql-submit` as UID 9999 (#213); read-only root for airflow, superset,
        flink-sql-submit and the `build-ca-bundle` inits (#321, #223). Remaining in the default
        render: `airflow-webserver`, `superset` (`runAsNonRoot`, incl. both `build-ca-bundle`
        inits; Superset `install-authlib` still root without `drop: [ALL]`). New since 2026-09:
        `seaweedfs`/`seaweedfs-backup-copy` `sync-data-dir` runs as root on purpose (D-FSYNC-4
        #520, D-DR-2 #529) and needs an exception entry (`T-017`) or `seaweedfs.syncWrites=false`.
        With `openmetadata.enabled=true`, `openmetadata`, `opensearch` and
        `openmetadata-migration` lack `runAsNonRoot`; the ratchet checks only the default render,
        so these are not pinned. No profile render has a Pod Security `baseline` violation
        (OpenSearch has no privileged sysctl init); G6 enforces that since this change.
      - 2026-12-04: **airflow-webserver and superset fixed statically.** Both pods now
        set a pod-level `runAsNonRoot: true`, the image user (`airflow` 50000:50000, `superset`
        1000:1000), the same `fsGroup` and `seccompProfile: RuntimeDefault`; every container and
        init container keeps `allowPrivilegeEscalation: false`, `capabilities.drop: [ALL]` and a
        read-only root. Superset's `install-authlib` init no longer runs as UID 0: the
        unchanged `uv pip install --require-hashes --no-deps --target /pylibs` writes only its
        emptyDirs, so root was never needed (it dated from the first `--target` install,
        8624ce8). Local docker with the pinned images, as those UIDs with a read-only root, no
        capabilities and `no-new-privileges`: the Superset init, `superset db upgrade`/`init`/`run`
        and `/health` OK; the Airflow inits, `pip install --require-hashes`, `db migrate`, all four
        processes, `/api/v2/monitor/health` healthy and a `beluga_remote_log_probe` run `success`.
        Both RUNTIME_BASELINE entries are removed, so any new gap on them fails the gate.
      - 2026-12-04: **airflow-webserver and superset verified live.** #557 merged as `1e847be`. A
        server-side dry-run at `restricted` showed no warning for `analytics` or `orchestration`.
        `tests/05`, `tests/38`, `tests/20`, `tests/22`, `tests/27` (run
        `manual__dbt_check_20261203T162333Z`) and `tests/28` (run
        `manual__maint_check_20261203T162333Z`) passed. Still open, so the box stays unticked: with
        `openmetadata.enabled=true`, `openmetadata`, `opensearch` and `openmetadata-migration` lack
        `runAsNonRoot` and are not ratcheted (`governance`, full profile).
      - 2026-12-04: **still open.** Default render: 2/39 gaps, both the SeaweedFS `sync-data-dir` root init
        (`SE-009`); the read-only investigation in the #125 comment of 2026-12-04 05:10 UTC found no non-root
        equivalent (`chattr +S` needs the inode owner; `/data` is `0:0`). The live lab runs OpenMetadata, and the
        2026-12-04 sweep confirms its gap live: `openmetadata`, its two inits and `opensearch` with its init lack only
        `runAsNonRoot` ([`evidence-2026-12-04-live-sweep.md`](evidence-2026-12-04-live-sweep.md)). Remaining: harden or register the `governance` full profile, and the owner's
        `SE-009` decisions (expiry trigger; how `--strict` treats it).
- [ ] `T-013` (`REQ-004`) On a booted cluster, inspect live `securityContext` for
      `postgres-main` (CNPG), `beluga-kafka`/`mixed` (Strimzi), `flink-cluster`
      (FlinkDeployment) and one Airflow KubernetesPodOperator pod
      (`files/dags/iceberg_maintenance.py`); apply the operator's supported configuration
      surface (Strimzi `template.pod`/`template.*Container`, Flink `podTemplate` incl. the
      `download-connectors` init container, KPO `security_context`/
      `container_security_context`) for any gap, or file a time-bounded exception.
      - 2026-12-03: **live-pending.** Static: the Flink `ha-handle-guard` init container is fully
        restricted (#508); `flink-main-container` (`05-flink-operator.yaml`) and the Strimzi
        `Kafka`/`KafkaNodePool` CRs declare no `securityContext`; CNPG `Cluster`s rely on operator
        defaults. A fifth operator-managed workload, `platform-system/manager-db`, was added after
        `T-002`.
      - 2026-12-04: the two Airflow KPO pods (`dbt_shop_medallion`, `iceberg_table_maintenance`, both in
        `analytics`) now pass `security_context` (UID/GID/fsGroup 10001 = the beluga-dbt image's
        `dbt` user, `RuntimeDefault`) and `container_security_context` (no escalation, drop ALL);
        no read-only root, because dbt writes its image-owned project dir. Checked statically
        (`tests/test_maintenance_dag.py`) and by building both pod objects with provider 10.19.0;
        no live KPO pod inspected yet.
      - 2026-12-04 (D-OPSC-1): **live dump done, Strimzi/Flink hardened statically (rollout
        live-pending).** Live (Vagrant, read-only `kubectl get pod -o json` per pod, effective =
        container value or pod fallback):

        | Pod / container | runAsNonRoot | allowPrivilegeEscalation=false | drop ALL | seccomp RuntimeDefault | readOnlyRootFilesystem |
        |---|---|---|---|---|---|
        | `database/postgres-main-1` `bootstrap-controller` (init), `plugin-barman-cloud` (init), `postgres` | yes (UID 26) | yes | yes | yes | yes |
        | `platform-system/manager-db-1`, same three containers | yes (UID 26) | yes | yes | yes | yes |
        | `streaming/beluga-kafka-mixed-*` `kafka` (pod: `fsGroup: 0` only) | no | no | no | no | no |
        | `streaming/beluga-kafka-entity-operator` `topic-operator`, `user-operator` | no | no | no | no | no |
        | `streaming/flink-cluster` (JM) `ha-handle-guard` (init) | yes (UID 9999) | yes | yes | yes | yes |
        | `streaming/flink-cluster` (JM) and `flink-cluster-taskmanager-*` `flink-main-container` | no | no | no | no | no |
        | `analytics/iceberg-maintenance-*` (KPO, 14:30 run) `base` | yes (UID 10001) | yes | yes | yes | no (by design, see above) |

        The processes already ran non-root without effective capabilities (Kafka/Strimzi UID 1001
        gid 0, Flink UID 9999), but `NoNewPrivs: 0` and `Seccomp: 0`; the KPO pod shows
        `NoNewPrivs: 1`, `Seccomp: 2`, `CapEff: 0`, so the 2026-12-04 KPO change is live-verified
        (pod only; the DAG run result is `tests/28`'s job). A `restricted` enforce
        dry-run (`kubectl label --dry-run=server`) on `streaming` lists 9 violating pods; on
        `database`, none. The `download-connectors` init container no longer exists (connectors
        are baked into the beluga-flink image). CNPG needs nothing: 1.30's defaults are fully
        restricted with a read-only root, and the render test pins the `Cluster` CRs to them.
        Fix through the operators' CRs (`_operator-security-context.tpl`): `KafkaNodePool/mixed`
        and `Kafka/beluga-kafka` `template.pod` (`runAsNonRoot`, `RuntimeDefault`, Strimzi's own
        `fsGroup: 0` restated), `template.kafkaContainer` (restricted + read-only root),
        `template.initContainer` (restricted; opt-in NodePort only, never observed live, so no
        read-only root); entity operator `template.pod`, `topicOperatorContainer`,
        `userOperatorContainer` (restricted + read-only root); FlinkDeployment top-level
        `podTemplate` pod context (UID/GID 9999, since the image `USER` is the name `flink`) and
        `flink-main-container` (restricted, no read-only root). The operator deep-merges
        `jobManager.podTemplate` over the top-level one (the live JM has both templates' fields in
        `flink-main-container`), so the JM gets them too. Read-only root evidence:
        `find / -xdev -newermt 2026-11-30` in the running broker and both entity-operator
        containers lists only mount-point directories; in the Flink JM/TM it lists
        `/opt/flink/plugins/flink-s3-fs-hadoop-1.20.0/`, `/opt/flink/log/*.log` and `/tmp/*`.
        Server dry-run with `--validate=strict` of the rendered `Kafka`, `KafkaNodePool` and
        `FlinkDeployment` is accepted and returns every field. Docker, same UID,
        `--cap-drop ALL`, `no-new-privileges`: a single-node KRaft broker of the Strimzi Kafka
        image with `--read-only` (tmpfs `/tmp`, `/var/opt/kafka`, data volume) created a topic and
        round-tripped a message; the Strimzi topic and user operators started under `--read-only`
        (they then fail only on the missing Kafka/API server); the beluga-flink JobManager served
        `/overview`, and with `--read-only` it fails on `/opt/flink/plugins` and
        `/opt/flink/conf/config.yaml`. Render test `tests/test_operator_workload_security_context.py`.
        Residual: Flink `readOnlyRootFilesystem` (needs writable `plugins/` with the built-in
        plugins copied in, `log/` and `/tmp`; proposed exception text in the PR, owner's call).
        `streaming` stays at warn=`baseline` because the bootstrap-installed Strimzi and Flink
        operator pods are unreviewed. Remaining: roll out and re-dump live.
      - 2026-12-04: **rolled out and verified live (#590, `59e8882`).** Strimzi rolled the 3 brokers and the
        entity operator (Kafka Ready 05:47:57 UTC); the FlinkDeployment is STABLE with all 3 jobs RUNNING, restored
        from checkpoints; `tests/02`, `03`, `29`, `31`, `42` rc=0; the restricted KPO pod ran the 06:30 UTC scheduled
        maintenance run (`tests/28` rc=0). The sweep's dump ([`evidence-2026-12-04-live-sweep.md`](evidence-2026-12-04-live-sweep.md)) shows every broker, entity-operator, CNPG and
        Flink container restricted, and Flink `flink-main-container` without a read-only root. Remaining (owner):
        the Flink read-only-root exception text proposed in #590. Outside this task's list, the bootstrap-installed
        `strimzi-cluster-operator` and `flink-kubernetes-operator` pods are still unrestricted (`SE-010`).
- [ ] `T-014` (`REQ-005`, `REQ-010`) Decide and implement the `grafana-external` outcome:
      route through `apisix-gateway` with a new `*.local.beluga.internal` subdomain, remove
      the direct NodePort (#138 reports no Grafana is installed, so its selector matches
      nothing; confirm), or add a dated, owner-approved exception to
      `docs/security-exceptions.md`. In the same task record Kafka `:30094` (plaintext, no
      ACLs) with its client scope, and give each unauthenticated management route (Flink REST,
      SeaweedFS filer UI, Lakekeeper) an auth control or a time-bounded exception. Notify
      `beluga-manager` and `:30094` consumers first (`T-034`).
      - 2026-12-23: the owner decided to remove the external Kafka listener (#6), so no `:30094`
        exception entry is needed. No consumer notice is recorded (`T-034` stays open).
      - 2026-12-03: **partial.** Done: `grafana-external` NodePort removed; Grafana is a `ClusterIP` behind
        the gateway with Keycloak SSO (#366/#368; `SERVICE_BASELINE` holds only the gateway).
        Kafka's external NodePort listener was then opt-in and off by default
        (`kafka.externalListenerEnabled: false`, #169; removed 2026-12-23, #6). Flink REST and the SeaweedFS filer UI are
        behind gateway OIDC with `allowedGroups` (D-MSSO-14, 5b6ea34); the catalog UI is gateway
        OIDC and the catalog API is Lakekeeper with OpenFGA in every profile (D-MCAT-3).
        Remaining: exception/ownership entry for the catalog API
        gateway bypass; `T-034` notice before any further exposure change.
- [x] `T-015` (`REQ-001`, `REQ-002`, `REQ-014`) Depends on `T-011` for the same namespace.
      Add default-deny ingress+egress `NetworkPolicy` plus DNS allow rules to the 8
      namespaces currently missing them (`platform-system`, `iam`, `cert-manager`,
      `database`, `streaming`, `lakehouse`, `analytics`, `orchestration`), one namespace at
      a time per the rollout order in `CHANGE.md` (blast-radius order, gateway last), one
      namespace per commit, reusing the `storage`/`governance` default-deny pattern already
      in this repo (not the OpenForge template verbatim). After each: verify denied flows
      and re-confirm allowed flows.
      - 2026-12-03: **partial.** `lakehouse` done (#212, allows fixed in #215). Eight namespaces remain
        (`analytics`, `argocd`, `cert-manager`, `database`, `iam`, `orchestration`,
        `platform-system`, `streaming`); G7 keeps six of them baselined
        (`scripts/ci/networkpolicy-baseline.yaml`) and the baseline checker holds `argocd` and
        `cert-manager` in `EXTRA_DEFAULT_DENY_BASELINE`.
      - 2026-12-04: **`orchestration` default-deny, static (live-pending).**
        `07b-orchestration-network-policy.yaml` adds `default-deny-all` (Ingress+Egress, sync-wave -2)
        after its allows (sync-wave -3); `orchestration` is removed from `networkpolicy-baseline.yaml`
        and from `ACCEPTED_BASELINE_NAMESPACES`, so it cannot be baselined again without a gate code
        change. Every shipped profile renders (default, sso, Vagrant with the shop lab, full, Kakao,
        remote logging off); `tests/test_orchestration_netpol.py` pins the policy set, the order and
        each destination against the pod configuration. Live check: `tests/39-orchestration-netpol.sh`
        (required: DNS, DB, S3, Kubernetes API, SSO discovery/JWKS through the gateway; denied: Keycloak
        and OpenFGA in-cluster, Trino, the internet from Airflow, `default` and unlabeled pods to
        Airflow; allowed: gateway to Airflow). Seven namespaces remain.
      - 2026-12-04: **`analytics` default-deny, static (live-pending).**
        `08b-analytics-network-policy.yaml` adds `default-deny-all` (Ingress+Egress, sync-wave -2) after
        eight allows (sync-wave -3, seven NetworkPolicies and one `CiliumNetworkPolicy`); `analytics` is
        removed from `networkpolicy-baseline.yaml` and `ACCEPTED_BASELINE_NAMESPACES`; the alerting network
        contract pins `superset-package-index-egress`. Every shipped profile renders (default, sso, Vagrant
        with the shop lab, full with the Trino worker, Kakao, openfga off); `tests/test_analytics_netpol.py`
        pins the policy set, the order, the selectors (including the DAG `labels=`) and each destination and
        caller against the configuration. Live check: `tests/40-analytics-netpol.sh` (Trino and Superset
        required/denied egress, a task-pod stand-in, `default` and unlabeled pods denied, gateway to Trino
        `/v1/info` and Superset `/health`). Six namespaces remain.
      - 2026-12-04: **`database` default-deny, static (live-pending).**
        `02d-database-network-policy.yaml` adds `default-deny-all` (Ingress+Egress, sync-wave -2) after five
        allows (sync-wave -3, four NetworkPolicies and one `CiliumNetworkPolicy`); the shop-gen
        CiliumNetworkPolicies stay unchanged. `database` is removed from `networkpolicy-baseline.yaml` and
        `ACCEPTED_BASELINE_NAMESPACES`; the alerting network contract pins
        `postgres-main-kube-apiserver-egress` and the VM-only 9187 rule. Every shipped profile renders (default,
        sso, Vagrant with the shop lab, full with OpenMetadata, Kakao); `tests/test_database_netpol.py` pins the
        policy set, the order, and derives the 5432 caller set from every rendered pod in both charts that
        names the postgres-main Service (no missing, no extra caller). Live check: `tests/41-database-netpol.sh`
        (instance newer than the deny, Cluster Ready and archiving, a WAL archived after the restart, postgres
        egress allowed/denied, every client reconnected, hook Jobs succeeded after the deny, VM scrape up,
        `default` and unlabeled pods denied). Five namespaces remain.
      - 2026-12-04: **`streaming` default-deny, static (live-pending).**
        `03b-streaming-network-policy.yaml` adds `default-deny-all` (Ingress+Egress, sync-wave -2) after 12
        NetworkPolicies and five `CiliumNetworkPolicy` allows (sync-wave -3); the existing `flink-cluster-ingress`
        moves to sync-wave -3. New switches `strimzi.ciliumEntityEgress`, `flink.ciliumEntityEgress`,
        `clickstreamGen.ciliumFqdnEgress` (default `true`). `streaming` is removed from
        `networkpolicy-baseline.yaml` and `ACCEPTED_BASELINE_NAMESPACES`. Every shipped profile renders;
        `tests/test_streaming_netpol.py` pins the policy set, the order, the Strimzi internal peers, and derives
        the Kafka client set (port by port) and the Connect/Flink REST callers from every rendered pod, the SQL
        files and the broker-CLI scripts. Live check: `tests/42-streaming-netpol.sh` (pods newer than the deny,
        Kafka/topics/FlinkDeployment Ready, connector and jobs RUNNING, hooks after the deny, topics grow, new
        checkpoints, egress allowed/denied from the JobManager, Connect, a broker and clickstream-gen, VM scrape
        up, `default` and unlabeled pods denied). Four namespaces remain.
      - 2026-12-04: **`cert-manager` default-deny, static (live-pending).**
        `beluga-platform` `cert-manager-network-policy.yaml` adds `default-deny-all` (Ingress+Egress, sync-wave -2) after
        two NetworkPolicies and two `CiliumNetworkPolicy` allows (sync-wave -3); the whole set, deny included, is behind
        the new `certManager.ciliumEntityPolicies` (default `true`; `false` renders no cert-manager policy, since the
        deny without the Cilium API/admission rules would break cert-manager). `cert-manager` was never in G7's baseline (no chart
        workload); it is removed from `EXTRA_DEFAULT_DENY_BASELINE` in `check-k8s-security-baseline.py` (SE-012 now
        covers `argocd` only). The alerting network contract pins both CNPs and the VictoriaMetrics-only 9402 rule.
        Every shipped beluga-platform profile renders (default, Vagrant, Kakao); `tests/test_cert_manager_netpol.py`
        pins the policy set, the order, the selectors against the pinned upstream install and the scrape job, that no
        issuer needs egress, and both switches. Live check: `tests/43-cert-manager-netpol.sh` (pods newer than the deny,
        both Leases held and renewed by the new pods, `caBundle` injected, a server-side dry-run admitted and an
        invalid one rejected by the webhook itself, a throwaway Certificate issued, VM scrape up, `default` and
        unlabeled pods denied, a stand-in reaches only the API server). Three namespaces remain.
      - 2026-12-04: **`argocd` default-deny, static (live-pending).**
        `beluga-platform` `argocd-network-policy.yaml` adds `default-deny-all` (Ingress+Egress, sync-wave -2) after
        ten NetworkPolicies and two `CiliumNetworkPolicy` allows (sync-wave -3), all labeled
        `beluga.internal/policy-set=argocd-default-deny`; the whole set is behind the new `argocd.ciliumPolicies`
        (default `true`; `false` renders no argocd policy). `argocd` leaves `EXTRA_DEFAULT_DENY_BASELINE` (now empty;
        SE-012 closed, SE-007 keeps only the Pod Security labels). The alerting network contract pins both CNPs and the
        VictoriaMetrics-only metrics rules; `tests/36` now probes only `github.com` from the repo-server (the one host
        it may reach; the #583 review follow-up moved the probe to the unproxied argocd-server and restored
        `ghcr.io` and `quay.io`). Every shipped beluga-platform profile renders (default, Vagrant, Kakao);
        `tests/test_argocd_netpol.py` pins the policy set, the labels, the order, that every Application fetches only
        from `github.com`, the bootstrap's OIDC issuer and unconfigured dex/notifications, the pinned install, the
        scrape ports and the switch. Live check: `tests/44-argocd-netpol.sh` (policy sets present, pods newer than the
        deny with clean logs, repo-server `git ls-remote` and a Go fetch from GitHub, a refresh of all three
        Applications reaching Synced/Healthy at HEAD, UI/API through the gateway, issuer discovery and a full SSO
        login, egress probes from the real pods, unlisted pods denied, VM scrape up). Residual: the upstream policies
        still admit any source to the server and any namespace to the metrics/appset/dex-metrics ports. Two
        namespaces remain.
      - 2026-12-04: **`iam` default-deny, static (live-pending).** `beluga-platform` `iam-network-policy.yaml` adds
        `default-deny-all` (Ingress+Egress, sync-wave -2) after nine NetworkPolicies (sync-wave -3), all labeled
        `beluga.internal/policy-set=iam-default-deny`. `iam` leaves `networkpolicy-baseline.yaml` and
        `ACCEPTED_BASELINE_NAMESPACES` (SE-011 now `platform-system` only). The alerting network contract pins
        OPA 8181 to Trino and VictoriaMetrics. Every shipped profile renders (beluga-platform default, Vagrant, Kakao;
        beluga-data renders no iam policy); `tests/test_iam_netpol.py` pins the exact set, the labels, the order, the
        workload labels, the callers derived from the pod templates and ConfigMaps, the cross-namespace counterparts,
        the Keycloak database/port/federation config and the OPA scrape. Live check: `tests/45-iam-netpol.sh` (policy
        set present and alone, pods and hooks newer than the deny with clean logs, Keycloak database and
        `/health/ready`, OpenFGA init containers, discovery/JWKS and an LDAP-federated password grant through
        `https://sso.<baseDomain>` with a wrong password rejected, every client directly or by a labelled stand-in,
        unlisted callers and egress denied, VM `opa` scrape up). One namespace remains (`platform-system`).
      - 2026-12-04: **`platform-system` default-deny, static (live-pending).** `beluga-platform`
        `platform-system-network-policy.yaml` (behind `platformSystem.ciliumPolicies`, default `true`) adds
        `default-deny-all` (Ingress+Egress, sync-wave -2) after seven NetworkPolicies and three CiliumNetworkPolicies
        (sync-wave -3), all labeled `beluga.internal/policy-set=platform-system-default-deny`: DNS; APISIX to etcd, to
        itself on 443 (the `openid-connect` hairpin to `sso.<baseDomain>`) and to every ApisixUpstream; etcd only from
        APISIX; the controller to the admin API; the manager to its audit DB, the gateway, Flink and (per feature)
        Keycloak, Lakekeeper and Trino; the audit DB to its peers and SeaweedFS S3; the migrate hook to 5432; API egress
        (`toEntities: kube-apiserver`) only for the controller, the CA hook, the manager and the CNPG instance;
        `api.github.com` (`toFQDNs`) only for the manager. The twelve older pod-scoped policies and
        `victoria-metrics-entity-egress` stay unchanged and unlabeled, so the label break-glass restores the pre-deny
        state. The CA hook pod gets `app: internal-ca-distribution`. Inventory: Hubble SYN/UDP flows on all four
        agents (02:52-03:37 UTC) plus `cilium-dbg bpf ct list global` for the long-lived etcd/API connections.
        `platform-system` leaves `networkpolicy-baseline.yaml` and `ACCEPTED_BASELINE_NAMESPACES` (both now empty;
        SE-011 closed; the gate self-test pins the empty ceiling). The alerting network contract pins the three new
        CNPs. Every shipped profile renders (beluga-platform default, Vagrant, Kakao; beluga-data renders no
        platform-system policy); `tests/test_platform_system_netpol.py` pins the exact set, the labels, the order, the
        switch, the API users derived from the pod templates, every ApisixUpstream and manager URL in both directions,
        the data plane left open and the runbook break-glass. Live check: `tests/46-platform-system-netpol.sh`
        (policy sets present and alone, pods and hooks newer than the deny, manager-db Ready and archiving, every
        gateway host through APISIX, `openid-connect` redirects, discovery/JWKS, egress from the real APISIX, manager
        and manager-db pods, labelled stand-ins for the controller and hooks, unlisted pods denied, ingress from
        `default` limited to the data plane, VM scrapes up). No namespace remains in the G7 ceiling.
      - 2026-12-04: **done.** All 8 namespaces merged and verified live in blast-radius order, gateway last:
        `orchestration` #560 (`aa13cdd`), `analytics` #565 (`c9b7601`), `database` #569 (`c0a14c0`), `streaming`
        #574 (`ef53005`) + #576 (`2e1d62d`, the start-up API egress that the first broker roll exposed) + #577,
        `cert-manager` #580 (`eef6902`), `argocd` #583 (`4dbe7cb`) + #584, `iam` #585 (`833bac8`) + #586/#587,
        `platform-system` #588 (`e8ecb2a`) + #589. After each sync the namespace's pods were restarted under the
        deny and its live test passed (`tests/39`-`tests/46` rc=0), with the denied flows observed as Hubble
        `DROPPED` where checked. `check-k8s-security-baseline.py` on `ecc695a`: 0/11 namespaces missing default-deny;
        G7 ceiling empty; SE-011 and SE-012 closed.
- [ ] `T-016` (`REQ-008`, `REQ-011`) Read-only node inventory (OpenForge
      `check-host-security.sh` where available): AppArmor enabled/enforcing (`aa-status`),
      a sampled container profile per node from `/proc/<pid>/attr/current` (resolve the
      unconfirmed expected name `cri-containerd.apparmor.d` for Ubuntu 26.04 + k3s), and
      the ufw/nftables/firewalld state; do not disable AppArmor to unblock any of the above
      and do not enable a host firewall.
      - 2026-12-03: **live-pending.** One live fact exists: on Ubuntu 26.04 (box 0.3.5) container processes
        were labeled `cri-containerd.apparmor.d//&unconfined` (stacked) until `01-node-prep.sh`
        set `kernel.apparmor_restrict_unprivileged_unconfined=0` (#449, `docs/mistakes-log.md`
        2026-11-27). That confirms AppArmor is active and the profile name is
        `cri-containerd.apparmor.d`. No per-node `aa-status`/firewall record exists.
      - 2026-12-04: **partial.** Container side, read through `kubectl exec` with no debug pod ([`evidence-2026-12-04-live-sweep.md`](evidence-2026-12-04-live-sweep.md)):
        on each of the four nodes a running Beluga container reports `/proc/1/attr/current` =
        `cri-containerd.apparmor.d (enforce)` (no longer the stacked `//&unconfined` of 2026-11-27),
        `/sys/module/apparmor/parameters/enabled` = `Y`, `CapEff` 0, `NoNewPrivs` 1, `Seccomp` 2. That resolves the
        expected profile name. Not run: `aa-status` and the ufw/nftables/firewalld state, which need a root shell on
        each node (`vagrant ssh` + `sudo` or a privileged `kubectl debug node` pod); that is a privileged action left
        to the owner.
- [ ] `T-017` (`REQ-009`, `REQ-011`, `REQ-013`) Create `docs/security-exceptions.md` (+
      `-ko.md` per this repo's bilingual convention) recording: mesh mTLS/authorization,
      SELinux, public/private Gateway separation as N/A with topology rationale and a
      review trigger or expiry; the host OS firewall exception (owner @dasomel, expiry
      2027-03-31 per #138, pending owner confirmation); `kube-system`/`metallb-system`
      permanent exceptions (annual review); plus any exception from `T-013`/`T-014`/`T-011`
      with owner and expiry.
      - 2026-12-03: **not started.** `docs/security-exceptions.md` does not exist; control C18
        (time-bounded exceptions register) is `gap` in `docs/security-control-evidence-map.md`.
      - 2026-12-04: **partial (static).** `docs/security-exceptions.md` and
        `docs/security-exceptions-ko.md` record 14 entries (`SE-001`..`SE-014`): the three N/A controls,
        the host OS firewall exception (owner @dasomel, expiry 2027-03-31, pending owner
        confirmation), `kube-system`/`metallb-system` proposed permanent exceptions (annual review; `CHANGE.md` is still `Draft`), the
        `argocd`/`cnpg-system` label gap, SeaweedFS `sync-data-dir`, `streaming` at `warn=baseline`,
        the G7/G6 default-deny baselines, the `release.yml` CI egress exception and the Kafka
        listener debt; other exception stores are indexed, not copied. Found while writing it: the
        Kakao profile exposes the gateway on a public NLB IP, so the gateway-separation N/A review
        trigger ("public VIP, cloud mode") has already fired for Kakao. Remaining: owner
        confirmation of the #138 dates/owner, entries for the catalog API gateway bypass and the
        `T-013` operator pods, and a checker (C18 was `gap`; `partial` since #50).
- [ ] `T-018` (`REQ-012`) Enable Hubble and `hostFirewall.enabled=true` in the Cilium values
      (`scripts/cluster/03-cni-metallb.sh`) in a maintenance window, apply a host
      `CiliumClusterwideNetworkPolicy` in **audit** only (must allow SSH, kube-apiserver,
      kubelet, VXLAN, DNS, MetalLB, NodePorts), then roll-restart pods that started before
      the agent restart. Rollback: `helm rollback cilium`. Hubble images, if deployed, must
      be listed in `VERSIONS.md` (in that implementation PR, not this one). **Enforce is not
      part of this task**: owner @dasomel; review due by 2027-03-31 (`T-036`).
      - 2026-12-03: **not started.** `scripts/cluster/03-cni-metallb.sh` installs Cilium 1.20.0 without
        Hubble or `hostFirewall`.
      - 2026-12-04: **not started (owner, maintenance window).** Live (sweep, [`evidence-2026-12-04-live-sweep.md`](evidence-2026-12-04-live-sweep.md)): every agent reports
        `Host firewall: Disabled`. Correction: the Cilium 1.20 chart default already runs the in-agent Hubble server
        (`enable-hubble: true`, 4095-flow ring buffer), which every per-namespace inventory used; Hubble Relay, UI and
        metrics are not deployed, and `03-cni-metallb.sh` sets no Hubble value.

## Verify

- [ ] `T-020` (`AC-002`, `AC-003`, `AC-008`) Re-run `scripts/ci/check-k8s-security-baseline.py`
      after `T-010`-`T-012`/`T-014`/`T-015` and confirm 0 namespaces without default-deny, 0
      workloads with a runtime gap, 0 unresolved non-`ClusterIP` exposures. **Strict gate
      flip (proposed, pending owner confirmation):** add
      `python3 scripts/ci/check-k8s-security-baseline.py --strict` to `make validate` (and
      keep `.github/workflows` parity) in the same PR that lands the last of `T-012` and
      `T-015`, i.e. when the default run reports 0 namespaces missing default-deny and 0
      workloads with a gap; not earlier, so CI does not go red for namespaces not yet
      reached. Owner: @dasomel. `--strict` counts only those two gap classes; non-`ClusterIP`
      exposures, operator-managed workloads and egress candidates stay report-only because
      they end in documented exceptions. The script already ships `--strict` (default
      report-only) with offline tests in `tests/15-k8s-security-baseline-inventory.py`.
      - 2026-12-03: **partial.** The default run is a fail-closed ratchet in `make validate` (#168).
        `--strict` exits 1 with 12 gaps (8 namespaces + 4 workloads), so it is not in
        `make validate` yet. `tests/15-k8s-security-baseline-inventory.py` was not wired into make
        or CI and one of its cases failed on `main` (profile renders also run the LimitRange gate);
        this change fixes that case and adds the file to `make validate`.
      - 2026-12-04: **owner-pending.** The default run on `main` (`ecc695a`) reports 0/11 namespaces
        missing default-deny and 2/39 workloads with a gap, both the `SE-009` SeaweedFS init; `--strict` therefore
        still exits 1 with 2 gaps. 0 unresolved non-`ClusterIP` exposures beyond the gateway. The flip needs an owner
        choice (#125 comment 2026-12-04 05:10 UTC): let `--strict` skip SE-pinned entries, or remove the gap with a
        one-time `chown` of `/data`. No gate was changed.
- [ ] `T-021` (`AC-001`, `AC-004`) On a booted cluster, exercise every required flow
      (APISIX→Keycloak, Trino→Lakekeeper/SeaweedFS, Airflow→Postgres, etc.) and at least one
      denied flow per namespace (e.g. `analytics`→`database` direct); capture Hubble or
      `kubectl exec ... curl/nc` transcripts for both.
      - 2026-12-04: **partial.** Required and denied flows have been probed directly live, with Hubble
        cross-checks, for 10 of 11 namespaces: `lakehouse` (`tests/16`), the eight #125 namespaces (`tests/39`-`46`,
        rc=0, #125 comments) and `governance` (sweep, [`evidence-2026-12-04-live-sweep.md`](evidence-2026-12-04-live-sweep.md): required flows connected, Keycloak, Trino and the
        internet `DROPPED`). The example flows are covered: APISIX to Keycloak (`tests/45`, `tests/46`), Trino to
        Lakekeeper/SeaweedFS (`tests/40`), Airflow to Postgres (`tests/39`, `tests/41`), analytics to database direct
        denied (`tests/40`). `storage`: `tests/09` (main `403d56c`, 2026-12-04 09:40:11-09:40:34Z, rc=0, [#125 comment](https://github.com/dasomel/beluga/issues/125#issuecomment-7407666055)) proves the denied path and authz (unauthenticated and forged S3 requests 403, `default` blocked from the S3/filer ports, bucket-scoped identities, fsync on `flink-system`); the allow paths into SeaweedFS (Trino, Lakekeeper, Flink, manager-db backup) are exercised only indirectly by data-path tests (`tests/07`, `tests/27` Iceberg queries, Flink checkpoints completing after #590, manager-db's ObjectStore archiving); there is no dedicated per-allow probe for `storage`. Remaining: a direct required-flow probe for `storage`; the
        transcripts live in the test output and the #125 comments, not as files.
      - 2026-12-06: `storage` required flows are now probed directly by `tests/47-storage-netpol.sh` (2026-12-06
        00:25:07-00:31:15 UTC, rc=0, [`evidence-2026-12-06-storage-netpol.md`](evidence-2026-12-06-storage-netpol.md)), together with denied flows from `default`, an
        unlabeled `storage` pod and wrong-label stand-ins. Every namespace now has direct required and denied probes.
        Left open for the owner: whether test output and evidence files satisfy "capture Hubble or `kubectl exec`
        transcripts" without stored Hubble captures.
- [x] `T-022` (`AC-005`) Capture live `securityContext` evidence for the 4 operator-managed
      workloads.
      - 2026-12-04: **done.** Live `securityContext` of the operator-managed workloads recorded twice: before
        #590 in `T-013` (per-container table) and after its rollout in the sweep ([`evidence-2026-12-04-live-sweep.md`](evidence-2026-12-04-live-sweep.md)): CNPG `postgres-main` and
        `manager-db` (UID 26, all restricted fields, read-only root), Strimzi brokers and entity operator (restricted,
        read-only root), FlinkDeployment JM/TM (restricted, no read-only root), the KPO pod (`T-013`, 14:30 KST run).
- [ ] `T-023` Run `make lint` and `make validate` after every implementation commit; run
      `make test` (live E2E) before considering the change complete.
- [x] `T-024` Add the required-vs-denied connectivity checks as a durable regression check
      (static preflight at minimum, e.g. alongside `tests/11-identity-plaintext-preflight.sh`'s
      pattern; live Hubble/connectivity script if the pattern used by
      `tests/07-trino-authz-live.sh` fits).
      - 2026-12-03: **partial.** Static: G7 coverage ratchet (#148) and the D5 egress preflight. Live:
        `tests/08-apisix-admin-restrict.sh`, `tests/16-lakehouse-netpol.sh`,
        `tests/09-seaweedfs-authz-live.sh`. No durable required-vs-denied suite across
        namespaces.
      - 2026-12-04: **done.** Durable regression checks exist at both levels. Static, in `make validate`: G7
        (`check-networkpolicy-coverage.py`, empty ceiling), the G6 ratchet and the per-namespace render tests
        `tests/test_{orchestration,analytics,database,streaming,cert_manager,argocd,iam,platform_system}_netpol.py`,
        which pin each policy set and derive callers from the rendered pods. Live, in `make test`
        (`tests/run-all.sh`): `tests/16` and `tests/39`-`tests/46`, one per namespace, each with required and denied
        probes, all run live on 2026-12-03/04. The #586 and #589 follow-ups made the probes classify a real
        connection, a drop and a Service-level reject correctly. `governance` has no live script of its own.
      - 2026-12-06: `tests/47-storage-netpol.sh` adds the live per-allow suite for `storage` to `tests/run-all.sh`
        (run live 2026-12-06 00:25-00:31 UTC, rc=0); it has no static render test of its own.
- [ ] `T-025` (`AC-007`, `AC-009`) Collect the per-node LSM and host-firewall evidence from
      `T-016` in the implementation PR (`aa-status`, `/proc/<pid>/attr/current`, ufw/nftables/
      firewalld state, `grep -r Unconfined gitops/`).
      - 2026-12-04: **partial.** Done: one `/proc/1/attr/current` sample per node and `grep -rn Unconfined
        gitops/` (no match) ([`evidence-2026-12-04-live-sweep.md`](evidence-2026-12-04-live-sweep.md)). Remaining: `aa-status` and the firewall state, as in `T-016`.
- [ ] `T-026` (`AC-010`) Run the host-firewall audit (`T-018`) for at least 24 h including a
      full `make test`; export the Hubble AUDIT flows and confirm no host-policy drops.
      - 2026-12-04: **not started.** Depends on `T-018`; scheduled with the owner's maintenance window. Not run
        by the evidence sweep.
- [ ] `T-027` (`AC-011`) Run the rollback drill on `lakehouse` under selfHeal (`git revert`,
      push, ArgoCD sync, confirm selfHeal does not revert the restored state); verify the
      other enforcement types per `CHANGE.md` "Rollback by enforcement type".
      - 2026-12-04: **not started.** A write to `main` and a forced re-sync; owner-scheduled. Not run by the
        evidence sweep.
- [ ] `T-028` (`AC-001`, `AC-012`) Run the PSA negative probe (a pod without a
      securityContext is rejected) per enforced namespace and the `--dry-run=server` label
      review on the system namespaces.
      - 2026-12-04: **partial; no namespace enforces yet.** `kubectl apply --dry-run=server` of a Pod with no
        `securityContext`: admitted in every namespace, with the `restricted` warning in the eight namespaces that
        warn at `restricted`, no warning in `storage`/`streaming` (`warn=baseline`) and in the unlabeled namespaces.
        The `--dry-run=server` label review on the system namespaces is done (`kube-system`, `metallb-system`,
        `argocd`, `cnpg-system`, `cert-manager`; results under `T-010`). Both in [`evidence-2026-12-04-live-sweep.md`](evidence-2026-12-04-live-sweep.md). Remaining: repeat the negative
        probe in each namespace once `T-010` adds `enforce`, and expect a rejection.

## Synchronize durable truth

- [ ] `T-030` Update `AGENTS.md` Source Map / `docs/development.md` if implementation adds a
      new `make` target or CI stage; update `docs/mistakes-log.md` if a reusable failure
      pattern is discovered (e.g. a dependency broken by default-deny that inventory missed).
      - 2026-12-03: **partial.** Patterns found along the way are in `docs/mistakes-log.md` (e.g. the
        AppArmor stacking discriminator, 2026-11-27). `docs/security-gates*.md` G6 and
        `docs/security-control-evidence-map*.md` C05 are updated in this change.
      - 2026-12-04: **synced, kept open.** No new `make` target or CI stage was added; the #125 checks run
        inside `make validate` and `make test`. `docs/development.md`/`-ko.md` now describe them and list tests 35-46;
        `docs/security-gates*.md` lists the live netpol tests. The start-up-path lesson is in `docs/mistakes-log.md`
        (D-NP-STREAM-API-1). `AGENTS.md` has no source-map section that these checks change. Stays open while
        `T-010`/`T-018` can add more.
- [ ] `T-031` Add ADR `docs/adr/0003-kubernetes-security-baseline.md` and its
      `-ko.md` pair, and index both in `docs/adr/README.md` / `README-ko.md`
      (`docs-check.yml` enforces pairing and index); it records the Cilium-CRD portability
      trade-off (`CiliumNetworkPolicy`/`CiliumClusterwideNetworkPolicy`) and the staging
      decision. See `CHANGE.md` "ADR threshold result".
      - 2026-12-03: **not started.** ADR number 0003 is now `0003-beluga-data-platform-plane.md`; the next
        free number is 0013.
      - 2026-12-04: **drafted as Proposed.** `docs/adr/0014-kubernetes-security-baseline.md` and `-ko.md`,
        indexed in both ADR READMEs; `CHANGE.md` now points at 0014. It records only what the merged PRs did:
        per-namespace portable default-deny, Cilium CRDs only for API, admission and FQDN rules, allows-first staging
        without `policyAuditMode`, and the label-scoped break-glass. Pod Security enforce, the `--strict` flip and
        the host firewall are listed as not decided. Acceptance goes with the Change Package (owner).
- [ ] `T-032` Update `docs/security-exceptions.md` if any exception's scope changes during
      implementation; no release/packaging/compatibility notes expected (Class D scope here
      is security-boundary, not release).
      - 2026-12-04: **synced.** `docs/security-exceptions.md`/`-ko.md`: SE-011 and SE-012 are closed with live
        evidence (`tests/43`-`tests/46`), SE-007's default-deny note and SE-002's AppArmor note point at live
        evidence, and the operator-workload item reflects #590. No entry was added; SE-009's expiry trigger and the
        Flink read-only-root exception wait for the owner.
- [ ] `T-033` Report the completed adoption back to
      `dasomel/openforge#77`/`docs/kubernetes-zero-trust-adoption-2026-09.md`'s adoption
      evidence contract (profile, inventory, implementation, verification, exceptions), and
      file an OpenForge issue for any reusable gap found (e.g. a missing default-deny
      template variant, or a static-inventory technique worth generalizing). Include the
      three #138 findings: Cilium `ipBlock` vs entity identities, the VIP hairpin under
      socket-LB, and staging default-deny under selfHeal.
      - 2026-12-04: **not started (owner).** An external report to `dasomel/openforge`. Candidate reusable
        findings for it: start-up-path inventory before default-deny (D-NP-STREAM-API-1), the webhook admission
        identity (`host`/`remote-node`, D-NP-CM-1), and probe classification of silent servers (#586).
- [ ] `T-034` (`REQ-010`) Notify `beluga-manager` and Kafka `:30094` consumers before `T-014`
      changes that exposure.
      - 2026-12-23: the listener was removed (#6); no notice is recorded.
- [ ] `T-035` Update `docs/access-guide*.md` (NodePorts) and `docs/development*.md` (new
      tests/gates) if the implementation changes them.
      - 2026-12-04: **synced.** `docs/development*.md` lists tests 35-46 and the #125 gates. No NodePort
        changed, so `docs/access-guide*.md` is unchanged.
- [ ] `T-036` (`REQ-011`, `REQ-012`) Renewal/enforce review, owner @dasomel, due before
      2027-03-31 (pending owner confirmation): confirm whether Cilium Host Firewall reached
      **enforce**. If not, extend the host-firewall exception with evidence of the residual
      risk and the vmnet12 boundary and open the enforce change package; if enforce landed,
      close the exception. Record the outcome in `docs/security-exceptions.md`. Also
      re-review the public/private-separation N/A by the same date or on the first review
      trigger (public VIP, cloud mode, port forward beyond the host-only network).

## Completion review

- [ ] Every requirement (`REQ-001`..`REQ-015`) maps to an acceptance scenario and a
      verification result.
- [ ] Material scope changes were reflected in `CHANGE.md` and re-reviewed.
- [ ] Expected evidence (static inventory JSON, live connectivity transcripts, live
      `securityContext` dumps) is attached or linked in the implementation PR(s).
- [ ] Known incomplete work has an owner and tracking issue.
- [ ] The PR states the checks actually run and any important unverified path.

## Open questions for the human

1. **`grafana-external` outcome** — should it be routed through `apisix-gateway` (new
   subdomain + TLS, following the existing 9-host pattern), removed outright, or kept as a
   documented, time-bounded exception? This affects `T-014` and whether `docs/security
   -exceptions.md` needs an entry at all.
2. **Cluster-wide vs. per-namespace NetworkPolicy** — 8 new namespaces each need a
   default-deny + several allow rules (mirroring `storage`/`governance`). Is a
   `CiliumClusterwideNetworkPolicy` baseline (fewer, DRYer resources, but a Cilium-CRD
   dependency not yet used elsewhere in this repo) preferred over repeating the existing
   per-namespace `NetworkPolicy` pattern nine more times? (Cilium CRDs are needed anyway
   for FQDN/entity/hairpin rules and the host policy; the ADR in `T-031` records the
   portability trade-off. #138's `policyAuditMode` staging alternative would temporarily
   disable `apisix-admin-restrict` and `seaweedfs-data-plane-restrict`; default here is
   per-namespace allows-first plus Hubble.)
3. **Fail-closed gate timing** — `--strict` now exists and the default stays report-only.
   `T-020` proposes flipping it in `make validate` only when the default run reports 0
   namespaces missing default-deny and 0 workloads with a gap (owner @dasomel). Confirm, or
   choose an earlier flip accepting that CI shows red for namespaces not yet reached.
4. **Egress destination confirmation** — `repo1.maven.org` (Flink JAR fetch at pipeline
   submit time, `14-flink-jobs.yaml`) looks like the only genuine external runtime
   dependency found; can the human confirm there is no other external call (e.g. an
   Airflow DAG, a Superset data source, or an OpenMetadata connector once
   `openmetadata.enabled` flips true) before the egress allow-list is finalized?
5. **`docs/security-exceptions.md` bilingual pairing** — this repository's `docs/*.md`
   convention is English-canonical + `-ko.md` sibling (e.g. `docs/architecture.md` /
   `docs/architecture-ko.md`), matching OpenForge's own `docs/security-exceptions.md` /
   `docs/security-exceptions-ko.md` pair. Confirming the human wants the new file to follow
   that same pattern (`docs/security-exceptions.md` + `docs/security-exceptions-ko.md`)
   before implementation creates it, since `.github/workflows/docs-check.yml` today only
   enforces bilingual pairing for the root-level docs it lists (`README.md`,
   `CONTRIBUTING.md`, etc.), not `docs/*.md` — so a mismatch here would not be caught by CI.
6. **`openmetadata.enabled` timing** — `governance`'s default-deny is currently a
   zero-risk pre-stage (no live workloads). Should its explicit allow rules be authored now
   (Class B, in this baseline work) or deferred to whichever issue flips
   `openmetadata.enabled: true`, to avoid maintaining allow rules for a dependency graph
   that isn't live yet?
7. **Exception dates and owners** — the dates `2027-03-31` (host OS firewall exception
   expiry, public/private-separation N/A re-review, Cilium Host Firewall enforce review) and
   owner @dasomel come from #138's proposal, not from an accepted decision. Confirm or
   replace them.
8. **Kafka `:30094`** — who are the external clients? Keep it as a scoped exception,
   restrict the source to `192.168.77.0/24`, or remove it (#138)?
   **Answered 2026-12-23 (owner, #6): removed.**
9. **Management surfaces** — accept time-bounded exceptions for Flink REST, the SeaweedFS
   filer UI and Lakekeeper (OpenFGA off), or add gateway auth (`openid-connect` plugin) in
   this change? The latter widens scope into auth/gateway behavior and needs both
   entry-path checks (#138).
10. **System namespaces** — bring `argocd`, `cert-manager`, `cnpg-system` under default-deny
    now, or keep them at `audit`/`warn` with an expiry (#138)?
