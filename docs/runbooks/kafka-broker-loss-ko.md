# Kafka 브로커 손실

[English](kafka-broker-loss.md) | 한국어

[이슈 #32](https://github.com/dasomel/beluga/issues/32) 복구 시나리오의 일부이며, 결과는
[dr-exercise-log-ko](../dr-exercise-log-ko.md)에 기록한다. **상태: 차트와 2026-12-19 라이브 조회를 근거로 작성했다.
브로커 볼륨이나 노드 손실은 실행한 적이 없다.** 아래 각 단계는 관찰한 것인지 절차일 뿐인지 밝힌다.

## 클러스터 현황 (2026-12-19 조회)

| 사실 | 값 | 출처 |
|---|---|---|
| 브로커 | `beluga-kafka-mixed-0..2`, 각각 controller+broker(KRaft) | `kubectl -n streaming get pods -l strimzi.io/cluster=beluga-kafka` |
| 데이터 볼륨 | 브로커당 5Gi `local-path` PVC 하나, 노드 풀 `deleteClaim: false`, PV 회수 정책 `Delete`, 만들어진 노드에 고정 | `03-strimzi-kafka.yaml`, `kubectl get pv` |
| 배치 | 조회 시점에는 노드당 브로커 하나(worker-2, worker-3, worker-1). **강제되지 않음**: 노드 풀에 anti-affinity나 topology spread가 없어 재구축하면 한 노드에 두 브로커가 놓일 수 있음 | 클러스터 조회; 차트에 규칙 없음 |
| 복제 | 선언된 `KafkaTopic` 5개는 RF=1에 파티션 1개; 내부 offsets/transaction 토픽과 Debezium Connect 저장 토픽도 RF=1이지만 파티션 수는 차트에 정해져 있지 않아 세 브로커에 퍼질 수 있음 | `03-source-topics.yaml`, `03-cdc-heartbeat-topics.yaml` |
| 쿼럼 | controller 3개; 하나를 잃으면 쿼럼 유지(3 중 2), 둘을 잃으면 쿼럼 상실 | KRaft 과반 규칙 |
| 리스너 | 클라이언트는 SCRAM-SHA-512 TLS 리스너 9095를 사용 | [#6](https://github.com/dasomel/beluga/issues/6) |

RF=1이므로 브로커의 파티션은 그 브로커의 볼륨에만 있다. 볼륨을 잃으면 그 파티션의 데이터를 잃는다.

## 시나리오

| # | 장애 | 데이터 | 가용성 | 상태 |
|---|---|---|---|---|
| A | 브로커 파드가 재시작(롤아웃, 축출, OOM), 볼륨 유지 | 유지 | 그 브로커의 파티션은 복귀할 때까지 사용 불가 | 2026-12-19 롤링 재시작은 브로커당 약 1분(#711, #713 롤아웃 중 관찰, 전용 훈련 아님) |
| B | 브로커 하나의 볼륨 또는 노드 손실 | 그 브로커의 파티션 **손실** | 나머지 두 브로커와 쿼럼은 유지 | **실행하지 않음** |
| C | 브로커 둘의 볼륨 또는 노드가 동시에 손실 | 해당 파티션 손실 | controller 쿼럼 상실, 클러스터 사용 불가 | **실행하지 않음**; 여기서는 범위 밖이며 소유자에게 에스컬레이션 |

## 탐지

읽기 전용이다. 먼저 kubeconfig를 격리한다(`AGENTS.md` 참조).

```bash
kubectl -n streaming get kafka beluga-kafka -o jsonpath='{.status.conditions}'
kubectl -n streaming get pods -l strimzi.io/cluster=beluga-kafka -o wide
kubectl -n streaming get kafkatopic
tests/02-ingest-cdc.sh       # PostgreSQL 변경이 Debezium을 거쳐 Kafka에 도달
tests/03-stream-iceberg.sh   # Kafka -> Flink -> Iceberg 테이블, Trino로 조회
tests/48-kafka-tls-negative.sh  # TLS 리스너가 여전히 거부해야 할 것을 거부
```

브로커 안에서 Kafka JVM CLI(`kafka-topics.sh` 등)를 실행하지 않는다. 2Gi 브로커가 OOM으로 죽은 적이 있다.
`KafkaTopic` 리소스를 쓰거나 `scripts/common/kafka_probe.py`를 `clickstream-gen` 파드에 흘려 넣는다(모드는 `topics`, `end-offsets`, `consume`, `topic-configs`, `placement`).

## A. 브로커 파드 재시작, 볼륨 유지

1. 기다린다. 파드는 PVC를 유지한 채 다시 합류한다. `Kafka`가 `Ready`이고 파드가 `Running`인지 확인한다.
2. Flink 소스는 커밋된 그룹 오프셋부터, Debezium은 저장된 오프셋부터 재개하므로 처음부터 다시 읽지 않아야 한다(잡 설정에서
   기대하는 동작이며 브로커 재시작에서 관찰하지는 않았다). 브로커가 돌아오면 `tests/02`와 `tests/03`을 실행한다.
3. 브로커가 몇 분 안에 돌아오지 않으면 다른 조치 전에 `kubectl -n streaming describe pod <broker>`와 PVC
   (`kubectl -n streaming get pvc`)를 읽는다. 파드가 `Pending`에 머무르면 대개 그 PV의 노드가 내려갔거나 가득 찬
   것이며, 이는 시나리오 B다.

## A2. 모든 VM의 전원이 동시에 끊김

2026-12-22에 관찰했다(#867). 모든 VM이 종료 절차 없이 멈췄다. 부팅 뒤 Kafka에는 가장 최근 CDC 이벤트와 Debezium의 최신
오프셋이 없었고, `shop-cdc`는 새 스냅숏을 떴다(`snapshot.mode: when_needed`, `op: r` 이벤트). 스냅숏은 존재하는 행만 알린다.
스냅숏 약 20초 전에 삭제된 주문은 삭제 이벤트 없이 Iceberg에 남았다. 마지막으로 저장된 이벤트와 새 스냅숏 사이의 모든 삭제가
위험하며, 부팅 뒤의 삭제도 포함된다.

당시 로그가 없어 추론한 것: Kafka가 확인 응답한 레코드를 OS가 아직 디스크에 쓰지 않았고, PostgreSQL은 더 새로운 슬롯 위치를
유지했기 때문에 Debezium이 옛 오프셋에서 재개할 수 없었다.

D-KFSYNC-1부터 브로커는 확인 응답 전에 매 추가 기록을 디스크에 쓴다(`log.flush.interval.messages: 1`). 랩 VM
4대의 전원을 한 번 끊은 시험(2026-12-27)에서 확인한 토픽 3개의 레코드는 사라지지 않았고, Debezium은 새 스냅숏 없이 저장된
오프셋에서 재개했다. 볼륨 손실(시나리오 B)이나 복제 슬롯 손실은 막지 못한다.

전원이 끊긴 뒤, 그리고 `shop-cdc`가 새 스냅숏을 뜰 때**마다** `tests/50`을 실행한다. `persistent_extra`가 스냅숏이 지우지
못한 행이다. 각 키가 PostgreSQL에 없는지 확인한 뒤, 승인받은 변경으로 `iceberg.lake.orders`에서 지운다. Flink 잡은 이 행을
지우지 않는다. `lake.customers`도 같은 위험이 있지만 이런 테스트가 없다.

## B. 브로커 하나의 볼륨 또는 노드 손실

**절차일 뿐 실행하지 않았다.** 먼저 무엇을 잃었는지 정한다: 그 브로커에 단일 파티션이 있던 토픽이 어느 것인지.
대응은 브로커 셸이 아니라 브로커 자신의 메타데이터에서 읽는다:

```bash
kubectl -n streaming exec -i deploy/clickstream-gen -c producer -- python - placement <topic>... < scripts/common/kafka_probe.py
```

각 줄은 `<topic>:<partition>:leader=<id>:replicas=<ids>:isr=<ids>`다. 브로커 id는 파드 `beluga-kafka-mixed-<id>`의 노드 id다
(Strimzi가 파드 이름을 노드 id로 짓는다; `kafkanodepool`의 `status.nodeIds`는 `[0,1,2]`였다).
2026-12-19 라이브 조회(RF=1이므로 리더가 유일한 레플리카):

| 토픽 | 브로커 |
|---|---|
| `events.clickstream`, `__debezium-heartbeat.cdc.shop` | 0 |
| `cdc.shop.public.orders`, `cdc.shop.public.customers` | 2 |
| `cdc.shop.public.cdc_heartbeat` | 1 |
| `__consumer_offsets`(파티션 50개: 브로커 0, 1, 2에 16, 17, 17), `debezium-cluster-offsets`(25개: 8, 8, 9), `debezium-cluster-status`(5개: 1, 2, 2), `debezium-cluster-configs`(1개, 브로커 0) | 세 브로커에 분산 |

따라서 브로커 하나를 잃으면 데이터 토픽 일부와 함께 커넥터·컨슈머 그룹 오프셋 일부도 잃는다. 이 표는 시점 기록이다:
배치는 Kafka가 정하며 재구축하면 달라질 수 있다.

차트 기준으로 재생 가능한 것:

| 데이터 | 재생 가능? | 근거 |
|---|---|---|
| `cdc.shop.public.orders`, `cdc.shop.public.customers`, `cdc.shop.public.cdc_heartbeat` | PostgreSQL에서, **삭제는 제외**(A2) | Debezium `shop-cdc`가 `snapshot.mode: when_needed`와 복제 슬롯 `beluga_shop_slot`을 씀 |
| `events.clickstream` | **불가** | 합성 생성기 출력으로 한 번만 생산됨; 잃은 레코드는 다시 만들어지지 않음 |
| SeaweedFS의 Iceberg 테이블 | 이미 영속 | Flink가 체크포인트(30초)마다 커밋하며 브로커 볼륨과 무관 |
| 커넥터 오프셋, 컨슈머 그룹 오프셋 | 그 브로커에 있었다면 **함께 손실** | 내부 토픽도 RF=1 |

단계마다 의존하기 전에 일회용 클러스터에서 확인해야 한다:

1. 악화시키지 않는다: `Kafka`나 `KafkaNodePool` 리소스를 지우지 않고, 건강한 브로커의 PVC도 지우지 않는다.
2. 잃은 브로커를 위해 노드나 볼륨을 복원한다(Kubernetes 쪽). Strimzi가 같은 노드 ID의 빈 볼륨 브로커를 깨끗이
   되살리는지는 여기서 **검증하지 않았다**. 설치된 버전(1.1.0)의 Strimzi 문서를 확인하고 실제 손실 전에 시험한다.
3. 브로커가 돌아오면 어느 토픽이 데이터를 잃었는지, Debezium과 Flink 소스가 어떻게 동작하는지 확인한다.
   Debezium이 `when_needed`로 재스냅숏하면 그 사이에 삭제된 행이 남는다(A2에서 관찰, `tests/50` 실행). Flink 소스가
   `earliest`로 돌아가 Iceberg 테이블에 중복을 쓰는지는 **미검증**이다.
4. `tests/02`, `tests/03`, `tests/48`을 실행한 뒤 CDC 테이블의 Iceberg 행 수를 PostgreSQL과 비교한다.

## 이 런북이 아직 답하지 못하는 질문

- Kafka의 RTO와 RPO는 정의되지 않았다([ha-dr-objectives-ko](../ha-dr-objectives-ko.md), D6은 결정이 아닌 제안).
- 공유 실습 환경에서 시나리오 B 훈련이 허용되는지: 브로커 데이터를 지우고 파이프라인을 멈추므로 소유자 승인이
  필요하다.
- 브로커를 노드에 분산(anti-affinity)하고 RF 3, `min.insync.replicas` 2로 올리면 시나리오 B가 데이터 손실에서
  재시작으로 바뀐다. 이것이 [ha-dr-objectives-ko](../ha-dr-objectives-ko.md)의 HA 프로파일이다.
