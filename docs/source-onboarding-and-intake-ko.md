# 거버넌스 기반 소스 온보딩, 외부 연동 및 수집 정합성 검증 프레임워크 (제안)

[English](source-onboarding-and-intake.md) | 한국어

관련 이슈: #71, #75, #77, #78, #82.

> **상태: 제안 (PROPOSAL). 문서 전용.** 본 문서로 변경되는 매니페스트, DAG, 스크립트, 정책, 레지스트리 또는 `VERSIONS.md` 값은 없으며, 어떠한 커넥터나 파이프라인도 배포되지 않습니다. 저장소 관련 서술은 `origin/main` 커밋 `d424c38` 기준 `file:line` 실측에 근거합니다. 라이브 클러스터 사실은 2026-10-08 지정된 격리 kubeconfig(`/private/tmp/claude-501/-Users-m-Documents-IdeaProjects-20-dasomel-mdp/428036c9-2f2b-4b75-b009-3cf5a1d348da/scratchpad/kubeconfig`)로 실행한 읽기 전용 조회에 기반하며, 실측하지 못한 항목은 **라이브 미검증(not verified live)**으로 명시합니다. 외부 표준은 2026-10-08 열람한 공식 문서에 근거합니다([참고 문헌](#8-참고-문헌)). **제안(Proposed)**으로 표기된 항목은 설계 제안이며 현재 구현되어 있지 않습니다.

관련 문서:
- [`medallion-architecture-ko.md`](medallion-architecture-ko.md) (브론즈 적재, 스키마 진화 및 미결 결정 Q1–Q7)
- [`data-standards-ko.md`](data-standards-ko.md) 및 [`policies/data-standards.yaml`](../policies/data-standards.yaml) (메타데이터 기준선, 식별자 명명 규칙, 분류값 `internal` 및 `pii`)
- [`data-contract-standard-ko.md`](data-contract-standard-ko.md) (Open Data Contract Standard 기준선)
- [`data-quality-framework-ko.md`](data-quality-framework-ko.md) (품질 차원, 게이트 메커니즘)
- [`lineage-and-metadata-quality-ko.md`](lineage-and-metadata-quality-ko.md) (리니지 전파 및 메타데이터 완전성)
- [`pii-classification-enforcement-ko.md`](pii-classification-enforcement-ko.md) (데이터 민감도 및 마스킹 규칙)
- [`data-lifecycle-policy-ko.md`](data-lifecycle-policy-ko.md) (보존 훅 및 스냅샷 만료)

---

## 1. 목적 및 이슈 매핑

본 제안은 데이터 수집 및 거버넌스와 밀접하게 연계된 5개 이슈를 단일 플랫폼 수집 아키텍처로 통합합니다:
1. **이슈 #71**: 이기종 소스 온보딩 프레임워크 (소스 등록, 브론즈 적재, 재생 가능성).
2. **이슈 #75**: 데이터베이스 스키마 발견, 프로파일링 및 리버스 엔지니어링 프레임워크 (PostgreSQL, MySQL, Oracle, MSSQL).
3. **이슈 #77**: OpenAPI 및 비관계형 소스를 위한 외부 API 커넥터 프레임워크 (인증, 페이지네이션, 레이트 리밋, 재시도).
4. **이슈 #78**: OpenAPI 기반 외부 연동 계약 및 스키마 거버넌스 (드리프트 감지, 계약 버전 관리).
5. **이슈 #82**: 거버넌스 기반 데이터 수집 제어 평면 및 소스-플랫폼 정합성 조정 (실행 라이프사이클, Iceberg 스냅샷별 레코드 건수 및 체크섬 일치).

| 이슈 | 인수 조건 (Acceptance Criterion) | 다루는 절 |
|---|---|---|
| #71 | 주요 소스 클래스별 최소 1개 소스를 문서화된 템플릿으로 온보딩 | 4.1 |
| #71 | 브론즈 데이터셋에 일관된 수집 메타데이터(`_ingest_ts`, `_source_ref` 등) 포함 | 4.1 |
| #71 | 스키마 변경 및 이상 레코드가 문서화된 격리(quarantine) 동작을 따름 | 4.1 |
| #71 | 재생 및 백필이 의도치 않은 중복 없이 결정론적으로 동작 | 4.1, 4.5 |
| #71 | 소스에서 브론즈까지 리니지 및 소유권 가시성 확보 | 4.1, 4.5 |
| #71 | 거버넌스/보안 메타데이터 누락 시 프로덕션 온보딩 사전 검사(preflight) 실패 | 4.1, 5.1 |
| #75 | 대표 RDBMS(PostgreSQL, MySQL, Oracle, MSSQL)를 문서화된 어댑터로 발견 가능 | 4.2 |
| #75 | 데이터베이스 엔진 간 일관된 표준 스키마 모델 생성 | 4.2 |
| #75 | 키, 관계, 인덱스 및 제약조건 캡처 | 4.2 |
| #75 | 무제한 전체 테이블 스캔 없이 행/열 통계를 포함한 프로파일링 보고서 생성 | 4.2 |
| #75 | 정책 모델에 따라 PII 후보를 분류하고 샘플 데이터 보호 | 4.2 |
| #75 | 두 번의 발견 실행 결과를 비교(diff)하여 스키마/프로파일 변경 감지 | 4.2 |
| #75 | 최소 권한 발견 자격증명 및 오픈소스 라이선스 준수 | 4.2 |
| #77 | OpenAPI로 기술된 대표 소스를 재사용 가능한 커넥터 패턴으로 등록 및 수집 | 4.3, 4.4 |
| #77 | 커넥터 코드 변경 없이 OAuth2 및 API 키 자격증명을 안전하게 주입하고 로테이션 | 4.3 |
| #77 | 페이지네이션, 레이트 리밋, 재시도 및 증분 추출 시연 | 4.3 |
| #77 | 원본 페이로드 및 출처 보존, HTTP 장애 관측 및 격리 처리 | 4.3 |
| #77 | 외부 제공자 의존 없이 목(mock) API를 상대로 커넥터 테스트 실행 | 4.3, 5.3 |
| #78 | OpenAPI 3.x 규격을 등록, 검증, 버전 관리하고 커넥터 계약으로 활용 | 4.4 |
| #78 | 파괴적(breaking) 변경과 비파괴적 API 변경을 자동 검사로 감지 | 4.4 |
| #78 | 선언된 계약 대비 관측된 페이로드 드리프트 보고 | 4.4 |
| #78 | OpenAPI가 없는 API는 동등한 거버넌스 스키마 경로 사용 | 4.4 |
| #82 | 대표 DB, API, 에지, 파일 플로우의 라이프사이클 및 상태 가시화 | 4.5 |
| #82 | 소스 대 플랫폼 정합성 조정이 의도적 불일치를 감지 | 4.5, 5.4 |
| #82 | 부분/중복 전송을 결정론적으로 감지하고 처리 | 4.5 |
| #82 | 재생/복구 증적 보존 | 4.5 |
| #82 | 신선도 및 SLA 위반을 카탈로그/품질 메타데이터에 노출 | 4.5 |

---

## 2. 현재 상태 (검증됨)

### 2.1 저장소 아티팩트 (코드 및 매니페스트)

현재 플랫폼은 특정 수집 컴포넌트를 구현하고 있으나, 범용적인 온보딩 및 수집 제어 평면은 부재합니다:

- **Debezium CDC 수집**:
  - Debezium Kafka Connect는 `gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml`의 독립 Deployment `debezium-connect`로 배포되어 이미지 `ghcr.io/dasomel/beluga-debezium-connect`(Debezium PostgreSQL 커넥터 3.7.1.Final)(digest 고정, [`VERSIONS.md`](../VERSIONS.md))을 사용하며, 포트 8083의 Service `debezium-connect`를 엽니다. Kafka에는 KafkaUser `debezium-connect`로 SCRAM-SHA-512-over-TLS 리스너(9095)에 씁니다(D-KTLS-4, [Kafka TLS 전환](kafka-tls-migration-ko.md)).
  - 커넥터 등록 Job `debezium-register-shop`(같은 파일)은 `http://debezium-connect.streaming.svc.cluster.local:8083/connectors/shop-cdc/config`에 멱등한 HTTP PUT 요청을 보내 `shop-cdc` 커넥터를 등록합니다.
  - 커넥터 설정(Job의 요청 본문)은 `io.debezium.connector.postgresql.PostgresConnector`, 호스트 `postgres-main-rw.database.svc.cluster.local`, 데이터베이스 `shop`, 토픽 접두사 `cdc.shop`, 복제 슬롯 `beluga_shop_slot`, 테이블 목록 `public.orders,public.customers,public.cdc_heartbeat`를 지정합니다.
  - 운영 테이블 `public.cdc_heartbeat`는 10초 단일 행 UPSERT이며 `filtered` / `dbz_publication`에 포함됩니다. 두 heartbeat 토픽은 GitOps KafkaTopic으로 생성하고 Flink는 업무 토픽만 명시 구독합니다. [WAL 복구·탐지 런북](runbooks/cdc-slot-wal-retention-ko.md)을 따릅니다.
  - 데이터베이스 암호(D-CDC-SECRET-1, #609): 요청 본문에는 값이 아니라 config provider 참조 `${dir:/pg-cdc:password}`가 들어가며 훅은 Secret을 읽지 않습니다. Debezium Connect가 `/pg-cdc`에 읽기 전용으로 마운트한(Deployment의 볼륨 `pg-cdc`) Secret `postgres-admin-credential`의 `password` 키에서 값을 풉니다. #609 이전에는 훅이 Secret을 읽어 `sed`로 본문에 암호를 넣었습니다.
- **Iceberg로의 스트리밍 수집 (Flink SQL)**:
  - Flink SQL 파이프라인이 CDC Kafka 토픽을 읽어 Iceberg 테이블로 직접 적재합니다(`gitops/charts/beluga-data/files/flink-sql/cdc_customers.sql:1-62`, `cdc_orders.sql:1-67`, `events_sessionization.sql:1-73`).
  - `cdc_customers.sql`에서 Flink는 `http://lakekeeper.lakehouse.svc.cluster.local:8181/catalog`(`:10-21`)의 Lakekeeper REST 카탈로그에 연결하고, `format-version = '2'` 및 `write.upsert.enabled = 'true'`(`:50-51`) 설정으로 `lakekeeper.lake.customers`(`:42-52`)에 씁니다.
  - 수집 토픽은 `cdc.shop.public.customers`이며 포맷은 `debezium-json`(`:34-40`)입니다. 체크포인트 간격은 30초로 강제되어 있습니다(`:2`).
  - [`medallion-architecture-ko.md`](medallion-architecture-ko.md) 4절(`:98-138`)에서 확인된 바와 같이, 이 테이블들은 불변의 브론즈 원본 복사본 없이 타입 변환과 중복 제거를 거쳐 `lake` 네임스페이스로 바로 업서트됩니다.
- **Airflow 오케스트레이션**:
  - Airflow 3.4.0(`VERSIONS.md:36`)의 실행 executor는 `LocalExecutor`(단일 파드 다중 프로세스)입니다; `KubernetesExecutor` 전환은 `D-AIRFLOW-EXECUTOR` 탈출구(`orchestration` ns RBAC, pod template, `kubernetes_executor.namespace`)가 필요합니다(`gitops/charts/beluga-data/templates/07-airflow.yaml:186-196`).
  - 네임스페이스 `orchestration`의 Airflow ServiceAccount `airflow`는 `orchestration`(`07-airflow.yaml:8-34`) 및 `analytics`(`:39-60`) 네임스페이스에서 파드에 대한 `create`, `get`, `list`, `watch`, `delete`, `patch` 권한을 갖는 Role/RoleBinding `airflow-pod-operator`를 보유합니다(`:14-16, 45-47`).
  - 현재 존재하는 유일한 DAG는 `iceberg_table_maintenance`(`gitops/charts/beluga-data/files/dags/iceberg_maintenance.py:1-53`)이며, `KubernetesPodOperator`를 통해 Trino 상에서 컴팩션과 스냅샷 만료를 실행합니다(`:24-50`). 현재 데이터 수집이나 정합성 조정 전용 DAG는 없습니다.
- **데이터 표준 및 거버넌스**:
  - [`policies/data-standards.yaml`](../policies/data-standards.yaml)은 필수 테이블 메타데이터(`owner`, `classification`, `description`, `retention`, `freshness`) 및 열 메타데이터(`description`, `classification`)를 정의합니다(`:25-28`). 허용 분류값은 `internal`과 `pii`로 제한됩니다(`:28`).
  - 스키마 발견은 정적입니다. `policies/data-standards.yaml`에 DDL 원천 파일이 나열되어 있으며(`:8-16`), `make validate` 시 `scripts/ci/check-data-standards.py`로 검증됩니다.
  - 공식 API 계약(OpenAPI 규격) 및 수집 정합성 매니페스트는 부재합니다(`docs/critical-interfaces-inventory.md:78`에서 공식 계약 아티팩트 미수립 확인).
- **메타데이터 및 거버넌스 엔진**:
  - Lakekeeper v0.15.1(`VERSIONS.md:40`)이 SeaweedFS S3를 스토리지로 하는 `lake` 웨어하우스의 Iceberg REST 카탈로그를 관리합니다(`gitops/charts/beluga-data/templates/12-lakekeeper-bootstrap.yaml:1-120`).
  - OpenMetadata 2.1.1(`VERSIONS.md:43`) 및 OpenSearch 3.10.1(`VERSIONS.md:44`)이 `gitops/charts/beluga-data/templates/11-openmetadata.yaml:1-348`에 정의되어 있습니다.

### 2.2 라이브 클러스터 상태 (2026-10-08 실측)

지정된 kubeconfig를 통해 다음 사실을 읽기 전용으로 확인했습니다:
- **활성 워크로드**:
  - `streaming` 네임스페이스: 파드 `debezium-connect-848597646b-6kcnv` 정상 실행 중(`Running`, 1/1); Job `debezium-register-shop-6jkws` 완료(`Completed`, 0/1); Flink 파드 `flink-cluster-787f4dd587-gjl4r`, `flink-cluster-taskmanager-2-1`, `flink-cluster-taskmanager-2-2` 실행 중(`Running`, 1/1); Kafka 브로커 파드 `beluga-kafka-mixed-0`, `1`, `2` 실행 중.
  - `database` 네임스페이스: 파드 `postgres-main-1` 실행 중(`Running`, 1/1); Job `shop-seed-smvcc` 완료(`Completed`).
  - `orchestration` 네임스페이스: 파드 `airflow-webserver-798bf8db59-2nzgt` 실행 중(`Running`, 1/1).
  - `lakehouse` 네임스페이스: 파드 `lakekeeper-66bbf6776c-dtpcx` 실행 중(`Running`, 1/1).
  - `governance` 네임스페이스: 파드 `openmetadata-5547c79cb5-6vm9j` 및 `opensearch-65c94b9f97-hszx2` 실행 중(`Running`, 1/1).
  - `storage` 네임스페이스: 파드 `seaweedfs-0` 실행 중(`Running`, 1/1).
- **네트워크 경계**: `04b-lakehouse-network-policy.yaml`에 의해 Lakekeeper 8181 포트 수신은 Trino, Flink, APISIX로 제한되며, Airflow는 Lakekeeper REST에 직접 접근할 수 없습니다.

---

## 3. 인수 조건 대비 격차 분석

| 식별자 | 내용 | 근본 원인 및 현재 상태 |
|---|---|---|
| G-INT-1 | 이기종 소스를 위한 통합 온보딩 템플릿 및 라이프사이클 부재 (#71) | 수집 경로가 Flink SQL 스크립트와 Debezium 등록 Job에 하드코딩되어 있습니다. 신규 소스 등록을 위한 선언적 YAML 모델이 없습니다. |
| G-INT-2 | 브론즈를 우회하여 실버 형태의 테이블로 직접 적재 (#71) | `cdc_customers.sql`과 `cdc_orders.sql`이 `lake.customers` 및 `lake.orders`로 직접 업서트합니다. 원본 CDC 엔벨로프와 수집 메타데이터가 Iceberg에 보존되지 않습니다. |
| G-INT-3 | 데이터베이스 스키마 자동 발견 및 프로파일링 부재 (#75) | 스키마가 SQL DDL에 수동 작성되어 `policies/data-standards.yaml`에 복제되어 있습니다. 라이브 DB에서 제약조건, 근사 통계, PII 감지를 수행하는 자동 리플렉션이 없습니다. |
| G-INT-4 | 최소 권한 프로파일링 역할 부재 (#75) | 현재 Debezium 등록 및 시딩 작업이 슈퍼유저 성격의 `beluga_admin`으로 연결됩니다(`03-strimzi-kafka.yaml:261`). 리소스 제한이 적용된 읽기 전용 프로파일링 전용 역할이 없습니다. |
| G-INT-5 | 외부 API 커넥터 프레임워크 부재 (#77) | 플랫폼이 PostgreSQL CDC와 내부 Kafka 클릭스트림 이벤트만 처리합니다. HTTP/REST 페이지네이션, 레이트 리밋(HTTP 429), 지수 백오프를 처리하는 런타임이 없습니다. |
| G-INT-6 | OpenAPI 계약 거버넌스 및 드리프트 감지 부재 (#78) | OpenAPI 3.x 규격이 등록·버전 관리되지 않으며 인입 페이로드와 대조되지 않습니다. 스키마 변경 시 하류 변환 작업이 조용히 중단될 위험이 있습니다. |
| G-INT-7 | 수집 제어 평면 및 소스-플랫폼 정합성 조정 부재 (#82) | 계획 레코드 대비 실제 수신 레코드를 추적하거나 소스 건수를 Iceberg 스냅샷 메타데이터(`total-records`)와 비교하는 메커니즘이 없습니다. 누락이나 중복 적재를 사전에 감지하지 못합니다. |

---

## 4. 제안 내용 (Proposed)

### 4.1 통합 소스 온보딩 프레임워크 (이슈 #71)

#### 4.1.1 지원 소스 클래스
Beluga는 5가지 표준 소스 클래스를 정의합니다:
1. **관계형 / CDC (Relational / CDC)**: Debezium Connect를 통해 Kafka 토픽으로 지속 캡처되는 RDBMS 소스(PostgreSQL, MySQL, Oracle, MSSQL) 또는 배치 JDBC 쿼리 추출 소스.
2. **외부 API (External API)**: OpenAPI 3.x로 기술된 HTTP/REST 엔드포인트, SaaS 내보내기 및 웹훅.
3. **파일 / 배치 오브젝트 스토리지 (Files / Batch)**: SeaweedFS S3 또는 외부 스토리지로 전달되는 구분자 텍스트(CSV, TSV), JSON Lines, Parquet 파일.
4. **스트리밍 메시지 버스 (Streaming)**: 외부 Kafka 토픽, MQTT 및 이벤트 스트림.
5. **비정형 및 미디어 (Unstructured & Media)**: SeaweedFS S3에 직접 저장되고 Iceberg 매니페스트 테이블로 관리되는 문서(PDF, Word), 로그 아카이브, 오디오/비디오 파일.

#### 4.1.2 선언적 소스 등록 스키마
모든 소스는 배포 전 Git의 `sources/<domain>/<source_name>.yaml` 경로에 선언적으로 등록되어야 합니다. 필수 메타데이터가 누락된 경우 CI 사전 검사에서 차단됩니다:

```yaml
# 제안: sources/shop/shop_postgres_customers.yaml
apiVersion: beluga.data/v1alpha1
kind: SourceRegistration
metadata:
  name: shop-postgres-customers
  domain: shop
spec:
  owner: data-platform
  classification: pii             # 'internal' 또는 'pii' 필수 (policies/data-standards.yaml 준수)
  sourceClass: relational-cdc     # relational-cdc | external-api | file-batch | stream | unstructured
  freshnessSLA: PT15M             # ISO-8601 기간
  retention: P365D                # ISO-8601 기간
  ingestionMode: continuous-cdc   # continuous-cdc | scheduled-batch | event-stream | webhook
  connection:
    secretRef:
      name: shop-cdc-source-credential
      namespace: streaming
  targetBronze:
    namespace: bronze_shop
    tableName: cdc_customers
    partitionBy: "day(_ingest_ts)"
  schemaContractRef: contracts/shop/customers-contract.yaml
```

#### 4.1.3 표준 브론즈 수집 계약
[`medallion-architecture-ko.md`](medallion-architecture-ko.md) 3절(`:90-93`) 및 7절(`:225-238`)에 따라, 모든 브론즈 Iceberg 테이블은 원본 페이로드를 보존하며 공통 수집 메타데이터 열을 추가해야 합니다:

| 열 이름 | Iceberg 타입 | 설명 |
|---|---|---|
| `_raw` | `STRING` | 수정되지 않은 원본 레코드 페이로드(JSON 문자열 또는 인코딩 문자열). Iceberg format-version 2의 호환성을 위해 `STRING`으로 저장(`medallion-architecture.md:92`). |
| `_ingest_ts` | `TIMESTAMP(6)` | 브론즈에 레코드가 기록된 UTC 타임스탬프. |
| `_source_system` | `STRING` | 등록된 소스 식별자(예: `shop-postgres`). |
| `_source_ref` | `STRING` | 소스 시스템 내 좌표(Kafka `topic/partition/offset`, 파일 S3 URI + SHA-256 체크섬, 또는 API 요청 ID + 커서). |
| `_batch_id` | `STRING` | 수집 제어 평면이 발급한 수집 실행 UUID. |
| `_schema_version` | `STRING` | 수집 시점의 유효 계약/스키마 버전 문자열. |

#### 4.1.4 이상 레코드 격리(Quarantine) 처리
- 브론즈 적재 중 파싱할 수 없거나 와이어 포맷 규칙을 위반한 레코드는 동일 브론즈 네임스페이스의 격리 테이블 `<bronze_table>_quarantine`으로 라우팅됩니다.
- 격리 테이블은 `_raw`, `_ingest_ts`, `_source_ref`, `_batch_id` 외에 `_error_code`, `_error_message`를 함께 보관합니다.
- 격리 레코드는 원본 데이터셋의 최고 민감도 분류(기본 `pii`)를 계승하며 분석가의 접근이 엄격히 차단됩니다(`medallion-architecture.md:84-85, 179-181`).

#### 4.1.5 결정론적 재생 및 백필
- 재생은 원천 시스템을 다시 찌르지 않고 브론즈 스냅샷에서 수행합니다(`medallion-architecture.md:218-219`).
- 하류 실버 테이블로의 백필은 비즈니스 키(`customer_id`, `order_id`)를 기준으로 결정론적 `MERGE INTO` 연산을 수행하여 중복 레코드 없이 멱등성을 보장합니다.

---

### 4.2 데이터베이스 스키마 발견, 프로파일링 및 리버스 엔지니어링 (이슈 #75)

#### 4.2.1 확장 가능한 DB 발견 엔진
Beluga는 네임스페이스 `orchestration`에서 Airflow `KubernetesPodOperator` 작업으로 구동되는 컨테이너 기반 스키마 발견 엔진을 도입합니다:
- **핵심 기술**: Python 3.12 기반 SQLAlchemy 2.0 (MIT 라이선스) 및 공식 방언 드라이버.
- **지원 어댑터**:
  - PostgreSQL: `psycopg2-binary` (예외 조항 포함 LGPL / BSD 호환) 또는 `asyncpg` (Apache-2.0).
  - MySQL / MariaDB: `PyMySQL` (MIT 라이선스).
  - Microsoft SQL Server: `pymssql` (LGPL) 또는 FreeTDS ODBC.
  - Oracle: `python-oracledb` (Apache-2.0 / Universal Permissive License).
- **라이선스/SBOM 준수**: 현재 Beluga 기준선 정책(`policies/license-policy.yaml`)의 승인 라이선스는 `Apache-2.0`, `PostgreSQL License`, `OpenLDAP Public License 2.8`, `curl License`, `PSF License 2.0`으로 한정되어 있습니다(Grafana 한정 `AGPL-3.0` 예외 2026-11-09, `license_change_reviews` — 수정 없는 업스트림 이미지만, 다른 AGPL 컴포넌트는 각자 검토 항목 필요). 다른 라이선스를 갖는 드라이버 및 프로파일링 라이브러리(SQLAlchemy/PyMySQL의 MIT, psycopg2/pymssql의 LGPL 등)는 아직 승인 목록에 포함되어 있지 않습니다. 따라서 프로파일링 컨테이너 빌드 전 별도의 라이선스 변경 검토(`policies/license-policy.yaml:license_change_reviews`) 및 공식 승인이 선행되어야 합니다(결정 사항 OD-INT-6 참조). 카피레프트 전용(GPL) 드라이버는 프로덕션 컨테이너 빌드에서 전면 배제됩니다.

#### 4.2.2 검사 범위 및 표준 스키마 모델
발견 엔진은 소스 카탈로그를 조회하여 다음 정보를 표준 스키마 형태로 추출합니다:
- 테이블, 뷰, 머티리얼라이즈드 뷰.
- 열 정보: 이름, 서수(ordinal), 원천 데이터 타입, 매핑된 Iceberg 표준 데이터 타입, null 허용 여부, 기본값, 문자 길이, 숫자 정밀도 및 스케일.
- 제약조건: 기본키(PK), 외래키(FK, 참조 테이블 및 열 포함), 유니크 제약, 체크 제약.
- 인덱스: 인덱스명, 대상 열 목록, 고유 인덱스 플래그.

**표준 타입 매핑 표 (제안)**:

| 원천 DB 타입 (PostgreSQL / MySQL / Oracle / MSSQL) | Beluga 표준 / Iceberg 타입 |
|---|---|
| `INT`, `INTEGER`, `SERIAL`, `NUMBER(9,0)` | `INTEGER` |
| `BIGINT`, `BIGSERIAL`, `NUMBER(18,0)` | `BIGINT` |
| `NUMERIC(p,s)`, `DECIMAL(p,s)`, `NUMBER(p,s)` | `DECIMAL(precision, scale)` |
| `VARCHAR`, `TEXT`, `CHAR`, `NVARCHAR`, `CLOB` | `STRING` |
| `BOOLEAN`, `TINYINT(1)`, `BIT` | `BOOLEAN` |
| `FLOAT`, `REAL`, `FLOAT4`, `BINARY_FLOAT` | `FLOAT` |
| `DOUBLE PRECISION`, `FLOAT8`, `BINARY_DOUBLE` | `DOUBLE` |
| `DATE` | `DATE` |
| `TIMESTAMP`, `DATETIME2`, `TIMESTAMP WITHOUT TIME ZONE` | `TIMESTAMP(6)` |
| `TIMESTAMPTZ`, `TIMESTAMP WITH TIME ZONE` | `TIMESTAMPTZ` |
| `JSON`, `JSONB` | `STRING` (Iceberg v2 표현) |
| `BYTEA`, `BLOB`, `VARBINARY` | `BINARY` |

#### 4.2.3 안전하고 제한된 프로파일링 및 리소스 제약
운영 DB에 부하를 주지 않도록 다음과 같은 제약을 강제합니다:
- **엄격한 쿼리 제한**: 100,000행을 초과하는 미파티션 테이블에 대한 전체 테이블 스캔을 금지합니다.
- **샘플링**: 통계 수집 시 `TABLESAMPLE SYSTEM (5)` (PostgreSQL) 또는 제한된 샘플링(`SELECT ... FROM (SELECT ... FROM table LIMIT 10000) sample`)을 사용합니다.
- **수집 통계**:
  - 테이블 수준: 근사 레코드 수(`pg_class.reltuples` / `information_schema`), 물리 크기.
  - 열 수준: null 비율(%), 근사 카디널리티(HyperLogLog / 샘플 `COUNT(DISTINCT)`), 최소/최대값(숫자/일시 비PII 필드 대상), 평균 문자 길이.
- **리소스 한도**: 프로파일링 파드는 Kubernetes 리소스 한도(`limits.cpu: "1000m"`, `limits.memory: "1Gi"`)와 30초 쿼리 타임아웃(`statement_timeout = '30000'`)을 엄격히 적용받습니다.

#### 4.2.4 PII 후보 감지 및 샘플 마스킹
- 발견 엔진은 열 이름, 코멘트 및 샘플 데이터를 정규식 휴리스틱(이메일, 전화번호, 주민등록번호, 신용카드 번호 등)과 대조합니다.
- 일치하는 열은 후보 메타데이터에 `classification: pii`로 자동 플래그 지정됩니다.
- **샘플 보호**: 수집된 샘플 데이터는 리포트에 기록되기 전 인메모리에서 즉시 마스킹 처리(예: `user@domain.com` → `u***@domain.com`)됩니다. 원본 PII는 발견 산출물에 절대 저장되지 않습니다.

#### 4.2.5 최소 권한 발견 계정
프로파일링은 데이터베이스 최고 관리자 계정으로 실행되지 않습니다. DB별 전용 최소 권한 역할을 생성합니다:
- PostgreSQL 예시:
  ```sql
  CREATE ROLE beluga_profiler WITH LOGIN PASSWORD '...';
  GRANT CONNECT ON DATABASE shop TO beluga_profiler;
  GRANT USAGE ON SCHEMA public TO beluga_profiler;
  GRANT SELECT ON ALL TABLES IN SCHEMA public TO beluga_profiler;
  ALTER ROLE beluga_profiler SET statement_timeout = '30s';
  ```

#### 4.2.6 발견 실행 간 드리프트 감지
각 실행 결과는 표준 JSON 아티팩트 `discovery/<source_id>/<timestamp>.json`에 저장됩니다. CI 또는 Airflow diff 작업이 연속된 스냅샷을 비교합니다:
- 비파괴적 변경 (새로운 null 허용 열 추가): 자동 계약 업데이트 후보로 등록.
- 파괴적 변경 (열 삭제, 데이터 타입 축소, 키 변경): 경보를 발령하고 파이프라인 자동 승격을 차단.

---

### 4.3 외부 API 커넥터 프레임워크 (이슈 #77)

#### 4.3.1 커넥터 구조 및 런타임
외부 API 커넥터는 네트워크와 의존성을 격리하기 위해 Airflow `KubernetesPodOperator`를 통해 컨테이너 작업으로 실행됩니다:
- **인증 핸들러**:
  - OAuth2 Client Credentials 및 Refresh Token 기반 Authorization Code.
  - OIDC / 서비스 계정 JWT.
  - API 키 (HTTP 헤더 또는 쿼리 파라미터 주입).
  - Kubernetes Secret에서 마운트한 클라이언트 인증서를 사용하는 상호 TLS(mTLS).
- **자격증명 관리**: 인증 정보는 Kubernetes Secret(`secretKeyRef`)에 보관되며 코드나 DAG 파일에 하드코딩되지 않습니다.

#### 4.3.2 데이터 추출 및 복원력 패턴
- **페이지네이션**: 커서 기반(`next_cursor`), 오프셋/리밋(`offset`, `limit`), 페이지 번호(`page`, `size`), Link 헤더(`RFC 5988`) 방식을 지원합니다.
- **레이트 리밋 및 스로틀링**: 제공자의 쿼터에 맞춘 토큰 버킷 알고리즘을 클라이언트 측에 구현합니다.
- **HTTP 429 대응**: 응답의 `Retry-After` 헤더를 준수하며, 지수 백오프와 지터를 적용하여 최대 5회 재시도합니다.
- **증분 추출**: SeaweedFS S3에 마지막 성공 워터마크(`last_extracted_updated_at` 또는 시퀀스 ID)를 상태 파일로 커밋하여 증분 수집을 보장합니다.
- **서킷 브레이커**: 연속 3회 5xx 응답 또는 인증 실패 시 작업을 즉시 중단하고 인시던트 레코드를 남깁니다.

#### 4.3.3 웹훅 수집 경로
이벤트 구동형 API의 경우:
- 외부 웹훅은 APISIX 인그레스 게이트웨이(`apisix.platform-system.svc.cluster.local`)에서 수신합니다.
- APISIX가 HMAC 서명을 검증한 후 원본 페이로드를 전용 Kafka 토픽 `webhooks.<source_domain>.<event_type>`으로 전달합니다.
- Flink SQL 또는 Airflow가 해당 토픽을 소비하여 브론즈 테이블에 적재합니다.

#### 4.3.4 구현된 범위: 오프라인 참조 추출기 라이브러리 (이슈 #77)

존재하는 것(stdlib만 사용, 오프라인 실행, `make validate`가 `tests/test_api_extract.py` 실행; 정적/단위 증거만 해당하며 실제 API나 클러스터에는 접속하지 않음):
- **라이브러리** `scripts/api_extract.py`. `scripts/intake_reconcile.py`처럼 `scripts/` 아래 평평한 모듈로 두었습니다(이 저장소에는 `dags/`나 `ingest/` Python 트리가 없으며, 이후 Airflow 러너 이미지가 import할 수 있음). 테스트 `tests/test_api_extract.py`는 `127.0.0.1` 임시 포트의 프로세스 내 `http.server`와 raw 소켓을 상대로 하며, sleep·RNG·벽시계·단조 시계를 주입하므로 재시도 테스트는 대기하지 않습니다(slow-drip 테스트만 실시간 약 1초 대기).
- **페이지네이션** `paginate()`: 본문 필드 커서(`CursorPagination(mode="body")`), `Link: <...>; rel="next"` 헤더 커서(`mode="link"`, 다음 URL은 동일 origin이어야 함), `OffsetPagination`(`offset`/`limit`, 선택적으로 짧은 페이지에서 중단). 인자는 요청 전, 첫 `next()` 전에 즉시 검증됩니다: `max_pages`, style, id/window, 자격증명처럼 보이는 파라미터 이름은 호출 시점에 `ValueError`입니다. 단순 빈 페이지이거나 다음 커서가 없거나 비어 있으면 멈춥니다. 조용한 종료 대신 이름 있는 이상 상태로 처리합니다: `records_field`가 없거나 리스트가 아닌 본문은 `quarantine(records_field_invalid)`, 다음 커서/링크가 있는데 빈 페이지면 `quarantine(empty_page_with_cursor)`. 반복된 커서는 `PaginationLoop`, `max_pages`를 넘기는 경우 `PaginationLimit`를 발생시킵니다(조용한 절단 없음). 판정이 `accept`가 아닌 페이지는 반환된 뒤 순회가 멈춥니다. `Page.position`은 URL이 아닌 불투명 토큰(커서, 오프셋, Link 방식은 `link:<index>:<sha256>`)이며 `Page`/`Response`의 repr에는 헤더·본문·레코드가 나오지 않습니다.
- **레이트 리밋, 재시도, 시간 제한** `HttpClient`: 멱등 메서드(`GET HEAD OPTIONS PUT DELETE TRACE`)만, 429·5xx·연결 오류에서만, 다른 4xx는 절대 재시도하지 않으며, 최대 `RetryPolicy.max_retries`회(기본 5, 4.3.2와 일치). 지연은 full-jitter 지수 백오프(`rng.random() * min(max_delay, base_delay * 2**attempt)`)이고, `Retry-After` 헤더(초 또는 HTTP-date, 날짜는 주입된 벽시계 기준)는 하한으로 준수하며 `max_retry_after`를 넘으면 대기하지 않고 `RetryExhausted`로 중단합니다. 재시도 소진 시 `RetryExhausted` 또는 `ConnectionFailed`가 발생합니다. 제한은 세 가지로 분리됩니다: `timeout`(기본 10초)은 소켓 연산 하나에만 적용되며 바이트를 조금씩 흘려보내는 서버를 막지 못합니다. `request_deadline`(기본 `3 * timeout`, 벽시계)은 연결·헤더·본문 전체를 포함한 한 번의 시도를 감시 스레드가 소켓을 닫는 방식으로 제한합니다. `total_deadline`(기본 `10 * request_deadline`, 주입된 단조 시계)은 한 번의 `request()` 호출의 모든 시도, 백오프 대기, 리다이렉트를 제한하며, 이를 넘을 대기는 대기하지 않고 `DeadlineExceeded`를 발생시킵니다. 따라서 최악의 경우는 `max_retries * max_retry_after`가 아니라 대략 `total_deadline`에 소켓 타임아웃 하나를 더한 값(기본값에서 300초)입니다. TLS/인증서 실패(`ssl.SSLError`, TLS 핸드셰이크에 평문 HTTP로 답하거나 연결을 끊는 서버 포함)는 즉시 `TlsFailure`이며 재시도하지 않습니다. DNS 해석은 이 제한 밖에서 블록될 수 있습니다(미검증).
- **재생 키** `replay_key(source_id, endpoint, params, cursor, window)`: `{v: 2, source_id, endpoint 경로, params, cursor, window}`의 정규 JSON(키 정렬, 공백 없음)에 대한 `sha256:` 값입니다. 파라미터 값은 타입 태그가 붙으므로(`1`, `"1"`, `None`, `"None"`, `True`, `"True"`는 모두 다름) 같은 전송 요청이라도 Python 값 타입이 다르면 키가 달라집니다. 실행 간 타입을 일관되게 유지해야 하며 지원하지 않는 값 타입은 `ValueError`입니다. 스킴, 호스트, 자격증명은 포함되지 않으며 자격증명처럼 보이는 파라미터 이름은 `ValueError`로 거부합니다. Link 방식은 `link:<페이지 인덱스>:<원본 링크 경로+쿼리의 sha256>`을 쓰므로 링크가 민감한 이름의 파라미터(예: `page_token`)에서만 다른 페이지도 서로 다른 키를 가집니다. 키는 요청 위치를 식별할 뿐 응답 내용을 식별하지 않습니다.
- **격리 판정** `decide(response, contract)`는 `accept`, `quarantine(reason)`, `fail(reason)`를 반환하는 순수 함수입니다. 순서: 401/403은 `fail(auth_failure)`, 429/5xx는 `fail(upstream_error)`로 먼저 판정되며 본문이 잘려 있어도 동일합니다. 그다음 `truncated_body`, `unexpected_status`(예: 400/404/204/3xx), `content_type_mismatch`, `malformed_json`(UTF-8 아님, JSON 아님, 중복 키, `NaN`/`Infinity`, `1e999`처럼 비유한 float로 넘치는 숫자, 100자리 초과 정수, 깊이 64 초과 중첩), `schema_violation`(detail은 값이 아니라 경로와 타입 이름만). `decide_record()`는 레코드 하나에 항목 스키마를 적용합니다. 계약은 `load_contract()`로 읽으며 `scripts/ci/check-api-contract-drift.py`의 스키마 프로파일을 재사용합니다(`check-source-onboarding.py`처럼 경로로 import하며 부작용 없음). 따라서 `contracts/apis/mock-rest/openapi.json`과 `mock-legacy` 같은 등록형 계약이 모두 동작합니다. 응답 검증기는 type, `required`, 선언된 properties, 배열 `items`를 검사하며 추가 속성은 허용합니다(4.4.2에서 추가는 NON_BREAKING).
- **자격증명: 보호하는 것과 보호하지 않는 것.** 라이브러리는 파일이나 환경 변수를 읽지 않습니다. 호출자가 `auth_provider() -> {header: value}`를 넘기며 시도마다 호출됩니다(로테이션 대응). 제공자 실패는 예외 타입만 보고하며 `__context__`/`__cause__`가 없습니다. 토큰이 예외, `repr`, 로그 출력, 재생 키에 나타나지 않음을 테스트가 단언합니다. `redact_url()`은 userinfo와 fragment를 제거하고, 자격증명처럼 보이는 쿼리 이름(휴리스틱 목록: `pass`, `session`, `sid`, `otp`, `ak`, `sig`, `signature`, token 변형 등)의 값과 `=` 없는 bare 쿼리 항목을 치환합니다. 보호하지 않음: `request(params=...)`는 자격증명을 포함해 어떤 쿼리 파라미터든 전송하며 라이브러리가 막지 않습니다(`replay_key()`와 `paginate(params=...)`만 자격증명처럼 보이는 이름을 거부). URL 경로에 박힌 비밀(예: `/bot<id>:<secret>/...`)과 휴리스틱이 모르는 이름의 자격증명은 마스킹되지 않습니다. 인증 헤더는 동일 origin 리다이렉트에도 전송됩니다. `auth_provider`를 통한 헤더 인증을 권장합니다.
- **전송 안전성.** 양수 타임아웃과 데드라인이 필수이고, 응답 크기는 상한(`max_bytes`, 기본 8 MiB; 선언된 `Content-Length`와 스트리밍 읽기 모두, 길이 없는 chunked 본문 포함)이 있으며, TLS는 `ssl.create_default_context()`를 쓰고 검증을 끄는 옵션이 없습니다. 평문 `http`는 `allow_plaintext_loopback=True`이면서 호스트가 정확히 `localhost`이거나 파싱된 loopback IP 리터럴일 때만 허용됩니다(`127.0.0.1.evil.com`과 IPv4-mapped IPv6은 거부, 테스트 전용). 클라이언트는 하나의 origin만 대상으로 하며 GET/HEAD 리다이렉트를 같은 origin 안에서만(최대 `max_redirects`, 기본 3, 0 이상) 따라가고 다른 origin이면 `RedirectRefused`를 발생시킵니다. `Content-Encoding`은 해제하지 않습니다(압축 해제 폭탄 없음).

존재하지 않는 것: Airflow DAG 또는 `KubernetesPodOperator` 통합과 러너 이미지(OD-INT-3은 아직 제안); Kubernetes Secret/Vault에서의 자격증명 주입과 로테이션(주입형 provider 이음새만 있음); OAuth2/OIDC/mTLS 흐름과 쿼리 파라미터 API 키(지원 경로는 헤더 인증); 페이지 번호 방식, 클라이언트 토큰 버킷 레이트 리밋, 서킷 브레이커, 4.3.2의 증분 워터마크; 4.3.3의 웹훅 경로; 원본 페이로드·출처·격리 배치의 Bronze/SeaweedFS 기록과 수집 실행 레코드(`scripts/intake_reconcile.py`) 발행; JSON이 아닌 소스나 파일 소스; 실제 API(런타임에 대해 G-INT-5는 열린 상태). 실제 TLS 엔드포인트, 실제 인증서 체인, 실제 제공자에 대한 동작은 검증되지 않았습니다.

#### 4.3.5 구현된 범위: data.go.kr Rust 추출기 (이슈 #77)

존재하는 것(정적·단위·루프백 증거만 해당하며 data.go.kr이나 클러스터에는 접속하지 않음): Rust 크레이트 [`tools/datagokr`](../tools/datagokr/README.md). 라이브러리와 CLI `datagokr fetch|parse`로 이루어지며, `tools/`의 Cargo 워크스페이스에 들어 있고 `Cargo.lock`을 커밋했다. 툴체인은 `tools/rust-toolchain.toml`에서 1.100.1로 고정한다. `make tools-check`(CI `tools` 잡이며, `cargo fetch`가 crates.io를 필요로 하므로 `make validate` 밖에 둔다)는 `cargo fmt --check`, `cargo clippy -D warnings`, `cargo test --locked --offline`를 실행한다. 테스트에는 잠금 파일의 모든 패키지에 대한 의존성 라이선스 허용 목록 검사가 포함된다. 이 크레이트는 dasomel/egovframe-boot-starter-opendata(Apache-2.0)의 응답 처리를 이식했고, 4.3.4가 Python 추출기에 대해 적은 공백 세 가지를 data.go.kr에 한해 메운다:
- **페이지 번호 페이지네이션**(`pageNo`/`numOfRows`). `totalCount`로 페이지를 계획하며, 최대 페이지 가드를 넘으면 잘라 내지 않고 실패한다. 페이지 사이에 `totalCount`가 바뀌거나, 페이지가 다른 `pageNo`를 돌려주거나, 페이지의 항목 수가 틀리거나, 최종 건수가 다르면 실행을 격리(quarantine)한다.
- **쿼리 파라미터 API 키**(`serviceKey`). 키는 환경 변수나 파일(Secret 마운트)에서만 읽고 argv에서는 받지 않는다. 포털이 발급하는 인코딩/디코딩 두 형태를 정규화해 정확히 한 번만 퍼센트 인코딩하므로, 이중 인코딩된 키는 거부한다. 로그 URL에는 `serviceKey=REDACTED`가 찍힌다. 모든 로그 줄과 요약, 격리된 본문에서는 키의 각 문자가 그 자체(대소문자 구분), 두 가지 16진 대소문자의 `%HH`, 이중 인코딩된 `%25HH`, JSON `\/`로 쓴 `/`, 공백으로 쓴 `+`로 나타나는 경우를 섞여 있어도 찾아 지운다. JSON `\uXXXX` 이스케이프, HTML 엔티티, 키의 일부는 인식하지 않는다. 테스트는 이 표기들을 손으로 만들어 오류, `Debug` 출력, 로그 URL, 격리된 본문에 키가 없음을 단언한다. drop 시 지우는 것은 키 자신의 디코딩 사본뿐이며, 요청 URL, HTTP 버퍼, 환경 변수는 지우지 않는다.
- **클라이언트 측 토큰 버킷**(GCRA, 주입한 시계로 테스트).

이 밖에 JSON과 XML 엔벌로프를 파싱하며, Java 스타터가 읽지 못하는 XML `OpenAPI_ServiceResponse` 서비스 오류 엔벌로프도 읽는다. DOCTYPE은 거부하므로 XXE가 없다. items는 배열, 단일 객체, `""`, 누락의 네 형태로 정규화한다. 결과 코드는 Ok / Retryable(`04 05 22`, HTTP 429와 5xx) / Fail / Quarantine(`03` NODATA, 코드 누락, 엔벌로프가 아닌 본문)으로 분류하고, 코드마다 `src/result_code.rs`에 문서화했다. 결과 코드 `000`(일부 최신 API)은 알 수 없는 코드로서 Java와 같이 실패로 처리한다. 계획에는 1페이지에서 서버가 알려 준 `numOfRows`를 쓰며, 이후 페이지가 다른 `numOfRows`를 보고하면 격리한다. 시도마다 타임아웃이, 실행 전체에는 데드라인이 걸리고, 환경 변수의 프록시 설정은 무시한다. 한 페이지에는 기본적으로 항목 10,000개까지(`--max-items-per-page`), 그리고 정해진 수까지의 XML 요소 또는 JSON 값과 컨테이너만 허용하며, 이를 트리를 만들기 전에 센다. 측정한 최대 메모리는 약 90 MiB 미만이므로 러너 파드에는 256 MiB 한도가 필요하다. 출력은 NDJSON이며, 예측할 수 없는 이름의 `O_EXCL` 임시 파일에 써서 fsync한 뒤 실행이 완료되었을 때만 이름을 바꾼다.

의존성 냉각(D4): `tools/Cargo.lock`의 모든 패키지를 2026-12-21에 crates.io API(`/api/v1/crates/<name>/<version>`, `version.created_at`)로 확인했으며, 기준은 "2026-12-07T00:00:00Z 이전 생성"(최소 14일 경과)이다. 이를 맞추려고 `quick-xml`을 0.42.0으로 낮추고 전이 크레이트 여덟 개를 더 오래된 버전으로 고정했다. 가장 최근 패키지는 `serde_json` 1.0.156(14.2일)이다. 확인은 수동이므로 잠금 파일이 바뀔 때마다 다시 해야 한다.

존재하지 않는 것(오너 결정 필요): `apis.data.go.kr`로 나가는 egress NetworkPolicy, 자격 증명 Secret과 그 교체, 러너 이미지, Airflow DAG 연결(OD-INT-3), Bronze 적재, intake 실행 레코드. 실행 레코드 계약은 추출기가 알 수 없는 플랫폼 측 건수와 스냅숏 ID를 요구하므로, 이후의 러너가 기록한다. 실제 포털을 상대로 한 동작은 검증하지 않았다.

---

### 4.4 OpenAPI 기반 계약 및 스키마 거버넌스 (이슈 #78)

#### 4.4.1 OpenAPI 규격 등록
외부 API는 공식 규격(OpenAPI 3.0.x 또는 3.1.x)을 `contracts/apis/<source_id>/openapi.yaml`에 등록해야 합니다:
- 단일 원천: [OpenAPI Specification v3.1.0](https://spec.openapis.org/oas/v3.1.0.html) (2026-10-08 열람; Apache License 2.0).
- Beluga가 활용하는 핵심 OpenAPI 객체:
  - `paths`: 엔드포인트 URI, 경로 파라미터, 쿼리 파라미터 정의 (`oas:4.8.8`).
  - `operationId`: 수집 파이프라인 작업에 매핑되는 고유 식별자 (`oas:4.8.10`).
  - `responses`: `200 OK` 응답 페이로드 스키마 정의 (`oas:4.8.16`).
  - `components.schemas`: 엔티티 모델에 매핑되는 재사용 가능한 데이터 스키마 (`oas:4.8.7, 4.8.24`).
  - `securitySchemes`: OAuth2 플로우, API 키, HTTP 베어러 토큰 정의 (`oas:4.8.27`).

#### 4.4.2 자동 계약 드리프트 및 호환성 검사
브론즈에 적재된 페이로드 샘플과 등록된 OpenAPI 스키마를 비교하는 계약 검증기(`scripts/ci/check-api-contract-drift.py`)를 운영합니다:
- **비파괴적 변경**:
  - 응답 스키마에 새로운 선택적(필수 아님) 필드 추가.
  - 신규 엔드포인트 또는 오퍼레이션 추가.
- **파괴적 변경**:
  - 기존 응답 속성 삭제.
  - 속성 데이터 타입 변경(예: `integer` → `string` 또는 스칼라 → 배열).
  - 기존 속성 이름 변경.
- 런타임에 파괴적 드리프트가 감지된 경우:
  - 해당 배치는 `<table_name>_quarantine`으로 격리됩니다.
  - 수집 제어 평면은 상태를 `CONTRACT_DRIFT_QUARANTINED`로 기록하고 실버 승격을 차단합니다.

#### 4.4.3 비 OpenAPI 규격 대체 경로
OpenAPI 규격이 없는 레거시 인터페이스의 경우:
- [`data-contract-standard-ko.md`](data-contract-standard-ko.md)에 정의된 Open Data Contract Standard (ODCS v3.2.0) 또는 JSON Schema (draft 2020-12) 파일을 등록합니다.
- 계약 검증기는 동일한 호환성 규칙을 해당 스키마에 적용합니다.

#### 4.4.4 구현된 범위: 등록형 JSON Schema 계약, 버전 규칙, 매니페스트 연결 (이슈 #78)

`scripts/ci/check-api-contract-drift.py`, `scripts/ci/check-source-onboarding.py`, `contracts/apis/`에 오프라인으로 구현되어 `make validate`에서 실행됩니다(정적 증거만 해당하며 실제 API에 대해 실행된 것은 없습니다).

- **비 OpenAPI 등록 절차.** `contracts/apis/<source_id>/contract.json`을 만들고 `"beluga-contract": "json-schema/v1"`, `info.title`, `info.version`(엄격한 `MAJOR.MINOR.PATCH`), 선택적 `x-beluga-source`, operation ID를 키로 하는 `operations`(각각 `responses` -> 상태 -> `description`과 선택적 `schema`, 미디어 타입은 암묵적으로 `application/json`), 공유 스키마는 `$defs`에 두고 `#/$defs/<Name>`으로 참조합니다. 스키마는 OpenAPI 경로와 동일한 제한된 키워드 프로파일(명시적 `type`, `properties`, `required`, `items`, 주석; 그 외 키워드는 거부)을 따릅니다. 검증기가 문서를 동일한 operation 인벤토리로 정규화하므로 파괴적/비파괴적 판정이 같습니다. 선언 문서와 관측 문서는 같은 형식이어야 합니다. 합성 예시는 `contracts/apis/mock-legacy/`(`contract.json`, `observed-additive.json`, `observed-breaking.json`)입니다. draft 2020-12의 부분집합만 다루며 ODCS 파일은 이 검증기가 읽지 않습니다(ODCS는 `scripts/ci/check-data-contracts.py` 참고).
- **버전 상향 규칙.** 이전 계약(`--base-ref <git ref>` 또는 `--base-file <경로>`, 또는 환경 변수 `API_CONTRACT_BASE_REF` / `API_CONTRACT_BASE_FILE`)이 주어지면, diff에 BREAKING 변경이 있을 때 현재 계약의 `info.version`이 올라가야 하며 어떤 경우에도 내려갈 수 없습니다. 비파괴적 추가나 주석만의 수정은 상향이 필요 없습니다(상향은 허용). 엄격한 증가만 강제하며 semver의 어느 자리인지는 강제하지 않습니다. 기준 ref에 없는 계약은 신규로 보고 통과합니다(아래 이름 변경/이동/삭제 경우 제외). 기준이 없으면 로컬에서는 `VERSION: SKIPPED`를 출력하고 종료 0이며(`scripts/ci/check-license-change.py`와 동일), `--require-base`(또는 `API_CONTRACT_REQUIRE_BASE=1`)에서는 기준 누락, 해석 불가 ref, 파싱 불가 버전, 형식 불일치가 종료 2로 실패합니다(fail closed). `make validate`는 인자 없이 `check-api-contract-drift.py --all`을 실행합니다. 기준 ref는 환경 변수로만 읽으며(레시피에 보간하지 않으므로 따옴표가 든 ref가 셸 인용을 탈출할 수 없습니다), `.github/workflows/ci.yml`은 pull request에서만 `API_CONTRACT_BASE_REF`를 `origin/<base>`로 설정하므로 push 실행은 이 규칙을 건너뜁니다(`LICENSE_BASE_REF`와 같은 선례).
- **적용 범위(`--all`).** 스크립트가 모든 `contracts/apis/<dir>/`를 찾아냅니다. 디렉터리마다 선언 계약(`openapi.json` 또는 `contract.json`)이 정확히 하나 있어야 하고(둘 다 없거나 `observed-*.json` fixture만 있거나 둘 다 있으면 종료 2), `info.title`은 디렉터리 간에 유일해야 하며, 선언 계약은 `observed-additive.json`(없으면 자기 자신)과 비교되고 버전 규칙이 적용됩니다. 나머지 `observed-*.json`은 선언 형식으로 올바르게 유지되어야 합니다(네거티브 fixture 판정은 `tests/test_api_contract_drift.py`가 검증). 따라서 새 계약 디렉터리는 Makefile 수정 없이 자동으로 포함되며, `tests/test_api_contract_drift.py`가 Makefile 단계가 정확히 이 `--all` 호출임을 검증합니다. 레이아웃은 평면입니다. `contracts/apis/<dir>/`에는 선언 계약과 `observed-*.json` fixture만 둡니다. 계약 디렉터리 아래에 중첩된 파일(예: `contracts/apis/x/v2/openapi.json`), 계약 디렉터리 안에서 정확히 `openapi.json`, `contract.json`, `observed-*.json`이 아닌 `.json`/`.yaml`/`.yml` 파일(확장자는 대소문자 무시, 예: `openapi-v2.json`, `openapi.yaml`, `observed-x.JSON`, `contracts/apis/` 바로 아래의 이런 파일)은 건너뛰지 않고 종료 2입니다. `README.md` 같은 그 밖의 파일은 허용됩니다. 발견 단계의 모든 문제(파싱할 수 없거나 `info.title`이 없는 선언 계약 포함)는 한 번의 실행에서 모두 `ERROR: <경로>: ...`로 보고되며, 나머지 유효한 디렉터리도 계속 검사하지만 종료 코드는 2입니다.
- **이름 변경/이동/삭제된 계약.** 계약에는 안정적인 id 필드가 없으므로(`apiContract` 매니페스트 링크는 경로를 가리키고 `x-beluga-source`는 설명용) 식별자는 (경로, `info.title`) 쌍이며 어느 하나만 믿지 않습니다. id 필드 추가는 새 스키마 관례가 됩니다. 기준 ref에 없는 계약 경로는 모든 후보 선행 계약에 대해 버전 규칙을 적용합니다. 후보는 같은 `info.title`을 가진 기준 계약(title을 유지한 이름 변경/이동, `treated as a rename/move`로 보고), 작업 트리에서 경로가 사라진 기준 계약, 그리고 `info.title`이 작업 트리 어디에도 없는 기준 계약입니다(뒤의 두 경우는 식별자 일부를 잃었으므로 title과 무관하게 어떤 새 경로든 후계자일 수 있음). 이로써 title 교환(A를 새 title로 옮기며 파괴적 변경, A의 옛 title로 C 추가)과 미끼(A를 새 title로 옮기고 A의 옛 경로에 다른 title의 무관한 C 배치)가 막혀, A의 파괴적 변경은 버전을 올리지 않는 한 새 경로에서 실패합니다. (경로, title) 식별 모델의 남은 한계: 한 파일이 A의 옛 경로와 옛 title을 **둘 다** 유지하면 A는 그 경로에서 이어진 것으로 보며(그 경로에서 A 대비 버전 규칙은 여전히 적용), 새 경로의 title 바꾼 사본은 평범한 새 계약이 됩니다. 이 경우는 리뷰로만 잡힙니다. 이 후보 탐색의 기준 계약은 분기점 `git merge-base <기준 ref> HEAD`에서 읽습니다(merge-base가 없으면, 예: 얕은 클론, 종료 2로 전체 이력을 가져오라고 알립니다). 따라서 오래된 브랜치를 로컬에서 검사해도 분기 뒤 기준에 추가된 계약이 삭제된 것처럼 보이지 않습니다. PR CI에서 `HEAD`는 머지 ref이고 `origin/<base>`와의 merge-base는 기준 tip이므로 CI 의미는 바뀌지 않습니다. 기준 ref에 존재하는 계약의 경로별 비교는 여전히 기준 ref 자체를 씁니다. 버전 규칙을 지킨 title 변경 이름 변경은 이제 확인 없이 통과합니다. 새 계약이 유지되는 기준 계약과 무관하거나 파괴적 변경을 수용하는 경우, 정확히 그 비교만 `--allow-new-contract <기준 경로>=<새 경로>`(반복 가능) 또는 환경 변수 `API_CONTRACT_ALLOW_NEW`(쉼표 구분 쌍)로 확인합니다. 확인은 그 쌍에만 적용되어 다른 파일을 덮지 못합니다. 경로 하나만 쓰는 이전 형식, 중첩/비계약 경로, 자기 자신과의 쌍은 종료 2이며, 어떤 비교에도 쓰이지 않은 확인은 `WARNING`을 출력합니다. CI에는 PR 범위로 확인을 넘기는 방법이 없습니다. `.github/workflows/ci.yml`은 `API_CONTRACT_ALLOW_NEW`를 설정하지 않으므로, 확인이 필요한 PR 작성자는 같은 PR에서 validate 단계의 `env`에 `API_CONTRACT_ALLOW_NEW: <기준>=<새 경로>`를 추가하거나(리뷰 대상 워크플로 수정이며 머지 후 제거) 버전 규칙을 통과하도록 계약을 바꿔야 합니다. title이 사라진 기준 계약과의 비교는 정당한 변경(예: 제자리 title 변경과 무관한 새 계약을 함께 추가)에도 걸릴 수 있으며, 그때도 같은 쌍 확인이 필요합니다. `sources/**` 매니페스트가 여전히 참조하는 계약의 삭제는 `check-source-onboarding.py`도 `apiContract.contract not found`로 실패시킵니다(단위 테스트로 검증). 각 확인이 정당한지는 여전히 리뷰어가 판단해야 합니다.
- **삭제(기준 ref가 있는 `--all`, Issue #91).** 분기점(위와 같은 `git merge-base <기준 ref> HEAD`)의 모든 계약은 파일이 남아 있거나 후계 계약이 있어야 합니다. 후계 계약은 새 경로의 선언 계약 중 그 계약에 대해 버전 규칙을 만족하거나(같은 형식, 파괴적 변경이면 `info.version` 상향) 일치하는 `--allow-new-contract <그 계약>=<새 경로>` 쌍의 `<새 경로>`인 것이며 title은 무관합니다. 쌍이 여러 삭제 계약에 같은 새 계약을 지정해도 새 계약 하나는 삭제된 계약 하나만 잇고, 기준에 이미 있던 계약은 후계자가 될 수 없습니다. 인정한 후계 계약의 `info.title`이 삭제된 계약과 다르면 `NOTICE` 줄로 알립니다(실패 아님). 그렇지 않으면 `FAIL: <경로>: API contract removed: expected ...; actual: ...`로 실패합니다(종료 1, 계약이 잘못된 내용이 되었거나 삭제된 계약의 기준 사본을 읽을 수 없으면 종료 2). 디렉터리 삭제/이동과, 다른 파일은 남긴 채 `openapi.json`/`contract.json`만 지운 경우를 포함합니다. 빈 파일, 파싱 불가, operation 없는 내용으로의 교체는 이미 종료 2입니다. 데이터 계약 게이트처럼 삭제는 지원하지 않습니다. `policies/contract-approvals.json`은 분류·보존 변경만 승인하므로 여기서는 쓰지 않으며 새 승인 유형도 추가하지 않았습니다. 따라서 삭제된 계약에 대한 쌍은 비교를 건너뛰는 데 그치지 않고 `<새 경로>`를 대체 계약으로 수용합니다. 한계: 기준 ref가 필요하므로 CI에서는 pull request에서만 실행됩니다(push 실행과 `API_CONTRACT_BASE_REF` 없는 로컬 `make validate`는 건너뜀). 쌍이 없으면 후계 판정은 버전 규칙뿐이라 버전이 충분히 높은 무관한 새 계약은 통과하며 리뷰로만 잡힙니다.
- **매니페스트 필드 `apiContract`.** `sources/**` 매니페스트의 선택적 객체로 `contract`(드리프트 게이트가 찾는 유일한 파일인 `contracts/apis/<source>/openapi.json` 또는 `contract.json` 경로), `operationId`, `version`만 정확히 가집니다. `check-source-onboarding.py`는 파일이 없거나, 계약에 operation ID가 없거나, 버전이 `MAJOR.MINOR.PATCH`가 아니거나, 계약의 `info.version`과 다르면 실패시킵니다. 이 온보딩 범위가 API 계약이 없는 관계형 shop CDC 소스만 다루므로 선택 사항이며, `sourceClass`가 `external-api`이면 필수입니다(코드와 단위 테스트에서 검사하며 현재 CDC 어댑터로는 도달할 수 없음). 따라서 `sources/shop/shop-cdc.json`에는 이 필드가 없습니다. 기존 매니페스트의 마이그레이션은 필요 없으며, 외부 API 어댑터를 추가할 때 해당 매니페스트는 이 필드를 포함해야 합니다.

아직 열려 있는 항목: 파괴적 변경 수용 승인 워크플로, 생성형 커넥터 계약 테스트, operation ID의 릴리스 증적 번들 연결(계약 버전은 번들의 `contracts.json`에 나열됨), 아래 관측 페이로드 드리프트 요약의 소비자(저장하거나 알리는 실행기가 아직 없음), PR 기준 ref 이외의 자동 기준 선택.

**관측 페이로드 드리프트.** `scripts/api_extract.py`(4.3.4의 라이브러리)의 `DriftReport`는 한 실행의 레코드에는 있지만 계약에는 선언되지 않은 필드를 나열한다. `paginate()`의 모든 `Page`를 넣고 `summary()`를 읽는다. 결과는 `DriftSummary(operation_id, records_inspected, pages_not_inspected, undeclared, truncated)`이며 `undeclared`는 `("$record.tags[].w", 2)` 같은 `(경로, 레코드 수)`의 정렬된 튜플이다. `tests/test_api_extract.py`의 모의 API로 오프라인 검증했고 실제 API로는 검증하지 않았다.
- 보고만 한다. `decide()`는 바뀌지 않으므로 필드가 추가되어도 레코드를 거부하지 않는다. 타입 오류와 필수 필드 누락은 기존처럼 격리한다. `schema_violation`으로 격리된 페이지도 검사한다(이름이 바뀐 필드가 여기에 나타난다). 그 밖의 사유로 격리되거나 실패한 페이지는 `pages_not_inspected`에 수만 센다.
- 값은 보관하지 않는다. 필드 이름은 외부 입력이며 그 자체가 민감할 수 있다. 출력 불가 문자와 `\ . [ ]`는 이스케이프하고, 이름은 64자에서 자르며(`...` 표시), 경로는 최대 50개만 보관한다(정렬 순서상 앞쪽, 개수는 정확). `truncated: true`는 목록이 불완전하거나 잘린 이름이 있다는 뜻이다.
- 범위: 레코드만 보며 페이지 외피(envelope)는 보지 않는다. 선언되지 않은 객체나 배열은 그 자체만 한 번 적고 내부는 적지 않는다. 속성을 하나도 선언하지 않은 객체는 자유 형식으로 보고 키를 나열하지 않는다.
- `additionalProperties`(`false` 포함)는 지원하는 스키마 프로파일 밖이므로, 이를 쓴 계약은 기존처럼 로드 단계에서 거부된다.

---

### 4.5 거버넌스 기반 데이터 수집 제어 평면 및 소스-플랫폼 정합성 조정 (이슈 #82)

#### 4.5.1 수집 흐름 라이프사이클
제어 평면은 모든 소스 클래스의 데이터 전송 실행 단계를 추적합니다:
```
[계획됨 (PLANNED)] ---> [추출/수집 중 (INGESTING)] ---> [브론즈 적재 (LANDED_BRONZE)]
                                                                   |
                                                         [정합성 검증 (RECONCILING)]
                                                          /                       \
                                           (일치 OK)     /                         \  (불일치 / 드리프트)
                                                       v                           v
                                              [커밋됨 (COMMITTED)]        [격리/실패 (QUARANTINED/FAILED)]
                                                       |                           |
                                               (실버 파이프라인 트리거)       (운영자 경보 및 감사 증적 보존)
```

**수집 실행 메타데이터 기록 항목**:
- `run_id`: 수집 배치 UUIDv4.
- `source_id`: 등록된 소스 식별자.
- `target_dataset`: 대상 Iceberg 테이블(예: `bronze_shop.cdc_customers`).
- `execution_window`: 실행 윈도우 `[window_start_ts, window_end_ts]`.
- `source_metrics`: 소스 예상 레코드 수, 예상 바이트 크기, 소스 체크섬/해시.
- `platform_metrics`: 실제 적재 레코드 수, Iceberg 스냅샷 ID, 데이터 파일 수.
- `reconciliation_status`: `COMMITTED`, `QUARANTINED`, `MISMATCH_FLAGGED`.

#### 4.5.2 소스-플랫폼 정합성 조정 메커니즘
원천에서 전송된 데이터와 레이크하우스에 커밋된 데이터의 일치 여부를 검증합니다:

1. **배치 및 API 수집 정합성 검증**:
   - **소스 건수**: 실행 윈도우 동안 API 또는 DB에서 추출된 총 레코드 수.
   - **플랫폼 건수**: 테이블 전체의 최신 스냅샷을 단순 정렬(`ORDER BY committed_at DESC LIMIT 1`)하여 조회하면 동시 쓰기 작업자의 스냅샷과 혼동되어 거짓 성공/실패를 유발할 수 있습니다. 따라서 수집 태스크는 카탈로그 커밋 응답에서 반환된 정확한 `snapshot_id`를 기록하거나, 해당 실행에 귀속된 `_batch_id` 기준으로 건수를 대조해야 합니다:
     ```sql
     -- 해당 배치 실행 run_id에 귀속된 커밋 레코드 수 직접 조회
     SELECT COUNT(*) AS committed_records
     FROM iceberg.bronze_shop."cdc_customers"
     WHERE _batch_id = :run_id;

     -- 또는 커밋 트랜잭션이 반환한 특정 snapshot_id 메타데이터 대조
     SELECT snapshot_id,
            summary['added-records'] AS added_records,
            summary['total-records'] AS total_records
     FROM iceberg.bronze_shop."cdc_customers$snapshots"
     WHERE snapshot_id = :committed_snapshot_id;
     ```
   - **오차 계산**:
     $$\text{오차} = |\text{소스 레코드 수} - \text{해당 배치 커밋 레코드 수}|$$
   - 배치 및 API 추출의 허용 오차는 엄격히 **0%**입니다. 단 1건이라도 차이가 발생하면 파이프라인이 중단되고 해당 배치는 격리됩니다.
2. **스트리밍 및 CDC 수집 정합성 검증**:
   - 지속적인 CDC(Debezium → Kafka → Flink → Iceberg)는 버퍼링과 Flink 체크포인트 간격(30초, `cdc_customers.sql:2`)으로 인해 즉각적인 건수 일치가 어렵습니다.
   - 특히 원천 DB의 현재 기본키(PK) 건수와 추가 전용(append-only) 브론즈 CDC 이벤트 건수는 서로 다른 개념입니다. 브론즈 CDC에는 삽입, 수정, 삭제(`op = 'd'`) 이벤트가 시간순으로 누적되므로, 브론즈의 distinct key 수는 원천에서 삭제된 레코드를 반영하지 못하며 스냅샷/백필 경계에서도 불일치나 누락을 은폐할 위험이 있습니다.
   - 정합성 비교 경계 및 의미론:
     - **동일 경계 정렬**: 비교는 원천 DB의 특정 트랜잭션 로그 LSN(Log Sequence Number) 또는 오프셋 체크포인트 경계에 엄격히 맞추어야 합니다.
     - **검증 계층 분리**:
       - *이벤트 전달 검증*: 원천 LSN `:target_lsn`까지 Debezium이 방출한 변경 이벤트 건수와 Kafka 오프셋/Flink 커밋 이벤트 수를 대조.
       - *상태 정합성 검증*: 원천의 일관된 스냅샷 상태(삭제 레코드 포함)와 비교하는 검증은 미가공 브론즈가 아닌, 해당 LSN 워터마크까지 중복 제거 및 압축이 반영된 실버(Silver) 테이블을 대상으로 수행.
     - **허용 오차 기준**: 변경 버퍼가 완전히 소진된 시점에 누락 0건을 엄격히 적용합니다(결정 사항 OD-INT-4 참조).
3. **체크섬 및 볼륨 검증**:
   - 파일 수집(CSV/Parquet)의 경우: S3 ETag는 SHA-256이 아닙니다. Amazon S3 Object 공식 규약(`https://docs.aws.amazon.com/AmazonS3/latest/API/API_Object.html`)에 따르면 ETag는 단일 파트 업로드에서만 MD5 다이제스트이고, 멀티파트 업로드 등에서는 파트별 해시 조합값으로 구성된 불투명(opaque) 식별자입니다.
   - 따라서 올바른 데이터 무결성 검증을 위해:
     - 업로드 시 명시적 SHA-256 체크섬 헤더(`x-amz-checksum-sha256` 또는 `x-amz-meta-sha256`)를 기록하고 이를 원천 SHA-256 해시와 대조하거나,
     - 랜딩된 목적지 바이트를 직접 스트리밍하여 동일한 SHA-256 해시를 재계산한 후 `_source_ref`에 기록하고 정합성을 확정해야 합니다.

#### 4.5.3 부분 전송 및 중복 전송 처리
- **부분 전송(Partial Transfer)**: API 추출 도중 네트워크 단절 등으로 중단된 경우 해당 수집 실행은 즉시 폐기됩니다. Flink 체크포인트 커밋 또는 Airflow 작업 배치 단위로 원자적 쓰기가 이뤄지므로 불완전한 배치는 실버로 전파되지 않습니다.
- **중복 전송(Duplicate Transfer)**: Kafka의 At-least-once 전달이나 API 재시도로 발생한 중복 레코드는 브론즈에서 실버로 변환될 때 기본키와 이벤트 타임스탬프를 기준으로 중복 제거됩니다(`medallion-architecture.md:65, 220-221`).

#### 4.5.4 구현된 범위: 실행 레코드 계약과 오프라인 대사 비교기 (Issue #82)

존재하는 것(오프라인, stdlib만 사용, `make validate`에서 실행; 정적 증거일 뿐 클러스터에 접속하지 않음):
- **실행 레코드 계약** `contracts/intake/run-record.schema.json`: `run_id`(소문자 UUIDv4), `source_id`, `target_dataset`, `flow_type`(`batch|api|cdc|file`), `status`(4.5.1의 여덟 가지 수명주기 상태), `reconciliation_status`, `window_start`/`window_end`, `expected_count`, `received_count`, 선택 `source_checksum`/`platform_checksum`(SHA-256, 둘 다 있거나 둘 다 없음), 선택 `snapshot_id`와 `snapshot_added_records`, `snapshot_total_records`(4.5.2의 Iceberg `added-records`/`total-records`; 셋 모두 있거나 모두 없음), `recorded_at`. 숫자와 패턴은 ASCII만 허용한다. 타임스탬프는 주입되는 데이터다. 4.5.1에 정의되지 않은 추가 항목: `flow_type`, `expected_total_records`(`total-records`의 선택적 주입 기대값), `recorded_at`. 4.5.1은 테이블별 건수를 정의하지 않으므로 모델링하지 않았고, `edge` 유형은 모델링하지 않았으며 그 정의는 검증하지 않았다.
- **허용되는 상태 조합.** `reconciliation_status`는 `PLANNED`, `EXTRACTING`, `INGESTING`, `LANDED_BRONZE`, `FAILED`에서는 없어야 하고, `RECONCILING`에서는 없거나 `MISMATCH_FLAGGED`, `COMMITTED`에서는 정확히 `COMMITTED`, `QUARANTINED`에서는 `QUARANTINED` 또는 `MISMATCH_FLAGGED`여야 한다. 그 외 조합은 형식 오류(종료 코드 2)다.
- **비교기** `scripts/intake_reconcile.py <records.json>...`는 레코드마다 결정적 JSON 판정을 이유 문구와 함께 출력하며 시계를 읽지 않는다. 판정은 여러 개 해당하면 먼저 나온 것이 우선이고(모든 이유는 나열): `partial`(`PLANNED`/`EXTRACTING`/`INGESTING`/`FAILED`), `pending`(`LANDED_BRONZE`/`RECONCILING`, 아직 대사 전), `mismatch_flagged`, `quarantined`, `duplicate`(수신이 기대보다 많거나 `run_id` 반복, 건수가 다른 재전송 포함), `checksum_mismatch`, `snapshot_mismatch`(스냅샷 `added-records`가 `received_count`와 다르거나 `total-records`가 `expected_total_records`와 다름), `missing`(수신이 기대보다 적음), `unverified`, `matched`. `COMMITTED` 상태이고 `reconciliation_status`가 `COMMITTED`이며 건수가 일치하고 검증 증거가 있는 레코드만 `matched`다. 종료 코드: 0 전부 일치, 1 그 외 판정 존재, 2 입력 형식 오류(잘못된 UUID, `sources/` 매니페스트의 `name`이 아닌 `source_id`, 뒤집힌 윈도우, 알 수 없는 필드, 허용되지 않는 상태 조합, 체크섬/스냅샷 그룹 일부만 존재, 비ASCII 숫자). 형식 오류 레코드는 판정하지 않는다.
- **증거 규칙.** 4.5.2 항목 3은 `COMMITTED` 전에 체크섬 또는 볼륨 검증을 요구한다. 따라서 `COMMITTED` 레코드는 두 체크섬 또는 스냅샷 세트 필드가 있어야 하며 없으면 `unverified`다. 흐름 유형별로 어떤 증거가 적절한지는 이 범위에서 정하지 않았다.
- **허용 오차**의 기본값은 0이다(OD-INT-4 옵션 A; 4.5.2는 배치/API와 버퍼 소진 후 CDC에 엄격히 0을 요구). 커밋된 fixture는 0을 쓴다. `--tolerance-percent`는 최대 5까지의 일반 소수만 받는다(초과 값, 분수, 지수, 밑줄은 종료 코드 2). `cdc` 흐름의 과소 수신만 허용하며 과다 수신은 계속 `duplicate`이고 배치, API, 파일 흐름은 0을 유지한다. 허용 오차가 결과를 바꾸면 출력의 `tolerance_applied`(결과별과 최상위)에 실행이 나열되고 stderr에 경고가 출력된다. OD-INT-4는 여전히 소유자 확인이 필요한 제안이며 이 범위가 확정하지 않는다. 5퍼센트 상한은 제안 값이 아니라 이 도구의 안전 한도다.
- **Fixture와 테스트** `tests/fixtures/intake-run-records/`, `tests/test_intake_reconcile.py`가 정상 실행, 의도적 불일치(5.4 방식), 중복 전송, 부분 전송, pending/quarantined/mismatch-flagged 실행, 증거 없는 `COMMITTED`, 체크섬/스냅샷 불일치, 반복된 `run_id`, 건수가 다른 재전송, 허용 오차가 있는 과다 수신, 알 수 없는 소스 id, 잘못된 UUID, 뒤집힌 윈도우, 허용되지 않는 상태 조합, 비ASCII 숫자를 다루며 실패 이유 문구를 단언한다. `make validate`는 정상 fixture와 모든 음성 fixture를 실행하고 각각 종료 코드 0, 1 또는 2를 요구한다. 테스트는 JSON Schema 파일과 검증기(필수 필드, enum, 타입, 최솟값, 패턴, 형식)를 비교한다.

존재하지 않는 것(4.5.5 이후): `public.orders` -> `iceberg.lake.orders` 외 테이블의 라이브 대사, Airflow DAG나 Flink 잡의 실행 레코드 발행(레코드를 어디에 누가 쓰는지 설계 결정 필요), 상태 영속화나 UI의 수명주기 가시화, 카탈로그/품질 메타데이터로의 신선도/SLA 위반 노출, 불일치 판정 시 Silver DAG 차단, CDC LSN 정렬 대사(4.5.2 항목 2), 실행 간 윈도우 공백/중복 탐지. `docs/data-quality-framework-ko.md`의 G5는 실행 레코드 계약이 생겼다는 점만 바뀌며 아직 실행 식별자를 발행하는 곳은 없다.

#### 4.5.5 구현된 범위: shop-cdc 주문의 읽기 전용 라이브 대사 (Issue #82)

존재하는 것(라이브, 읽기 전용, 명시 활성화 불필요; 증거 등급: 라이브 클러스터):
- **프로브** `scripts/ops/intake_reconcile_live.py`, `tests/50-intake-reconcile-live.sh`가 실행한다(`tests/run-all.sh` 포함). 소스: CNPG 프라이머리에서 `postgres`로 `kubectl exec psql`을 실행해 `BEGIN READ ONLY`와 `statement_timeout` 20초 안에서 `public.orders`의 `order_id`를 읽는다(`tests/33`의 exec 경로). 레이크: 게이트웨이를 거쳐 Trino에서 `beluga-analyst`로 `iceberg.lake.orders`의 `order_id`를 읽고(`live_checks.internal_query`, `tests/07` 케이스 2가 증명하는 읽기), 카탈로그 리더가 직전에 돌려준 스냅샷에 `FOR VERSION AS OF`로 고정한다. 카탈로그 읽기가 실패하면 쿼리는 고정 없이 Trino가 계획할 때의 현재 스냅샷으로 실행되고 요약에 `pinned: false`와 이유가 출력된다. 쿼리 하나는 스냅샷 하나를 읽으므로 판정은 유효하지만 그때는 스냅샷 진단이 없다. 각 쪽은 최대 100000개 키만 읽는다(`--max-keys`; 생성기 `maxOrders` 1000의 100배). 그보다 많거나 한쪽이 비면 fail closed(종료 코드 2)다.
- **구간 읽기.** 시도마다 소스, Iceberg, 소스 순으로 읽고 관측한 소스 키 집합의 이력을 둔다. `matched`는 Iceberg 키가 Iceberg 읽기 전 60초(`cdc_orders.sql`의 30초 Flink 체크포인트 간격 두 번) 안에 여전히 현재였던 소스 키 집합과 같아야 하며 지연을 보고한다. 같은 구간의 소스와만 비교하면 충분하지 않다: 2026-12-21 shop 생성기가 켜진 상태에서 300초 동안 안정 구간 47개가 Iceberg를 소스보다 정확히 생성기 삭제+삽입 한 쌍 뒤에서 발견했고(생성기는 약 30초마다 주문 키를 바꾸고 싱크는 30초마다 커밋), 일치한 구간은 하나뿐이었다. 같은 키가 모든 안정 구간(구간 동안 소스 불변)에서 60초 이상의 Iceberg 읽기에 걸쳐 빠져 있거나(또는 남거나 중복되면) 불일치로 본다. 그 외에는 300초 마감(체크포인트 간격 10번) 뒤 실행이 `RECONCILING`이 되고 판정은 `pending`이며 불일치가 아니다. 남은 시간은 하위 호출마다 먼저 확인하고 각 전송은 타임아웃을 그 시간으로 줄이므로, 느린 시도가 마감을 넘기는 폭은 `internal_query`의 exec 여유 15초를 넘지 않는다. 중간에 끊긴 시도는 버린다.
- **판정.** 실행 레코드 하나(`flow_type cdc`, `source_id shop-cdc`, `target_dataset lake.orders`, 정렬된 키의 건수와 SHA-256 체크섬)를 `scripts/intake_reconcile.py`에서 import한 `validate_record`/`reconcile`로 검증하고 판정한다. 비교기의 우선순위를 따른다(체크섬이 다른 누락 키는 `checksum_mismatch`로 보고되고 이유에 건수 차이도 나온다). 종료 코드는 비교기와 같다: 0 일치, 1 그 외 판정, 2 판정 불가.
- **스냅샷 진단.** `beluga-analyst`는 `orders$snapshots`가 거부된다(OPA default-deny; `PERMISSION_DENIED`, 2026-12-21 라이브 확인). 그래서 현재 스냅샷 summary는 `manager-catalog-reader` 클라이언트로 Lakekeeper REST 카탈로그에서 읽는다(`tests/30` 경로; `docs/privileged-access-inventory-ko.md`에 기재). 출력만 하고 판정하지 않으며 레코드에 스냅샷 필드는 없다.
- **관측: 이 테이블에서 `total-records`는 행 수가 아니다.** `lake.orders`는 format-version 2에 `write.upsert.enabled`이므로 갱신과 삭제가 equality/position delete가 되고 `total-records`는 그 적용 전 데이터 파일 행 수를 센다. 2026-12-21 라이브: 같은 스냅샷의 `count(*)`가 1001일 때 `total-records` 1287과 1328(`total-equality-deletes` 208과 238, `total-position-deletes` 182와 208). 실행 사이에 파일이 재작성된 뒤에는(`total-data-files` 120에서 12) 1001행에 대해 1012~1031(equality delete 22개). `added-records`는 커밋별 증분(3)이다. 둘 다 CDC upsert 테이블의 플랫폼 건수가 될 수 없고, 고정된 스냅샷의 키 수가 그 역할을 한다.
- **단위 테스트** `tests/test_intake_reconcile_live.py`(`make validate`에서 실행)가 일치, 누락 키, 초과 키, 레이크 행 중복, 바뀐 키, 움직이는 소스(`pending`), settle 창보다 짧은 차이(`pending`), 지연을 둔 최근 소스 상태와의 일치, 일치하면 안 되는 오래된 소스 상태, 빈 쪽과 키 상한(fail closed), 정수가 아닌 키, 순서 무관 체크섬, 스냅샷 읽기 실패(고정 없는 대체 경로, `pinned: false`), 고정 경로, 하위 호출마다 확인하는 마감(가짜 시계), `cdc_orders.sql`의 간격과 같은 `CHECKPOINT_SECONDS`, 계약이 거부하는 레코드를 다룬다.
- **라이브 실행**(2026-12-21 08:35:22Z, Vagrant, main dc427954 기반 브랜치): `tests/50` 종료 코드 0, `matched`, 소스 키 1001 = Iceberg 키 1001, 지연 5.2초, 스냅샷 `total-records` 1031.

다루지 않는 것: CDC LSN 정렬 대사(4.5.2 항목 2: 이력 창은 LSN 대신 체크포인트 간격으로 워터마크를 근사한다), 컬럼 값(키만 비교하므로 유실된 갱신은 탐지하지 못함), `public.customers`(analyst는 `lake.customers`가 거부됨), 실행 레코드의 발행이나 영속화.

---

## 5. 검증 및 테스트 아이디어

### 5.1 테스트 1: 소스 온보딩 사전 검사 게이트 (정적 CI)
- **목표**: 필수 필드가 누락된 잘못된 소스 등록 파일이 병합되지 않도록 차단하는지 검증.
- **방법**: `owner`와 `classification`이 누락된 테스트 YAML에 대해 CI 검증 스크립트 실행.
- **기대 결과**: `policies/data-standards.yaml` 필수 메타데이터 누락 오류를 출력하며 0이 아닌 종료 코드로 실패.

### 5.2 테스트 2: 라이브 PostgreSQL 스키마 자동 인트로스펙션
- **목표**: 최소 권한 계정이 `shop-schema.sql`에 정의된 키, 제약조건, 타입을 정확히 읽어내는지 검증.
- **방법**: 읽기 전용 역할로 `postgres-main-rw.database.svc.cluster.local:5432/shop`을 대상으로 프로파일링 스크립트 실행.
- **기대 결과**: `customers` 테이블의 기본키 `customer_id`, 열 `name`, `email`, `city`, `created_at`을 추출하고 `email`과 `name`을 PII 후보로 분류한 JSON 스키마 산출.

### 5.3 테스트 3: 격리된 목(Mock) OpenAPI 커넥터 및 드리프트 테스트
- **목표**: 외부 네트워크 의존 없이 API 페이지네이션, 재시도, 계약 드리프트 감지 동작 확인.
- **방법**: 로컬 Python HTTP 서버로 OpenAPI 3.1.0 응답을 제공하는 목 서버 구동 후 수집 실행. 2단계에서는 필수 필드를 임의로 삭제하여 파괴적 변경 주입.
- **기대 결과**: 1단계에서는 100% 레코드 일치 완료. 2단계에서는 파괴적 드리프트를 감지하여 배치를 격리 테이블로 보내고 `CONTRACT_DRIFT_QUARANTINED` 기록.

### 5.4 테스트 4: 의도적 수집 불일치 정합성 조정 테스트
- **목표**: 소스 건수와 플랫폼 건수 불일치 시 제어 평면이 이를 감지하는지 검증.
- **방법**: 브론즈 테이블에 100건을 적재하되 매니페스트에는 105건이 전송된 것으로 조작.
- **기대 결과**: 5건의 오차를 감지하고 상태를 `MISMATCH_FLAGGED`로 전환, 감사 증적을 남기며 하류 실버 DAG 실행 차단.

---

## 6. 소유자 미결 결정 사항

| 결정 ID | 항목 | 검토된 대안 | 권고안 | 권고 근거 |
|---|---|---|---|---|
| **OD-INT-1** | 소스 등록 정보 저장소 | (A) GitOps YAML 디렉토리 (`sources/**/*.yaml`)<br>(B) DB 테이블 / OpenMetadata REST API 전용 | **대안 A: GitOps YAML 기준선** | PR 리뷰, 이력 추적 및 CI 검증을 거친 후 런타임에 OpenMetadata로 동기화하는 것이 안전함. |
| **OD-INT-2** | 프로파일링 실행 엔진 | (A) Python/SQLAlchemy 기반 Airflow `KubernetesPodOperator`<br>(B) OpenMetadata 내장 Ingestion 프레임워크 | **대안 A: Airflow Pod Operator** | 오케스트레이션을 Airflow로 단일화하고 OpenMetadata가 비활성화된 저용량 프로파일에서도 작동 가능함. |
| **OD-INT-3** | 외부 API 수집 런타임 | (A) 폴링 API용 Airflow 스케줄 배치 파드<br>(B) 전용 상시 마이크로서비스 데몬 | **대안 A: Airflow 스케줄 파드** | 유휴 메모리 점유를 최소화하고 온디맨드로 파드를 띄워 실행 후 종료할 수 있음. |
| **OD-INT-4** | CDC 정합성 오차 허용치 | (A) 버퍼 소진 후 엄격한 0% 차이<br>(B) 휴리스틱 허용치 (예: ±0.1%) | **대안 A: 버퍼 소진 후 0% 엄격 적용** | 핵심 트랜잭션 테이블(`customers`, `orders`)의 조용한 데이터 유실을 방지함. |
| **OD-INT-5** | 브론즈 원본 페이로드 저장 포맷 | (A) 문자열 (UTF-8 JSON 문자열)<br>(B) 바이너리 (압축 바이트 배열) | **대안 A: 문자열 (STRING)** | 독점 variant 타입 없이 Iceberg format-version 2와 완벽 호환됨(`medallion-architecture.md:92`). |
| **OD-INT-6** | DB 프로파일링 드라이버 라이선스 정책 | (A) 현재 허용 라이선스 내 `asyncpg`(Apache-2.0) 및 `python-oracledb`(Apache-2.0) 우선 적용, MIT(`PyMySQL`)는 정책 변경 검토 신청<br>(B) 프로파일링 컨테이너에 대해 `policies/license-policy.yaml`에 MIT 및 LGPL 일괄 허용 추가<br>(C) PostgreSQL 외 타 DB 프로파일링 보류 | **대안 A: Apache-2.0 드라이버 우선 준수 + 공식 라이선스 정책 변경 검토 절차 분리** | 현재 `policies/license-policy.yaml`의 엄격한 승인 기준을 위반하지 않으면서 필요한 드라이버별 검토 승인 절차를 명확히 분리함. |

---

## 7. 후속 구현 과제 (단계별)

1. **과제 1: 소스 등록 스키마 및 CI 사전 검사기 개발**
   - `sources/**/*.yaml`의 필수 필드(`owner`, `classification`, `freshnessSLA`, `retention`)를 검증하는 스크립트 `scripts/ci/check-source-definitions.py` 작성.
   - *인수 테스트 아이디어*: 유효한 소스 fixture는 통과하고, `classification`이 누락된 fixture는 실패함을 확인.
2. **과제 2: 최소 권한 PostgreSQL 스키마 발견 스크립트 작성**
   - `shop` 데이터베이스에 연결하여 표준 JSON 스키마를 추출하고 PII 후보를 식별하는 컨테이너용 스크립트 구현.
   - *인수 테스트 아이디어*: `postgres-main` 대상 실행 시 `shop-schema.sql:1-48`의 테이블 정의와 일치하는 JSON 출력 확인.
3. **과제 3: OpenAPI 계약 드리프트 검증기 구현**
   - 샘플 JSON 페이로드와 OpenAPI 3.1.0 스키마를 비교하여 파괴적 변경 여부를 판정하는 도구 개발.
   - *인수 테스트 아이디어*: 속성 삭제 시 종료 코드 1과 변경 내역을 출력하는 단위 테스트 수행.
4. **과제 4: 참조 Airflow API 수집 및 정합성 조정 DAG 구축**
   - 목 API에서 데이터를 가져와 브론즈 Iceberg 테이블에 적재하고 `$snapshots` 메타데이터를 조회하여 건수 일치를 검증하는 Airflow DAG 구현.
   - *인수 테스트 아이디어*: 정상 건수에서는 성공 커밋하고, 인위적 건수 조작 시 실패 경보를 발생시킴을 확인.

---

## 8. 참고 문헌

### 8.1 외부 규격 및 표준
- [S1] OpenAPI Initiative, *OpenAPI Specification v3.1.0*, https://spec.openapis.org/oas/v3.1.0.html (2026-10-08 열람). Apache License 2.0. 열람 절: 4.8.7 Components, 4.8.8 Paths, 4.8.10 Operation, 4.8.16 Responses, 4.8.24 Schema Object, 4.8.27 Security Scheme.
- [S2] Databricks, *What is the medallion lakehouse architecture?*, https://docs.databricks.com/aws/en/lakehouse/medallion (2026-10-07 열람).
- [S3] Apache Iceberg, *Iceberg Table Spec v2*, https://iceberg.apache.org/spec/ (2026-10-07 열람).
- [S4] Open Data Contract Standard, https://github.com/bitol-io/open-data-contract-standard (2026-10-07 열람). Apache License 2.0.

### 8.2 저장소 원천 (커밋 `d424c38` 기준 실측)
- Debezium 배포 및 등록: `gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml:120-275`.
- Flink SQL 스트리밍 수집: `gitops/charts/beluga-data/files/flink-sql/cdc_customers.sql:1-62`, `cdc_orders.sql:1-67`.
- Airflow 오퍼레이터 및 RBAC: `gitops/charts/beluga-data/templates/07-airflow.yaml:1-60`.
- 유지보수 DAG: `gitops/charts/beluga-data/files/dags/iceberg_maintenance.py:1-53`.
- Lakekeeper 부트스트랩: `gitops/charts/beluga-data/templates/12-lakekeeper-bootstrap.yaml:1-120`.
- OpenMetadata 및 OpenSearch: `gitops/charts/beluga-data/templates/11-openmetadata.yaml:1-348`.
- 거버넌스 기준선: `policies/data-standards.yaml:1-117`.
- 컴포넌트 버전: `VERSIONS.md:1-60`.
- Lakekeeper 네트워크 정책: `gitops/charts/beluga-data/templates/04b-lakehouse-network-policy.yaml:1-50`.

### 8.3 라이브 클러스터 검증 (2026-10-08 실측)
- 네임스페이스 `streaming`, `database`, `orchestration`, `lakehouse`, `governance`, `storage`, `analytics`의 파드 실행 상태를 kubeconfig `/private/tmp/claude-501/-Users-m-Documents-IdeaProjects-20-dasomel-mdp/428036c9-2f2b-4b75-b009-3cf5a1d348da/scratchpad/kubeconfig`를 통해 `kubectl get pods -A` 명령으로 확인.
- *라이브 미검증 항목*: Debezium 내부 복제 슬롯 지연 세부 수치, Oracle/MSSQL 실제 DB 연결(로컬 VM 미프로비저닝), 실제 외부 OpenAPI 엔드포인트 네트워크 도달성.
