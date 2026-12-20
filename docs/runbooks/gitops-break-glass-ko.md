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

일시 중지 전에 열고 복원 후에 닫는다. 후속 PR 본문에, PR이 생기기 전에는 이슈에 둔다(**Proposed**. 기록 보존 기간은 소유자
결정 D4).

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

아래 명령은 4단계를 빼고 2026-12-20 모의 실행에서 실행했다. `<app>`은 대상 하위 앱이다(모의 실행에서는 `beluga-platform`.
`beluga-data`도 같은 Application 스키마라 같은 방식으로 동작하지만 실행하지 않았다).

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

### 3. 변경

라이브 변경을 적용한다. ConfigMap만 바꾸면 아무것도 재시작되지 않는다: 그것을 읽는 Deployment에 `kubectl rollout restart`를
실행한다(`AGENTS.md`).

### 4. 같은 변경을 Git에 커밋 (실행하지 않음)

같은 변경을 브랜치에 커밋하고 PR을 열어 기록에 링크한다. Application은 `https://github.com/dasomel/beluga.git`의
`targetRevision: HEAD`를 추적하므로, 그때까지 수정이 **머지되고 푸시되지** 않았다면 동기화 복원이 라이브 변경을 되돌린다.
5단계 전에 `git ls-remote origin main`이 수정을 담은 커밋을 가리키는지, ArgoCD가 그것을 보는지(새로 고침 후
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

그 항목만 지운다. `test` 연산은 인덱스가 더 이상 `kubectl-patch`를 가리키지 않으면(예: 그사이 목록이 바뀐 경우) 패치를 실패시킨다.
그때는 다시 나열하고 재시도한다:

```bash
IDX=<kubectl-patch에 출력된 인덱스>
kubectl -n argocd patch application <name> --type json -p "[
  {\"op\":\"test\",\"path\":\"/metadata/managedFields/${IDX}/manager\",\"value\":\"kubectl-patch\"},
  {\"op\":\"remove\",\"path\":\"/metadata/managedFields/${IDX}\"}]"
```

다시 나열해 `kubectl-patch`가 사라지고 `metadata.generation`이 그대로인지 확인한다(managedFields는 spec이 아니라 메타데이터다).
다른 매니저는 건드리지 않는다. `beluga-root`의 `kubectl-client-side-apply/Update`는 부트스트랩 `kubectl apply`에서 온 기존 항목이다.
3단계에서 바꾼 리소스의 매니저도 나열한다: 모의 실행에서 ConfigMap에는 이후 `argocd-controller/Apply`만 남았지만, Argo가 소유하지
않는 필드의 `kubectl-*` 매니저는 `selfHeal` 뒤에도 남으므로 같은 방식으로 해제해야 한다.

### 8. 검증과 기록 종료

```bash
make drift-live                       # RESULT: PASS, unauthorized 0 이어야 한다
```

릴리스 후에는 배포된 커밋으로 사전 점검도 실행한다:
`make release-preflight RELEASE_REV=<배포된 40자 hex sha>`([드리프트 제어](../gitops-drift-control-ko.md) 4.5 참고).
복원 시각과 결과를 기록에 적는다.

## 일시 중지 중의 신호

일시 중지는 드러나므로 잊어버린 일시 중지도 잡힌다. 일시 중지 중 `make drift-live`의 보고(모의 실행, 04:16:33Z):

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
뒤에는 하위 앱 자체도 `OutOfSync`를 보고했다.

## 중단

break-glass를 포기하려면 즉시 동기화를 복원한다(5~8단계). 그러면 `selfHeal`이 한 번의 리컨실 안에 **커밋되지 않은 모든 라이브
변경**을 Git 상태로 되돌린다: 머지·푸시되지 않은 긴급 수정은 사라진다. 수정을 유지해야 한다면 먼저 머지하거나, 장애가 다시
나타나는 것을 받아들인다.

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

| 시각 (UTC) | 단계 | 관찰 |
|---|---|---|
| 04:16:33 | 기준 | ConfigMap `iam/opa-config` sha `54b51047a8df` |
| 04:16:33 | `beluga-root`, 이어서 `beluga-platform` 일시 중지(1단계) | 둘 다 `patched`, 둘 다 `spec.syncPolicy.automated` 비어 있음 |
| 04:16:33 | 일시 중지 중 `drift-live` | `RESULT: FAIL`: `syncpolicy` 2건, `sync` 1건(beluga-root OutOfSync), `resource` 2건(beluga-root 안의 Application 객체 OutOfSync) |
| 04:16:34 | Git 밖 변경 | `kubectl -n iam patch cm opa-config --type merge`로 `config.yaml`에 주석 줄 `# break-glass drill #39` 추가(의미상 동일, 재시작 없음) |
| 04:16:34 ~ 04:20:44 | 240초 대기(리컨실 120초 + 지터 60초 초과) | 변경이 그대로 남고 `beluga-platform` `OutOfSync`: 일시 중지가 유지됨 |
| 04:20:44 / 04:20:45 | `beluga-platform`, 이어서 `beluga-root` 복원(5단계) | 둘 다 `patched` |
| 04:21:05 | 복귀 확인(6단계) | 표시 줄 사라짐, sha 다시 `54b51047a8df`. `beluga-root`, `beluga-platform`, `beluga-data` `Synced`/`Healthy`, `map[prune:true selfHeal:true]` |
| 04:21:24 | 필드 매니저 정리(7단계) | `beluga-root` 인덱스 3(generation 721→721), `beluga-platform` 인덱스 1(828→828)의 `kubectl-patch/Update` 제거. `opa-config`에는 `argocd-controller/Apply`만 있음 |
| 04:22:00 | 복원 후 `drift-live`(8단계), 기본 리비전 `origin/main` | `RESULT: PASS`. untracked 검사 11개 네임스페이스 객체 213개, expected 24, tolerated 38, unauthorized 0 |

**실행하지 않음:** 4단계(같은 변경의 커밋과 머지. 실제 변경이 없었다), `beluga-data` 일시 중지, `argocd app set` 방식, 진행 중인
`/operation` 정리, 일시 중지 중이나 이후의 `make release-preflight`, `rollout restart`가 필요한 변경.
