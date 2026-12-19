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

`bash scripts/gitops/01-argocd-bootstrap.sh`를 다시 실행한다. 코드상 자격 증명은 `beluga-credentials`가 없을 때만 생성되고
`ensure_cred`는 없는 키만 추가하므로 기존 값은 다시 만들어지지 않으며, 네임스페이스와 파생 Secret은
`--dry-run=client -o yaml | kubectl apply`로 적용된다. 그러면 ArgoCD가 모든 차트를 Git에서 조정하고 `selfHeal`이 수동 수정을 되돌린다.
미검증: 살아 있고 데이터가 있는 클러스터에 스크립트 전체를 다시 실행하는 것(빈 클러스터 실행만 관찰함), 그리고 실행 중인 워크로드가 이미
쓰는 값 위에 Secret을 다시 적용하는 단계가 있는지. `tests/26`(부트스트랩 사전 렌더가 Application 렌더와 같은지)과
`kubectl -n argocd get applications`로 확인한다.

## C. `beluga-credentials`를 잃음, 클러스터 정상

**부트스트랩을 실행해 "고치려" 하지 않는다.** 모든 키에 새 무작위 값을 만드는데(`openssl rand`), 옛 값에 의존하는 데이터는 옛 값을
그대로 갖는다: PostgreSQL 롤 `beluga_admin`은 비밀번호를 데이터베이스 안에 가지고, Keycloak은 클라이언트 시크릿을 자기 데이터베이스에
가지며, SeaweedFS는 Secret에서 렌더한 identity 아래 데이터를 가진다. 이후 워크로드가 조정되는지(CNPG는 Secret에서 롤 비밀번호를
설정하고 Keycloak Job은 클라이언트 시크릿을 다시 쓴다) 아니면 스스로 잠기는지는 **미검증**이다. 플랫폼 전체의 자격 증명 교체로 보고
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
