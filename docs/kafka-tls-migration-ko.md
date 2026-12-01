# Kafka TLS 리스너 전환 (#6)

[English](kafka-tls-migration.md) | 한국어

## 범위

이슈 #6은 운영 Kafka 리스너 전부에 인증된 TLS를 요구한다. 클라이언트를 한꺼번에 옮기면 CDC와
Flink 잡이 함께 멈추므로 단계별로 진행한다. 먼저 TLS 리스너를 추가하고, 클라이언트를 하나씩
옮긴 뒤, 마지막에 평문 리스너를 없앤다.

## 결정

- **D-KTLS-1: 내부 TLS 리스너 `tls`(포트 9095), SCRAM-SHA-512 인증.** 평문 `plain` 리스너(9092)와
  나란히 두며, `strimzi.oauthListener`가 9092를 OAuth 리스너(9093)로 바꿔도 남는다.
  - **SCRAM을 고른 이유:** KafkaUser Secret 하나(비밀번호)로 Python 클라이언트, Kafka Connect,
    Flink Kafka 커넥터가 모두 붙는다. Keycloak(D20 OAuth 리스너)도, 클라이언트별 키스토어(mTLS)도
    필요 없다.
  - **인증서:** Strimzi cluster CA가 브로커 인증서를 발급·갱신한다. SAN에는 bootstrap 서비스 FQDN
    (`beluga-kafka-kafka-bootstrap.streaming.svc.cluster.local`)과 브로커별 주소가 들어 있다
    (2026-12-01 실측). 클라이언트는 `beluga-kafka-cluster-ca-cert`의 `ca.crt`로 검증한다. 지금
    클라이언트는 모두 `streaming`에 있어 다른 네임스페이스로 CA를 복사할 필요가 아직 없다.
  - **인가:** 클러스터 인가는 기본적으로 꺼져 있어, 인증된 사용자는 모든 토픽에 접근할 수 있다.
    ACL은 D18(simple)이나 D14(OPA)와 함께 들어온다.
  - **탈출구:** `strimzi.scramTlsListener.enabled: false`.
- **D-KTLS-2: 클릭스트림 생성기를 먼저 옮긴다.** 합성 데이터라 연결이 끊겨도 데모 이벤트만 잃는다.
  KafkaUser `clickstream-gen`(SCRAM-SHA-512)을 받는다. ACL(`events.clickstream`에 Write, Describe)은
  클러스터 인가가 켜진 곳에서만 붙인다. 인가 기능이 없는 클러스터에서 ACL을 요구하는 KafkaUser는
  Ready가 되지 않는다. 생성기는 SASL_SSL인데 사용자, 비밀번호, CA 파일 중 하나라도 없으면 기동을
  거부하며, 평문으로 되돌아가지 않는다.
- **D-KTLS-3: 평문 부채에 담당자와 재검토 기한을 둔다.**
  `scripts/ci/check-kafka-listener-security.py`(`make validate`에 포함)는 이미 TLS·지원 인증이 아닌
  리스너를 실패시키고, 동결된 항목만 예외로 둔다. 이제 동결 항목마다 담당자와 재검토 기한
  (2027-03-31)을 적어야 하고, 기한이 지나면 실패한다. 9092를 쓰는 클라이언트 목록도 정확히
  고정한다. 옮긴 클라이언트는 목록에서 빼야 하고, 9092를 쓰는 새 클라이언트가 생기면 실패한다.

## 클라이언트와 순서

| 순서 | 클라이언트 | 연결 설정 위치 | 상태 |
|---|---|---|---|
| 1 | 클릭스트림 생성기(`Deployment/streaming/clickstream-gen`) | `KAFKA_BOOTSTRAP` 환경 변수 | 옮김(D-KTLS-2) |
| 2 | Debezium Connect(`Deployment/streaming/debezium-connect`, PostgreSQL CDC) | `BOOTSTRAP_SERVERS` 환경 변수, producer·admin 클라이언트 설정 | 다음: `CONNECT_SECURITY_PROTOCOL`, `CONNECT_SASL_*`, 그에 맞는 `CONNECT_PRODUCER_*`/`CONNECT_CONSUMER_*` 설정과 truststore가 필요하다. worker가 재시작하는 동안 CDC가 멈춘다 |
| 3 | Flink SQL 잡(`ConfigMap/streaming/flink-sql-files`: `cdc_orders`, `cdc_customers`, `events_sessionization`) | 각 잡의 `properties.bootstrap.servers` | Debezium 다음: 커넥터 옵션에 `properties.security.protocol`, `properties.sasl.*`와 TaskManager가 읽을 수 있는 truststore가 필요하다. 잡을 다시 제출하고 커밋된 그룹 오프셋에서 이어 간다 |
| 4 | `plain`(9092) 제거 | — | 게이트의 클라이언트 목록이 비면 진행하고 기준 항목을 지운다 |
| — | 외부 NodePort 리스너(9094) | 명시적 활성화 때만 | 기본은 꺼져 있다. 랩 밖에서 켜려면 TLS와 인증이 먼저 필요하다 |

Kafka 클라이언트가 아닌 것: 여기 Trino에는 Kafka 커넥터가 없고, Manager는 Kafka가 아니라 Flink와
Kubernetes를 읽는다. `tests/02-ingest-cdc.sh`는 브로커 안에서 `localhost:9092`로 토픽을 조회하므로
4단계에서 함께 옮긴다.

## 동기화 때 일어나는 일

리스너를 추가하거나 바꾸면 브로커 설정이 바뀌므로, Strimzi 오퍼레이터가 브로커 파드 세 개
(`beluga-kafka-mixed-0..2`)를 하나씩 재시작한다. 여기 토픽은 모두 복제 계수가 1이다. 그래서 각
파티션은 브로커 하나에만 있고, 그 브로커가 재시작하는 동안 쓸 수 없다. 생산자(Debezium, 생성기)는
재시도하고, Flink 잡은 마지막 체크포인트에서 태스크를 다시 시작할 수 있다. KRaft 컨트롤러 쿼럼
(결합 노드 세 개)은 내내 과반을 유지한다. 브로커별 재시작 시간은 여기서 측정하지 않았다. 하나당
수십 초에서 몇 분으로 예상한다.

복제 계수 1인 토픽 때문에 Strimzi 순차 재시작이 가용성을 기다리는지는 확인하지 않았다. 업스트림
코드 기준으로는 복제 계수가 `min.insync.replicas` 이하이면 기다리지 않을 것으로 예상한다.

## 동기화 뒤 확인

1. `kubectl -n streaming get kafka beluga-kafka -o jsonpath='{.status.listeners}'`에 포트 9095의 `tls`가 보인다.
2. `kubectl -n streaming get kafkauser clickstream-gen`이 Ready이고 Secret `clickstream-gen`이 있다(내용은 출력하지 않는다).
3. 생성기 로그에 이벤트 생산이 보이고 평문 연결이 없으며, `events.clickstream`이 계속 늘어난다
   (`tests/03-stream-iceberg.sh`와 Flink `events_sessionization` 잡).
4. 자격 증명 없는 클라이언트는 9095에서 거부된다(익명 접근은 fail closed).
