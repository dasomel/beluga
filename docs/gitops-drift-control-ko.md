# GitOps 설정 드리프트 제어 (제안)

[English](gitops-drift-control.md) | 한국어

[Issue #39](https://github.com/dasomel/beluga/issues/39) ("Detect and enforce GitOps configuration drift") 관련 문서.

> **상태: 제안(PROPOSAL). 문서 전용.** 스크립트, Application, 정책, CI 워크플로를 변경하지 않는다. 이 문서는
> 이미 존재하는 것 위에 서 있다: [권위 있는 설정 소스](configuration-sources-ko.md)(기준 1)와 읽기 전용
> `make drift-live` 검사. 저장소 관련 서술에는 이 문서를 작성한 커밋에서 읽은 `file:line`을 붙였다.
> 라이브 관련 서술은 2026-10-07(약 14:07 UTC)에 실행한 읽기 전용 명령에서 나왔으며 **L#** 로 표시한다. 측정하지 않은 항목은 **not
> verified live** 이다. 외부 서술은 공식 페이지 `[S#]`(접근일 2026-10-07)를 인용하거나 **no official recommendation** 이라고 밝힌다.
> **Proposed** 또는 **Owner decision** 으로 표시한 항목은 저장소에 근거가 없다.
> (영문 라벨은 그대로 유지한다: **Proposed** = 제안, **Owner decision** = 소유자 결정, **not verified live** = 라이브 미검증,
> **no official recommendation** = 공식 권고 없음.)
>
> **갱신 (2026-12-20, #39 슬라이스, T1/T5 부분 구현):** `check-live-drift.py`가 이제 `expected`를 내보내고, 추적되지 않는
> Service/NetworkPolicy/Role/RoleBinding 객체의 존재를 검사한다(2.2, 3, 7절). 아래 저장소 사실은 갱신했지만 2026-10-07 라이브
> 측정(2.3)은 갱신하지 않았으며, 새 검사는 이 문서에서 **not verified live** 이다.
>
> **갱신 (2026-12-20, #39 슬라이스, T7):** `make release-preflight RELEASE_REV=<sha>`가 릴리스 사전 점검을 구현한다(4.5, T7: 프로모션 전에는 배포된 SHA, 후에는 릴리스 SHA).
> `drift-live`는 라이브 전용 `syncpolicy` 규칙을 추가하고, kubectl 권한 오류를 `--skip-if-unreachable`로 건너뛸 수 없는 종료 코드 2로
> 처리한다(2.2). 오프라인 단위 테스트만 있으며 둘 다 이 문서에서 **not verified live** 이다.
>
> **갱신 (2026-12-20, #39 슬라이스, T6):** break-glass 절차는 런북
> [`runbooks/gitops-break-glass-ko.md`](runbooks/gitops-break-glass-ko.md)이다(4.3, G6, T6). 그 `kubectl` 일시 중지/복원 명령,
> 필드 매니저 정리, 일시 중지 중의 `syncpolicy` 발견 사항을 2026-12-20 Vagrant 랩에서 모의 실행했다(라이브 클러스터 증거, 런북에
> 요약). 변경의 Git 커밋, `beluga-data`, `argocd app set`은 실행하지 않았다. 승인자와 최대 기간은 여전히 소유자 결정 D2이다.

---

## 1. 목적 및 이슈 매핑

| Issue #39 인수 기준 | 현재 상태 | 여기서 다루는 위치 |
|---|---|---|
| 권위 있는 설정 소스가 문서화되어 있다 | 완료: [`configuration-sources.md` section 1](configuration-sources-ko.md) | 반복하지 않음 |
| 중대한 드리프트를 탐지하고 보고한다 | 부분적: 요청 시, 커버되는 범위에 한해(2.2) | 3절, 4.2절, 4.4절 |
| 비인가 라이브 변경을 예상된 생성 상태와 구분한다 | 부분적: 커버되는 범위에 분류가 있음 | 3절, 4.1절 |
| 조정(reconciliation) 절차가 반복 가능하다 | 부분: break-glass [런북](runbooks/gitops-break-glass-ko.md) 2026-12-20 모의 실행. 집행 방식과 승인자/기간(D1/D2)은 열려 있음 | 4.3절 |
| 드리프트 증적을 운영 검토를 위해 보존한다 | 산출물만 있음(수동) | 4.4절 |

---

## 2. 현재 상태 (확인됨)

### 2.1 ArgoCD에 의한 강제

| 사실 | 근거 |
|---|---|
| 두 워크로드 Application 모두 `automated: {prune: true, selfHeal: true}`와 `ServerSideApply=true`를 가진다. `beluga-data`는 `RespectIgnoreDifferences=true`와 `ignoreDifferences` 규칙 하나(StatefulSet `volumeClaimTemplates`의 API 기본값 필드)를 추가한다 | [`beluga-data.yaml:20-26`](../gitops/apps/beluga-data.yaml#L20-L26), [`:30-37`](../gitops/apps/beluga-data.yaml#L30-L37). `ignoreDifferences` 의미 [S4] |
| ArgoCD는 자동 sync 간격을 `timeout.reconciliation` ConfigMap 값(기본 120초 + 60초 지터)으로 문서화하며, `selfHeal`은 self-heal 타임아웃(기본 5초) 이후 재시도한다 [S1]. 라이브 `argocd-cm`은 `timeout.reconciliation`을 재정의하지 않으므로(L2) 기본값이 적용된다 | [S1], L2 |
| Self-heal은 대역 외(out-of-band) 수정을 조용히 되돌리며, 커밋만 하고 푸시하지 않은 수정도 포함한다. 이미 디버깅 시간을 소모시킨 바 있다 | [`mistakes-log.md:49`](mistakes-log.md#L49), [`:63`](mistakes-log.md#L63) |
| ArgoCD는 고유한 (커밋, 파라미터) 쌍당 sync를 한 번만 자동화하며 같은 커밋에서 실패한 시도를 재시도하지 않는다 [S1]. 멈춘 훅이 Application을 붙잡을 수 있다 | [S1], [`mistakes-log.md:53`](mistakes-log.md#L53), [`:86`](mistakes-log.md#L86) |

### 2.2 `make drift-live` (기존)

| 사실 | 근거 |
|---|---|
| 읽기 전용(`kubectl get`만 사용). 종료 코드 0은 정상, 1은 비인가, 2는 도달 불가/검증 불가 리비전/권한 거부. `make validate`의 일부가 **아니다**(오프라인 단위 테스트는 포함됨). kubectl의 권한/자격 증명 오류(Forbidden, Unauthorized, "provide credentials", exec 플러그인/getting credentials 실패)는 단순 종료 코드 2("permission denied, NOT a drift verdict")이며 `--skip-if-unreachable`로 건너뛰지 **않는다**. 연결 실패만 도달 불가로 본다 | [`Makefile:294-302`](../Makefile#L294-L302), [`Makefile:197-198`](../Makefile#L197-L198), [`check-live-drift.py:103-105`](../scripts/ops/check-live-drift.py#L103-L105) |
| 분류: `expected`, `tolerated`, `unauthorized`. 검사: sync 리비전, 추적 리소스 OutOfSync, 컨테이너별 이미지 대 차트 렌더, 누락/미선언 워크로드, 상태(health)는 tolerated로 보고, `untracked` 객체, 오래된 `baseline` 항목, `syncpolicy`. `expected`는 `untracked` 검사에서만 나온다(컨트롤러 또는 Argo 추적 소유자가 생성한 객체) | [`check-live-drift.py:7-35`](../scripts/ops/check-live-drift.py#L7-L35) |
| `syncpolicy` 규칙(라이브 전용 속성, #39 T7 슬라이스): 라이브에 있는 각 기대 Application에 대해, 커밋된 `gitops/apps/*.yaml` Application이 `spec.syncPolicy.automated.prune` 또는 `.selfHeal`을 true로 선언했는데 라이브 값이 true가 아니면(`automated` 없음, 플래그가 false이거나 없음, 또는 `automated.enabled: false`) `unauthorized`이다(sync 일시 중지 또는 정책의 Git 밖 수정: break-glass 예외를 기록하고 복원한다). 커밋된 `automated` 플래그가 없는 Application은 비교하지 않는다. 커밋된 집합은 항상 `gitops/apps`이다(Kakao와 full 프로필 Application도 같은 `automated` 값을 선언한다). 커밋된 Application을 읽을 수 없으면 종료 코드 2. 결과: 4.3의 break-glass 일시 중지(`--sync-policy none`)는 sync를 다시 켤 때까지 비인가 드리프트로 보고된다 | [`check-live-drift.py:29-32`](../scripts/ops/check-live-drift.py#L29-L32), [`:343`](../scripts/ops/check-live-drift.py#L343), [`:371`](../scripts/ops/check-live-drift.py#L371) |
| `untracked` 검사(#39 슬라이스): 기대 Application의 Argo 추적 네임스페이스 리소스가 하나 이상 있는 각 네임스페이스(라이브 `status.resources`에서 도출, 하드코딩하지 않음)의 모든 라이브 Service, NetworkPolicy, Role, RoleBinding을 나열하고 group/kind/namespace/name으로 Argo 추적 리소스와 대조한다. Argo가 추적하지 않는 객체는 컨트롤러 ownerReference가 있으면(소유자 존재는 검증하지 **않음**) 또는 같은 네임스페이스의 Argo 추적 소유자를 가리키는 ownerReference가 있으면(Strimzi는 `Kafka` CR에서 생성한 객체에 `controller: false`를 단다) `expected`, 검토된 기준선 `scripts/ops/drift-untracked-baseline.yaml`과 kind/namespace/name이 정확히 일치하면 `tolerated`(`source`는 `scripts/ci/bootstrap-upstream-images.yaml`의 잠긴 아티팩트 `url:`이어야 하며, tolerated 객체의 내용은 검사하지 **않음**), 그 밖에는 `unauthorized`. 아무것도 허용하지 않는 기준선 항목은 `tolerated` `baseline` 발견 사항이 된다. 라이브 모드는 읽기 전용 `kubectl get services,networkpolicies,roles,rolebindings` 호출 하나를 추가한다. 객체 입력이 없는 파일 모드에서는 보고서에 `untracked_checked: false`가 기록되고 검사를 수행하지 않았다고 출력한다. 한계: 컨트롤러 ownerReference를 가졌거나 Argo 추적 소유자를 가리키는 ownerReference(예: 실제 소유자 UID를 위조한 참조)를 가진 객체는 `expected`로 분류되므로 의도적인 변조는 이 검사를 회피할 수 있다. 이 검사는 우발적/비인가 드리프트를 탐지하며 적대적 행위자를 탐지하지 않는다. `scripts/ci/bootstrap-upstream-images.yaml`에서 ArgoCD, cert-manager, Strimzi, Flink 오퍼레이터 `url:`을 올리면 기준선 `source` URL을 갱신하고 항목을 라이브 부트스트랩에 대해 다시 확인할 때까지 `test_committed_baseline_loads_with_locked_sources`와 `make drift-live`가 실패한다(종료 코드 2) | [`check-live-drift.py:22-28`](../scripts/ops/check-live-drift.py#L22-L28), [`:412`](../scripts/ops/check-live-drift.py#L412), [`:467`](../scripts/ops/check-live-drift.py#L467), [`drift-untracked-baseline.yaml`](../scripts/ops/drift-untracked-baseline.yaml) |
| 명시된 커버리지 한계: Application(sync 상태/리비전, Git 대비 automated prune/selfHeal), 추적 리소스 sync 상태, 워크로드 이미지, GitOps 관리 네임스페이스의 Service/NetworkPolicy/Role/RoleBinding **존재**. 이들의 **내용**은 Argo sync 상태 이상으로 비교하지 않는다. ClusterRole/ClusterRoleBinding, ConfigMap/Secret 내용, Argo 추적 리소스가 없는 네임스페이스(예: `kube-system`, `metallb-system`, `cnpg-system`, `cilium-secrets`, `default`, `kube-public`)는 **아니다**. 차트로 렌더링되지도 Argo가 추적하지도 않는 워크로드(오퍼레이터, 업스트림 매니페스트, add-on)는 `skipped`이며 이미지도 검사하지 않는다 | [`check-live-drift.py:37-47`](../scripts/ops/check-live-drift.py#L37-L47) |
| 증적 산출물: `--out <file>`이 결정적 JSON을 쓴다. 저장과 검토는 수동이며 스케줄러도 보존 정책도 없다 | [`configuration-sources.md` section 4](configuration-sources-ko.md#L101), [`Makefile:294-302`](../Makefile#L294-L302) |
| 예상되는 생성 상태가 문서화되어 있다(자격 증명, 오퍼레이터가 생성한 Secret/Certificate, API 서버 기본값, sync 훅 Job) | [`configuration-sources.md` section 2](configuration-sources-ko.md#L34) |
| 정적 게이트가 이미 머지 전에 금지된 변경 몇 가지를 막는다(이미지 고정, NetworkPolicy 커버리지, 보안 기준선, 평문 ID 엔드포인트, Kafka 리스너 보안). [보안 게이트](security-gates-ko.md) 참고 | [`Makefile:64-120`](../Makefile#L64-L120) |

### 2.3 라이브 측정 (읽기 전용, 2026-10-07)

| # | 명령 | 결과 |
|---|---|---|
| L1 | `kubectl -n argocd get applications` 및 `-o json` | Application 3개(`beluga-root`, `beluga-platform`, `beluga-data`), 모두 `9f74c2be...`에서 Synced/Healthy(**측정 시점 2026-10-07 ~14:07 UTC 기준**이며 당시 `origin/main`과 같았고, 이후 앞으로 나아갔다). 세 곳 모두 `selfHeal`, `prune`이 true. `beluga-data`만 `ignoreDifferences`(위의 StatefulSet 규칙)가 있다. `retry` 블록 없음 |
| L2 | `kubectl -n argocd get cm argocd-cm -o json` (키) | `resource.customizations.ignoreResourceUpdates.*`와 `resource.exclusions`뿐. `timeout.reconciliation` 없음 |
| L3 | `kubectl -n argocd get cm argocd-notifications-cm` | `DATA 0`: 알림 트리거나 서비스 없음. 알림 스택도 없다([모니터링 커버리지](monitoring-alerting-coverage-ko.md) L1 참고) |
| L4 | `make drift-live DRIFT_ARGS="--expect-revision 9f74c2be... --out <scratch>"`(리비전은 측정 시점 ~14:07 UTC 기준) | `RESULT: PASS (no unauthorized drift)`. 요약 `expected 0 / tolerated 15 / unauthorized 0`. 15건 모두 "no sync status reported (sync-hook / untracked)"인 `resource` 항목(예: `ConfigMap/streaming/flink-sql-files`). 라이브 워크로드 42개 중 14개의 이미지를 검사, 28개 건너뜀 |
| L5 | `kubectl get networkpolicy -A --no-headers \| wc -l`; `kubectl get clusterrolebinding` 개수 | NetworkPolicy 25개, ClusterRoleBinding 83개 존재. 각각이 Argo 추적 대상인지 업스트림인지는 **확인하지 않았다** |

---

## 3. 인수 기준 대비 공백

| # | 공백 | 중요한 이유 |
|---|---|---|
| G1 | **일시적 드리프트는 보이지 않는다.** `selfHeal`은 추적 리소스를 조정 윈도우 안에 바로잡고, `drift-live`는 이력이 없는 특정 시점 스냅샷이다. 복구된 비인가 수정은 보존되는 기록을 남기지 않는다 | 기준 2와 5: "중대한 드리프트 탐지"는 윈도우 안에 누군가 검사를 실행할 때만 참이다 |
| G2 | **알림도 스케줄도 없다.** `drift-live`를 실행하는 CronJob/CI 잡이 없다(Makefile이 유일한 호출자). `argocd-notifications-cm`은 비어 있다(L3) | 기준 2 |
| G3 | **추적되지 않는 추가분은 탐지되지 않는다.** `prune`과 `OutOfSync`는 Application에 속한 리소스만 다룬다. 워크로드 네임스페이스에 수동으로 만든 리소스는 "orphaned resource"이며, ArgoCD가 경고할 수 있는 것은 AppProject가 `orphanedResources`를 활성화한 경우뿐이다 [S3]. 라이브 AppProject 설정은 **확인하지 않았다**. **부분 해소(#39 슬라이스):** `drift-live`가 이제 Argo 추적 리소스가 있는 네임스페이스의 추적되지 않는 Service/NetworkPolicy/Role/RoleBinding을 보고한다(2.2). 남은 것: 다른 종류(ConfigMap, Secret, 워크로드, CR), 클러스터 범위 객체, Argo 추적 리소스가 없는 네임스페이스, 실행 사이의 일시적 추가분(G1) | 기준 2/3 |
| G4 | **범위 한계.** RBAC, NetworkPolicy, Service 노출, ConfigMap/Secret 내용은 `drift-live` 커버리지 밖이다(2.2). 라이브 워크로드 42개 중 28개가 건너뛰어지며, 모든 오퍼레이터와 ArgoCD, 부트스트랩 스크립트가 설치한 기본 add-on이 여기에 포함된다(L4). **부분 해소(#39 슬라이스):** GitOps 관리 네임스페이스의 Service/NetworkPolicy/Role/RoleBinding 존재를 검사한다(2.2). 남은 것: Argo sync 상태를 넘는 이들의 내용(포트/타입, 정책 규칙, 롤 규칙, 바인딩 subject)과 부트스트랩 설치 객체의 내용, ClusterRole/ClusterRoleBinding, ConfigMap/Secret 내용, 건너뛴 워크로드 | 이슈가 바로 이것들을 명시한다(Helm values, 매니페스트, RBAC, NetworkPolicy, 서비스 노출, 핵심 런타임 설정) |
| G5 | **생성 상태는 부분적으로만 구분된다.** 자격 증명과 파생 Secret은 설계상 비교하지 않는다. `expected`는 예약만 되어 있고 내보내지 않았으므로, 검사하지 않는 종류의 생성 변경과 비인가 변경을 구분하지 못했다. **부분 해소(#39 슬라이스):** `untracked` 검사가 컨트롤러/소유자가 생성한 객체에 `expected`를 내보낸다(2.2). 남은 것: 문서화된 예외 목록(파생 Secret, Certificate, API 서버 기본값)과 `untracked` 검사 밖 종류에 대한 `expected`. ownerReference는 신뢰하며, 소유자가 Argo 추적 대상이 아니면 존재를 검증하지 않는다 | 기준 3 |
| G6 | **조정 / break-glass 절차가 없다.** 비인가 드리프트를 알림만 할지, `selfHeal`(이미 켜져 있음)로 복구할지, 기록된 예외가 필요한지 정해지지 않았다. 일시 중지 명령은 이제 [네트워크 정책 런북](runbooks/database-network-policy-ko.md)에 문서화되어 있지만(`beluga-root`를 먼저 끄고 하위 앱을 끈다) 전반적인 결정은 아직 열려 있다. **변경(#39 T7 슬라이스):** `drift-live`가 이제 일시 중지되거나 약화된 자동 sync(`syncpolicy`, 2.2)를 `unauthorized`로 보고하므로, 복원하지 않은 일시 중지는 다음 실행에서 드러난다. **부분 해결(#39 T6 슬라이스):** break-glass 절차와 기록 양식은 [break-glass 런북](runbooks/gitops-break-glass-ko.md)이며 2026-12-20 랩에서 모의 실행했다(일시 중지, 변경, 복원, 필드 매니저 정리, 깨끗한 `drift-live`). Git 커밋 단계, `beluga-data`, `argocd app set`은 실행하지 않았고, 승인자/최대 기간(D2)과 집행 방식(D1)은 아직 열려 있다 | 기준 4 |
| G7 | **릴리스 사전 점검은 클러스터가 아니라 Git만 다룬다.** 정적 게이트는 Git의 금지된 변경을 막지만, 프로모션 전후에 클러스터를 릴리스와 비교하는 것은 없다. **부분 해소(#39 T7 슬라이스):** `make release-preflight RELEASE_REV=<sha>`(4.5)가 정확히 그 트리에서 `make validate`를 실행한 뒤 `drift-live`로 클러스터를 그 커밋과 비교한다. 프로모션 전에는 현재 배포된 SHA로, 프로모션과 ArgoCD 동기화 후에는 릴리스 SHA로 실행한다. 남은 것: 수동 실행이며(스케줄러 없음, 클러스터에 닿는 CI 잡 없음) 인증서와 CA 신뢰 검사(#47, 4.5의 8단계) 외에는 `drift-live` 범위(2.2)만 다룬다 | 이슈의 마지막 요구 사항 |
| G8 | **오퍼레이터와 부트스트랩이 설치한 컴포넌트는 GitOps 밖에 있다**([업그레이드 절차](upgrade-rollback-procedures-ko.md) 2.1 참고). 이들의 드리프트는 ArgoCD로는 전혀 탐지할 수 없다 | "권위 있는 소스"의 범위 |

---

## 4. 제안 (모두 **Proposed**)

### 4.1 드리프트 분류

| 분류 | 정의 | 예시 | 대응 |
|---|---|---|---|
| expected | 설계상 생성되거나 기본값이 채워진 것 | 파생 Secret, cert-manager/CNPG가 생성한 Secret, 무시 대상 StatefulSet 필드의 API 서버 기본값 | 없음. 예외 목록은 `configuration-sources.md`에 유지 |
| tolerated | 운영상 수용되고 범위가 한정된 것 | sync 상태가 없는 훅 Job(L4), Progressing/Degraded 상태 | 보고만 |
| unauthorized | Git과 다른 그 밖의 모든 것 | 수정된 Deployment 이미지, 추가 Service/RoleBinding/NetworkPolicy 변경, 삭제된 정책 | 알림 후 조정하거나 break-glass 예외를 기록 |

제안: 문서화된 예외 목록에 대해 `expected`를 실제로 내보내도록 하여, 검토자가 산문을 읽지 않고도 생성된 것과 비인가 변경을 구분할 수 있게 한다.

### 4.2 탐지 계층

1. **지속적(ArgoCD):** `argocd_app_info{sync_status,health_status}`를 내보내고 [S2], Application이 조정 주기 몇 번보다 오래 `Synced`가 아니면 알림을 보낸다. 메트릭 스택이 필요하다([모니터링 커버리지](monitoring-alerting-coverage-ko.md) T1 참고). **구현됨(#14, D-ALERT-36):** `ArgoCDAppOutOfSync`(30분 동안 `Synced` 아님)와 `ArgoCDAppUnhealthy`(15분 동안 `Degraded`/`Missing`/`Unknown`), 둘 다 warning이며 이름 지정 없이 모든 Application에 적용된다([모니터링 커버리지](monitoring-alerting-coverage-ko.md#argocd-application-경보-2026-12-21-14), [런북](runbooks/gitops-state-recovery-ko.md)). 30분이 넘는 승인된 break-glass 일시 중지는 설계상 경보를 발생시키며, application controller가 다운되면 시리즈가 사라져 `ScrapeTargetDown`만 덮는다. `beluga-platform` 동기화 뒤 적재되며 발생은 검증되지 않았다.
2. **이벤트 기록:** ArgoCD notifications(sync 상태 변경 시 트리거)를 로그나 채널로 보내, 복구된 드리프트가 기록을 남기게 한다(G1). 서비스/채널은 **Owner decision** 이다.
3. **예약 스냅샷:** 읽기 전용 RBAC를 가진 스케줄러(클러스터 내 CronJob 또는 운영자 호스트)에서 `drift-live --out`을 실행하고 JSON 산출물을 보관한다.
4. **고아 리소스 탐지:** AppProject에서 `orphanedResources: {warn: true}`를 활성화하고 [S3], 리포트에 "orphaned"를 포함한다(G3).
5. **커버리지 확장(작은 단계):** NetworkPolicy, Service 타입/포트, RoleBinding/ClusterRoleBinding subject, 선택한 ConfigMap 키(Secret 값은 절대 제외)를 `drift-live`에 추가한다. 오퍼레이터는 `VERSIONS.md` 고정값과 비교한다(G4, G8).

### 4.3 조정 및 break-glass

| 상황 | 절차 (**Proposed**) |
|---|---|
| 비인가 드리프트 발견 | 기본은 `selfHeal`이 되돌리는 것. 운영자가 `make drift-live`로 확인한 뒤 발견 사항을 기록 |
| 의도적인 긴급 라이브 변경 | 먼저 break-glass 기록(누가, 무엇을, 왜, 만료)을 열고, `beluga-root`, 이어서 해당 Application의 자동 sync를 일시 중지(`argocd app set <app> --sync-policy none`. `beluga-data`만 멈추면 `beluga-root`의 selfHeal이 하위 앱의 자동 sync를 되살린다. [네트워크 정책 런북](runbooks/database-network-policy-ko.md) 참고)하고, 변경한 뒤 **같은 변경을 Git에 커밋**하고, 해당 Application과 `beluga-root`의 sync를 다시 켜고 `drift-live`를 실행. **런북:** [`runbooks/gitops-break-glass-ko.md`](runbooks/gitops-break-glass-ko.md). 같은 효과의 `kubectl patch` 방식(`spec.syncPolicy.automated` 제거, merge 패치로 복원, 이어서 `kubectl-patch` 필드 매니저 제거)은 2026-12-20 라이브로 검증했고 `argocd app set` 방식은 검증하지 않았다(운영 호스트에 CLI 미설치) |
| 커밋만 하고 푸시하지 않은 수정 | 다음 sync에서 드리프트로 취급(알려진 실패, `mistakes-log.md:63`). 런북은 `drift-live`가 이미 요구하듯 `git ls-remote`가 기대 리비전과 같은지 확인 |
| 롤백 | Git에서 revert. ArgoCD는 자동 sync가 켜진 Application에서 `rollback` 명령을 허용하지 않는다 [S1] |

### 4.4 증적 보존

예약된 JSON 리포트와 break-glass 기록을 모두 소유자가 정한 기간 동안 CI 산출물이나 운영 저장소에 보관한다. 스키마는 이미 결정적이다. 보존 규칙은 데이터 라이프사이클 및 릴리스 증적 관행과 연결한다. 기간: **Owner decision**.

### 4.5 릴리스 사전 점검

**구현됨(#39 T7 슬라이스):** `make release-preflight RELEASE_REV=<40자 hex SHA> [PREFLIGHT_OUT=<dir>]`
([`scripts/release/preflight.py`](../scripts/release/preflight.py)). `RELEASE_REV`는 클러스터가 동기화되어 있어야 하는
커밋이며, 검증하는 트리도 정확히 그 커밋이다.

**언제, 어느 SHA로 실행하는가.** Application은 `targetRevision: HEAD`를 추적하고
([`beluga-data.yaml:10`](../gitops/apps/beluga-data.yaml#L10)), `drift-live`는 기대와 다른 동기화 리비전을 비인가 `sync`
발견 사항으로 보고한다. 프로모션 전에는 클러스터가 아직 이전 커밋에 있으므로 릴리스 SHA로 실행하면 절대 통과할 수 없다. 따라서:

- **프로모션 전:** 현재 배포/동기화된 SHA(Application이 `status.sync.revision`에 보고하는 리비전)의 깨끗한 체크아웃에서
  실행한다. 통과하면 클러스터가 지금 시점의 Git과 일치한다는 뜻이므로, 프로모션이 기존 드리프트에서 출발하거나 그것을 가리지 않는다.
- **프로모션 후, ArgoCD 동기화가 끝난 뒤:** 릴리스 SHA로 실행한다. 통과하면 릴리스가 반영되었고 그로부터 드리프트가 없다는 뜻이다.

단계(처음 실패한 단계에서 fail closed로 멈춘다):

1. `RELEASE_REV`는 전체 40자 소문자 hex SHA여야 한다(접두사, ref 이름 불가). 아니면 종료 코드 2.
2. `KUBECONFIG`가 설정되어 있고 비어 있지 않아야 한다. 아니면 종료 코드 2. 공유 `~/.kube/config`의 current-context는 수시로
   바뀌므로(AGENTS.md) 클러스터를 명시해야 한다.
3. 작업 트리가 깨끗하고(추적되지 않는 파일 포함) `HEAD`가 `RELEASE_REV`와 같아야 한다. 아니면 종료 코드 2. 정적 게이트와 drift
   검사의 차트 렌더가 정확히 그 트리에서 실행되게 하기 위함이다(4단계 뒤에 다시 확인).
4. `make validate`. 0이 아니면 종료 코드 1("static gates failed")이며 drift 검사는 실행하지 않는다.
5. 로컬 kubeconfig 읽기만으로 클러스터 식별 정보를 얻는다(`kubectl config current-context`,
   `kubectl config view --minify -o jsonpath={.clusters[0].cluster.server}`. drift 스크립트처럼 `$KUBECTL`을 따른다). 읽을 수
   없거나 비어 있으면 종료 코드 2.
6. `check-live-drift.py --expect-revision RELEASE_REV --out <PREFLIGHT_OUT>/drift-<sha12>-<UTC 타임스탬프>.json`.
   `--skip-if-unreachable`은 절대 넘기지 않으며 래퍼는 추가 인자를 받지 않는다. drift 종료 코드 1이고 읽을 수 있는 보고서가
   `unauthorized > 0`이면 종료 코드 1(비인가 드리프트). 종료 코드 1인데 읽을 수 있는 보고서가 없거나 보고서가 `unauthorized: 0`이면
   종료 코드 2(드리프트 판정 아님). 2 또는 그 밖의 0이 아닌 값은 종료 코드 2(클러스터/리비전 검증 불가, 사전 점검 통과 아님).
7. 보고서가 `untracked_checked: true`, `RELEASE_REV`, `unauthorized: 0`을 담아야 한다. 아니면 종료 코드 2.
8. [`certificate_check.py`](../scripts/release/certificate_check.py)(#47, `kubectl get`만 사용. 범위는
   [인증서 수명주기](certificate-lifecycle-ko.md) 3.3): 인증서 또는 CA 신뢰 문제는 종료 코드 1, 그 밖의 0이 아닌 결과는 종료
   코드 2. 통과하면 `PREFLIGHT PASS <sha>`와 증적·메타 경로를 출력하고 종료 코드 0.

6단계가 실행된 뒤에는 drift 보고서 옆에 사이드카 `<evidence>.meta.json`을 쓰고 출력한다: `release_rev`, `kubeconfig`,
`context`, `server`, UTC 타임스탬프(시작, drift 시작, 종료), validate 결과, drift 종료 코드, `certificate_check_exit`(8단계를 실행하지 않았으면 null), 사전 점검 종료 코드와 결과. 기본 증적
디렉터리 `dist/preflight/`는 gitignore 대상이다(`dist/`). 보존은 여전히 수동이다(4.4). `make`를 거치면 모든 실패가 make의 종료
코드 2가 되며, 스크립트 자체의 코드는 출력된다(`PREFLIGHT FAIL (exit N)`). 금지된 변경 규칙은 정적 게이트에 두고, 라이브에만
존재하는 속성이 있을 때만 규칙을 추가한다. 첫 규칙이 `syncpolicy`(2.2), 즉 Application의 automated prune/selfHeal 비활성화이다.
오프라인 테스트: `tests/test_release_preflight.py`(`make validate`에 포함). 여기서는 **not verified live** 이다.

---

## 5. 검증 및 테스트 아이디어

| 테스트 | 인수 신호 |
|---|---|
| 이미지 드리프트: 랩에서 `selfHeal`을 일시 중지하고 Deployment 이미지를 수동으로 설정 | `drift-live`가 `image` 발견 사항과 함께 종료 코드 1. 복구하면 사라짐 |
| 비인가 NetworkPolicy 수정 | 커버리지를 확장한 뒤에는 `unauthorized` 발견. 그 전에는 누락된 커버리지를 이 테스트의 예상 실패로 문서화 |
| 고아 리소스: Service를 수동으로 생성 | AppProject 경고가 나타나고 [S3] 보고됨 |
| 복구된 드리프트 기록 | `selfHeal`이 수동 수정을 되돌린 뒤 이벤트/알림이 존재함 |
| break-glass 모의 실행 | 기록, 일시 중지, 변경, 커밋, 재개, 깨끗한 `drift-live` |
| 리포트 결정성 | 변경 없는 클러스터에서 두 번 실행하면 타임스탬프 필드를 제외하고 바이트 단위로 같은 JSON(기존 스키마 확인) |

---

## 6. 남은 소유자 결정

| # | 결정 | 권고 (근거) |
|---|---|---|
| D1 | 강제 모드: 알림만 vs `selfHeal`(현재) | `selfHeal`은 켜 두고, 복구가 조용히 일어나지 않도록 알림과 기록을 추가(G1) |
| D2 | break-glass: 승인 가능한 사람, 최대 기간 | 소유자 단독 승인, 짧은 만료, 이후 Git 커밋 필수 |
| D3 | 스케줄러 위치(클러스터 내 CronJob vs 운영자 호스트) | 최소 ServiceAccount를 가진 클러스터 내 읽기 전용 CronJob. 랩 CI는 클러스터에 도달할 수 없음(미검증) |
| D4 | 드리프트 증적 보존 기간 | 릴리스 증적 보존 기간에 맞춤 |
| D5 | 알림 채널 | 소유자 입력 필요(L3) |
| D6 | 오퍼레이터/부트스트랩 컴포넌트를 드리프트 검사 대상으로 편입 | `VERSIONS.md`와의 고정값 비교부터(G8) |

---

## 7. 후속 구현 작업 (순서대로, 작게)

| # | 작업 | 인수 테스트 아이디어 |
|---|---|---|
| T1 | `check-live-drift.py`에서 문서화된 예외 목록에 대해 `expected`를 내보낸다. **상태: 부분 구현(#39 슬라이스):** 컨트롤러 ownerReference 또는 Argo 추적 소유자가 있는 추적되지 않는 Service/NetworkPolicy/Role/RoleBinding에 `expected`를 내보낸다. 파생 Secret, Certificate 등 다른 문서화된 예외는 아직 아니다 | 파생 Secret 픽스처를 쓰는 단위 테스트(미완). 컨트롤러 소유 및 Argo 추적 소유자 픽스처는 `tests/test_live_drift.py`에 있다 |
| T2 | 읽기 전용 RBAC로 `drift-live --out`을 예약 실행한다 | 타임스탬프가 있는 리포트 두 개가 존재 |
| T3 | `orphanedResources.warn`을 활성화하고 이를 드러낸다 | 수동으로 만든 Service가 리포트에 나타남 |
| T4 | sync 상태 변경 시 ArgoCD notification | 수동 수정이 알림 기록을 남김 |
| T5 | 커버리지 확장: NetworkPolicy, Service, RoleBinding. **상태: 부분 구현(#39 슬라이스):** Argo 추적 리소스가 있는 네임스페이스의 추적되지 않는 Service/NetworkPolicy/Role/RoleBinding 존재 검사와 검토된 부트스트랩 기준선 `scripts/ops/drift-untracked-baseline.yaml`. 내용 비교(Service 타입/포트, 정책 규칙, 바인딩 subject)와 ClusterRoleBinding은 아직 아니다 | 종류별 단위 테스트가 `tests/test_live_drift.py`에 있다(오프라인). 라이브 실행에서 비인가 0은 여기서 **not verified live** |
| T6 | break-glass 런북(문서화된 ArgoCD 일시 중지 명령을 확인한 후). **상태: 구현됨(#39 슬라이스):** 기록 양식과 검증된 `kubectl` 일시 중지/복원/필드 매니저 명령을 담은 [`runbooks/gitops-break-glass-ko.md`](runbooks/gitops-break-glass-ko.md). 승인자/기간은 여전히 D2(**Proposed** 기본값 명시) | 런북에 모의 실행 기록(라이브 클러스터, 2026-12-20: 일시 중지, Git 밖 변경이 240초 유지, 복원이 되돌림, `drift-live` PASS). 실행하지 않음: Git 커밋 단계, `beluga-data`, `argocd app set` |
| T7 | 릴리스 사전 점검 래퍼(`validate` + `drift-live`, 그리고 #47의 인증서 검사). **상태: 구현됨(#39 슬라이스):** `make release-preflight RELEASE_REV=<sha>`(4.5: 프로모션 전에는 배포된 SHA, 프로모션과 동기화 후에는 릴리스 SHA. `KUBECONFIG` 필수, 클러스터 식별 정보를 `.meta.json` 사이드카에 기록)와 `drift-live`의 라이브 전용 `syncpolicy` 규칙 | 종료 코드 1/2에서 실패: `tests/test_release_preflight.py`가 오프라인으로 검증(가짜 git/validate/drift). 라이브 실행은 여기서 **not verified live** |

---

## 출처

모두 2026-10-07에 접근했다.

| ID | 출처 |
|---|---|
| S1 | ArgoCD automated sync policy: https://argo-cd.readthedocs.io/en/stable/user-guide/auto_sync/ |
| S2 | ArgoCD metrics (`argocd_app_info`): https://argo-cd.readthedocs.io/en/stable/operator-manual/metrics/ |
| S3 | ArgoCD orphaned resources monitoring: https://argo-cd.readthedocs.io/en/stable/user-guide/orphaned-resources/ |
| S4 | ArgoCD diffing customization (`ignoreDifferences`): https://argo-cd.readthedocs.io/en/stable/user-guide/diffing/ |
