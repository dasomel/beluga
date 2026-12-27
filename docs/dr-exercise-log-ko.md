# DR 훈련 기록

[English](dr-exercise-log.md) | 한국어

이슈 [#32](https://github.com/dasomel/beluga/issues/32)의 복구 훈련 이력을 보관한다(인수 기준: 복구 훈련 이력을 운영
증거로 유지, 편차는 추적되는 시정 조치로 이어짐). 목표와 시나리오는 [HA·DR 목표](ha-dr-objectives-ko.md)에 있다. 모든
행의 증거 등급은 **라이브 클러스터**(Vagrant, VMware Fusion)이며 관찰한 대로 기록한다. 실행하지 않은 시나리오는 실행하지
않았다고 적고, 체크하지 않는다.

## 1. 항목 추가 방법

훈련 하나당 한 행: 날짜, 시나리오, 실행 방법(스크립트 또는 절차와 커밋), 측정값(실제 RTO, 복구 시점 지연), 결과, 그 훈련이
낳은 시정 조치(이슈 또는 PR 번호). 아직 고치지 않은 편차는 담당자와 함께 4절에 둔다. 시나리오가 다루는 컴포넌트의 구조가
크게 바뀌면 그 시나리오를 다시 한다. **주기: 제안**(소유자가 결정하지 않음): 스크립트가 있는 시나리오는 릴리스 태그마다,
그리고 백업 경로·스토리지 배치·부트스트랩 순서가 바뀔 때마다.

## 2. 훈련

| 날짜(KST) | 시나리오 | 절차 | 실제 RTO | 복구 시점 | 결과 |
|---|---|---|---|---|---|
| 2026-12-01 | PostgreSQL 복구(`postgres-main`) | `tests/34-postgres-restore-verify.sh`, 4회 | 회차별 값은 [ha-dr-objectives-ko](ha-dr-objectives-ko.md) 2.4절 | 지연 55-190초 | 4/4 통과 |
| 2026-12-19 | PostgreSQL 복구(`postgres-main`) | main `4dc40d7`에서 `RESTORE_DRILL=1 tests/34-postgres-restore-verify.sh` | 82초 | 복구된 최신 쓰기가 T0보다 58초 전, 마지막 아카이브 WAL 54초 전(기준 900초) | 통과: DB 7개, 소스 테이블 전부 존재, `shop.orders` 1001행, `shop.customers` 양쪽 100건; 훈련 네임스페이스 삭제 |
| 2026-12-19 | PostgreSQL 복구(`platform-system/manager-db`) | 같은 스크립트, `RESTORE_SOURCE=platform-system/manager-db` | 51초 | 마지막 아카이브 WAL 303초 전(기준 900초); 쓰기 시각은 없음 | 통과: DB 1개, 테이블 존재; 훈련 네임스페이스 삭제 |
| 2026-12-19 | PostgreSQL 백업의 노드 밖 사본(읽기 전용) | 재구축 이후 main `d8fe4ff`에서 `tests/35-postgres-backup-copy-verify.sh` | 해당 없음(복구 없음) | 해당 없음 | 통과: 사본(`seaweedfs-backup-copy-0`)은 worker-1, 주 SeaweedFS와 postgres-main은 worker-3에서 돈다. 두 백업 버킷의 안정된 객체가 모두 같은 크기로 사본에 있고, 가장 오래된 공통 베이스 백업의 가장 큰 파일은 양쪽 MD5가 같다(postgres-main, manager-db). 사본에서 바로 복구하는 것은 훈련하지 않았다 |
| 2026-12-19 | SSO 로그인 기준선(읽기 전용, 복구 아님) | main `4f54a2b`에서 `BELUGA_GATEWAY_IP=192.168.77.200`로 `tests/22-sso-login-e2e.sh` | 해당 없음 | 해당 없음 | 통과: Manager 로그인, `groups`에 `/admins`, 변조 토큰은 401; 신원 [런북](runbooks/identity-recovery-ko.md)의 기준선 |
| 2026-12-18/19 | git에서 전체 플랫폼 재구축: VM 파기 후 `make up`(`scripts/up.sh`), 2회 | 클린 부트스트랩, ArgoCD가 `beluga-root`, `beluga-platform`, `beluga-data`를 동기화 | RTO로 측정하지 않음 | 해당 없음(복원한 데이터 없음, 복구가 아니라 재구축) | 2회차: 노드 4개 Ready, Running이 아닌 파드 0, Application 3개 Synced·Healthy, 라이브 테스트 01-13, 16, 18, 20, 31, 44, 46 통과. 1회차가 3절의 결함을 찾아냈다 |

## 3. 발견한 편차와 시정 조치

| 발견 | 편차 | 시정 조치 |
|---|---|---|
| 재구축 1회차 | `env.sh`가 `SCRIPT_DIR`을 덮어써서 `up.sh`가 box-pin 헬퍼를 찾지 못함 | [#699](https://github.com/dasomel/beluga/pull/699) |
| 재구축 1회차 | Keycloak LDAP 연동·그룹 매퍼 Job 대기가 `beluga-data` 차트 적용 전에 실행됨 | [#700](https://github.com/dasomel/beluga/pull/700) |
| 재구축 1회차 | 스케줄링 교착: 가득 찬 워커에 고정된 stateful PV, 어느 워커에도 맞지 않는 Flink TaskManager, 메모리를 쥔 stateless 파드 | [#702](https://github.com/dasomel/beluga/pull/702)(PriorityClass `beluga-stateful-data`) |
| 재구축 2회차 | 연동 Job 대기(180초)가 실제 소요보다 짧음 | [#703](https://github.com/dasomel/beluga/pull/703)(600초) |
| 재구축 이후 | Airflow LocalExecutor가 유휴 워커 32개까지 늘어 OOMKill | [#705](https://github.com/dasomel/beluga/pull/705)(풀 제한). 8시간 측정 뒤 [#704](https://github.com/dasomel/beluga/issues/704) 종료 |

## 4. 열린 편차(시정 조치 미완료)

- PostgreSQL 백업에는 노드 밖 사본이 있다(객체 크기와 베이스 백업 MD5로 검증)(2026-12-19 행, 설계는 [ha-dr-objectives-ko](ha-dr-objectives-ko.md)
  2.5절). 그러나 주 SeaweedFS와 postgres-main은 여전히 한 노드를 공유하고, 사본에서 복구한 적은 없으며, 노드 손실 훈련은
  **실행하지 않았다**(파괴적이며 소유자 승인이 필요).
- Kafka 브로커 손실은 런북([kafka-broker-loss-ko](runbooks/kafka-broker-loss-ko.md), 차트와 라이브 조회를 근거로 작성)이 있지만
  훈련은 없다: 토픽이 RF=1이라 브로커 볼륨을 잃으면 데이터를 잃고, 훈련은 브로커 데이터를 지우므로 소유자 승인이 필요하다.
- 신원(Keycloak, OpenLDAP) 복구는 런북([identity-recovery-ko](runbooks/identity-recovery-ko.md))이 있지만 훈련은 없다: 디렉터리도
  자격 증명 Secret도 백업되지 않으며, 훈련은 신원 데이터를 지우므로 소유자 승인이 필요하다.
- 객체 스토리지(SeaweedFS) 복구는 런북([seaweedfs-recovery-ko](runbooks/seaweedfs-recovery-ko.md))이 있지만 훈련은 없다: `beluga-lake`는 사본이 없고,
  노드 밖 사본에서 백업 버킷을 되돌리는 복구는 실행한 적이 없다(T10); 훈련은 주 데이터를 지우므로 소유자 승인이 필요하다.
- GitOps 상태 복구(kubeconfig, ArgoCD, 자격 증명)는 런북([gitops-state-recovery-ko](runbooks/gitops-state-recovery-ko.md))이 있지만 훈련은 없다:
  호스트 밖으로 복사된 것이 없어 클러스터나 호스트를 잃으면 모든 데이터와 자격 증명을 잃는다는 점을 기록했다. 호스트 밖 사본을 둘지는
  아직 열려 있다(소유자 결정).
- 컨트롤 플레인 노드 손실은 런북([control-plane-loss-ko](runbooks/control-plane-loss-ko.md))이 있지만 훈련은 없다: 데이터스토어는 `master-1`의 내장
  etcd이고 스냅숏은 같은 디스크에 있으며 다른 곳에 사본이 없어 그 디스크를 잃으면 API 상태 전체를 잃는다(복구 시점을 둘지는 소유자 결정).
- 아직 훈련하지 않은 것: 원래 `.kube`·자격 증명 없는 GitOps 상태 복구, 전체 플랫폼 재구축의 복구 시간 측정. 각각 런북과 측정된 기록이
  있어야 [#32](https://github.com/dasomel/beluga/issues/32)를 닫을 수 있다.
