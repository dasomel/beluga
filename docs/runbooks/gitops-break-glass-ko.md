# GitOps break-glass (의도적 라이브 변경을 위한 ArgoCD 자동 동기화 일시 중지)

[English](gitops-break-glass.md) | 한국어

[이슈 #39](https://github.com/dasomel/beluga/issues/39), [GitOps 드리프트 제어](../gitops-drift-control-ko.md)(4.3절, 7절)의
T6 작업. **상태: 2026-12-20 Vagrant 랩(main `765442d9`)에서 절차를 모의 실행했다. 일시 중지, Git 밖 변경, 복원, 필드 매니저
정리, `make drift-live`를 관찰했다([모의 실행 증거](#모의-실행-증거-2026-12-20) 참고). 변경의 Git 커밋, `beluga-data`,
`argocd` CLI 방식은 실행하지 않았다.** break-glass를 누가 승인하고 얼마나 유지할 수 있는지는 그 문서의 소유자 결정 D2이며,
아래 값은 **Proposed**(제안)로 표시한다.

## 언제 쓰나

정상 경로(커밋, 리뷰, 머지, ArgoCD 동기화)를 기다릴 수 없는 **의도적인 긴급 라이브 변경**에만 쓴다. 예를 들어 동기화 자체가
막혔거나, 커밋이 리뷰되는 동안 라이브 수정이 유지되어야 하는 경우다.

비인가 드리프트에 대한 대응이 **아니다**. 그 경우 기본은 그대로다: `selfHeal`(`gitops/apps/`의 모든 Application에서 켜짐)이
변경을 되돌리고, 운영자는 `make drift-live`로 확인한 뒤 발견 사항을 기록한다([드리프트 제어](../gitops-drift-control-ko.md) 4.3).
롤백은 일시 중지가 아니라 `git revert`다: ArgoCD는 자동 동기화가 켜진 Application에 `rollback` 명령을 허용하지 않는다.

## 사전 조건

- `AGENTS.md`가 요구하는 격리된 kubeconfig. 다른 세션이 current-context를 바꾸는 공유 `~/.kube/config`는 절대 쓰지 않는다:

  ```bash
  kubectl --kubeconfig .kube/config config view --minify --flatten > /tmp/beluga-kubeconfig.yaml
  export KUBECONFIG=/tmp/beluga-kubeconfig.yaml
  ```

  (Colima에서는 저장소 로컬 파일이 클러스터를 가리키지 않는다: [colima-single-node](../colima-single-node-ko.md) 참고.)
- `argocd`의 `applications.argoproj.io`를 `patch`할 RBAC.
- 일시 중지 **전에** 연 break-glass 기록(다음 절).
- 시작 전에 `make drift-live`가 통과해야 이후 발견 사항이 이번 작업의 것임을 알 수 있다.

## break-glass 기록

일시 중지 전에 열고 복원 후에 닫는다. 후속 PR 본문에, PR이 생기기 전에는 이슈에 둔다(**Proposed**). 기록 보존 기간은 아직 어떤 소유자
결정에도 배정되지 않았다: D4는 드리프트 증적 보존 기간만 다루며, [드리프트 제어](../gitops-drift-control-ko.md) 4.4는 기록을 그 증적과
함께 보관하자고 제안한다(**Proposed**).

| 항목 | 내용 |
|---|---|
| 누가 | 운영자와 승인자 |
| 무엇을 | 정확한 라이브 변경(리소스, 네임스페이스, 필드, 명령) |
| 왜 | 정상 경로를 쓸 수 없게 만든 장애나 장애물 |
| 시작 | 일시 중지한 UTC 시각 |
| 만료 | 수정 상태와 관계없이 동기화를 복원해야 하는 UTC 시각 |
| 대상 Application | `beluga-platform` 또는 `beluga-data`(그리고 항상 함께 멈추는 `beluga-root`) |
| Git 후속 PR | 같은 변경을 커밋한 PR 링크 |
| 복원 시각 | 두 Application 모두 자동 동기화가 돌아온 UTC 시각과 `make drift-live` 결과 |

D2의 **Proposed** 기본값(소유자 결정, 미정): 소유자 단독 승인, 기록에 구체적인 시각으로 적는 짧은 만료, 이후 같은 변경의 Git 커밋
필수.

## 절차

2026-12-20 모의 실행에서 `<app>` = `beluga-platform`으로 실행한 것: 1단계(`kubectl` 방식, `beluga-root` 다음
`beluga-platform`), 2단계, 3단계(ConfigMap `iam/opa-config`에 주석 줄 추가, 재시작 없음), 5단계, 6단계, 7단계(Application마다 한 번씩
정리), 8단계의 `make drift-live`. 실행하지 않은 것: 1단계의 `argocd app set` 방식과 `/operation` 정리, 2단계의 리컨실 한 주기 후 재확인을
별도 명령으로, 4단계, 3단계의 `rollout restart`, 8단계의 `git fetch origin`과 `make release-preflight`. `beluga-data`도 같은 Application
스키마라 같은 방식으로 동작하지만 실행하지 않았다.

### 1. 일시 중지, 부모 먼저

`beluga-root`는 커밋된 하위 Application을 다시 적용한다. 하위 앱만 멈추면 그 `selfHeal`이 Git에서 하위 앱의 자동 동기화를
되살린다. 부모를 먼저 멈춘다:

```bash
kubectl -n argocd patch application beluga-root --type json -p '[{"op":"remove","path":"/spec/syncPolicy/automated"}]'
kubectl -n argocd patch application <app>       --type json -p '[{"op":"remove","path":"/spec/syncPolicy/automated"}]'
```

네트워크 정책 런북의 `argocd` CLI 방식 `argocd app set <app> --sync-policy none`(역시 부모 먼저)도 대안이지만, 운영 호스트에 CLI가
설치되어 있지 않아 **실행하지 않았다**. 검증된 것은 위의 `kubectl` 방식이다.

`automated`를 지워도 이미 진행 중인 동기화는 취소되지 않는다. 진행 중이면 [argocd 네트워크 정책 런북](argocd-network-policy-ko.md)처럼
지운다(`kubectl -n argocd patch application <name> --type json -p '[{"op":"remove","path":"/operation"}]' || true`). 모의 실행에서는
필요 없었고 실행하지 않았다.

### 2. 일시 중지 확인

```bash
kubectl -n argocd get application beluga-root <app> \
  -o jsonpath='{range .items[*]}{.metadata.name} {.spec.syncPolicy.automated}{"\n"}{end}'
```

각 이름 뒤에 아무것도 없어야 한다. 시작 시각을 기록에 적는다.

리컨실 한 주기(120초 + 최대 60초 지터, 약 3분) 뒤에 같은 명령을 다시 실행한다: 일시 중지할 때 이미 진행 중이던 동기화가 커밋된
`automated` 블록을 다시 적용할 수 있다. 다시 생겼으면 대기 중인 작업을 지우고(1단계) 다시 일시 중지한다. (모의 실행에서는 별도 명령으로
재확인하지 않았다. Git 밖 변경은 240초 뒤에도 남아 있었다.)

### 3. 변경

라이브 변경을 적용한다. ConfigMap만 바꾸면 아무것도 재시작되지 않는다: 그것을 읽는 Deployment에 `kubectl rollout restart`를
실행한다(`AGENTS.md`).

### 4. 같은 변경을 Git에 커밋 (실행하지 않음)

같은 변경을 브랜치에 커밋하고 PR을 열어 기록에 링크한다. Application은 `https://github.com/dasomel/beluga.git`의
`targetRevision: HEAD`를 추적하므로, 그때까지 수정이 **머지되고 푸시되지** 않았다면 동기화 복원이 라이브 변경을 되돌린다.
5단계 전에 `git ls-remote origin main`이 가리키는 커밋이 수정을 담은 커밋을 포함하는지, ArgoCD가 그것을 보는지(새로 고침 후
`kubectl -n argocd get application <app> -o jsonpath='{.status.sync.revision}'`) 확인한다. `AGENTS.md`의 머지 게이트는 그대로
적용된다(독립 리뷰. 관리자 머지는 PR 본문에 사유가 필요하다).

### 5. 복원, 하위 앱 먼저, 이어서 부모

```bash
kubectl -n argocd patch application <app>       --type merge -p '{"spec":{"syncPolicy":{"automated":{"prune":true,"selfHeal":true}}}}'
kubectl -n argocd patch application beluga-root --type merge -p '{"spec":{"syncPolicy":{"automated":{"prune":true,"selfHeal":true}}}}'
```

커밋된 값과 같다(`gitops/apps/`의 모든 파일에서 `prune: true`, `selfHeal: true`).

### 6. Synced/Healthy 대기

```bash
kubectl -n argocd get applications.argoproj.io \
  -o custom-columns=N:.metadata.name,S:.status.sync.status,H:.status.health.status,A:.spec.syncPolicy.automated
```

세 Application 모두 `Synced`, `Healthy`, `map[prune:true selfHeal:true]`여야 한다. 모의 실행에서는 약 20초 걸렸다.

### 7. `kubectl-patch` 필드 매니저 제거

패치는 각 Application의 `metadata.managedFields`에 `spec.syncPolicy.automated`를 소유하는 `kubectl-patch/Update` 항목을 남긴다.
ArgoCD는 이를 지우지 않는다. 매니저를 인덱스와 함께 나열한다:

```bash
for a in beluga-root <app>; do
  echo "== $a generation=$(kubectl -n argocd get application "$a" -o jsonpath='{.metadata.generation}')"
  kubectl -n argocd get application "$a" \
    -o jsonpath='{range .metadata.managedFields[*]}{.manager}/{.operation}{"\n"}{end}' | nl -v0
done
```

그 항목만 Application마다 한 번씩, 나열에서 얻은 **각자의** 인덱스로 지운다(모의 실행: `beluga-root` 3, `beluga-platform` 1).
`test` 연산은 인덱스가 더 이상 `kubectl-patch`를 가리키지 않으면(예: 그사이 목록이 바뀐 경우) 패치를 실패시킨다. 그때는 다시 나열하고
재시도한다:

```bash
IDX_ROOT=<beluga-root에서 kubectl-patch에 출력된 인덱스>
kubectl -n argocd patch application beluga-root --type json -p "[
  {\"op\":\"test\",\"path\":\"/metadata/managedFields/${IDX_ROOT}/manager\",\"value\":\"kubectl-patch\"},
  {\"op\":\"remove\",\"path\":\"/metadata/managedFields/${IDX_ROOT}\"}]"

IDX_APP=<<app>에서 kubectl-patch에 출력된 인덱스>
kubectl -n argocd patch application <app> --type json -p "[
  {\"op\":\"test\",\"path\":\"/metadata/managedFields/${IDX_APP}/manager\",\"value\":\"kubectl-patch\"},
  {\"op\":\"remove\",\"path\":\"/metadata/managedFields/${IDX_APP}\"}]"
```

다시 나열해 `kubectl-patch`가 사라지고 `metadata.generation`이 그대로인지 확인한다(managedFields는 spec이 아니라 메타데이터다).
다른 매니저는 건드리지 않는다. `beluga-root`의 `kubectl-client-side-apply/Update`는 부트스트랩 `kubectl apply`에서 온 기존 항목이다.
3단계에서 바꾼 리소스의 매니저도 나열한다: 모의 실행에서 ConfigMap에는 이후 `argocd-controller/Apply`만 남았지만, Argo가 소유하지
않는 필드의 `kubectl-*` 매니저는 `selfHeal` 뒤에도 남으므로 같은 방식으로 해제해야 한다.

### 8. 검증과 기록 종료

```bash
git fetch origin                      # drift-live 기본 리비전은 origin/main이며 git ls-remote와 같아야 한다
make drift-live                       # RESULT: PASS, unauthorized 0 이어야 한다
```

break-glass가 릴리스 전후에 걸리면 `make release-preflight RELEASE_REV=<40자 hex sha>`도 실행한다. `HEAD`가 정확히 `RELEASE_REV`인
깨끗한 체크아웃이 필요하며, SHA는 [드리프트 제어](../gitops-drift-control-ko.md) 4.5를 따른다: 프로모션 전에는 현재 배포/동기화된 SHA,
프로모션과 ArgoCD 동기화 후에는 릴리스 SHA.
복원 시각과 결과를 기록에 적는다.

## 일시 중지 중의 신호

일시 중지는 `make drift-live`에 드러나므로 잊어버린 일시 중지를 잡을 수 있지만, 누군가 점검을 실행할 때만이다: 주기 실행은 없다
([드리프트 제어](../gitops-drift-control-ko.md) 7절 T2가 열려 있음). 일시 중지 중 `make drift-live`의 보고(모의 실행, 04:16:33Z):

```text
UNAUTHORIZED resource: Application/argocd/beluga-platform (app beluga-root) - OutOfSync ...
UNAUTHORIZED resource: Application/argocd/beluga-root (app beluga-root) - OutOfSync ...
UNAUTHORIZED sync: Application/beluga-root - sync status is 'OutOfSync', expected 'Synced'
UNAUTHORIZED syncpolicy: Application/beluga-platform - live syncPolicy.automated is absent, Git declares prune/selfHeal true ...
UNAUTHORIZED syncpolicy: Application/beluga-root - live syncPolicy.automated is absent, Git declares prune/selfHeal true ...
RESULT: FAIL (unauthorized drift)
```

`syncpolicy` 발견 사항은 [드리프트 제어](../gitops-drift-control-ko.md) 2.2의 규칙에서 나온다. 릴리스 사전 점검은 비인가 발견
사항이 하나라도 있으면 실패하므로 일시 중지 중에는 통과할 수 없다(규칙상. 모의 실행에서 사전 점검은 실행하지 않았다). Git 밖 변경
뒤에는 하위 앱 자체도 `OutOfSync`를 보고했다(`kubectl -n argocd get application beluga-platform -o jsonpath='sync={.status.sync.status}'`로
읽음. Team Lead 명령 기록이며 tee한 로그에는 없음).

## 중단

break-glass를 포기하려면 즉시 동기화를 복원한다(5~8단계). 그러면 `selfHeal`이 한 번의 리컨실 안에 **Argo가 추적하는 리소스의
매니페스트에 선언된 필드**에 대한 커밋되지 않은 라이브 변경을 Git 상태로 되돌린다: 그런 종류의 긴급 수정이 머지·푸시되지 않았다면
사라진다. 수정을 유지해야 한다면 먼저 머지하거나, 장애가 다시 나타나는 것을 받아들인다.

`selfHeal`이 모든 것을 되돌리지는 **않는다**. 다음은 복원 뒤에도 남으므로 손으로 되돌려야 한다:

- 어떤 Application도 추적하지 않는, 손으로 만든 객체(예: 추가 Service, RoleBinding, ConfigMap);
- 오퍼레이터가 관리하거나 부트스트랩이 설치한 워크로드와 객체의 변경(GitOps 밖, [드리프트 제어](../gitops-drift-control-ko.md)
  G8 참고);
- Argo가 소유하거나 비교하지 않는, 추적 리소스의 필드(다른 필드 매니저가 소유한 필드, `ignoreDifferences` 대상 필드).

그다음 `make drift-live`로 확인한다(`git fetch origin` 후). 추적되지 않는 객체는 Argo 추적 리소스가 있는 네임스페이스의 Service,
NetworkPolicy, Role, RoleBinding에 대해서만 보고한다. 그 밖의 잔여물(ConfigMap/Secret 내용, 다른 종류, 클러스터 범위 객체, 다른
네임스페이스)은 기록의 "무엇을"과 대조해 손으로 확인해야 한다.

## 함정

- **하위 앱만 멈춤:** `beluga-root`가 커밋된 하위 Application을 다시 적용해 자동 동기화를 되살린다. 항상 부모를 먼저 멈추고
  마지막에 복원한다. 같은 root `selfHeal`이 2026-11-04 프로필 마이그레이션에서 하위 앱 드리프트를 되돌렸다
  ([mistakes-log](../mistakes-log.md#L42)).
- **커밋했지만 푸시(또는 머지)하지 않음:** ArgoCD는 원격을 따르므로 로컬 커밋은 다른 라이브 수정처럼 오류 없이 되돌려진다
  ([mistakes-log](../mistakes-log.md#L85)). 복원 전에 `git ls-remote origin main`을 확인한다.
- **ConfigMap만 바꾼 변경**은 파드를 재시작하지 않는다. 읽는 쪽에 `kubectl rollout restart`를 실행한다(`AGENTS.md`).
- **필드 매니저가 남음:** `kubectl-patch`와 그 밖의 `kubectl-*` 매니저는 Argo가 소유하지 않는 필드에서 `selfHeal` 뒤에도
  `managedFields`에 남는다. 해제한다(7단계).
- **잘못된 클러스터:** 공유 `~/.kube/config`로 패치하면 다른 클러스터의 ArgoCD를 멈출 수 있다. 모든 명령에 격리된 `KUBECONFIG`를 쓴다.

## 모의 실행 증거 (2026-12-20)

**등급: 라이브 클러스터**(Vagrant 랩, main `765442d9`, Team Lead가 실행. 기록은 저장소 밖에 두고 여기서 요약한다). 게이트웨이/인증
확인이 아니며 실제 긴급 변경도 아니다.
출처는 둘이다: tee한 로그(시각, `drift-live` 출력, 카운터와 매니저 목록)와 Team Lead가 실행한 명령의 기록(일부는 로그에 tee하지
않음). 각 행에 어느 쪽인지 적었다. 리비전 `765442d9`도 명령 기록에서 왔다.

| 시각 (UTC) | 단계 | 관찰 |
|---|---|---|
| 04:16:33 | 기준 | ConfigMap `iam/opa-config` sha `54b51047a8df` |
| 04:16:33 | `beluga-root`, 이어서 `beluga-platform` 일시 중지(1단계) | 둘 다 `patched`, 둘 다 `spec.syncPolicy.automated` 비어 있음 |
| 04:16:33 | 일시 중지 중 `drift-live` | `RESULT: FAIL`: `syncpolicy` 2건, `sync` 1건(beluga-root OutOfSync), `resource` 2건(beluga-root 안의 Application 객체 OutOfSync) |
| 04:16:34 | Git 밖 변경 | 로그: `changed`. Team Lead 명령 기록(tee한 로그에는 없음): `kubectl -n iam patch cm opa-config --type merge`로 `config.yaml`에 주석 줄 `# break-glass drill #39` 추가, 출력 `configmap/opa-config patched`. 측정이 아닌 추론: OPA는 시작할 때만 설정을 읽으므로 의미상 동일하고 재시작이 필요 없다 |
| 04:16:34 ~ 04:20:44 | 240초 대기(리컨실 120초 + 지터 60초 초과) | 로그: `still-changed-count=1`, `sync=OutOfSync`. 상태 줄을 `beluga-platform`에서 읽었다는 것은 Team Lead 명령 기록(`kubectl -n argocd get application beluga-platform -o jsonpath='sync={.status.sync.status}'`)이며 tee한 로그에는 없음. 일시 중지가 유지됨 |
| 04:20:44 / 04:20:45 | `beluga-platform`, 이어서 `beluga-root` 복원(5단계) | 둘 다 `patched` |
| 04:21:05 | 복귀 확인(6단계) | 로그: `drill-marker-count=0`, sha 다시 `54b51047a8df`. `beluga-root`, `beluga-platform`, `beluga-data` `Synced`/`Healthy`, `map[prune:true selfHeal:true]` |
| 04:21:24 | 필드 매니저 정리(7단계) | `beluga-root` 인덱스 3(generation 721→721), `beluga-platform` 인덱스 1(828→828)의 `kubectl-patch/Update` 제거. `opa-config`에는 `argocd-controller/Apply`만 있음 |
| 04:22:00 | 복원 후 `drift-live`(8단계). 기본 리비전 `origin/main`, `--expect-revision` 없음(Team Lead 명령 기록, tee한 로그에는 없음) | `RESULT: PASS`. untracked 검사 11개 네임스페이스 객체 213개, expected 24, tolerated 38, unauthorized 0 |

**실행하지 않음:** 4단계(같은 변경의 커밋과 머지. 실제 변경이 없었다), `beluga-data` 일시 중지, `argocd app set` 방식, 진행 중인
`/operation` 정리, 일시 중지 중이나 이후의 `make release-preflight`, `rollout restart`가 필요한 변경.
