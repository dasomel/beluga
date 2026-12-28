# 보안 예외 및 N/A 등록부

[English](security-exceptions.md) | 한국어

Beluga가 보안 기준선 통제 중 **N/A**(통제가 토폴로지에 적용되지 않음)로 표시하거나 **예외**(통제는
적용되지만, 문서화된 위험을 제한된 범위에서 수용)로 처리한 항목을 한곳에 모은 등록부입니다. Kubernetes
보안 기준선 Change Package([`CHANGE.md`](change/125-k8s-security-baseline/CHANGE.md),
[`TASKS.md`](change/125-k8s-security-baseline/TASKS.md), dasomel/beluga#125)의 `T-017` 작업이며
`REQ-009`, `REQ-011`, `REQ-013`을 다룹니다.

> [!IMPORTANT]
> **이 문서는 baseline이 아니라 등록부이자 색인입니다.** 여기에 항목을 쓴다고 baseline, 예외 파일,
> 매니페스트, 라벨이 바뀌지 않습니다. #50부터 등록부는 기계적으로 검사됩니다:
> [`policies/security-exceptions.yaml`](../policies/security-exceptions.yaml)이 각 항목의 구조화된
> 필드와 아래 요약 표의 원천이며, [`check-security-exceptions.py`](../scripts/ci/check-security-exceptions.py)
> (`make validate`)가 필드 누락, 잘못된 ID나 날짜, 지난 `expires_on`(확인 여부와 무관), 없거나 안전하지
> 않은 증거 경로, 낡은 요약 표, 어느 한 언어의 `### SE-NNN` 제목 누락, Kafka 리스너 게이트의
> `review_by`와 다른 SE-014 날짜에 실패합니다(증거 맵 통제 C18은 `partial`,
> [`security-control-evidence-map-ko.md`](security-control-evidence-map-ko.md)). 검사하는 것은 형식이지
> 사실이 아닙니다: 소유자나 날짜를 확인해 주지 않으며, 인용한 줄이 항목의 주장을 실제로 담는지도 증명하지
> 않습니다. CI 게이트가 이미 고정한 예외는 그 게이트 파일이 원천이며 이 등록부는 가리키기만 합니다. 아래
> 모든 사실은 이 저장소의 파일을 인용하며, 클러스터에서 측정한 것은 없습니다.

> [!WARNING]
> **날짜와 소유자는 대부분 제안입니다.** 호스트 방화벽과 게이트웨이 분리 재검토의 2027-03-31 날짜와
> 소유자 @dasomel은 #138 제안에서 왔으며 **소유자 확인 대기** 상태입니다(`REQ-009`, `REQ-011`,
> TASKS 열린 질문 7). 저장소가 소유자를 지정하지 않은 항목은 그렇게 적거나, #125 Change Package 소유자
> (`dasomel`, [`CHANGE.md:6`](change/125-k8s-security-baseline/CHANGE.md#L6))를 적고 그 사실을 표시합니다. Change Package 자체가 아직
> `Draft`이고 수용되지 않았으므로([`CHANGE.md:8-9`](change/125-k8s-security-baseline/CHANGE.md#L8-L9), [`CHANGE.md:521`](change/125-k8s-security-baseline/CHANGE.md#L521)), 이
> 등록부가 그 요구사항에서 가져온 목표, 영구 예외, 소유자는 모두 결정이 아니라 사람의 수용을 기다리는
> 제안입니다.

## 상태 값

| 상태 | 의미 |
|---|---|
| `N/A` | 통제가 현재 토폴로지에 적용되지 않음. 재검토 트리거가 발생하면 다시 평가. |
| `N/A, review triggered` | 한 프로파일에서는 N/A가 유지되지만 다른 프로파일에서 재검토 트리거가 이미 발생함. |
| `proposed permanent (CHANGE.md Draft)` | Change Package `REQ-013`이 영구 예외로 제안함. 패키지는 아직 `Draft`이며 사람의 수용 대기; 수용되면 매년 재검토. |
| `accepted, gate-pinned` | 신규/stale 항목에 실패하는 CI 게이트 파일이 고정함. |
| `pending owner confirmation` | 소유자와 날짜가 제안됐으나 소유자가 아직 확인하지 않음. |
| `interim` | `Draft` Change Package가 목표를 제안했으나 아직 수용·구현되지 않은 알려진 갭. |
| `closed` | 예외가 더는 존재하지 않음. 종료 날짜와 증거와 함께 이력으로 유지. |

## 요약

<!-- security-exceptions-summary:start -->
| ID | 통제 / 요구사항 | 범위 | 상태 | 만료 또는 재검토 트리거 |
|---|---|---|---|---|
| [SE-001](#se-001) | 서비스 메시 mTLS / AuthorizationPolicy | 클러스터 전체 | `N/A` | 메시 도입 결정 |
| [SE-002](#se-002) | SELinux | 모든 노드 | `N/A` | 노드 OS 계열 변경 |
| [SE-003](#se-003) | 공개/비공개 게이트웨이 분리 | `platform-system/apisix-gateway` | `N/A, review triggered` (Kakao) | 2027-03-31(대기) 또는 공개 VIP / 클라우드 모드 / 포트 포워드 |
| [SE-004](#se-004) | 호스트 OS 방화벽(ufw/nftables/firewalld) | 모든 노드 | `pending owner confirmation` | 만료 2027-03-31(대기) |
| [SE-005](#se-005) | Pod Security `restricted`(`REQ-013`) | `kube-system` | `proposed permanent (CHANGE.md Draft)`, 라벨 미적용 | 연례 재검토 |
| [SE-006](#se-006) | Pod Security `restricted`(`REQ-013`) | `metallb-system` | `proposed permanent (CHANGE.md Draft)`, 라벨 미적용 | 연례 재검토 |
| [SE-007](#se-007) | Pod Security 라벨(default-deny는 2026-12-04 제외, D-NP-ARGO-1) | `argocd` | `interim` | 부트스트랩 라벨링(`T-010`) |
| [SE-008](#se-008) | Pod Security 라벨 | `cnpg-system` | `interim` | 부트스트랩 라벨링(`T-010`) |
| [SE-009](#se-009) | `runAsNonRoot`(`REQ-003`) | `storage/seaweedfs`, `storage/seaweedfs-backup-copy` init `sync-data-dir` | `accepted, gate-pinned` | 기록 없음 |
| [SE-010](#se-010) | Pod Security `restricted`(`REQ-001`, `REQ-004`) | `streaming` | `interim` | `T-013` 라이브 검토 |
| [SE-011](#se-011) | default-deny ingress+egress(`REQ-001`) | 없음 (`iam`은 2026-12-04 제외, D-NP-IAM-1; `platform-system`은 2026-12-04 제외, D-NP-PS-1) | `closed` (2026-12-04, 라이브 검증: `tests/45` #586, `tests/46` #588/#589) | 없음 |
| [SE-012](#se-012) | default-deny ingress+egress(`REQ-001`) | 없음(`cert-manager`는 2026-12-04 제거, D-NP-CM-1; `argocd`는 2026-12-04 제거, D-NP-ARGO-1) | `closed` (2026-12-04, 라이브 검증: `tests/43` #580, `tests/44` #583/#584) | 없음 |
| [SE-013](#se-013) | CI 이그레스 `block`(D-CI-EGRESS-1) | `release.yml` 잡 `gate`, `release` | `closed` (2026-12-04) | v0.3.0 릴리스로 충족(block 모드 유지) |
| [SE-014](#se-014) | 리스너 TLS + 인증(`REQ-010`) | `streaming/beluga-kafka` `plain` 9092 (insecure dev profile) | `accepted, gate-pinned` | 2027-03-31까지 재검토(강제됨) |
| [SE-015](#se-015) | Pod Security `baseline`(`hostPath` 금지) | `log-collection/log-collector` | `accepted, gate-pinned` | 기록 없음. 다른 hostPath는 게이트가 거부한다 |

종류별 항목 15개: `na` 3, `exception` 9(`expires_on` 날짜 있음 2, 그중 확인됨 0; `expiry: pending-owner-decision` 5; `expiry: none-recorded` 2), `closed` 3. 시간 제한이 기록되지 않은 열린 예외: SE-009, SE-015. 소유자가 기록되지 않은 열린 예외(`owner_gap`): 없음. 소유자 확인: 15개 중 1. [`policies/security-exceptions.yaml`](../policies/security-exceptions.yaml)에서 생성.
<!-- security-exceptions-summary:end -->

SE-007과 SE-012는 더는 겹치지 않습니다: `argocd` default-deny는 차트가
렌더하고(D-NP-ARGO-1) SE-007에는 Pod Security 라벨만 남습니다.

## 항목

<a id="se-001"></a>

### SE-001 서비스 메시 mTLS 및 인가

| 필드 | 값 |
|---|---|
| 통제 | 서비스 간 워크로드 ID와 mTLS, 메시 `AuthorizationPolicy`(OpenForge 기준선; Istio Ambient `PeerAuthentication`/`AuthorizationPolicy`). |
| 범위 | 클러스터 전체, 모든 프로파일. |
| 근거(토폴로지) | Beluga에는 서비스 메시가 배포돼 있지 않습니다. `gitops/`, `scripts/`, `csp/` 아래에 Istio, Linkerd, `PeerAuthentication` 리소스가 없습니다. 통제를 붙일 대상이 없으며, 메시 도입은 별도 결정입니다. |
| 보완 통제 | 네임스페이스별 `NetworkPolicy`/`CiliumNetworkPolicy`(부분, SE-011 참고); 이미 이전된 곳의 애플리케이션 수준 TLS(Kafka SCRAM-over-TLS, [`kafka-tls-migration-ko.md`](kafka-tls-migration-ko.md)); 관리 경로의 게이트웨이 OIDC(`T-014`). |
| 소유자 | @dasomel(#125 Change Package 소유자; 별도 확인 없음). |
| 만료 / 재검토 트리거 | 메시 도입 결정. 날짜 없음. |
| 증거 | [`CHANGE.md:150-152`](change/125-k8s-security-baseline/CHANGE.md#L150-L152), [`CHANGE.md:207-214`](change/125-k8s-security-baseline/CHANGE.md#L207-L214)(`REQ-009`). |
| 상태 | `N/A` |

<a id="se-002"></a>

### SE-002 SELinux

| 필드 | 값 |
|---|---|
| 통제 | 기준선 표의 SELinux 격리 열. |
| 범위 | 모든 노드, 모든 프로파일. |
| 근거(토폴로지) | 노드는 AppArmor 기본인 Ubuntu입니다. Vagrant 박스는 `dasomel/ubuntu-26.04-xfs`([`configs/cluster.env:46`](../configs/cluster.env#L46), [`Vagrantfile:77`](../Vagrantfile#L77)), Kakao 이미지 기본값은 `Ubuntu 24.04`([`variables.tf:153-157`](../csp/kakao-cloud/terraform/variables.tf#L153-L157))입니다. 갭이 아니라 호스트 OS에 따른 N/A입니다. |
| 보완 통제 | AppArmor 활성 유지(`REQ-008`); `01-node-prep.sh`가 컨테이너를 `cri-containerd.apparmor.d` 프로파일에 유지(#449, [`mistakes-log.md`](mistakes-log.md) 2026-11-27); G6가 렌더된 파드의 `Unconfined` seccomp/AppArmor를 거부([`check-k8s-security-baseline.py`](../scripts/ci/check-k8s-security-baseline.py)). 2026-12-04 라이브: 네 노드 각각에서 표본 컨테이너가 `cri-containerd.apparmor.d (enforce)`로 실행됨([증거](change/125-k8s-security-baseline/evidence-2026-12-04-live-sweep.md)); 노드별 `aa-status`는 아직 대기(`T-016`). |
| 소유자 | @dasomel(#125 Change Package 소유자; 별도 확인 없음). |
| 만료 / 재검토 트리거 | `BOX_NAME`(또는 Kakao `image_name`)의 OS 계열 변경. |
| 증거 | [`CHANGE.md:153-154`](change/125-k8s-security-baseline/CHANGE.md#L153-L154). |
| 상태 | `N/A` |

<a id="se-003"></a>

### SE-003 공개/비공개 게이트웨이 분리

| 필드 | 값 |
|---|---|
| 통제 | 외부(공개)와 내부(비공개) Gateway/LoadBalancer 클래스를 분리. |
| 범위 | `platform-system/apisix-gateway`, 허용된 유일한 비-`ClusterIP` Service(`SERVICE_BASELINE`, [`check-k8s-security-baseline.py:136`](../scripts/ci/check-k8s-security-baseline.py#L136)). |
| 근거(토폴로지) | Vagrant에서는 모든 도메인이 `/etc/hosts`를 통해서만 host-only `vmnet12` 네트워크(`192.168.77.0/24`, [`Vagrantfile:31-35`](../Vagrantfile#L31-L35), [`Vagrantfile:74`](../Vagrantfile#L74))의 단일 MetalLB VIP로 풀립니다. 분리할 공개 인터넷 노출이 없습니다. |
| 이미 발생한 재검토 | **Kakao 프로파일은 "공개 VIP / 클라우드 모드" 트리거에 해당합니다.** 게이트웨이를 80/443 공개 IP의 NLB 뒤에 둡니다([`csp/kakao-cloud/README.md:11`](../csp/kakao-cloud/README.md#L11), [`modules/loadbalancer/main.tf:88-89`](../csp/kakao-cloud/terraform/modules/loadbalancer/main.tf#L88-L89)). 따라서 N/A 근거는 Vagrant에만 성립하며, Kakao의 분리 결정은 열려 있습니다. 2026-10-21 이후 Kakao 클러스터가 없어 현재 노출은 없으며, 재배포 전에 결정해야 합니다. |
| 보완 통제 | Kakao: 노드에 공개 IP가 없고, 노드 보안 그룹은 NLB에서 오는 게이트웨이 NodePort 외에 공개 인그레스를 받지 않으며([`modules/security/main.tf`](../csp/kakao-cloud/terraform/modules/security/main.tf)), Kubernetes API는 공개되지 않습니다([`csp/kakao-cloud/README.md:61`](../csp/kakao-cloud/README.md#L61)). 두 프로파일 공통: 관리 경로의 게이트웨이 OIDC + `allowedGroups`(D-MSSO-14), APISIX 속도·본문 크기 제한(C06). |
| 소유자 | @dasomel(#138 제안, 소유자 확인 대기). |
| 만료 / 재검토 트리거 | 2027-03-31까지 재검토(소유자 확인 대기), 또는 공개 VIP, 클라우드 모드, host-only 네트워크 밖으로의 포트 포워드가 생기면 그보다 먼저. |
| 증거 | [`CHANGE.md:159-163`](change/125-k8s-security-baseline/CHANGE.md#L159-L163), [`CHANGE.md:207-214`](change/125-k8s-security-baseline/CHANGE.md#L207-L214), [`TASKS.md:379-385`](change/125-k8s-security-baseline/TASKS.md#L379-L385)(`T-036`). |
| 상태 | `N/A`(Vagrant); `N/A, review triggered`(Kakao). |

<a id="se-004"></a>

### SE-004 호스트 OS 방화벽

| 필드 | 값 |
|---|---|
| 통제 | 모든 노드의 관리형 호스트 OS 패킷 필터(ufw/nftables/firewalld)(`REQ-011`). |
| 범위 | 모든 클러스터 노드. |
| 근거 | 의도적으로 켜지 않음: Cilium eBPF 데이터패스 옆의 조율되지 않은 두 번째 호스트 패킷 필터는 기준선이 금지하는 맹목적 방화벽 변경입니다. 의도된 노드 방화벽은 Cilium Host Firewall입니다(`REQ-012`, audit 먼저). `scripts/cluster/01-node-prep.sh`는 ufw/nftables/firewalld를 설정하지 않습니다(`scripts/cluster/` 아래에 해당 이름 없음). |
| 보완 통제 | Vagrant: 노드는 host-only `vmnet12` 네트워크에 있음([`Vagrantfile:74`](../Vagrantfile#L74)). Kakao: SSH는 bastion에서만, 클러스터 포트는 VPC/서브넷에서만 허용하는 클라우드 보안 그룹([`modules/security/main.tf:27-111`](../csp/kakao-cloud/terraform/modules/security/main.tf#L27-L111)). 계획됐으나 미완: Hubble과 함께 audit 모드의 Cilium Host Firewall(`T-018`, 미착수). |
| 소유자 | @dasomel(#138 제안, **소유자 확인 대기**). |
| 만료 / 재검토 트리거 | 2027-03-31 만료(**소유자 확인 대기**). 만료 전(`T-036`): Cilium Host Firewall이 enforce에 도달했으면 이 항목을 닫고, 아니면 잔여 위험과 `vmnet12` 경계의 증거와 함께 연장. |
| 증거 | [`CHANGE.md:142-145`](change/125-k8s-security-baseline/CHANGE.md#L142-L145), [`CHANGE.md:221-226`](change/125-k8s-security-baseline/CHANGE.md#L221-L226)(`REQ-011`), [`TASKS.md:379-385`](change/125-k8s-security-baseline/TASKS.md#L379-L385)(`T-036`). 읽기 전용 노드별 방화벽 인벤토리(`T-016`, `AC-009`)는 라이브 대기이며 기록된 노드 상태가 없습니다. |
| 상태 | `pending owner confirmation` |

<a id="se-005"></a>

### SE-005 kube-system Pod Security

| 필드 | 값 |
|---|---|
| 통제 | Pod Security `restricted`(`REQ-013`). |
| 범위 | `kube-system`(Cilium 설치 위치, [`03-cni-metallb.sh:51-52`](../scripts/cluster/03-cni-metallb.sh#L51-L52); k3s 시스템 컴포넌트). |
| 근거 | 설계상 호스트 네트워킹과 capability 필요(CNI 데이터패스). 제안된 목표(`REQ-013`, Change Package `Draft`): `enforce=privileged` + `audit`/`warn=restricted`. |
| 보완 통제 | 부트스트랩 소유이며 차트가 조정하지 않음; 컴포넌트 버전은 고정되고 체크섬 검증됨(`fetch_verified`, [`03-cni-metallb.sh:50`](../scripts/cluster/03-cni-metallb.sh#L50)). |
| 소유자 | @dasomel(#125 Change Package 소유자; 별도 확인 없음). |
| 만료 / 재검토 트리거 | 업스트림 컴포넌트가 여전히 그 권한을 필요로 한다는 증거와 함께 연례 재검토. |
| 증거 | [`CHANGE.md:234-239`](change/125-k8s-security-baseline/CHANGE.md#L234-L239)(`REQ-013`), `AC-012`; 현재 라벨 없음([`check-k8s-security-baseline.py:101-102`](../scripts/ci/check-k8s-security-baseline.py#L101-L102), `T-010` 잔여). |
| 상태 | `proposed permanent (CHANGE.md Draft)`; 라벨은 아직 미적용(`T-010`). |

<a id="se-006"></a>

### SE-006 metallb-system Pod Security

| 필드 | 값 |
|---|---|
| 통제 | Pod Security `restricted`(`REQ-013`). |
| 범위 | `metallb-system`(MetalLB controller와 speaker, [`03-cni-metallb.sh:86-96`](../scripts/cluster/03-cni-metallb.sh#L86-L96)). |
| 근거 | speaker DaemonSet은 L2 announcement를 위해 설계상 호스트 네트워킹과 capability를 씁니다. 제안된 목표(`REQ-013`, Change Package `Draft`): `enforce=privileged` + `audit`/`warn=restricted`. |
| 보완 통제 | 부트스트랩 소유; Vagrant에서 announce되는 VIP는 host-only 네트워크에만 있음. |
| 소유자 | @dasomel(#125 Change Package 소유자; 별도 확인 없음). |
| 만료 / 재검토 트리거 | 업스트림 컴포넌트가 여전히 그 권한을 필요로 한다는 증거와 함께 연례 재검토. |
| 증거 | [`CHANGE.md:234-239`](change/125-k8s-security-baseline/CHANGE.md#L234-L239), `AC-012`; 현재 라벨 없음([`check-k8s-security-baseline.py:101-102`](../scripts/ci/check-k8s-security-baseline.py#L101-L102)). |
| 상태 | `proposed permanent (CHANGE.md Draft)`; 라벨은 아직 미적용(`T-010`). |

<a id="se-007"></a>

### SE-007 argocd Pod Security 라벨과 default-deny

| 필드 | 값 |
|---|---|
| 통제 | Pod Security 라벨(`REQ-013`). default-deny ingress+egress(`REQ-001`) 부분은 2026-12-04 이 항목에서 빠졌습니다: 차트가 렌더합니다(D-NP-ARGO-1, [`argocd-network-policy.yaml`](../gitops/charts/beluga-platform/templates/argocd-network-policy.yaml); 2026-12-04 `tests/44-argocd-netpol.sh`로 라이브 검증, #583/#584). |
| 범위 | `argocd`. |
| 근거 | 네임스페이스는 차트가 아니라 부트스트랩이 업스트림 매니페스트로 만듭니다([`01-argocd-bootstrap.sh:373-378`](../scripts/gitops/01-argocd-bootstrap.sh#L373-L378)). 그래서 차트 템플릿이 라벨을 달 수 없습니다. 차트는 그곳에 get 전용 Role/RoleBinding만 렌더합니다(D-MSSO-16). 영구 예외로 제안되지 **않았습니다**: 제안된 목표(`REQ-013`, Change Package `Draft`)는 `audit`/`warn=restricted`, 위반 0이면 enforce입니다. |
| 보완 통제 | 부트스트랩이 ArgoCD OIDC를 Keycloak에 연결(`sync_sso_and_argocd_oidc`, [`01-argocd-bootstrap.sh:59-60`](../scripts/gitops/01-argocd-bootstrap.sh#L59-L60)); 차트의 reader Role은 get 전용. 게이트 고정: `argocd`는 `PSA_BASELINE`에 있음([`check-k8s-security-baseline.py:87-88`](../scripts/ci/check-k8s-security-baseline.py#L87-L88)); `EXTRA_DEFAULT_DENY_BASELINE`에서는 D-NP-ARGO-1로 빠짐. |
| 소유자 | @dasomel(#125 Change Package 소유자; 별도 확인 없음). |
| 만료 / 재검토 트리거 | `T-010`의 부트스트랩 라벨링. 날짜 없음. |
| 증거 | [`CHANGE.md:234-239`](change/125-k8s-security-baseline/CHANGE.md#L234-L239), [`check-k8s-security-baseline.py:52-56`](../scripts/ci/check-k8s-security-baseline.py#L52-L56), [`:102-103`](../scripts/ci/check-k8s-security-baseline.py#L102-L103); CHANGELOG `[Unreleased]`의 Pod Security Admission 1단계 항목(#554). |
| 상태 | `interim` |

<a id="se-008"></a>

### SE-008 cnpg-system Pod Security 라벨

| 필드 | 값 |
|---|---|
| 통제 | Pod Security 라벨(`REQ-013`). |
| 범위 | `cnpg-system`(CloudNativePG 오퍼레이터와 Barman Cloud 플러그인). |
| 근거 | 부트스트랩이 업스트림 매니페스트로 만듭니다([`01-argocd-bootstrap.sh:806-809`](../scripts/gitops/01-argocd-bootstrap.sh#L806-L809), [`install-barman-cloud-plugin.sh`](../scripts/gitops/install-barman-cloud-plugin.sh)). 라벨을 달 차트 Namespace가 없습니다. 제안된 목표(`REQ-013`, Change Package `Draft`): `audit`/`warn=restricted`, 위반 0이면 enforce. 영구 예외로 제안되지 않았습니다. |
| 보완 통제 | 부트스트랩에서 오퍼레이터 매니페스트를 `fetch_verified`(체크섬 고정)로 받습니다. 차트 네임스페이스가 아니라 G6도 G7도 검사하지 않습니다. |
| 소유자 | @dasomel(#125 Change Package 소유자; 별도 확인 없음). |
| 만료 / 재검토 트리거 | `T-010`의 부트스트랩 라벨링. 날짜 없음. |
| 증거 | [`CHANGE.md:234-239`](change/125-k8s-security-baseline/CHANGE.md#L234-L239), [`check-k8s-security-baseline.py:102-103`](../scripts/ci/check-k8s-security-baseline.py#L102-L103); CHANGELOG `[Unreleased]`의 Pod Security Admission 1단계 항목(#554). |
| 상태 | `interim` |

<a id="se-009"></a>

### SE-009 SeaweedFS sync-data-dir root init 컨테이너

| 필드 | 값 |
|---|---|
| 통제 | `runAsNonRoot: true`(`REQ-003`); `storage`의 Pod Security `restricted`. |
| 범위 | `storage/seaweedfs`와 `storage/seaweedfs-backup-copy`의 init 컨테이너 `sync-data-dir`([`_seaweedfs-sync.tpl:7-16`](../gitops/charts/beluga-data/templates/_seaweedfs-sync.tpl#L7-L16)); `storage` 네임스페이스는 `baseline`으로 warn. |
| 근거 | 설계상(D-FSYNC-4, #412, PR #520): local-path가 만든 `/data` 디렉터리는 root 소유이고, 파일시스템 sync 속성(`chattr +S`)은 소유자만 걸 수 있습니다. SeaweedFS 4.41의 S3 PUT은 fsync하지 않았으므로 응답한 쓰기를 디스크에 남기는 유일한 수단이었습니다. 배포 중인 4.57은 릴리스 노트상 fsync 규칙을 S3 업로드에도 전달하지만(4.45 #10906, 4.48 #11449) 다시 실측하지 않았으므로 속성을 유지합니다(#757)([`values.yaml:15-18`](../gitops/charts/beluga-data/values.yaml#L15-L18)). off-node 백업 사본도 같은 init 컨테이너를 씁니다(D-DR-2, #529). 이 root 단계 하나 때문에 `storage`는 `restricted`가 아닌 `baseline`으로 warn합니다. |
| 보완 통제 | capability를 추가하지 않고 `/data` 한 항목만 건드립니다. 안쪽 파일은 UID 1000의 `sync-data-files` init이 처리합니다([`_seaweedfs-sync.tpl:42-43`](../gitops/charts/beluga-data/templates/_seaweedfs-sync.tpl#L42-L43)). G6가 갭을 정확히 이 컨테이너로 고정하고(`RUNTIME_BASELINE`) 다른 신규 갭이나 Pod Security `baseline` 위반에는 실패합니다. 탈출구: `seaweedfs.syncWrites=false`(속성을 제거하기 위해 init이 계속 돌므로 갭은 남음). |
| 소유자 | 저장소에 기록 없음; #125 Change Package 소유자로 @dasomel. |
| 만료 / 재검토 트리거 | 저장소에 기록 없음. |
| 증거 | [`check-k8s-security-baseline.py:68-81`](../scripts/ci/check-k8s-security-baseline.py#L68-L81)(`RUNTIME_BASELINE`), [`:93-94`](../scripts/ci/check-k8s-security-baseline.py#L93-L94)(`PSA_AUDIT_WARN` 근거), [`TASKS.md:190-191`](change/125-k8s-security-baseline/TASKS.md#L190-L191). |
| 상태 | `accepted, gate-pinned`(만료 없음). |

<a id="se-010"></a>

### SE-010 streaming의 warn=baseline

| 필드 | 값 |
|---|---|
| 통제 | Pod Security `restricted`(`REQ-001`); 오퍼레이터 관리 파드 보안 상태(`REQ-004`). |
| 범위 | `streaming` 네임스페이스: Strimzi `Kafka`/`KafkaNodePool` 파드와 Flink JobManager/TaskManager 파드. |
| 근거 | 이 파드들은 오퍼레이터가 렌더합니다. `KafkaNodePool`과 `Kafka` CR([`03-strimzi-kafka.yaml:4`](../gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml#L4), [`:37`](../gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml#L37))과 `flink-main-container`([`05-flink-operator.yaml:177`](../gitops/charts/beluga-data/templates/05-flink-operator.yaml#L177))는 `securityContext`를 선언하지 않고, Strimzi와 Flink 오퍼레이터는 부트스트랩이 설치합니다([`01-argocd-bootstrap.sh:815-823`](../scripts/gitops/01-argocd-bootstrap.sh#L815-L823)). 그래서 `streaming`은 `baseline`으로 warn합니다. |
| 보완 통제 | Flink `ha-handle-guard` init 컨테이너는 완전히 restricted(#508); G6는 Pod Security `baseline`을 위반하는 렌더된 파드(FlinkDeployment 파드 템플릿 포함)에 여전히 실패합니다. |
| 소유자 | @dasomel(#125 Change Package 소유자; 별도 확인 없음). |
| 만료 / 재검토 트리거 | `T-013` 라이브 `securityContext` 검토 후 `template.pod`/`podTemplate`로 강화하거나 여기에 기간 제한 예외를 등록. 날짜 없음. |
| 증거 | [`check-k8s-security-baseline.py:95-97`](../scripts/ci/check-k8s-security-baseline.py#L95-L97), [`TASKS.md:215-232`](change/125-k8s-security-baseline/TASKS.md#L215-L232). |
| 상태 | `interim` |

<a id="se-011"></a>

### SE-011 NetworkPolicy default-deny 래칫(G7)

| 필드 | 값 |
|---|---|
| 통제 | 네임스페이스 전체 default-deny ingress+egress(`REQ-001`). |
| 범위 | 없음. `database`, `orchestration`, `streaming`, `analytics`는 앞서 빠졌습니다(D-NP-DB-1, D-NP-ORCH-1, D-NP-STR-1, D-NP-ANA-1). `iam`은 2026-12-04에 빠졌습니다: 차트가 SSO, LDAP, OPA, OpenFGA, 데이터베이스 명시 허용과 함께 default-deny를 렌더합니다(D-NP-IAM-1, [`iam-network-policy.yaml`](../gitops/charts/beluga-platform/templates/iam-network-policy.yaml); 2026-12-04 `tests/45-iam-netpol.sh`로 라이브 검증, #585-#587). 마지막 `platform-system`도 같은 날 빠졌습니다: 차트가 기존 파드 단위 정책 12개 옆에 게이트웨이, etcd, 인그레스 컨트롤러, manager, 감사 DB, CA 훅 명시 허용과 함께 default-deny를 렌더합니다(D-NP-PS-1, [`platform-system-network-policy.yaml`](../gitops/charts/beluga-platform/templates/platform-system-network-policy.yaml), [런북](runbooks/platform-system-network-policy-ko.md); 2026-12-04 `tests/46-platform-system-netpol.sh`로 라이브 검증, #588/#589). `networkpolicy-baseline.yaml`과 `ACCEPTED_BASELINE_NAMESPACES`는 비어 있습니다. |
| 근거 | 네임스페이스별 근거는 게이트 파일에 있습니다: 라이브 SSO/LDAP, CDC, DAG, 스트리밍, 쿼리, 게이트웨이 경로를 실측하지 않고 default-deny를 추가하면 끊길 수 있습니다(issue #11). `platform-system`의 정책(`apisix-admin-restrict`와 관측성·manager 정책)은 파드 단위뿐이었습니다. |
| 보완 통제 | 게이트는 신규 미커버 네임스페이스, stale 항목, 가짜 default-deny, 대상 없는 egress 규칙에 실패하며, YAML 편집만으로는 목록을 늘릴 수 없습니다(`ACCEPTED_BASELINE_NAMESPACES`, [`check-networkpolicy-coverage.py:89`](../scripts/ci/check-networkpolicy-coverage.py#L89)). 상한이 이제 비어 있어 커버되지 않은 워크로드 네임스페이스는 모두 게이트에 실패합니다. |
| 소유자 | 게이트 파일에 기록 없음(issue #11). |
| 만료 / 재검토 트리거 | 없음. `T-015` 라이브 트래픽 증거가 2026-12-04 종료를 확인했습니다(#586 뒤 `tests/45` rc=0, #588·#589 뒤 `tests/46` rc=0). |
| 증거 | [`networkpolicy-baseline.yaml`](../scripts/ci/networkpolicy-baseline.yaml)(원천, 비어 있음), `tests/test_iam_netpol.py`, `tests/test_platform_system_netpol.py`. |
| 상태 | `closed`(2026-12-04, 라이브 검증). |

<a id="se-012"></a>

### SE-012 cert-manager와 argocd default-deny

| 필드 | 값 |
|---|---|
| 통제 | 네임스페이스 전체 default-deny ingress+egress(`REQ-001`). |
| 범위 | 없음. `cert-manager`는 2026-12-04 범위에서 빠졌습니다: 차트가 명시적 웹훅·API 허용과 함께 default-deny를 렌더합니다(D-NP-CM-1, [`cert-manager-network-policy.yaml`](../gitops/charts/beluga-platform/templates/cert-manager-network-policy.yaml); 2026-12-04 `tests/43-cert-manager-netpol.sh`로 라이브 검증, #580). `argocd`도 같은 날 빠졌습니다: 차트가 업스트림 Ingress 정책 일곱 개 옆에 GitOps·게이트웨이·SSO·메트릭 명시 허용과 함께 default-deny를 렌더합니다(D-NP-ARGO-1, [`argocd-network-policy.yaml`](../gitops/charts/beluga-platform/templates/argocd-network-policy.yaml), [런북](runbooks/argocd-network-policy-ko.md); 2026-12-04 `tests/44-argocd-netpol.sh`로 라이브 검증, #583/#584). |
| 근거 | 두 네임스페이스 모두 차트 정책이 없는 부트스트랩 소유였습니다(`argocd`는 D-MSSO-16). |
| 보완 통제 | `EXTRA_DEFAULT_DENY_BASELINE`이 이제 비어 있어, 어느 쪽이든 렌더된 default-deny를 잃으면 게이트가 실패합니다. |
| 소유자 | 스크립트에 기록 없음; #125 Change Package 소유자로 @dasomel. |
| 만료 / 재검토 트리거 | 없음. `T-015` 라이브 트래픽 증거가 2026-12-04 종료를 확정했습니다(#580 뒤 `tests/43` rc=0, #583·#584 뒤 `tests/44` rc=0). |
| 증거 | [`check-k8s-security-baseline.py:52-57`](../scripts/ci/check-k8s-security-baseline.py#L52-L57), `tests/test_cert_manager_netpol.py`, `tests/test_argocd_netpol.py`. |
| 상태 | `closed`(2026-12-04, 라이브 검증). |

<a id="se-013"></a>

### SE-013 release.yml의 CI 이그레스

| 필드 | 값 |
|---|---|
| 통제 | 모든 CI 잡은 `egress-policy: block`의 `step-security/harden-runner`로 시작(D-CI-EGRESS-1, #103). |
| 범위 | `.github/workflows/release.yml` 잡 `gate`, `release`(`allow: audit`). |
| 근거 | 태그로만 트리거되어 실제 릴리스 전에는 차단 allow-list를 검증할 수 없고, 빠진 엔드포인트가 있으면 릴리스 자체가 실패합니다. `release`는 PR 실행이 거치지 않는 Sigstore/attestation 및 릴리스 업로드 엔드포인트도 필요합니다. |
| 보완 통제 | Harden-Runner는 모든 잡의 첫 단계에서 실행되며 전환 이후 block 모드; 게이트는 stale·중복·reason 없는 항목에 실패합니다. 파일은 목록이 "줄어들기만 해야 한다(should only shrink)"고, 항목 추가는 리뷰된 변경이라고 적습니다; 새 항목을 막는 검사는 없고 리뷰만 막습니다. |
| 소유자 | baseline 파일에 기록 없음(issue #103). |
| 만료 / 재검토 트리거 | 2026-12-04 충족: v0.1.0, v0.2.0 릴리스 실행의 audit 로그를 읽고 두 잡을 `block`으로 전환(허용 목록과 호스트별 증거는 [upstream-artifact-verification-ko.md](upstream-artifact-verification-ko.md) 3.5절). `v0.3.0` 릴리스(2026-12-28)가 첫 block 모드 실행이었고 차단된 호스트는 없었다. 대응 절차는 [RELEASING-ko.md](../RELEASING-ko.md) "릴리스 실행의 이그레스 차단". |
| 증거 | [`release.yml`](../.github/workflows/release.yml), [`harden-runner-baseline.yaml`](../scripts/ci/harden-runner-baseline.yaml)(이제 비어 있음), [`check-harden-runner-policy.py`](../scripts/ci/check-harden-runner-policy.py), [`security-gates-ko.md`](security-gates-ko.md)의 G25. |
| 상태 | `closed`(2026-12-04); 이력으로 유지. |

<a id="se-014"></a>

### SE-014 Kafka 평문 리스너

| 필드 | 값 |
|---|---|
| 통제 | 리스너 TLS와 인증(`REQ-010`). |
| 범위 | `streaming/beluga-kafka`: 비보안 개발 프로파일에서만 렌더되는 내부 `plain` 리스너 9092. `external` NodePort 리스너(`:30094`)는 제거됨(#6). |
| 근거 | plain 리스너는 명시적 비보안 개발 프로파일(`strimzi.scramTlsListener.enabled=false`)에서만 렌더되며, 다른 프로파일의 모든 클라이언트는 SCRAM-over-TLS 리스너를 씁니다([`kafka-tls-migration-ko.md`](kafka-tls-migration-ko.md)). |
| 보완 통제 | 배포 프로파일 어디에도 plain 리스너가 없음(있으면 게이트 실패); 평문 클라이언트는 고정(`PLAINTEXT_CLIENTS`)되어 9092에 새 클라이언트가 나타나면 게이트가 실패. 내부(internal)가 아닌 리스너는 모두 실패. |
| 소유자 | dasomel(게이트 파일에 기록). |
| 만료 / 재검토 트리거 | `review_by: 2027-03-31`; 날짜가 지나면 게이트가 실패(D-KTLS-3). 날짜가 강제되는 유일한 게이트 예외 저장소입니다. 이 등록부의 `expires_on`(SE-004, SE-014)도 `check-security-exceptions.py`가 강제하지만 두 날짜 모두 소유자 확인을 받지 않았습니다. |
| 증거 | [`check-kafka-listener-security.py:16-30`](../scripts/ci/check-kafka-listener-security.py#L16-L30)(원천). |
| 상태 | `accepted, gate-pinned`. `T-034` 소비자 공지는 아직 열려 있음. |

<a id="se-015"></a>
### SE-015 Log collector hostPath

| 항목 | 값 |
|---|---|
| 통제 | Pod Security `baseline`(`hostPath` 볼륨 금지). |
| 범위 | DaemonSet `log-collection/log-collector`, 볼륨 `pod-logs`(`/var/log/pods`, 읽기 전용). |
| 사유 | 컨테이너 로그는 노드 파일로만 존재하며 이 방식은 Kubernetes API 자격증명이나 RBAC가 필요 없다([ADR-0016](adr/0016-central-audit-log-store-ko.md)). |
| 보완 통제 | default-deny가 걸린 전용 네임스페이스, non-root uid(gid 0), capability 제거, 읽기 전용 루트, ServiceAccount 토큰 없음. 노드의 모든 파드 로그 파일을 읽을 수 있다. |
| 소유자 | dasomel(2026-12-27 승인, PR #868). |
| 만료 / 재검토 트리거 | 기록 없음. 다른 `hostPath`는 게이트가 거부하므로 범위를 넓히려면 새 결정이 필요하다. |
| 근거 | [`log-store.yaml`](../gitops/charts/beluga-platform/templates/log-store.yaml), [`check-k8s-security-baseline.py`](../scripts/ci/check-k8s-security-baseline.py)의 `PSS_BASELINE_EXCEPTIONS`. |
| 상태 | `accepted, gate-pinned`. |

## 아직 등록되지 않은 항목

`T-017`이 포함하라고 한 항목 중 제안된 예외가 아직 없는 것:

- **카탈로그 API 게이트웨이 우회**(`T-014` 잔여): 카탈로그 UI는 게이트웨이 OIDC 뒤에 있고, 카탈로그
  API는 Lakekeeper 인가(모든 프로파일에서 OpenFGA, D-MCAT-3)에 의존합니다. 소유권/예외 결정이 기록되지
  않았습니다.
- **오퍼레이터 관리 워크로드**(`T-013`): CNPG `Cluster`, Strimzi, FlinkDeployment, Airflow
  KubernetesPodOperator 파드. SE-010은 네임스페이스 수준만 다룹니다. #590 뒤 2026-12-04 라이브: Flink
  `flink-main-container`의 읽기 전용 루트를 빼고 모두 restricted이며, 그 예외 문안(#590에서 제안)은 소유자 결정을
  기다립니다. 부트스트랩이 설치한 `strimzi-cluster-operator`와 `flink-kubernetes-operator` 파드는 restricted가
  아닙니다(SE-010).
- **런타임 갭**(`T-012`): `orchestration/airflow-webserver`와 `analytics/superset`은 #557에서
  고쳐졌고(non-root, Pod Security `restricted`; 2026-12-04 라이브) `RUNTIME_BASELINE`에서 빠졌으므로 예외가
  필요 없습니다. `openmetadata.enabled=true`이면 `governance` 워크로드가 `runAsNonRoot`를 갖지 않으며 고정되지 않습니다.

## 기타 예외 저장소(색인)

이 저장소들은 #125 패키지보다 먼저 존재했으며 각자의 예외에 대한 원천입니다. 이 등록부는 그 항목을
복사하지 않습니다. 필드, 범위, 증가 방지 장치는 [`security-gates-ko.md` 5절](security-gates-ko.md#5-현존하는-예외-및-만료-메커니즘)에
있습니다. Kafka 리스너 baseline(SE-014)을 제외하면 **어느 것도 만료 날짜를 갖지 않습니다**.

| 저장소 | 종류 | 만료 필드 |
|---|---|---|
| [`.trivyignore.yaml`](../.trivyignore.yaml) | Trivy `KSV-0041`, `apisix-gateway.yaml`로 한정 | 없음 |
| [`trivy-high-baseline.yaml`](../scripts/ci/trivy-high-baseline.yaml) | Trivy HIGH 래칫 | 없음 |
| [`networkpolicy-baseline.yaml`](../scripts/ci/networkpolicy-baseline.yaml) | G7 default-deny 래칫(비어 있음; SE-011 종료) | 없음 |
| [`check-kafka-listener-security.py`](../scripts/ci/check-kafka-listener-security.py) | Kafka 리스너 부채(SE-014) | `review_by`, 강제됨 |
| [`identity-bootstrap-baseline.yaml`](../scripts/ci/identity-bootstrap-baseline.yaml) | ROPC/인라인 시크릿 발견 | 없음 |
| [`image-digest-baseline.yaml`](../scripts/ci/image-digest-baseline.yaml) | 태그만 고정된 이미지(상한은 `check-pin-enforcement.py`) | 없음 |
| [`.github/image-tag-allowlist.txt`](../.github/image-tag-allowlist.txt) | 부동 태그 예외 | 없음 |
| [`check-upstream-artifacts.py`](../scripts/ci/check-upstream-artifacts.py) | 리뷰된 Helm 라인 allowlist | 없음 |
| [`policies/license-policy.yaml`](../policies/license-policy.yaml) | `license_change_reviews` | 없음(승인자 필수) |
| [`external-endpoints-baseline.yaml`](../scripts/ci/external-endpoints-baseline.yaml) | 외부 호스트 인벤토리(승인 아님) | 없음 |
| [`harden-runner-baseline.yaml`](../scripts/ci/harden-runner-baseline.yaml) | CI 이그레스 audit 잡(비어 있음; SE-013 종료) | 없음 |
| [`check-k8s-security-baseline.py`](../scripts/ci/check-k8s-security-baseline.py)의 `RUNTIME_BASELINE`, `PSA_BASELINE`, `PSA_AUDIT_WARN`, `EXTRA_DEFAULT_DENY_BASELINE`, `SERVICE_BASELINE` | G6 Kubernetes 기준선 래칫(SE-007..SE-012) | 없음 |

## 등록부 유지

- 예외를 추가·확대·종료하는 같은 PR에서 두 언어 모두 항목을 추가하거나 고치고, 게이트 파일이 있는 경우
  그 파일을 원천으로 유지합니다(`T-032`).
- 모든 항목은 두 곳에 있습니다: [`policies/security-exceptions.yaml`](../policies/security-exceptions.yaml)의
  구조화된 필드와, 두 언어의 수기 `### SE-NNN` 절(영문 제목 텍스트는 항목의 `title`과 같고, 한국어 절은
  `<a id="se-nnn"></a>` 앵커를 유지). YAML을 고친 뒤 `security-exceptions-summary` 마커 사이의 요약 표를
  `python3 scripts/ci/check-security-exceptions.py --write`로 재생성합니다. 이 표를 손으로 고치지 않습니다.
- 필드: 모든 항목에 `id`, `title`, `control`, `scope`, `status`(위의 값), `kind`, `owner`(저장소가
  지정하지 않으면 `unrecorded`), `owner_source`, `owner_confirmed`, `rationale`, `mitigation`,
  `evidence`(저장소 경로, 선택적 `#Lx-Ly`), `summary` 표시 셀이 있고, `review_trigger`, `gate_source`, `owner_gap`은
  선택입니다. `kind`별로:
  - `na`: `review_trigger` 필수; `expires_on`과 `date_confirmed`는 선택.
  - `exception`: `expires_on: "YYYY-MM-DD"`와 `date_confirmed`, 또는 `expiry` 표지 중 정확히 하나.
    표지는 등록부가 결정이나 수용을 기다린다고 적은 경우 `pending-owner-decision`(`review_trigger`
    필수), 만료가 기록되지 않았고 결정 대기도 아닌 경우 `none-recorded`(`review_trigger` 없음; SE-009, SE-015).
    생성되는 집계 줄은 시간 제한이 기록되지 않은 열린 예외를 모두 나열합니다. 소유자가 `unrecorded`인
    열린 예외는 `owner_gap: true`가 필요하며 집계 줄에도 나열됩니다.
  - 상태와 kind는 일치해야 합니다(`N/A`, `N/A, review triggered` -> `na`; `closed` -> `closed`; 나머지
    -> `exception`). `accepted, gate-pinned`는 `gate_source`가 필요하고, `pending owner confirmation`은
    `owner_confirmed`나 `date_confirmed`가 true일 수 없습니다.
  - `closed`: `closed_on`과 증거 필수, 만료 없음.
- 지난 `expires_on`은 날짜가 미확인이어도 `make validate`를 실패시킵니다(Kafka 리스너 게이트의
  `review_by`와 같음). 항목을 종료하거나 리뷰된 PR에서 다시 승인합니다.
- `owner_confirmed`와 `date_confirmed`는 소유자가 리뷰된 PR에서 그 값을 확인했을 때만 true이며, 현재
  true인 것은 SE-015의 소유자뿐입니다. "소유자 확인 대기" 항목은 그때까지 그 상태를 유지합니다.
- 승인은 게이트 예외 파일과 마찬가지로 head SHA에 `independent-review` 상태가 달린 리뷰된 PR을
  뜻합니다([`security-gates-ko.md` 5절](security-gates-ko.md#5-현존하는-예외-및-만료-메커니즘)).
