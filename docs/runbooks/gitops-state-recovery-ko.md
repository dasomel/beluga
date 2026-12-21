# GitOps 상태 복구 (kubeconfig, ArgoCD, 자격 증명)

[English](gitops-state-recovery.md) | 한국어

[이슈 #32](https://github.com/dasomel/beluga/issues/32) 복구 시나리오의 일부이며, 결과는
[dr-exercise-log-ko](../dr-exercise-log-ko.md)에 기록한다. **상태: 스크립트, 차트, 2026-12-19 읽기 전용 라이브 조회를 근거로 작성했다.
GitOps 상태 손실은 실행한 적이 없다.** 증거가 있는 경로는 빈 클러스터에서의 부트스트랩 하나뿐이며, 2026-12-18/19 전체 플랫폼
재구축에서 두 번 실행했다. 각 단계는 관찰한 것인지 절차일 뿐인지 밝힌다.

## 상태가 있는 곳

| 상태 | 위치 | Git에 있나? | 클러스터를 잃어도 남나? |
|---|---|---|---|
| 원하는 상태(차트, values, Application) | 이 저장소; ArgoCD는 `https://github.com/dasomel/beluga.git`를 읽음(`gitops/apps/*.yaml`) | 예 | 예, GitHub와 작업 사본이 남으면 |
| ArgoCD와 Application 셋(`beluga-root`, `beluga-platform`, `beluga-data`, 모두 `selfHeal: true`) | `argocd` 네임스페이스, `scripts/gitops/01-argocd-bootstrap.sh`가 만듦 | Application은 예, 설치는 스크립트 | 스크립트로 재구성 |
| 플랫폼 자격 증명 | `platform-system`의 Secret `beluga-credentials`(2026-12-19에 키 47개: 비밀번호, 클라이언트 시크릿, S3 키, 서명 키)와 거기서 파생된 Secret | **아니오** | **아니오** |
| 호스트 kubeconfig | 작업 사본의 `.kube/config`(gitignore), `scripts/kubeconfig.sh`가 `master-1`의 k3s admin kubeconfig로 작성 | 아니오 | 클러스터에서 다시 생성 |
| 영속 데이터 | 한 호스트의 VM 디스크에 있는 `local-path` 볼륨 | 아니오 | **아니오**; PostgreSQL 백업의 노드 밖 사본은 같은 클러스터의 다른 노드에 있으므로 클러스터나 호스트를 잃으면 함께 사라진다 |

2026-12-19 라이브: `beluga-root`, `beluga-platform`, `beluga-data`는 `Synced`, `Healthy`였다.

## 시나리오

| # | 장애 | 상태 |
|---|---|---|
| A | 호스트가 `.kube/config`를 잃음(클러스터 정상) | 절차; 실행하지 않음 |
| B | ArgoCD나 Application이 삭제되거나 망가짐(클러스터 정상) | 절차; 빈 클러스터에서의 부트스트랩은 2026-12-18/19 재구축에서 두 번 실행, 살아 있는 클러스터에서의 재실행은 실행하지 않음 |
| C | Secret `beluga-credentials`를 잃음(클러스터 정상) | **실행하지 않음**; 즉흥으로 하지 않는다 |
| D | 클러스터 전체나 호스트를 잃음 | Git에서 재구축은 가능(2026-12-18/19 관찰); 호스트 밖에 복사된 것이 없어 **모든 데이터와 자격 증명을 잃는다** |

## 증상과 경보

vmalert 규칙 두 개(D-ALERT-36, [모니터링 커버리지](../monitoring-alerting-coverage-ko.md))가 `argocd_app_info`(job
`argocd-application-controller`)로 모든 ArgoCD Application을 이름 지정 없이 감시하므로 Kakao Application도 포함된다. 둘 다
`warning`이며 이 절로 연결된다(경보의 `runbook_url`은 영문판의 `#symptoms-and-alerts` 절).

| 경보 | 발생 조건 | 첫 해석 |
|---|---|---|
| `ArgoCDAppOutOfSync` | Application이 30분 동안 `OutOfSync` 또는 `Unknown` | 클러스터가 Git과 다르거나 ArgoCD가 비교하지 못함 |
| `ArgoCDAppUnhealthy` | 헬스가 15분 동안 `Degraded`, `Missing`, `Unknown`(`Progressing`, `Suspended`는 제외) | Application의 리소스가 실패하거나 없음 |

먼저 읽기 전용으로 확인한다:

```bash
kubectl -n argocd get applications.argoproj.io
kubectl -n argocd get application <name> -o jsonpath='{.status.sync.status} {.status.health.status} {.status.operationState.phase}{"\n"}{.status.conditions}{"\n"}'
kubectl -n argocd get application <name> -o jsonpath='{range .status.resources[*]}{.health.status} {.kind}/{.namespace}/{.name}{"\n"}{end}' | grep -E '^(Degraded|Missing|Unknown|Progressing) '
make drift-live
```

- **승인된 break-glass 중에는 예상된 경보다.** 자동 동기화를 멈춘 동안([break-glass 런북](gitops-break-glass-ko.md))
  `beluga-root`는 라이브 자식 Application이 Git과 달라 `OutOfSync`이고, 대역 외 변경이 들어가면 멈춘 자식도 그렇다. 따라서
  30분이 넘는 일시 중지는 `ArgoCDAppOutOfSync`를 발생시키며 이는 예상된 것이다. break-glass 기록에 경보를 적고, 원하면 기록의
  만료까지 Alertmanager에서 silence한다. 그 런북 6단계(모든 Application `Synced`) 뒤 한 스크레이프 안에 해소된다. 열린
  break-glass 기록이 없다면 미승인 드리프트나 실패하는 동기화로 다룬다.
- **`Unknown` 동기화**는 ArgoCD가 비교하지 못했다는 뜻이다: `.status.conditions`에서 `ComparisonError`를 찾는다. 흔한 원인은
  클러스터 변경이 아니라 repo-server가 `https://github.com/dasomel/beluga.git`에 닿지 못하는 것(DNS나 egress)이다.
- **자동 동기화가 켜진 채 `OutOfSync`**면 동기화가 계속 실패하거나 재시도 중이다: `.status.operationState.message`를 읽는다.
- **`Degraded`/`Missing`**은 `.status.resources`의 리소스를 가리킨다. 해당 컴포넌트 경보(예: Flink, 인증서 경보)가 보통 더 자세하고
  critical 심각도를 갖는다. 동기화 뒤 `Missing`은 보통 적용 실패나 prune을 뜻한다.
- **ArgoCD 자체가 다운.** application controller가 돌지 않거나 스크레이프되지 않으면 `argocd_app_info` 시리즈가 사라져 **두 경보
  모두 발생할 수 없다**(의도적으로 `absent()` 규칙이 없다). 이를 덮는 것은 `ScrapeTargetDown`(`up{job="argocd-application-controller"} == 0`,
  10분)뿐이며, 아래 시나리오 B로 넘어간다.
- 삭제된 Application도 시리즈를 잃고 경보를 내지 않는다. `kubectl -n argocd get applications`를 `gitops/apps/`와 비교한다(시나리오 B).

증거: 정적 계약과 2026-12-21 라이브 시리즈 읽기 전용 조회(위 레이블; 직전 이틀 동안 발생했을 에피소드 없음). 경보가 실제로
발생하는 것은 보지 못했다.

## A. 호스트가 kubeconfig를 잃음

작업 사본에서 `bash scripts/kubeconfig.sh`를 실행한다: `vagrant ssh`로 `master-1`의 `/etc/rancher/k3s/k3s.yaml`을 가져와 노드 IP로
고치고 `.kube/config`(모드 600)를 쓴다. VM의 Vagrant 상태가 필요하며, 그것도 없다면 `master-1`의 파일을 다른 방법으로 복사한다.
Colima에서는 저장소 로컬 파일이 클러스터를 가리키지 않는다: [colima-single-node-ko](../colima-single-node-ko.md)를 본다. 그 뒤
`AGENTS.md`대로 격리한다(`kubectl --kubeconfig .kube/config config view --minify --flatten > /tmp/beluga-kubeconfig.yaml`).
실행하지 않았으며 스크립트가 문서화된 경로다.

## B. ArgoCD나 Application을 잃음, 클러스터 정상

먼저 아무것도 지우지 않는다. 남은 것을 읽는다:

```bash
kubectl -n argocd get pods,applications.argoproj.io
kubectl -n platform-system get secret beluga-credentials -o name     # 아직 있어야 한다
```

`scripts/up.sh`가 실행하는 방식대로 부트스트랩을 다시 실행한다: `vagrant ssh master-1 -c "sudo ENABLE_OPENMETADATA=<같은 값> TRINO_WORKER_ENABLED=<같은 값> bash /vagrant/scripts/gitops/01-argocd-bootstrap.sh"`.
두 변수가 프로파일과 루트 Application 경로를 고르므로 클러스터를 만들 때의 값을 넘긴다(`beluga-root`의 경로는 현재 `gitops/apps`);
값이 틀리면 다른 프로파일이 선택된다. 코드상 자격 증명은 `beluga-credentials`가 없을 때만 생성되고 `ensure_cred`는 없는 키만
추가하므로 기존 값은 다시 만들어지지 않는다. 다만 스크립트는 파생 Secret 전부(예: `seaweedfs-s3-credentials`)를
`--dry-run=client -o yaml | kubectl apply`로 `beluga-credentials`의 값을 가져와 다시 적용하고, ArgoCD 매니페스트도 `--force-conflicts`로
다시 적용한다. 값은 같아야 하지만 재적용은 일어난다. 그러면 ArgoCD가 모든 차트를 Git에서 조정하고 `selfHeal`이 수동 수정을 되돌린다.
미검증: 살아 있고 데이터가 있는 클러스터에서 스크립트 전체의 동작(빈 클러스터 실행만 관찰함). `tests/26`은 정적 증거일 뿐이며
(`KUBECONFIG=/dev/null`로 실행하고 부트스트랩 사전 렌더가 Application 렌더와 같은지만 본다) 재실행이 안전함을 보일 수 없다.
이후 `kubectl -n argocd get applications`로 확인한다.

## C. `beluga-credentials`를 잃음, 클러스터 정상

**부트스트랩을 실행해 "고치려" 하지 않는다.** 모든 키에 새 무작위 값을 만드는데(`openssl rand`), 옛 값에 의존하는 데이터는 옛 값을
그대로 갖는다. 차트에서 `beluga_admin`은 `initdb` 부트스트랩에서만 만들어지고(`managed.roles`에는 `shop_generator`뿐) CNPG가 이후 그 비밀번호를
조정하지 않으므로, 데이터베이스에는 옛 비밀번호가 남고 Secret과 워크로드는 새 값을 얻어 잠길 가능성이 크다(차트에서 추정, 관찰하지
않음). Keycloak은 클라이언트 시크릿을 자기 데이터베이스에 가진다(Keycloak Job이 다시 쓸 수 있다). SeaweedFS는 파드가 뜰 때 Secret에서
S3 identity를 렌더하므로, 낡은 키를 가진 클라이언트는 Secret과 파드가 맞을 때까지 실패한다. 플랫폼이 스스로 회복하는지는 **미검증**이다. 플랫폼 전체의 자격 증명 교체로 보고
소유자와 계획한다. 먼저 남은 것을 읽는다: 각 네임스페이스(`iam`, `database`, `storage` 등)의 파생 Secret이 옛 값을 아직 갖고 있으며
유일한 사본이다.

## D. 클러스터 전체나 호스트를 잃음

`make up`으로 Git에서 재구축한다(2026-12-18/19 관찰: 파기한 VM 상태에서 두 번 실행, 첫 번째는
[dr-exercise-log-ko](../dr-exercise-log-ko.md) 3절의 시정 변경이 필요했다). 새 클러스터는 새 무작위 자격 증명과 **빈 볼륨**을 얻는다:
PostgreSQL 데이터, Iceberg 테이블, Kafka 토픽, 디렉터리는 사라지고, SeaweedFS의 백업은 호스트와 함께 사라졌다. 다른 곳에 남은 백업에서
PostgreSQL을 복구하면 다시 만들어진 `pg-password`와 다른 롤 비밀번호가 돌아온다. CNPG 복구 부트스트랩이 소유자 비밀번호를 어떻게
설정하는지는 여기서 확인하지 않았다.

## 열린 질문

- 호스트 밖으로 나간 것이 없다: 백업, `beluga-credentials`, 볼륨 모두 클러스터 밖 사본이 없다([ha-dr-objectives-ko](../ha-dr-objectives-ko.md)는
  클러스터 밖 사본을 다루지 않는 것으로 적는다). 실습 환경에 필요한지, 필요하다면 무엇을(자격 증명 Secret의 암호화된 내보내기가 가장 작은
  후보) 둘지는 비밀 취급 비용이 따르는 소유자 결정이므로 여기서는 보고만 한다.
- C나 D의 훈련은 공유 실습 환경의 자격 증명이나 클러스터를 파괴하므로 소유자 승인이 필요하다.
