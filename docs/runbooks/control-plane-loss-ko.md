# 컨트롤 플레인 노드 손실 (master-1)

[English](control-plane-loss.md) | 한국어

[이슈 #32](https://github.com/dasomel/beluga/issues/32) 복구 시나리오의 일부이며, 결과는
[dr-exercise-log-ko](../dr-exercise-log-ko.md)에 기록한다. **상태: 설치 스크립트와 2026-12-19 읽기 전용 조회를 근거로 작성했고,
2026-12-28에 데이터스토어 행과 시나리오 A를 갱신했다(#872). 디스크 손실(B)은 실행한 적이 없다.** 각 단계는 관찰한 것인지 절차일 뿐인지 밝힌다.

## 컨트롤 플레인의 실체

2026-12-19 조회, 데이터스토어와 스냅숏 행은 2026-12-28 조회(볼륨과 파드 행은 그 재구축 이전 값):

| 사실 | 값 | 출처 |
|---|---|---|
| 컨트롤 플레인 노드 | 하나, `master-1`(`192.168.77.10`, k3s v1.36.7+k3s1); 에이전트 셋 | `kubectl get nodes` |
| 데이터스토어 | k3s 내장 **etcd**(`--cluster-init`), `/var/lib/rancher/k3s/server/db/etcd`, 멤버 하나, 2026-12-28 재구축부터([ADR-0017](../adr/0017-k3s-embedded-etcd-ko.md)). 그 전에 만들었거나 `K3S_DATASTORE=sqlite`인 클러스터는 SQLite(`server/db/state.db`)를 쓴다 | `k3s.io/node-args` 어노테이션, `master-1`의 `ls` |
| 스냅샷 | k3s 기본 일정: 00:00과 12:00, 다섯 개 보관, **같은 디스크**의 `server/db/snapshots`. 저장소 어디에도 `master-1` 밖으로 복사하는 것이 없음 | [k3s 문서](https://docs.k3s.io/cli/etcd-snapshot), `scripts/`, `gitops/` 검색 |
| 안에 있는 것 | 모든 Kubernetes 오브젝트: Secret(`beluga-credentials` 포함), PV·PVC 오브젝트, ArgoCD와 Application, CR | k3s 설계 |
| 조인 토큰 | `/var/lib/rancher/k3s/server/token`, `scripts/cluster/02-k8s-init.sh`가 호스트의 `.kube/node-token`(gitignore)에 복사; Vagrant에서는 스크립트가 모드를 제한하지 않고 쓰므로(`/vagrant` 분기는 `umask 077`을 건너뜀) 호스트의 다른 사용자가 읽을 수 있을 가능성이 높다(모드는 확인하지 않음) | 해당 스크립트 |
| `master-1`의 볼륨 | 없음: PV 13개 모두 worker-1(6), worker-2(2), worker-3(5)에 있음 | `kubectl get pv` |
| `master-1`의 파드 | `trino-coordinator`와 Cilium, MetalLB DaemonSet 파드 | `kubectl get pods -A -o wide` |

따라서 `master-1`의 디스크를 잃으면 API 상태 전체를 한꺼번에 잃으며 **다른 곳에 사본이 없다**. 데이터 볼륨은 워커 디스크에 남지만 그것을
설명하는 것은 아무것도 남지 않는다.

## 시나리오

| # | 장애 | 상태 |
|---|---|---|
| A | `master-1`이 내려갔지만 디스크는 온전(VM 중지, 크래시, 재부팅) | 절차; 호스트 재부팅 경우는 예상된 일(소유자가 노트북을 끈다)이며 전용 측정은 없음 |
| B | `master-1`의 디스크나 VM 손실, 워커는 정상 | **실행하지 않음** |
| C | `master-1`과 워커 모두 손실(호스트 손실) | [gitops-state-recovery-ko](gitops-state-recovery-ko.md) 시나리오 D 참조 |

## A. `master-1` 중지, 디스크 온전

API 서버가 없는 동안 워커는 파드를 계속 실행하지만(`trino-coordinator`가 `master-1`에서 돌므로 Trino는 함께 내려간다) 스케줄링, 변경, 복구(ArgoCD `selfHeal`과 컨트롤러가 함께 중지)는 할 수 없다.
`master-1`을 되살린다(`vagrant up master-1`). etcd 데이터는 디스크에 있고 k3s가 거기서 재개한다. `kubectl get nodes`와
`kubectl -n argocd get applications`를 확인하고, 그동안 돌던 것과 관련된 테스트(`tests/02`, `tests/03`)를 실행한다. 2026-12-28에
`master-1`의 전원을 강제로 끄고 바로 켰을 때 API는 17~21초 뒤에 응답했고 확인 응답한 쓰기는 잃지 않았다(4회, ADR-0017). 모든 워크로드가
Ready가 될 때까지의 시간은 측정하지 않았다. SQLite에서는 매번 마지막 0.7~1.6초의 쓰기를 잃었다.

## B. `master-1`의 디스크나 VM 손실

**절차일 뿐 실행하지 않았다.** 결과를 가르는 두 사실은 모두 검증하지 않았다:

1. `scripts/cluster/02-k8s-init.sh`로 설치한 새 `master-1`은 **빈** 데이터스토어로 시작한다. 스냅숏 없이는 Secret도, PV·PVC
   오브젝트도, ArgoCD도 없다. 새 클러스터 CA와 새 조인 토큰이 만들어지므로 기존 에이전트는 옛 CA, 노드 비밀번호, 에이전트 상태를 그대로 가지고 있어 더 이상 맞지 않는다: 워커를 초기화한 뒤
   워커를 다시 조인해야 한다(새 master에서 스크립트가 `.kube/node-token`을 새 토큰으로 덮어쓰고 워커 조인이 그것을 읽는다; 시도하지 않음).
2. `local-path` 데이터는 워커의 디렉터리에 그대로 있지만 파드를 거기에 묶는 PV와 PVC가 없다. ArgoCD가 Git에서 워크로드를 다시 만들면 새
   PVC가 새 디렉터리를 얻고 옛 데이터는 스스로 붙지 않는다. 옛 경로로 PV 오브젝트를 다시 만들어 손으로 붙일 수 있는지는 시도하지 않았다.

실무적 의미(추정): 컨트롤 플레인 손실은 클러스터 전체 손실([gitops-state-recovery-ko](gitops-state-recovery-ko.md) 시나리오 D)처럼
동작하되 데이터가 워커 디스크에 남는다. `beluga-credentials`의 자격 증명도 사라지므로 볼륨을 다시 붙이더라도(PostgreSQL, 디렉터리,
SeaweedFS identity) 거기서 설명한 비밀번호 불일치를 겪는다.

## 상황을 바꿀 수 있는 것 (구현하지 않음)

- etcd 스냅숏을 서버 토큰(`/var/lib/rancher/k3s/server/token`)과 함께 `master-1` 밖으로 복사하면 API 상태의 복구 시점이 생긴다. 새
  `master-1`에 복원하는 것(`k3s server --cluster-reset --cluster-reset-restore-path=<파일> --token=<토큰>`)은 k3s 문서에 있는 절차이며 여기서
  시험하지 않았다. 복사본에는 모든 Secret이 들어 있으므로 자격 증명과 같은 보호가 필요하다.
- 서버 노드 셋은 HA 컨트롤 플레인을 주지만 32 GB 호스트가 감당하기 어려울 가능성이 높은 비용이 든다(추정이며 측정하지 않음).

둘 다 소유자 결정이며 이 런북은 보고만 한다.

## 열린 질문

- API 상태도, 조인 토큰과 CA도 `master-1` 밖으로 복사되지 않는다. 실습 환경에 그 복구 시점이 필요한지는 비밀 취급 비용이 따르는 소유자
  결정이다.
- 훈련(`master-1`의 VM 디스크 삭제)은 공유 실습 환경의 클러스터 상태를 파괴하므로 소유자 승인이 필요하다.
