# Debezium Connect 이미지

[English](debezium-connect-image.md) | 한국어

`ghcr.io/dasomel/beluga-debezium-connect`는 PostgreSQL Debezium 커넥터만 담은 Kafka Connect이며
`images/debezium-connect/`에서 빌드합니다(#777). Beluga는 `PostgresConnector`만 실행하고, quay.io는
`quay.io/debezium/connect:3.7.1.Final`이 다시 푸시될 때마다 하루 안팎에 고정한 인덱스를 삭제합니다.

차트는 이 이미지를 digest로 고정합니다(`VERSIONS.md`). 라이브 전환으로 확인하기 전까지는 아래 "증명하지 않은 것"이 남습니다.

## 입력

| 입력 | 고정 방식 |
|---|---|
| `apache/kafka:4.3.2`(Strimzi 브로커와 같은 Kafka 버전) | `Dockerfile`과 `VERSIONS.md`의 인덱스 digest |
| `debezium-connector-postgres-3.7.1.Final-plugin.tar.gz`(Maven Central) | `ADD --checksum`으로 SHA-256 확인. LICENSE, COPYRIGHT, 서드파티 파일은 `/kafka/connect`에 유지 |
| `curl`, `libcurl` 8.23.0-r0(liveness 프로브에 curl 필요) | 정확한 Alpine 리비전. 의존 패키지는 고정하지 않으며, 리비전이 삭제되면 빌드가 실패 |

플러그인에 든 JDBC 드라이버는 PostgreSQL(BSD-2-Clause) 하나입니다. Debezium과 Kafka는 Apache-2.0이고, 베이스에는 각자의
라이선스를 가진 Alpine 패키지와 Temurin JRE가 있습니다.

## 라이선스

이미지 라벨 `org.opencontainers.image.licenses="Apache-2.0"`은 Kafka와 Debezium만 설명하며 이미지 전체에는 맞지 않습니다.
라벨은 다음 이미지 빌드에서 고칩니다. 이미지에는 Apache-2.0 구성 요소 외에 PostgreSQL JDBC(BSD-2-Clause), Temurin JRE
(GPL-2.0 with Classpath Exception), Alpine 패키지가 있고 그중 busybox·apk-tools(GPL-2.0), bash·coreutils·gnupg
(GPL-3.0-or-later) 등은 GPL입니다(베이스의 apk 데이터베이스 기준, musl은 MIT). 이 패키지들은 업스트림 `apache/kafka`
이미지에서 온 그대로이며, 게시하면 Beluga도 배포자가 됩니다. 법률 자문이 아닙니다.

## 빌드, 시험, 게시

`.github/workflows/debezium-connect-image.yml`: PR은 amd64와 arm64 네이티브 러너에서 빌드하고
`scripts/ci/smoke-debezium-connect.sh`를 실행합니다(uid 1000, 읽기 전용 루트, 차트의 평문 환경 변수와 log4j 파일, 일회용
단일 노드 브로커). `main`은 provenance와 SBOM을 붙여 게시하며, 잡 summary의 digest를 채택합니다. 새로 게시한 GHCR 패키지는
보통 private이므로 채택 전에 소유자가 한 번 public으로 바꿉니다.

`tests/test_debezium_connect_image.py`(`make validate`)가 entrypoint를 오프라인으로 확인합니다.

`.github/workflows/debezium-connect-pin.yml`은 차트의 고정 digest가 바뀌면 같은 smoke 테스트를 그 digest에 대해 amd64와 arm64에서
실행합니다(게시 없음). `main` 게시는 PR에서 시험한 바이트가 아니라 다시 빌드한 것이므로, 채택하는 digest는 이 잡이 확인합니다.

## 로깅

차트는 Log4j 1.x 파일을 `/kafka/config/log4j.properties`에 마운트합니다. Kafka 4는 Log4j 2를 쓰며,
`KAFKA_LOG4J_OPTS`가 `log4j.configuration` properties 파일을 가리키면 `kafka-run-class.sh`가 1.x 호환 모드를 켭니다
(deprecation 안내를 출력). 업스트림도 같은 방식입니다. 로그 디렉터리는 `/kafka/logs`입니다.

## 업스트림과 의도적으로 다른 점

| 업스트림 `debezium/connect` 3.7.1.Final | 이 이미지 |
|---|---|
| 모든 Debezium 커넥터, 컨버터, Jolokia, OTel, scripting | PostgreSQL 커넥터 3.7.1.Final만(업스트림 플러그인 디렉터리와 같은 파일), Kafka의 JSON 컨버터와 `DirectoryConfigProvider` |
| Fedora 41(glibc)의 Kafka 4.3.1, OpenJDK 21 | `apache/kafka` Alpine(musl)의 Kafka 4.3.2, Temurin JRE 21 |
| 이미지 볼륨 `/kafka/config`에 worker 설정을 씀 | `/tmp/connect-distributed.properties`(0600)에 씀 |
| 값이 `sed`와 properties 파서를 거침(`&`, `\`, `@`가 값을 바꿈) | 값을 그대로 씀 |
| 정해진 비밀 이름 목록 외의 값은 출력 | 속성과 변수 이름만 출력 |
| flush 간격, 컨버터, 종료 제한 시간은 기본값이 `CONNECT_*`를 덮어씀 | `CONNECT_*`가 기본값을 덮어씀. 짧은 이름(`BOOTSTRAP_SERVERS`, `GROUP_ID`, `*_STORAGE_TOPIC`, `ADVERTISED_HOST_NAME`)은 여전히 우선 |
| `BOOTSTRAP_SERVERS`, `GROUP_ID`에 대체값 있음 | 필수. config·offset 저장 토픽도 필수 |
| `ADVERTISED_HOST_NAME`을 `ip addr`로 추정 | 주지 않으면 설정하지 않음(Kafka가 호스트 이름 사용) |
| `rest.port`, `rest.host.name` 설정 | 설정하지 않음: Kafka 4는 둘 다 무시하며 REST는 8083에서 수신 |
| `LOG_LEVEL`, `CONNECT_LOG4J_*`, `KEY_CONVERTER`, `VALUE_CONVERTER`, `APICURIO_REGISTRY`, `ENABLE_APICURIO_CONVERTERS`, `ENABLE_DEBEZIUM_SCRIPTING`, `ENABLE_JOLOKIA`, `ENABLE_OTEL`, `ENABLE_JMX_EXPORTER` | 값이 비어 있지 않으면(`false` 포함) 기동 실패 |
| `ENABLE_DEBEZIUM_KC_REST_EXTENSION`, `ENABLE_CHRONICLE_QUEUE`, `OFFSET_FLUSH_INTERVAL_MS`, `OFFSET_FLUSH_TIMEOUT_MS`, `SHUTDOWN_TIMEOUT`, `ADVERTISED_PORT`, `REST_PORT`, `REST_HOST_NAME`, `HOST_NAME`, `SENSITIVE_PROPERTIES`, JMX/JFR 변수 | 아무 안내 없이 무시. 설정은 `CONNECT_*`로 |
| 값의 바이트를 제한하지 않음 | 값의 제어 문자와 비ASCII 문자를 거부 |
| 컨테이너 사용자 `kafka`(1001) | 차트가 지정하는 uid 1000 |
| 이미지 볼륨 `/kafka/*` | 베이스의 사용하지 않는 볼륨 `/etc/kafka/secrets`, `/mnt/shared/config`, `/var/lib/kafka/data`를 상속 |

## 롤백

이전의 `quay.io/debezium/connect:3.7.1.Final@sha256:6b01dc39…`는 quay.io에서 삭제됐습니다. 도입 PR을 revert하면 그 이미지를
아직 캐시한 노드에서만 동작합니다(2026-12-23에 현재 Vagrant 클러스터의 worker-3으로 보고됐고 여기서 다시 확인하지 않음. 이미지 GC로 사라질 수 있음).
현실적인 롤백은 이전의 자체 이미지 digest(이번 첫 도입에는 없음)이거나, 새 업스트림 digest를 다시 고정하는 것입니다(하루
안팎에 삭제될 수 있음). 새 이미지가 저장 토픽에 쓴 뒤 업스트림 이미지로 돌아가는 것도 확인하지 않았습니다.

## 증명하지 않은 것

- Strimzi CA를 쓰는 TLS 위의 SCRAM-SHA-512.
- 실제 PostgreSQL 복제 슬롯, 등록한 `shop-cdc` 커넥터, 변경 이벤트.
- 업스트림 이미지가 쓴 기존 config·offset·status 토픽에서 이어받기.
- 클러스터에서의 동작: musl의 DNS, 메모리 사용량, 프로브, 파드 재시작.
