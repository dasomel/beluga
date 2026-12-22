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
- **D-KTLS-4: Debezium Connect를 두 번째로 옮긴다.** worker는 KafkaUser `debezium-connect`
  (SCRAM-SHA-512)로 `beluga-kafka-kafka-bootstrap.streaming.svc.cluster.local:9095`에 붙는다.
  `CONNECT_*`(worker: 저장 토픽 클라이언트와 공유 admin 클라이언트), `CONNECT_PRODUCER_*`(소스 태스크의
  producer), `CONNECT_CONSUMER_*`(나중의 싱크 태스크)마다 `SASL_SSL`, `SCRAM-SHA-512`, Secret 키
  `sasl.jaas.config`의 JAAS 설정, `/kafka-ca/ca.crt`의 PEM truststore(`beluga-kafka-cluster-ca-cert`의
  `ca.crt`만, 읽기 전용)를 둔다.
  - **`CONNECT_ADMIN_*`을 두지 않는 이유:** 이미지 진입점(`quay.io/debezium/connect:3.7.1.Final`,
    `/docker-entrypoint.sh`)은 `SENSITIVE_PROPERTIES`에 있는 이름을 빼고 모든 `CONNECT_*` 값을 기동 때
    출력한다. 이 목록은 `CONNECT_SASL_JAAS_CONFIG`, `CONNECT_PRODUCER_SASL_JAAS_CONFIG`,
    `CONNECT_CONSUMER_SASL_JAAS_CONFIG`는 가리지만 `CONNECT_ADMIN_SASL_JAAS_CONFIG`는 가리지 않는다.
    admin 재정의도 필요 없다: connect-runtime 4.3.0의 `ConnectDistributed`는 `SharedTopicAdmin`을
    worker 수준 설정인 `new HashMap<>(config.originals())`로 만든다(바이트코드로 확인).
  - **ACL**(D-KTLS-2처럼 클러스터 인가가 켜진 곳에서만): `debezium-cluster-configs`,
    `debezium-cluster-offsets`, `debezium-cluster-status`에 Read, Write, Describe, DescribeConfigs,
    Create(worker가 만들고 cleanup policy를 확인한다); 접두사 `cdc.shop.`과 `__debezium-heartbeat.`에
    Write, Describe, Create(새 CDC 토픽은 첫 produce 때 브로커가 자동 생성한다); 그룹
    `debezium-cluster`에 Read.
  - **NetworkPolicy:** 리스너가 켜진 동안 Connect의 Kafka egress와 브로커 ingress는 9095뿐이고,
    Connect의 9092는 드롭된다(`tests/42`).
  - **CA 갱신:** PEM truststore는 기동 때 한 번만 읽는다. Strimzi가 cluster CA를 갱신하면(현재 CA
    만료 2027-11-27) 갱신 뒤 Connect를 재시작하고
    (`kubectl -n streaming rollout restart deployment/debezium-connect`) `tests/02`와 `tests/29`를
    돌린다. 클릭스트림 생성기 클라이언트가 CA 파일을 다시 읽는지는 확인하지 않았으니 함께 재시작한다.
  - **비용:** Connect가 한 번 재시작한다(브로커 롤 없음). 기동하는 동안(약 1분) CDC가 멈췄다가
    커밋된 오프셋에서 이어 가고, 그 사이 복제 슬롯이 WAL을 보존한다.
  - **탈출구:** `strimzi.scramTlsListener.enabled: false`(KafkaUser 제거, Connect와 그
    NetworkPolicy는 9092로 복귀).
- **D-KTLS-5a: Flink SQL 잡은 차트에서 준비만 하고, 실행 중인 잡은 아직 옮기지 않는다.** SQL 파일
  (`files/flink-sql/*.sql`)마다 Kafka 소스에 `__KAFKA_CLIENT_OPTIONS__` 줄이 있고, Helm이
  `flink-sql-files` ConfigMap(`14-flink-jobs.yaml`)에서 이 줄을 채운다. 리스너가 켜져 있으면 옵션은
  bootstrap FQDN의 9095, `SASL_SSL`, `SCRAM-SHA-512`, `/kafka-ca/ca.crt`의 PEM truststore, KafkaUser
  `flink-sql`의 JAAS 줄이다. JAAS 줄의 비밀번호 자리에는 `${dir:/kafka-user:password}`가 들어간다.
  - **SQL에 비밀번호가 없다:** 클라이언트를 만들 때 Kafka의 `DirectoryConfigProvider`가 이 참조를
    푼다. JobManager(split enumerator, admin 클라이언트)와 TaskManager(reader)에서 모두 그렇다.
    읽는 파일은 `password`이고, `/kafka-user`에 읽기 전용으로 마운트한 Secret `flink-sql`의 유일한
    키다. ConfigMap, 제출 Job, 잡 그래프에는 참조만 남는다. 제출 Job의 `sed`는 S3·Lakekeeper
    자리표시자만 채우고 이 줄은 건드리지 않는다.
  - **shading된 클래스 이름:** `flink-sql-connector-kafka-3.4.0-1.20`(배포 jar; 5.1.0-2.3도 jar 목록상 같은 접두사)은 `org.apache.kafka`를
    `org.apache.flink.kafka.shaded.org.apache.kafka`로 옮겨 담는다. 그래서 provider 클래스와 JAAS 줄의
    `ScramLoginModule`도 이 접두사를 쓴다.
  - **로컬 확인(2026-12-08):** `flink:1.20.0-java17`에 커넥터 jar `flink-sql-connector-kafka-3.4.0-1.20.jar`(sha256
    `b860724fd97d7da0901bfc3859680442f4c1aa2b35ab944407558b393a1cf93e`, 당시 배포 jar; Dockerfile은 이후 5.1.0-2.3으로 옮겼고 shading 접두사는 jar 목록으로만 확인, 라이브 미검증)를 두고 확인했다. shading된 `ConsumerConfig`가 Secret 볼륨처럼 만든 디렉터리
    (`password -> ..data/password`, `..data -> <타임스탬프 디렉터리>`)에서 비밀번호를 풀었고, 로그에는
    `[hidden]`으로 찍혔다. 렌더된 옵션으로 `KafkaConsumer`와 `AdminClient`가 만들어졌다(SCRAM 로그인,
    PEM truststore). `sql-client`는 렌더된 `CREATE TABLE`(JAAS 리터럴 안의 `;` 포함)을 파싱했고,
    비밀번호 파일 없이 `EXPLAIN`을 계획했다.
  - **파드:** FlinkDeployment 최상위 `podTemplate`(JobManager와 TaskManager)이 `flink-main-container`에
    `kafka-ca`(`beluga-kafka-cluster-ca-cert`의 `ca.crt`만)와 `kafka-user`(`flink-sql`의 `password`만)를
    읽기 전용으로 마운트한다. 오퍼레이터는 `jobManager.podTemplate`을 배열 원소별로 합친다
    (`FlinkUtils.mergePodTemplates`, merge-arrays-by-name 미설정). 그래서 JobManager의 `volumes`는 같은
    헬퍼에서 나온 같은 두 항목으로 시작하고, 그 뒤에 `ha-handle-guard`를 둔다. 다른 항목을 두면 소스가
    둘인 볼륨 하나로 합쳐진다.
  - **ACL**(클러스터 인가가 켜진 곳에서만): `cdc.shop.public.orders`, `cdc.shop.public.customers`,
    `events.clickstream`에 Read와 Describe. 그룹 `flink-cdc-orders-group`, `flink-cdc-customers-group`,
    `flink-events-group`에 Read(오프셋 조회와 체크포인트마다의 커밋).
  - **NetworkPolicy:** `flink-cluster`는 브로커 ingress와 `flink-cluster-egress` 모두에서 TLS 포트를
    얻고 9092도 유지한다. `tests/42`가 JobManager가 둘 다에 닿는지 확인한다.
  - **잡이 9092에 남는 이유:** 제출 훅은 이미 활성인 파이프라인을 건너뛰고(#114), 실행 중인 잡은
    제출될 때의 잡 그래프를 유지한다. 훅은 SUSPENDED도 활성으로 본다(HA JobManager가 종료하는 동안에만
    보인다). 또 `GUARD_RECHECK_SECONDS`(30초) 간격의 `/jobs/overview` 두 번 조회가 모두 성공하고 둘 다
    비활성일 때만 제출하며, 조회가 실패하면 제출하지 않고 종료한다. 이 변경으로 JobManager가 재시작하는
    동안 훅이 도는 경우를 막는다.
  - **"소유자 승인 전환"은 세 잡이 모두 활성으로 남아 있는 동안에만 성립한다.** 다음 동기화(auto-sync와
    selfHeal이 켜져 있다) 때 FAILED, CANCELED, FINISHED인 파이프라인은 훅이 새 SQL로, 9095로, savepoint
    없이 다시 제출한다. 이것은 오류가 아니라 의도된 복구 경로이며, `events_sessionization`에는 아래
    `events_enriched` 주의가 그대로 적용된다.
  - **9095 잡에는 Secret `flink-sql`이 필요하다.** `kafka-user` 볼륨은 `optional: true`라서, Secret이
    없어도(User Operator가 아직 만들지 않았거나 KafkaUser가 Ready가 아님) JobManager와 TaskManager가
    ContainerCreating에 묶이지 않고 9092 잡은 계속 돈다. 이때 9095 잡은 비밀번호 파일이 없어 Kafka
    로그인에 실패하고, Secret이 생기면 파일이 나타난다.
  - **비용:** 새 볼륨 때문에 JobManager와 TaskManager가 한 번 재시작한다. 잡은 Kubernetes HA 저장소와
    마지막 체크포인트에서 이어 가며, 여전히 9092를 쓴다.
  - **탈출구:** `strimzi.scramTlsListener.enabled: false`이면 이전 9092 옵션이 그대로 렌더된다.
    KafkaUser와 볼륨은 빠진다.
- **D-KTLS-5b: 전환(소유자 승인, 별도 변경).** 2~4단계는 잡 하나씩 진행한다.
  0. 자동 동기화를 끈다. 부모부터: `argocd app set beluga-root --sync-policy none`, 이어서
     `argocd app set beluga-data --sync-policy none`(`beluga-data`만 끄면 `beluga-root` selfHeal이 git에서
     자동 동기화를 되살린다). `argocd app get <app> -o json | jq '.spec.syncPolicy.automated'`가 null인지
     확인한다. 끄지 않으면 다음 동기화의 훅이 멈춘 잡(2단계 뒤 FINISHED)을 savepoint 없이 다시 제출한다.
  1. 사전 조건을 확인한다: `kubectl -n streaming get kafkauser flink-sql`이 Ready다. JobManager와
     TaskManager 하나에서 `test -r /kafka-user/password`와 `test -r /kafka-ca/ca.crt`가 성공한다(파일은
     출력하지 않는다). `tests/42`가 통과한다.
  2. JobManager REST API로 savepoint를 남기고 drain 없이 잡을 멈춘다: `POST /jobs/<jid>/stop`에
     `{"targetDirectory": "s3://beluga-lake/flink-system/savepoints", "drain": false}`. `--drain`은 쓰지
     않는다. 열린 윈도를 모두 일찍 닫는다(아래 주의 참고).
  3. 다시 제출하기 직전에 `/jobs/overview`를 읽어 그 파이프라인 이름의 활성 잡이 없는지(그사이 훅이 다시
     제출하지 않았는지) 확인한다. 있으면 여기서 멈추고 두 번째 잡을 제출하지 않는다.
     같은 파일 앞에 `SET 'execution.savepoint.path' = '<savepoint 경로>';`를 붙여 다시 제출한다.
     `sql-client`로 `flink-cluster-rest:8081`에 제출하고, 자리표시자는 제출 훅과 같이 채운다. 그다음 새
     잡이 RUNNING인지, JobManager 로그에 `security.protocol = SASL_SSL`과 9095 bootstrap이 보이는지
     확인한다. 바뀐 것은 Kafka 옵션뿐이므로 연산자 상태가 새 플랜에 맞을 것으로 예상하지만, 확인하지는
     않았다.
  4. 복원이 거부되면 savepoint 없이 다시 제출한다(수동 `argocd app sync beluga-data`가 훅을 돌린다).
     CDC 잡은 기본 키로 upsert하고(`write.upsert.enabled`) 커밋된 그룹 오프셋에서 이어 가므로 잃는 것이
     없다.
  5. 세 잡이 모두 9095로 RUNNING이 되면 자동 동기화를 다시 켠다. 자식부터:
     `argocd app set beluga-data --sync-policy automated --auto-prune --self-heal`, 이어서 `beluga-root`도
     같게 하고 `.spec.syncPolicy.automated`를 다시 확인한다. 그러면 훅은 세 잡을 모두 SKIP한다.
  6. 그다음 `kafka-ingress`, `flink-cluster-egress`, `tests/42`에서 `flink-cluster`의 9092를 빼고, 아래
     표의 4단계로 간다.
  - **`events_enriched` 윈도 주의:** `events_sessionization`은 열린 1분 윈도(이벤트 시간, 워터마크 지연
    5초)를 상태로 가진다. Kafka 오프셋은 체크포인트마다 커밋되고, 그 커밋은 아직 열린 윈도에 있는
    이벤트까지 포함한다. savepoint 없이 재시작하면 그 부분 집계를 잃는다. 그러면 전환 시점에 열려 있던
    윈도(약 1~2분)가 너무 작은 `event_count`/`total_duration_ms`로 기록된다. `--drain`이면 열린 윈도가
    부분 집계로 일찍 닫히고, 재시작 뒤 이벤트가 같은 `(user_id, window_start)`에 두 번째 행을 더한다.
    싱크는 upsert하지 않고 append한다. 이 행들을 정확히 지키는 방법은 drain 없는 savepoint뿐이다.

## 클라이언트와 순서

| 순서 | 클라이언트 | 연결 설정 위치 | 상태 |
|---|---|---|---|
| 1 | 클릭스트림 생성기(`Deployment/streaming/clickstream-gen`) | `KAFKA_BOOTSTRAP` 환경 변수 | 옮김(D-KTLS-2) |
| 2 | Debezium Connect(`Deployment/streaming/debezium-connect`, PostgreSQL CDC) | `BOOTSTRAP_SERVERS` 환경 변수, `CONNECT_*`·`CONNECT_PRODUCER_*`·`CONNECT_CONSUMER_*` 보안 설정 | 차트에서 옮김(D-KTLS-4). 라이브 롤아웃은 ArgoCD 동기화와 `tests/02`·`tests/29`·`tests/42` 통과 전까지 대기(단일 worker가 재시작하는 동안 CDC가 멈춘다) |
| 3 | Flink SQL 잡(`ConfigMap/streaming/flink-sql-files`: `cdc_orders`, `cdc_customers`, `events_sessionization`) | 각 잡 소스의 Kafka 옵션(`__KAFKA_CLIENT_OPTIONS__`), JobManager와 TaskManager에 마운트한 파일 | 완료(D-KTLS-5a/5b). 2026-12-19에 떠 있던 잡은 5a 차트로 한 클린 부트스트랩이 제출한 것이라 이미 9095에서 돌고 있어 savepoint 전환이 필요 없었다. Flink의 9092 NetworkPolicy 규칙은 제거했다 |
| 4 | `plain`(9092) 제거 | — | 완료(D-KTLS-5c). 리스너는 명시적 비보안 개발 프로파일(`strimzi.scramTlsListener.enabled=false`)에서만 렌더되고, 기본값과 OAuth 프로파일에는 없다. `scripts/ci/check-kafka-listener-security.py`는 다른 프로파일이 렌더하면 실패한다. 개발 프로파일용 기준 항목은 남는다. 라이브 반영: 브로커 3대 순차 재시작 |
| — | 외부 NodePort 리스너(9094) | — | 제거됨(#6). opt-in은 없다: 남아 있는 `strimzi.externalListenerEnabled: true`는 렌더를 실패시키고, 게이트는 내부가 아닌 모든 리스너를 거부한다. 기존 Vagrant VM은 다음 `vagrant reload`까지 호스트 포워딩이 남는다 |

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

## 2026-12-01 관측(#521 롤아웃)

- **브로커 순차 재시작:** Strimzi가 05:41:44Z–05:43:17Z에 `beluga-kafka-mixed-0..2`를 하나씩
  재시작했다. 브로커마다 약 20–40초 준비되지 않은 상태였다. KafkaUser가 Ready가 됐고, 생성기는
  9095로 생산했으며, 9095에서 익명·평문·SASL 없는 TLS·틀린 비밀번호 연결은 모두 거부되고 올바른
  SCRAM 자격 증명만 통했다. Flink 잡은 RUNNING을 유지했고 `tests/03`이 통과했다.
- **CDC가 조용히 멈췄다.** 재시작 뒤 `shop-cdc` 커넥터는 UNASSIGNED였고, 태스크는 RUNNING으로
  보고했지만 멈춰 있었다(05:42:32Z `Offset reader closed while attempting to read offsets`).
  `beluga_shop_slot`이 비활성이 됐고 `cdc.shop.public.orders`는 오프셋 38857에서 멈췄다.
  `POST /connectors/shop-cdc/restart?includeTasks=true`로는 풀리지 않았고, Debezium 파드를 지우자
  (약 06:00Z) 회복했으며 `tests/29`도 다시 통과했다.
- **예전 `tests/02`는 멈춘 동안에도 통과했다.** 태스크 상태만 봤기 때문이다. 이제 커넥터 상태
  RUNNING, 해석 가능한 worker id, 활성 복제 슬롯, shop 생성기가 쓰는 동안 CDC 끝 오프셋 증가도
  요구한다.
- **worker id가 `null:-1`이었다.** Debezium 이미지는 `ip addr`에서 BROADCAST 줄 다음 두 번째 줄을 REST
  호스트로 고르는데, Cilium 환경에서는 그 줄이 `altname cilium_cni:eth0`이라 잘못된 URL을 광고했다. herder가 그룹 리더로
  넘기는 REST 호출이 이 URL을 쓴다. 이것이 멈춤의 원인이었는지는 확인하지 못했다. worker가 하나면
  할당 자체는 이 URL에 의존하지 않는다. 그래도 고쳤다(D-CDC-ADV-1: 파드 IP를 광고한다).
- **자가 회복(D-CDC-LIVE-1):** liveness probe가 `shop-cdc`가 UNASSIGNED나 FAILED이거나 REST API에
  닿지 않는 상태가 약 10분(기동 유예 3분 뒤 60초 간격 10회) 이어지면 Connect를 재시작한다. 아직
  등록되지 않은 커넥터, PAUSED·STOPPED 커넥터는 정상으로 본다. 커넥터가 RUNNING인데 태스크만 멈춘
  경우는 probe가 잡지 못하며, `tests/02`(오프셋 증가)와 `tests/29`가 잡는다.
- **수동 회복이 System OOM을 일으켰다.** 대체 Connect 파드(약 05:50Z)가 컨트롤 플레인 노드
  `master-1`(5.25Gi, 평소 약 75% 사용)에 잡혔다. 기본 스케줄러는 메모리 *요청* 비율이 가장 낮은
  (42%) 이 노드를 고르는데, 실제 사용률은 가장 높다. 이어서 SystemOOM 49건(05:50:26Z–05:51:33Z)이
  났고 MetalLB(speaker, frr-k8s), Alertmanager, 클릭스트림 생성기, Connect 자신(5회)이 OOMKilled됐다.
  클러스터는 스스로 회복했다. 삭제 전에 #516 런북이 요구하는 노드 메모리 사전 확인을 하지 않았다.
  조치: D-CDC-NODE-1은 Connect를 컨트롤 플레인 노드에서 뗀다(required node affinity,
  `debezium.avoidControlPlane: true`). D-CDC-RECREATE-1은 단일 Connect worker를 겹치지 않게
  교체해(`maxSurge: 0`, `maxUnavailable: 1`) 두 worker가 나란히 돌지 않게 한다.
- **probe 재시작 반복에서 빠져나오는 방법:** 재시작으로 고칠 수 없는 이유(예: 원천 장애)로 태스크가
  계속 실패하면 커넥터를 멈춘다. Connect 파드 안에서
  `curl -X PUT localhost:8083/connectors/shop-cdc/pause`(또는 `/stop`). PAUSED·STOPPED 커넥터는
  정상으로 보므로 probe가 재시작을 멈춘다. 원인을 고친 뒤 `/resume`으로 되돌린다.

**다음 단계를 위해:** 브로커가 순차 재시작할 때마다 Connect가 이렇게 멈출 수 있고, Debezium을 TLS
리스너로 옮기는 2단계는 Connect 자체도 재시작한다. 단계마다 태스크 상태를 믿지 말고 `tests/02`와
`tests/29`를 돌린다. CDC가 멈췄는데 probe가 아직 동작하지 않았다면, 먼저 새 Connect 파드가 갈 수
있는 노드와 그 노드의 메모리를 확인한다. Deployment에 컨트롤 플레인 회피 affinity가 있는지
(`kubectl -n streaming get deploy debezium-connect -o jsonpath='{.spec.template.spec.affinity}'`)
보고 `kubectl top nodes`를 돌린다. 2Gi limit을 받을 여유가 있는 워커가 있어야 한다. 그다음에만
Debezium 파드를 지운다: `kubectl -n streaming delete pod -l app=debezium-connect`. 커넥터는 커밋된
오프셋에서 이어 가고, 그 사이 PostgreSQL 슬롯이 WAL을 보존한다(`max_slot_wal_keep_size` 한도).

아직 컨트롤 플레인 노드 `master-1`에 있는 것(목록만, 여기서 바꾸지 않음): local-path
PersistentVolume으로 그 노드에 고정된 Kafka 브로커 `beluga-kafka-mixed-1`과 Strimzi 클러스터
오퍼레이터. 브로커를 옮기려면 데이터를 옮겨야 하므로 별도 결정이다.

단일 노드 클러스터: `debezium.avoidControlPlane: true`(기본값)이면 유일한 노드가 컨트롤 플레인인
경우(Colima 랩처럼) Connect가 Pending으로 남고 CDC가 멈춘다. 그런 클러스터는
`debezium.avoidControlPlane: false`로 둔다.

## 동기화 뒤 확인

1. `kubectl -n streaming get kafka beluga-kafka -o jsonpath='{.status.listeners}'`에 포트 9095의 `tls`가 보인다.
2. `kubectl -n streaming get kafkauser clickstream-gen debezium-connect flink-sql`이 Ready이고 같은 이름의 Secret이 있다(내용은 출력하지 않는다).
3. 생성기 로그에 이벤트 생산이 보이고 평문 연결이 없으며, `events.clickstream`이 계속 늘어난다
   (`tests/03-stream-iceberg.sh`와 Flink `events_sessionization` 잡).
4. 자격 증명 없는 클라이언트는 9095에서 거부된다(익명 접근은 fail closed).
5. Debezium Connect(D-KTLS-4): 기동 로그에 `BOOTSTRAP_SERVERS=...:9095`와 JAAS 줄마다
   `sasl.jaas.config=[hidden]`이 보이고, `shop-cdc`가 RUNNING이며, `tests/02`(CDC 오프셋 증가),
   `tests/29`, `tests/42`(Connect가 9095에 닿고 9092는 드롭)가 통과한다.
6. Flink(D-KTLS-5a): JobManager와 TaskManager가 한 번 재시작했고, 세 `beluga-` 잡이 HA 저장소에서
   다시 RUNNING이다(여전히 9092). `tests/03`과 `tests/42`가 통과하고, JobManager가 9092와 9095 모두에
   닿는다.
