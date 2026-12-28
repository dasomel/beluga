# Security Exceptions and N/A Register

English | [한국어](security-exceptions-ko.md)

A single register of the security-baseline controls Beluga marks **N/A** (the control does not
apply to the topology) or **excepts** (the control applies, and a documented risk is accepted for
a bounded scope). It is task `T-017` of the Kubernetes security baseline Change Package
([`CHANGE.md`](change/125-k8s-security-baseline/CHANGE.md), [`TASKS.md`](change/125-k8s-security-baseline/TASKS.md),
dasomel/beluga#125) and covers `REQ-009`, `REQ-011` and `REQ-013`.

> [!IMPORTANT]
> **This is a register and an index, not a baseline.** Writing an entry here changes no baseline,
> exception file, manifest or label. Since #50 the register is machine-checked:
> [`policies/security-exceptions.yaml`](../policies/security-exceptions.yaml) is the source of every
> entry's structured fields and of the Summary table below, and
> [`check-security-exceptions.py`](../scripts/ci/check-security-exceptions.py) (`make validate`) fails
> on a missing field, a malformed id or date, an `expires_on` that has passed (confirmed or not), a
> missing or unsafe evidence path, a stale Summary table, a missing `### SE-NNN` heading in either
> language, or an SE-014 date that differs from the Kafka listener gate's `review_by` (evidence map
> control C18 is `partial`, [`security-control-evidence-map.md`](security-control-evidence-map.md)).
> It checks form, not truth: it does not confirm an owner or date and does not prove that a cited line says
> what the entry claims. Where an exception is already pinned by a CI gate, the gate's file is the
> source of truth and this register only points to it. Every fact below cites a file in this
> repository; nothing here was measured on a cluster.

> [!WARNING]
> **Dates and owners are mostly proposals.** The 2027-03-31 dates and the owner @dasomel for the
> host firewall and the gateway-separation re-review come from the #138 proposal and are
> **pending owner confirmation** (`REQ-009`, `REQ-011`, TASKS open question 7). Where the
> repository names no owner, an entry says so, or names the #125 Change Package owner
> (`dasomel`, [`CHANGE.md:6`](change/125-k8s-security-baseline/CHANGE.md#L6)) and marks it as such. The Change Package itself is still
> `Draft` and not accepted ([`CHANGE.md:8-9`](change/125-k8s-security-baseline/CHANGE.md#L8-L9), [`CHANGE.md:521`](change/125-k8s-security-baseline/CHANGE.md#L521)), so every
> target, permanent exception and owner that this register takes from its requirements is a
> proposal pending human acceptance, not a decision.

## Status values

| Status | Meaning |
|---|---|
| `N/A` | The control does not apply to the current topology. Re-evaluated when the review trigger fires. |
| `N/A, review triggered` | N/A holds for one profile, but a review trigger has already fired for another. |
| `proposed permanent (CHANGE.md Draft)` | Proposed as a permanent exception by `REQ-013` of the Change Package, which is still `Draft` and pending human acceptance; to be reviewed annually once accepted. |
| `accepted, gate-pinned` | Pinned by a CI gate file that fails on new or stale entries. |
| `pending owner confirmation` | Proposed with an owner and date that the owner has not yet confirmed. |
| `interim` | A known gap with a target proposed in the `Draft` Change Package, not yet accepted or implemented. |
| `closed` | The exception no longer exists; kept for history with the closing date and evidence. |

## Summary

<!-- security-exceptions-summary:start -->
| ID | Control / requirement | Scope | Status | Expiry or review trigger |
|---|---|---|---|---|
| [SE-001](#se-001-service-mesh-mtls-and-authorization) | Service-mesh mTLS / AuthorizationPolicy | cluster-wide | `N/A` | mesh adoption decision |
| [SE-002](#se-002-selinux) | SELinux | all nodes | `N/A` | node OS family changes |
| [SE-003](#se-003-publicprivate-gateway-separation) | Public/private Gateway separation | `platform-system/apisix-gateway` | `N/A, review triggered` (Kakao) | 2027-03-31 (pending) or public VIP / cloud mode / port forward |
| [SE-004](#se-004-host-os-firewall) | Host OS firewall (ufw/nftables/firewalld) | all nodes | `pending owner confirmation` | expiry 2027-03-31 (pending) |
| [SE-005](#se-005-kube-system-pod-security) | Pod Security `restricted` (`REQ-013`) | `kube-system` | `proposed permanent (CHANGE.md Draft)`, labels not applied | annual review |
| [SE-006](#se-006-metallb-system-pod-security) | Pod Security `restricted` (`REQ-013`) | `metallb-system` | `proposed permanent (CHANGE.md Draft)`, labels not applied | annual review |
| [SE-007](#se-007-argocd-pod-security-labels-and-default-deny) | Pod Security labels (default-deny left 2026-12-04, D-NP-ARGO-1) | `argocd` | `interim` | bootstrap labeling (`T-010`) |
| [SE-008](#se-008-cnpg-system-pod-security-labels) | Pod Security labels | `cnpg-system` | `interim` | bootstrap labeling (`T-010`) |
| [SE-009](#se-009-seaweedfs-sync-data-dir-root-init-container) | `runAsNonRoot` (`REQ-003`) | `storage/seaweedfs`, `storage/seaweedfs-backup-copy` init `sync-data-dir` | `accepted, gate-pinned` | none recorded |
| [SE-010](#se-010-streaming-at-warnbaseline) | Pod Security `restricted` (`REQ-001`, `REQ-004`) | `streaming` | `interim` | `T-013` live review |
| [SE-011](#se-011-networkpolicy-default-deny-ratchet-g7) | Default-deny ingress+egress (`REQ-001`) | none (`iam` removed 2026-12-04, D-NP-IAM-1; `platform-system` removed 2026-12-04, D-NP-PS-1) | `closed` (2026-12-04, live-verified: `tests/45` #586, `tests/46` #588/#589) | none |
| [SE-012](#se-012-cert-manager-and-argocd-default-deny) | Default-deny ingress+egress (`REQ-001`) | none (`cert-manager` removed 2026-12-04, D-NP-CM-1; `argocd` removed 2026-12-04, D-NP-ARGO-1) | `closed` (2026-12-04, live-verified: `tests/43` #580, `tests/44` #583/#584) | none |
| [SE-013](#se-013-ci-egress-in-releaseyml) | CI egress `block` (D-CI-EGRESS-1) | `release.yml` jobs `gate`, `release` | `closed` (2026-12-04) | met by the v0.3.0 release (block mode held) |
| [SE-014](#se-014-kafka-plaintext-listeners) | Listener TLS + authentication (`REQ-010`) | `streaming/beluga-kafka` `plain` 9092 (insecure dev profile) | `accepted, gate-pinned` | review by 2027-03-31 (enforced) |
| [SE-015](#se-015-log-collector-hostpath) | Pod Security `baseline` (no `hostPath`) | `log-collection/log-collector` | `accepted, gate-pinned` | none recorded; the gate rejects any other hostPath |

15 entries by kind: 3 `na`, 9 `exception` (2 with an `expires_on` date, 0 of them confirmed; 5 with `expiry: pending-owner-decision`; 2 with `expiry: none-recorded`), 3 `closed`. Open exceptions with no time bound recorded: SE-009, SE-015. Open exceptions with no owner recorded (`owner_gap`): none. Owner confirmed: 1 of 15. Generated from [`policies/security-exceptions.yaml`](../policies/security-exceptions.yaml).
<!-- security-exceptions-summary:end -->

SE-007 and SE-012 no longer overlap: the `argocd` default-deny is chart-rendered (D-NP-ARGO-1), SE-007 keeps only the Pod Security labels.

## Entries

### SE-001 Service mesh mTLS and authorization

| Field | Value |
|---|---|
| Control | Workload identity and mTLS between services, mesh `AuthorizationPolicy` (OpenForge baseline; Istio Ambient `PeerAuthentication`/`AuthorizationPolicy`). |
| Scope | Cluster-wide, every profile. |
| Reason (topology) | No service mesh is deployed in Beluga. No Istio, Linkerd or `PeerAuthentication` resource exists under `gitops/`, `scripts/` or `csp/`. The control has nothing to attach to; adopting a mesh is a separate decision. |
| Compensating controls | Per-namespace `NetworkPolicy`/`CiliumNetworkPolicy` (partial, see SE-011); application-level TLS where already migrated (Kafka SCRAM-over-TLS, [`kafka-tls-migration.md`](kafka-tls-migration.md)); gateway OIDC on the management routes (`T-014`). |
| Owner | @dasomel (#125 Change Package owner; not separately confirmed). |
| Expiry / review trigger | A mesh adoption decision. No date. |
| Evidence | [`CHANGE.md:150-152`](change/125-k8s-security-baseline/CHANGE.md#L150-L152), [`CHANGE.md:207-214`](change/125-k8s-security-baseline/CHANGE.md#L207-L214) (`REQ-009`). |
| Status | `N/A` |

### SE-002 SELinux

| Field | Value |
|---|---|
| Control | SELinux confinement column of the baseline table. |
| Scope | All nodes, every profile. |
| Reason (topology) | The nodes run Ubuntu, which is AppArmor-native: the Vagrant box is `dasomel/ubuntu-26.04-xfs` ([`configs/cluster.env:46`](../configs/cluster.env#L46), [`Vagrantfile:77`](../Vagrantfile#L77)) and the Kakao image default is `Ubuntu 24.04` ([`variables.tf:153-157`](../csp/kakao-cloud/terraform/variables.tf#L153-L157)). N/A by host OS, not a gap. |
| Compensating controls | AppArmor stays enabled (`REQ-008`); `01-node-prep.sh` keeps containers on the `cri-containerd.apparmor.d` profile (#449, [`mistakes-log.md`](mistakes-log.md) 2026-11-27); G6 rejects `Unconfined` seccomp/AppArmor in rendered pods ([`check-k8s-security-baseline.py`](../scripts/ci/check-k8s-security-baseline.py)). Live 2026-12-04: a sampled container on each of the four nodes runs under `cri-containerd.apparmor.d (enforce)` ([evidence](change/125-k8s-security-baseline/evidence-2026-12-04-live-sweep.md)); per-node `aa-status` is still pending (`T-016`). |
| Owner | @dasomel (#125 Change Package owner; not separately confirmed). |
| Expiry / review trigger | `BOX_NAME` (or the Kakao `image_name`) changes OS family. |
| Evidence | [`CHANGE.md:153-154`](change/125-k8s-security-baseline/CHANGE.md#L153-L154). |
| Status | `N/A` |

### SE-003 Public/private Gateway separation

| Field | Value |
|---|---|
| Control | Separate external (public) and internal (private) Gateway/LoadBalancer classes. |
| Scope | `platform-system/apisix-gateway`, the only accepted non-`ClusterIP` Service (`SERVICE_BASELINE`, [`check-k8s-security-baseline.py:136`](../scripts/ci/check-k8s-security-baseline.py#L136)). |
| Reason (topology) | On Vagrant every domain resolves only through `/etc/hosts` to the single MetalLB VIP on the host-only `vmnet12` network (`192.168.77.0/24`, [`Vagrantfile:31-35`](../Vagrantfile#L31-L35), [`Vagrantfile:74`](../Vagrantfile#L74)); there is no public internet exposure to separate from. |
| Review already triggered | **The Kakao profile meets the "public VIP / cloud mode" trigger.** It puts the gateway behind an NLB with a public IP on 80/443 ([`csp/kakao-cloud/README.md:11`](../csp/kakao-cloud/README.md#L11), [`modules/loadbalancer/main.tf:88-89`](../csp/kakao-cloud/terraform/modules/loadbalancer/main.tf#L88-L89)). The N/A rationale therefore holds only for Vagrant; for Kakao the separation decision is open. No Kakao cluster exists since 2026-10-21, so nothing is exposed now; decide before any redeploy. |
| Compensating controls | Kakao: nodes have no public IP, the node security group admits no public ingress except the gateway NodePorts from the NLB ([`modules/security/main.tf`](../csp/kakao-cloud/terraform/modules/security/main.tf)), and the Kubernetes API is never public ([`csp/kakao-cloud/README.md:61`](../csp/kakao-cloud/README.md#L61)). Both profiles: gateway OIDC with `allowedGroups` on management routes (D-MSSO-14), APISIX rate and body-size limits (C06). |
| Owner | @dasomel (#138 proposal, pending owner confirmation). |
| Expiry / review trigger | Re-review by 2027-03-31 (pending owner confirmation), or earlier on any public VIP, cloud mode, or port forward beyond the host-only network. |
| Evidence | [`CHANGE.md:159-163`](change/125-k8s-security-baseline/CHANGE.md#L159-L163), [`CHANGE.md:207-214`](change/125-k8s-security-baseline/CHANGE.md#L207-L214), [`TASKS.md:379-385`](change/125-k8s-security-baseline/TASKS.md#L379-L385) (`T-036`). |
| Status | `N/A` (Vagrant); `N/A, review triggered` (Kakao). |

### SE-004 Host OS firewall

| Field | Value |
|---|---|
| Control | A managed host OS packet filter (ufw/nftables/firewalld) on every node (`REQ-011`). |
| Scope | All cluster nodes. |
| Reason | Not enabled by design: a second, uncoordinated host packet filter next to the Cilium eBPF datapath is the blind firewall mutation the baseline forbids. Cilium Host Firewall is the intended node firewall (`REQ-012`, audit first). `scripts/cluster/01-node-prep.sh` configures no ufw/nftables/firewalld (no match for those names under `scripts/cluster/`). |
| Compensating controls | Vagrant: nodes sit on the host-only `vmnet12` network ([`Vagrantfile:74`](../Vagrantfile#L74)). Kakao: cloud security group with SSH from the bastion only and cluster ports from the VPC/subnet only ([`modules/security/main.tf:27-111`](../csp/kakao-cloud/terraform/modules/security/main.tf#L27-L111)). Planned, not yet done: Cilium Host Firewall in audit mode with Hubble (`T-018`, not started). |
| Owner | @dasomel (#138 proposal, **pending owner confirmation**). |
| Expiry / review trigger | Expires 2027-03-31 (**pending owner confirmation**). Before expiry (`T-036`): if Cilium Host Firewall has reached enforce, close this entry; otherwise extend it with evidence of the residual risk and the `vmnet12` boundary. |
| Evidence | [`CHANGE.md:142-145`](change/125-k8s-security-baseline/CHANGE.md#L142-L145), [`CHANGE.md:221-226`](change/125-k8s-security-baseline/CHANGE.md#L221-L226) (`REQ-011`), [`TASKS.md:379-385`](change/125-k8s-security-baseline/TASKS.md#L379-L385) (`T-036`). The read-only per-node firewall inventory (`T-016`, `AC-009`) is live-pending; no node state is recorded. |
| Status | `pending owner confirmation` |

### SE-005 kube-system Pod Security

| Field | Value |
|---|---|
| Control | Pod Security `restricted` (`REQ-013`). |
| Scope | `kube-system` (Cilium is installed there, [`03-cni-metallb.sh:51-52`](../scripts/cluster/03-cni-metallb.sh#L51-L52); k3s system components). |
| Reason | Host networking and capabilities by design (CNI datapath). Proposed target (`REQ-013`, Change Package `Draft`): `enforce=privileged` with `audit`/`warn=restricted`. |
| Compensating controls | Bootstrap-owned and not reconciled by the charts; component versions are pinned and checksum-verified (`fetch_verified`, [`03-cni-metallb.sh:50`](../scripts/cluster/03-cni-metallb.sh#L50)). |
| Owner | @dasomel (#125 Change Package owner; not separately confirmed). |
| Expiry / review trigger | Annual review with evidence that the upstream component still needs the privilege. |
| Evidence | [`CHANGE.md:234-239`](change/125-k8s-security-baseline/CHANGE.md#L234-L239) (`REQ-013`), `AC-012`; not labeled today ([`check-k8s-security-baseline.py:101-102`](../scripts/ci/check-k8s-security-baseline.py#L101-L102), `T-010` remaining). |
| Status | `proposed permanent (CHANGE.md Draft)`; the labels are not applied yet (`T-010`). |

### SE-006 metallb-system Pod Security

| Field | Value |
|---|---|
| Control | Pod Security `restricted` (`REQ-013`). |
| Scope | `metallb-system` (MetalLB controller and speaker, [`03-cni-metallb.sh:86-96`](../scripts/cluster/03-cni-metallb.sh#L86-L96)). |
| Reason | The speaker DaemonSet uses host networking and capabilities for L2 announcements by design. Proposed target (`REQ-013`, Change Package `Draft`): `enforce=privileged` with `audit`/`warn=restricted`. |
| Compensating controls | Bootstrap-owned; on Vagrant the announced VIP is on the host-only network only. |
| Owner | @dasomel (#125 Change Package owner; not separately confirmed). |
| Expiry / review trigger | Annual review with evidence that the upstream component still needs the privilege. |
| Evidence | [`CHANGE.md:234-239`](change/125-k8s-security-baseline/CHANGE.md#L234-L239), `AC-012`; not labeled today ([`check-k8s-security-baseline.py:101-102`](../scripts/ci/check-k8s-security-baseline.py#L101-L102)). |
| Status | `proposed permanent (CHANGE.md Draft)`; the labels are not applied yet (`T-010`). |

### SE-007 argocd Pod Security labels and default-deny

| Field | Value |
|---|---|
| Control | Pod Security labels (`REQ-013`). The default-deny ingress+egress (`REQ-001`) part left this entry on 2026-12-04: the chart renders it (D-NP-ARGO-1, [`argocd-network-policy.yaml`](../gitops/charts/beluga-platform/templates/argocd-network-policy.yaml); live-verified 2026-12-04 by `tests/44-argocd-netpol.sh`, #583/#584). |
| Scope | `argocd`. |
| Reason | The namespace is created by the bootstrap ([`01-argocd-bootstrap.sh:373-378`](../scripts/gitops/01-argocd-bootstrap.sh#L373-L378)) from upstream manifests, not by a chart, so no chart template can label it. The chart renders only a get-only Role/RoleBinding there (D-MSSO-16). This is **not** proposed as a permanent exception: the proposed target (`REQ-013`, Change Package `Draft`) is `audit`/`warn=restricted`, then enforce at zero violations. |
| Compensating controls | the bootstrap configures ArgoCD OIDC against Keycloak (`sync_sso_and_argocd_oidc`, [`01-argocd-bootstrap.sh:59-60`](../scripts/gitops/01-argocd-bootstrap.sh#L59-L60)); the chart's reader Role is get-only. Gate pinning: `argocd` is in `PSA_BASELINE` ([`check-k8s-security-baseline.py:87-88`](../scripts/ci/check-k8s-security-baseline.py#L87-L88)); it left `EXTRA_DEFAULT_DENY_BASELINE` with D-NP-ARGO-1. |
| Owner | @dasomel (#125 Change Package owner; not separately confirmed). |
| Expiry / review trigger | Bootstrap labeling under `T-010`. No date. |
| Evidence | [`CHANGE.md:234-239`](change/125-k8s-security-baseline/CHANGE.md#L234-L239), [`check-k8s-security-baseline.py:52-56`](../scripts/ci/check-k8s-security-baseline.py#L52-L56), [`:102-103`](../scripts/ci/check-k8s-security-baseline.py#L102-L103); CHANGELOG `[Unreleased]` Pod Security Admission phase 1 entry (#554). |
| Status | `interim` |

### SE-008 cnpg-system Pod Security labels

| Field | Value |
|---|---|
| Control | Pod Security labels (`REQ-013`). |
| Scope | `cnpg-system` (CloudNativePG operator and the Barman Cloud plugin). |
| Reason | Created by the bootstrap ([`01-argocd-bootstrap.sh:806-809`](../scripts/gitops/01-argocd-bootstrap.sh#L806-L809), [`install-barman-cloud-plugin.sh`](../scripts/gitops/install-barman-cloud-plugin.sh)) from upstream manifests; no chart Namespace exists to label. Proposed target (`REQ-013`, Change Package `Draft`): `audit`/`warn=restricted`, enforce at zero violations. Not proposed as a permanent exception. |
| Compensating controls | The operator manifest is fetched with `fetch_verified` (checksum-locked) in the bootstrap. The namespace is not a chart namespace, so neither G6 nor G7 inspects it. |
| Owner | @dasomel (#125 Change Package owner; not separately confirmed). |
| Expiry / review trigger | Bootstrap labeling under `T-010`. No date. |
| Evidence | [`CHANGE.md:234-239`](change/125-k8s-security-baseline/CHANGE.md#L234-L239), [`check-k8s-security-baseline.py:102-103`](../scripts/ci/check-k8s-security-baseline.py#L102-L103); CHANGELOG `[Unreleased]` Pod Security Admission phase 1 entry (#554). |
| Status | `interim` |

### SE-009 SeaweedFS sync-data-dir root init container

| Field | Value |
|---|---|
| Control | `runAsNonRoot: true` (`REQ-003`); Pod Security `restricted` for `storage`. |
| Scope | Init container `sync-data-dir` in `storage/seaweedfs` and `storage/seaweedfs-backup-copy` ([`_seaweedfs-sync.tpl:7-16`](../gitops/charts/beluga-data/templates/_seaweedfs-sync.tpl#L7-L16)); namespace `storage` warns at `baseline`. |
| Reason | By design (D-FSYNC-4, #412, PR #520): the local-path `/data` directory is owned by root, and only its owner can set the filesystem sync attribute (`chattr +S`). SeaweedFS 4.41 S3 PUT did not fsync, so this was the only way an acknowledged write reached disk; the deployed 4.57 propagates fsync rules to S3 uploads per its release notes (4.45 #10906, 4.48 #11449), not re-measured, so the attribute stays (#757) ([`values.yaml:15-18`](../gitops/charts/beluga-data/values.yaml#L15-L18)). The off-node backup copy reuses the same init containers (D-DR-2, #529). This one root step is why `storage` warns at `baseline`, not `restricted`. |
| Compensating controls | The container adds no capabilities and touches only `/data`; the files inside are handled by the UID 1000 `sync-data-files` init ([`_seaweedfs-sync.tpl:42-43`](../gitops/charts/beluga-data/templates/_seaweedfs-sync.tpl#L42-L43)). G6 pins the gap to exactly this container (`RUNTIME_BASELINE`) and fails on any other new gap or on a Pod Security `baseline` violation. Escape hatch: `seaweedfs.syncWrites=false` (the gap remains while the init still runs to clear the attribute). |
| Owner | Not recorded in the repository; @dasomel as #125 Change Package owner. |
| Expiry / review trigger | None recorded in the repository. |
| Evidence | [`check-k8s-security-baseline.py:68-81`](../scripts/ci/check-k8s-security-baseline.py#L68-L81) (`RUNTIME_BASELINE`), [`:93-94`](../scripts/ci/check-k8s-security-baseline.py#L93-L94) (`PSA_AUDIT_WARN` rationale), [`TASKS.md:190-191`](change/125-k8s-security-baseline/TASKS.md#L190-L191). |
| Status | `accepted, gate-pinned` (no expiry). |

### SE-010 streaming at warn=baseline

| Field | Value |
|---|---|
| Control | Pod Security `restricted` (`REQ-001`); operator-managed pod posture (`REQ-004`). |
| Scope | Namespace `streaming`: Strimzi `Kafka`/`KafkaNodePool` pods and Flink JobManager/TaskManager pods. |
| Reason | These pods are rendered by operators. The `KafkaNodePool` and `Kafka` CRs ([`03-strimzi-kafka.yaml:4`](../gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml#L4), [`:37`](../gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml#L37)) and `flink-main-container` ([`05-flink-operator.yaml:177`](../gitops/charts/beluga-data/templates/05-flink-operator.yaml#L177)) declare no `securityContext`, and the Strimzi and Flink operators are bootstrap-installed ([`01-argocd-bootstrap.sh:815-823`](../scripts/gitops/01-argocd-bootstrap.sh#L815-L823)). `streaming` therefore warns at `baseline`. |
| Compensating controls | The Flink `ha-handle-guard` init container is fully restricted (#508); G6 still fails on any rendered pod (FlinkDeployment pod templates included) that violates Pod Security `baseline`. |
| Owner | @dasomel (#125 Change Package owner; not separately confirmed). |
| Expiry / review trigger | `T-013` live `securityContext` review, then either harden via `template.pod`/`podTemplate` or file a time-bounded exception here. No date. |
| Evidence | [`check-k8s-security-baseline.py:95-97`](../scripts/ci/check-k8s-security-baseline.py#L95-L97), [`TASKS.md:215-232`](change/125-k8s-security-baseline/TASKS.md#L215-L232). |
| Status | `interim` |

### SE-011 NetworkPolicy default-deny ratchet (G7)

| Field | Value |
|---|---|
| Control | Namespace-wide default-deny ingress+egress (`REQ-001`). |
| Scope | None. `database`, `orchestration`, `streaming` and `analytics` left it earlier (D-NP-DB-1, D-NP-ORCH-1, D-NP-STR-1, D-NP-ANA-1); `iam` left it on 2026-12-04: the chart renders its default-deny with explicit SSO, LDAP, OPA, OpenFGA and database allows (D-NP-IAM-1, [`iam-network-policy.yaml`](../gitops/charts/beluga-platform/templates/iam-network-policy.yaml); live-verified 2026-12-04 by `tests/45-iam-netpol.sh`, #585-#587). `platform-system`, the last one, left it the same day: the chart renders its default-deny with explicit gateway, etcd, ingress-controller, manager, audit-DB and CA-hook allows next to its twelve older pod-scoped policies (D-NP-PS-1, [`platform-system-network-policy.yaml`](../gitops/charts/beluga-platform/templates/platform-system-network-policy.yaml), [runbook](runbooks/platform-system-network-policy.md); live-verified 2026-12-04 by `tests/46-platform-system-netpol.sh`, #588/#589). `networkpolicy-baseline.yaml` and `ACCEPTED_BASELINE_NAMESPACES` are empty. |
| Reason | Per-namespace reasons are in the gate file: adding default-deny without measuring the live SSO/LDAP, CDC, DAG, streaming, query and gateway paths could break them (issue #11). `platform-system`'s policies (`apisix-admin-restrict` and the observability/manager ones) were pod-scoped only. |
| Compensating controls | The gate fails on a new uncovered namespace, on a stale entry, on a fake default-deny and on a target-less egress rule; the set cannot grow by editing YAML alone (`ACCEPTED_BASELINE_NAMESPACES`, [`check-networkpolicy-coverage.py:89`](../scripts/ci/check-networkpolicy-coverage.py#L89)); the ceiling is now empty, so any uncovered workload namespace fails the gate. |
| Owner | Not recorded in the gate file (issue #11). |
| Expiry / review trigger | None. `T-015` live traffic evidence confirmed the closure on 2026-12-04 (`tests/45` rc=0 after #586, `tests/46` rc=0 after #588 and #589). |
| Evidence | [`networkpolicy-baseline.yaml`](../scripts/ci/networkpolicy-baseline.yaml) (source of truth, empty), `tests/test_iam_netpol.py`, `tests/test_platform_system_netpol.py`. |
| Status | `closed` (2026-12-04, live-verified). |

### SE-012 cert-manager and argocd default-deny

| Field | Value |
|---|---|
| Control | Namespace-wide default-deny ingress+egress (`REQ-001`). |
| Scope | None. `cert-manager` left the scope on 2026-12-04: the chart now renders its default-deny with explicit webhook and API allows (D-NP-CM-1, [`cert-manager-network-policy.yaml`](../gitops/charts/beluga-platform/templates/cert-manager-network-policy.yaml); live-verified 2026-12-04 by `tests/43-cert-manager-netpol.sh`, #580). `argocd` left it the same day: the chart renders its default-deny with explicit GitOps, gateway, SSO and metrics allows next to the seven upstream Ingress policies (D-NP-ARGO-1, [`argocd-network-policy.yaml`](../gitops/charts/beluga-platform/templates/argocd-network-policy.yaml), [runbook](runbooks/argocd-network-policy.md); live-verified 2026-12-04 by `tests/44-argocd-netpol.sh`, #583/#584). |
| Reason | Both namespaces were bootstrap-owned with no chart policy (D-MSSO-16 for `argocd`). |
| Compensating controls | `EXTRA_DEFAULT_DENY_BASELINE` is now empty, so the gate fails if either namespace loses its rendered default-deny. |
| Owner | Not recorded in the script; @dasomel as #125 Change Package owner. |
| Expiry / review trigger | None. `T-015` live traffic evidence confirmed the closure on 2026-12-04 (`tests/43` rc=0 after #580, `tests/44` rc=0 after #583 and #584). |
| Evidence | [`check-k8s-security-baseline.py:52-57`](../scripts/ci/check-k8s-security-baseline.py#L52-L57), `tests/test_cert_manager_netpol.py`, `tests/test_argocd_netpol.py`. |
| Status | `closed` (2026-12-04, live-verified). |

### SE-013 CI egress in release.yml

| Field | Value |
|---|---|
| Control | Every CI job starts with `step-security/harden-runner` in `egress-policy: block` (D-CI-EGRESS-1, #103). |
| Scope | `.github/workflows/release.yml` jobs `gate` and `release` (`allow: audit`). |
| Reason | Tag-triggered only, so a blocking allow-list cannot be exercised before a real release, and a missed endpoint would fail the release; `release` also needs Sigstore/attestation and release-upload endpoints that no PR run exercises. |
| Compensating controls | Harden-Runner runs first in every job, in block mode since the switch; the gate fails on a stale, duplicate or reason-less entry. The file says the list "should only shrink" and that adding an entry is a reviewed change; no check blocks a new entry, only review does. |
| Owner | Not recorded in the baseline file (issue #103). |
| Expiry / review trigger | Met on 2026-12-04: the audit logs of the v0.1.0 and v0.2.0 release runs were read and both jobs switched to `block` (allow-lists and per-host evidence in [upstream-artifact-verification.md](upstream-artifact-verification.md) section 3.5). The `v0.3.0` release (2026-12-28) was the first block-mode run, with no blocked host; fallback in [RELEASING.md](../RELEASING.md) "Egress block on a release run". |
| Evidence | [`release.yml`](../.github/workflows/release.yml), [`harden-runner-baseline.yaml`](../scripts/ci/harden-runner-baseline.yaml) (now empty), [`check-harden-runner-policy.py`](../scripts/ci/check-harden-runner-policy.py), G25 in [`security-gates.md`](security-gates.md). |
| Status | `closed` (2026-12-04); kept for history. |

### SE-014 Kafka plaintext listeners

| Field | Value |
|---|---|
| Control | Listener TLS and authentication (`REQ-010`). |
| Scope | `streaming/beluga-kafka`: internal `plain` listener 9092, rendered only in the insecure dev profile. The `external` NodePort listener (`:30094`) was removed (#6). |
| Reason | The plain listener renders only in the explicit insecure dev profile (`strimzi.scramTlsListener.enabled=false`); every client in other profiles uses the SCRAM-over-TLS listener ([`kafka-tls-migration.md`](kafka-tls-migration.md)). |
| Compensating controls | No shipped profile renders the plain listener (the gate fails if one does); plaintext clients are pinned (`PLAINTEXT_CLIENTS`), so a new client on 9092 fails the gate. Any non-internal listener fails. |
| Owner | dasomel (recorded in the gate file). |
| Expiry / review trigger | `review_by: 2027-03-31`; the gate fails once the date has passed (D-KTLS-3). It is the only gate exception store with an enforced date; this register's `expires_on` (SE-004, SE-014) is also enforced by `check-security-exceptions.py`, but neither date is owner-confirmed. |
| Evidence | [`check-kafka-listener-security.py:16-30`](../scripts/ci/check-kafka-listener-security.py#L16-L30) (source of truth). |
| Status | `accepted, gate-pinned`. The `T-034` consumer notice is still open. |

### SE-015 Log collector hostPath

| Field | Value |
|---|---|
| Control | Pod Security `baseline` (no `hostPath` volume). |
| Scope | DaemonSet `log-collection/log-collector`, volume `pod-logs` (`/var/log/pods`, read-only). |
| Reason | Container logs exist only as node files; this needs no Kubernetes API credential or RBAC ([ADR-0016](adr/0016-central-audit-log-store.md)). |
| Compensating controls | Own namespace with default-deny, non-root uid (gid 0), capabilities dropped, read-only root, no ServiceAccount token. It can read every pod log file of its node. |
| Owner | dasomel (approved 2026-12-27, PR #868). |
| Expiry / review trigger | None recorded. The gate rejects any other `hostPath`, so a wider one needs a new decision. |
| Evidence | [`log-store.yaml`](../gitops/charts/beluga-platform/templates/log-store.yaml), `PSS_BASELINE_EXCEPTIONS` in [`check-k8s-security-baseline.py`](../scripts/ci/check-k8s-security-baseline.py). |
| Status | `accepted, gate-pinned`. |

## Not yet registered

Items `T-017` asks to fold in, which have no proposed exception yet:

- **Catalog API gateway bypass** (`T-014` remaining): the catalog UI is behind gateway OIDC, while
  the catalog API relies on Lakekeeper authorization (OpenFGA in every profile, D-MCAT-3). No
  ownership/exception decision is recorded.
- **Operator-managed workloads** (`T-013`): CNPG `Cluster`s, Strimzi, FlinkDeployment
  and the Airflow KubernetesPodOperator pod. SE-010 covers only the namespace level. Live 2026-12-04 after
  #590: all restricted except the Flink `flink-main-container` read-only root, whose exception text
  (proposed in #590) awaits the owner's decision. The bootstrap-installed `strimzi-cluster-operator` and
  `flink-kubernetes-operator` pods are not restricted (SE-010).
- **Runtime gaps** (`T-012`): `orchestration/airflow-webserver` and `analytics/superset` were
  fixed in #557 (non-root, Pod Security `restricted`; live 2026-12-04) and left `RUNTIME_BASELINE`,
  so they need no exception. With `openmetadata.enabled=true`, `governance` workloads lack `runAsNonRoot` and are not pinned.

## Other exception stores (index)

These stores predate the #125 package and are the source of truth for their own exceptions; this
register does not copy their entries. Fields, scope and growth guards are described in
[`security-gates.md` section 5](security-gates.md#5-exception-and-expiry-mechanism-as-it-exists).
Except for the Kafka listener baseline (SE-014), **none of them carries an expiry date**.

| Store | Kind | Expiry field |
|---|---|---|
| [`.trivyignore.yaml`](../.trivyignore.yaml) | Trivy `KSV-0041`, scoped to `apisix-gateway.yaml` | none |
| [`trivy-high-baseline.yaml`](../scripts/ci/trivy-high-baseline.yaml) | Trivy HIGH ratchet | none |
| [`networkpolicy-baseline.yaml`](../scripts/ci/networkpolicy-baseline.yaml) | G7 default-deny ratchet (empty; SE-011 closed) | none |
| [`check-kafka-listener-security.py`](../scripts/ci/check-kafka-listener-security.py) | Kafka listener debt (SE-014) | `review_by`, enforced |
| [`identity-bootstrap-baseline.yaml`](../scripts/ci/identity-bootstrap-baseline.yaml) | ROPC/inline-secret findings | none |
| [`image-digest-baseline.yaml`](../scripts/ci/image-digest-baseline.yaml) | tag-only images (ceiling in `check-pin-enforcement.py`) | none |
| [`.github/image-tag-allowlist.txt`](../.github/image-tag-allowlist.txt) | floating-tag exceptions | none |
| [`check-upstream-artifacts.py`](../scripts/ci/check-upstream-artifacts.py) | reviewed Helm-line allowlist | none |
| [`policies/license-policy.yaml`](../policies/license-policy.yaml) | `license_change_reviews` | none (approver required) |
| [`external-endpoints-baseline.yaml`](../scripts/ci/external-endpoints-baseline.yaml) | external host inventory (not approval) | none |
| [`harden-runner-baseline.yaml`](../scripts/ci/harden-runner-baseline.yaml) | CI egress audit jobs (empty; SE-013 closed) | none |
| `RUNTIME_BASELINE`, `PSA_BASELINE`, `PSA_AUDIT_WARN`, `EXTRA_DEFAULT_DENY_BASELINE`, `SERVICE_BASELINE` in [`check-k8s-security-baseline.py`](../scripts/ci/check-k8s-security-baseline.py) | G6 Kubernetes baseline ratchet (SE-007..SE-012) | none |

## Maintaining this register

- Add or change an entry in the same PR that adds, widens or closes the exception, in both
  languages, and keep the gate file as the source of truth where one exists (`T-032`).
- Every entry exists twice: as structured fields in
  [`policies/security-exceptions.yaml`](../policies/security-exceptions.yaml) and as a hand-written
  `### SE-NNN` section in both languages (the English heading text equals the entry's `title`; the
  Korean section keeps its `<a id="se-nnn"></a>` anchor). Edit the YAML, then regenerate the Summary
  tables between the `security-exceptions-summary` markers with
  `python3 scripts/ci/check-security-exceptions.py --write`; never edit those tables by hand.
- Fields: every entry has `id`, `title`, `control`, `scope`, `status` (the values above), `kind`,
  `owner` (`unrecorded` when the repository names none), `owner_source`, `owner_confirmed`,
  `rationale`, `mitigation`, `evidence` (repository paths, optional `#Lx-Ly`) and the `summary`
  display cells; `review_trigger`, `gate_source` and `owner_gap` are optional. Per `kind`:
  - `na`: `review_trigger` required; `expires_on` with `date_confirmed` optional.
  - `exception`: exactly one of `expires_on: "YYYY-MM-DD"` with `date_confirmed`, or an `expiry`
    marker: `pending-owner-decision` where the register says a decision or acceptance is pending
    (`review_trigger` required), or `none-recorded` where no expiry is recorded and none is
    pending (no `review_trigger`; SE-009, SE-015). The generated count line names every open exception with
    no time bound recorded. An open exception whose owner is `unrecorded` needs `owner_gap: true`,
    which the count line names too.
  - Status and kind must agree (`N/A`, `N/A, review triggered` -> `na`; `closed` -> `closed`; the
    rest -> `exception`); `accepted, gate-pinned` needs `gate_source`; `pending owner confirmation`
    forbids a true `owner_confirmed` or `date_confirmed`.
  - `closed`: `closed_on` and evidence required, no expiry.
- An `expires_on` in the past fails `make validate` even when the date is unconfirmed, as the Kafka
  listener gate does for `review_by`: close the entry or re-approve it in a reviewed PR.
- `owner_confirmed` and `date_confirmed` are true only when the owner confirmed the value in a
  reviewed PR; today only the owner of SE-015 is. Entries "pending owner confirmation" stay so until then.
- Approval means a reviewed PR with the `independent-review` status on its head SHA, as for the
  gate exception files ([`security-gates.md` section 5](security-gates.md#5-exception-and-expiry-mechanism-as-it-exists)).
