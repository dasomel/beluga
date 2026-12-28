# 아키텍처

> 2026-10-15: 이 문서에서 번호만 쓴 `#N` 이슈는 기존 beluga-manager 번호이며, 열린 이슈는 beluga #239-#260으로 이전되었습니다(예: #1은 현재 #239, #12는 #242; [매핑](https://github.com/dasomel/beluga/issues/239#issuecomment-6186301298) 참고).

Beluga Manager는 Beluga Data Platform의 통합 및 Control Plane 계층입니다.

사용자 경험, Beluga Domain API, Integration Adapter, 각 플랫폼 서비스의 authoritative source를 분리합니다.

```mermaid
flowchart TB
    U["플랫폼 사용자"] --> F["Manager Frontend"]
    F --> API["Beluga Domain API"]
    API --> D["Pipeline · Data Asset · Service · Operations"]
    D --> A["Capability 기반 Adapter"]
    A --> K["Kubernetes 및 플랫폼 API"]
    A --> DATA["Kafka · Flink · Iceberg · Trino"]
    A --> OPS["Airflow · Observability"]
```

Frontend와 Domain API는 구현되어 있고 `beluga-platform` 차트가 배포합니다. 아직 없거나
opt-in인 어댑터가 많으며 실제 실행 가능 범위는 [구현 상태](IMPLEMENTATION-STATUS-ko.md)를 기준으로 합니다.

## 설계 원칙

1. **API 우선 통합** — 각 구성요소가 제공하는 authoritative API를 사용합니다.
2. **통합 Domain Model** — 여러 OSS API를 Beluga의 개념으로 correlation합니다.
3. **불필요한 데이터 복제 금지** — Manager 자체를 또 하나의 metadata 플랫폼으로 만들지 않습니다.
4. **Locale-neutral API** — 현지화는 Frontend에서 처리합니다.
5. **Capability 기반 연동** — API 기능과 버전을 탐지합니다.
6. **명시적 Correlation** — 불확실한 관계를 authoritative 사실처럼 표시하지 않습니다.
7. **Air-gapped 친화성** — Self-hosted 환경에서 dependency와 runtime asset을 통제할 수 있어야 합니다.

## 내비게이션 / Information Architecture

이슈 #12를 위해 채택된 방향으로, Narwhal Portal의 Architecture/Operations/Security/Logs/SSO
경험과 이 플랫폼의 데이터 플랫폼 특성을 결합했다. **오늘 기준 배포됨**(`src/web/App.tsx`,
2026-09-19): Overview, Services, Pipelines, Data(catalog), Query, Policy, SSO. **구현됨**:
Architecture(이슈 #18 — 데이터 파이프라인과 Kubernetes 인프라 토폴로지를 별도 그래프로 유지하되, 인프라 그래프는 Resource 스키마에 워크로드/파드/서비스/PVC 관계 필드가 없으므로 리소스를 소속 네임스페이스에만 연결하고 그 외 관계는 그리지 않음) 및
첫 Operations 슬라이스(이슈 #19 — Kubernetes 리소스 목록, 이벤트 타임라인, 리소스/서비스/파이프라인
drill-down). 리소스에 upstream 로그 URL이 설정된 경우에만 해당 링크를 열며 Manager는 로그를 저장하지
않습니다. 이슈 #12는 이것으로 완전히 닫히지
않는다 — #18과 #19가 실제로 만들어질 때까지 열려 있다 — 하지만 방향 자체는 제안이 아니라 채택된
상태다: 데이터 플랫폼 개념이 1차 내비게이션이고, Kubernetes 운영 세부사항은 최상위로 승격되지
않고 Operations 하위로 범위가 제한되며, 전문 OSS UI는 재구현이 아니라 embed/link/API 연동으로
연결한다.

## 첫 번째 Vertical Slice

첫 번째 End-to-End 제품 검증 대상은 다음입니다.

`Source → Kafka → Flink → Iceberg → Trino`

사용자가 여러 전문 UI를 순차적으로 방문하지 않고 하나의 Beluga Pipeline으로 전체 흐름을 탐색할 수 있도록 합니다.

English version: [architecture.md](architecture.md)

## 소유권 경계

| 영역 | 소유자 |
|---|---|
| 통합 탐색 및 Domain Model | Beluga Manager |
| Workload와 서비스의 Desired State | Beluga GitOps / Kubernetes |
| 스트림과 Lakehouse Runtime State | Kafka, Flink, Iceberg, Trino API |
| Scheduling State | Airflow API |
| Metrics, Logs, Traces | Observability Backend |

Manager는 이 정보를 correlation하지만 별도의 competing system of record로 암묵 복제하지
않습니다. 파생되거나 불확실한 관계는 provenance와 confidence를 유지해야 합니다.

## 인증 경계 (D-MSSO-6/7/12)

Domain API는 health, `openapi.json`, `docs`를 제외한 모든 `/api/v1/*` 요청을 Keycloak이 발급한 bearer JWT로 인증합니다(RS256 고정, realm JWKS, 정확한 issuer, `beluga-manager`를 포함하는 audience). 신원은 검증된 토큰이 말하는 것뿐이며 쿠키와 게이트웨이가 전달한 헤더는 신뢰하지 않습니다. 이후 쓰기 라우트의 인가는 프로세스 내부 deny-by-default(`requireGroup('admins')`)입니다. `GET /api/v1/sso`는 클러스터에서는 GitHub `main`(blob/커밋 SHA, 제한된 stale 구간), 개발에서는 로컬 파일에서 선언 상태를 읽습니다. 상세와 변수: [API 레퍼런스](api-reference-ko.md#인증과-sso-소스-d-msso-6-d-msso-12).

## OSS API → 도메인 모델 매핑

이 절은 현재 코드를 그대로 설명한다. `gitops/`, `policies/`, `scripts/`, `tests/`로 시작하지 않는 경로는
`manager/packages/domain-api/src/` 기준이다. "배포 기본값"은 `beluga-platform` 차트 기본값
(`gitops/charts/beluga-platform/templates/manager.yaml`, `values.yaml`)을 뜻하며 라이브 관측이 아니다.

모든 어댑터는 opt-in이다(`wiring.ts`, `adapters/runtime.ts`, `adapters/upstream/config.ts`). 설정이 없으면 해당
도메인은 손으로 쓴 fixture(`stub-data/`)를 돌려주고, 쿼리 이력은 503을 돌려준다. `GET /api/v1/health`의
`components`가 연결 상태를 알려 준다.

### Flink

| 엔드포인트/클라이언트 | 도메인 엔티티와 필드 | 상관 키 |
|---|---|---|
| `GET /overview` (`adapters/flink/client.ts`, `adapter.ts`) | `Service` `svc-flink`: `version`, `status`, `keyMetrics`(TaskManager, 슬롯, 실행 중 잡) | 고정 id `svc-flink` |
| `GET /jobs/overview` | `Pipeline`(잡당 1개): `id` `pl-flink-<jid>`, `name`, `status`, `lastUpdatedAt`; `PipelineJob`: `id` `job-flink-<jid>`, `name`, `lastRun` | Flink `jid` |
| `GET /jobs/{jobid}` | `entity`가 `iceberg-table`(id `table-<slug>`)인 `PipelineStage`; `job-writes-table` 링크 1개(`adapters/flink/mapping.ts`) | 잡 그래프 vertex 이름의 `IcebergSink <name>` |

미연결: Kafka 원천 토픽(클라이언트가 토픽과 label을 읽지 않아 `topic-feeds-job` 링크가 없다), 체크포인트,
예외, `relatedResourceIds`(항상 비어 있음). 배포 기본값: 켜짐(`BELUGA_FLINK_REST_URL`).

### Trino

| 엔드포인트/클라이언트 | 도메인 엔티티와 필드 | 상관 키 |
|---|---|---|
| `GET /v1/query` (`adapters/upstream/trinoQueryHistory.ts`) | `QueryHistoryEntry`: `id`, `sql`(리터럴 마스킹), `state` | `queryId`; 자산·파이프라인과 연결하지 않음 |
| `iceberg.gold_shop.dbt_run_audit`에 대한 고정 쿼리 1개로 `POST /v1/statement` (`adapters/upstream/dbtRunReader.ts`) | `DataAsset` 상세의 `quality`(`adapters/measuredQuality.ts`) | 자산 id의 `<catalog>.<schema>.<table>`; dbt 테스트 node id 접두사 |
| 없음(아래 Kubernetes deployment) | `Service` `svc-trino`: `status`, `endpoint` | 고정 id |

`GET /api/v1/data-assets/{id}/query-context`는 Trino를 호출하지 않는다. 자산의 `catalog`, `namespace`, `name`으로
SQL을 만든다(`routes/queryContext.ts`). 미연결: Trino의 catalog/schema/table 메타데이터, Trino 버전, 라이브 원천의
`table-served-by-catalog` 링크. Trino는 `/v1/query`를 호출 신원으로 거르므로 배포 환경의 이력은 Manager 자신의
쿼리만 보인다. 배포 기본값: 이력과 품질 켜짐.

### Lakekeeper (Iceberg REST)

| 엔드포인트/클라이언트 | 도메인 엔티티와 필드 | 상관 키 |
|---|---|---|
| `GET /v1/config?warehouse=`, `/namespaces`, `/namespaces/{ns}/tables` (`adapters/upstream/lakekeeperCatalog.ts`) | `DataAsset` kind `catalog`/`schema`/`table`: `id`, `name`, `catalog`, `namespace`, `parentId`, `path`; `status`는 `unknown` | 파생 id `asset-<kind>-<catalog>.<ns>.<table>`(`lib/assetId.ts`) |
| `GET .../tables/{table}` | 상세의 `columns`, `location`, `format`, `metadataSummary`(`lakekeeperMapping.ts`); `BELUGA_LAKEKEEPER_NAMES_ONLY=true`면 생략 | 같은 id |
| `GET .../tables/{table}?snapshots=refs` (`adapters/upstream/lakekeeperFreshness.ts`) | sink 테이블 `PipelineStage`의 `status`, `detail` | Flink sink 이름의 첫 세그먼트를 `BELUGA_FLINK_SINK_WAREHOUSES`로 warehouse에 매핑 |

미연결: Kafka 토픽 데이터 자산(라이브 원천이 fixture를 대체하므로 토픽이 목록에 없다), `childCount`(항상
`null`), 사용자별 노드 필터링. 배포 기본값: 켜짐, 이름만, `iceberg=lake`, `lakekeeper=lake`. 따라서 배포 환경의
상세에는 columns, location, format이 없다.

테이블 상세에는 `governance`도 있다(`adapters/declaredGovernance.ts`): owner, classification, 목표값, 컬럼,
`upstream`/`downstream` 계보. 빌드 시 `policies/data-standards.yaml`에서 생성하고
`<catalog>.<schema>.<table>`로 결합하며 `basis: "declared"`로 표시한다. OSS API는 관여하지 않는다.

### Kafka

| 엔드포인트/클라이언트 | 도메인 엔티티와 필드 | 상관 키 |
|---|---|---|
| Strimzi `Kafka` CR `streaming/beluga-kafka`의 Kubernetes `GET` (`adapters/kubeWorkload.ts`) | `Service` `svc-kafka`: `status`, `keyMetrics` `ready`/`desired`(CR 개수) | 고정 이름 |

Kafka 클라이언트와 Kafka 어댑터는 없다. 토픽, consumer group, 브로커, lag, Kafka 버전, Kafka Connect(Debezium)는
읽지 않는다. Kafka 토픽은 fixture와 선언 계보에만 있다.

### Airflow

| 엔드포인트/클라이언트 | 도메인 엔티티와 필드 | 상관 키 |
|---|---|---|
| deployment `orchestration/airflow-webserver`의 Kubernetes `GET` (`adapters/kubeWorkload.ts`) | `Service` `svc-airflow`: `status`, `keyMetrics` | 고정 이름 |

Airflow API 클라이언트는 없다. DAG, run, task를 읽지 않는다. `PipelineJob.kind` `airflow`와 `dag-triggers-job`
관계는 fixture에만 있다. `version`은 `null`이다.

### Kubernetes

| 엔드포인트/클라이언트 | 도메인 엔티티와 필드 | 상관 키 |
|---|---|---|
| `GET /readyz`, 이름이 고정된 deployment·statefulset·`Kafka` CR `GET` (`adapters/kubeWorkload.ts`) | `Service`(`svc-flink` 제외 전부): `status`, `namespace`, `workloadRef`, `keyMetrics` | 고정 서비스-워크로드 맵 `WORKLOADS` |
| `analytics`, `orchestration`, `lakehouse`, `streaming`의 deployment·statefulset·job 목록 (`adapters/kubeResources.ts`) | `Resource`(`Workload`, `Job`): `id`, `name`, `namespace`, `status` | `kubernetes:<ns>/<kind>/<name>` |
| 같은 네임스페이스의 core `events` 목록; Argo CD Application 2개 `GET` (`adapters/kubeEvents.ts`) | `Event`: `timestamp`, `severity`, `message`, `relatedResourceId`, `source` | involved object, 같은 id 형식 |

미연결: pod, service, endpoint, PVC, CPU·메모리, 로그 URL. 라이브 리소스의 `relatedServiceId`와
`relatedPipelineId`는 `null`이다. 라이브 이벤트도 둘 다 `null`이다. 라이브 서비스는 `version` `null`,
`dependencies` `[]`다. 배포 기본값: 켜짐(`KUBE_API_*`).

Superset과 observability도 같은 Kubernetes 워크로드 조회를 쓴다. 경보, 결정, 정책, SSO는 위 6개 API에서 오지
않는다([API 레퍼런스](api-reference-ko.md) 참고).

### 집계·상관 규칙

서비스(`adapters/registry.ts`, `adapters/kubeWorkload.ts`, `compat/`):

- registry는 어댑터 호출 전에 `type`으로 거른다. `status`는 health 조회 뒤에 거른다. 어댑터가 실패하거나
  3000 ms를 넘기면 `unknown`이다.
- 워크로드: 원하는 replica가 모두 준비되면 `healthy`, 사용 가능한 것이 없으면 `unavailable`, 그 외는
  `degraded`, 조회 실패는 `unknown`이다. 필수 워크로드가 없으면 `healthy`가 되지 않는다. observability의
  워크로드 일부만 없으면 `degraded`다. ready 수는 관측된 generation의 ready/updated/available 중 최솟값이다.
- registry는 `Compatibility` key metric을 더한다. `status`는 바꾸지 않는다.

파이프라인(`adapters/flink/mapping.ts`, `adapters/sinkFreshness.ts`, `routes/pipelines.ts`):

- Flink 잡 1개가 Pipeline 1개다. 여러 잡을 하나의 end-to-end Pipeline으로 합치지 않는다.
- `Pipeline.status`는 Flink 잡 상태에서만 온다([상태 표](api-reference-ko.md#upstream-adapter-flink-opt-in-읽기-전용)).
  stage freshness는 바꾸지 않는다.
- sink stage 상태: 기준 시간(기본 15분) 안의 데이터 commit은 `healthy`; 더 오래됐거나 commit이 없으면 `stale`;
  테이블이 없으면 `unavailable`; compaction, 매핑 없는 catalog, catalog 조회 실패는 `unknown`이다.
- `Pipeline.correlation`은 `method: "inferred"`이고 confidence는 링크 중 최솟값, 링크가 없으면 0.3이다.
- 라이브와 fixture 파이프라인은 섞지 않는다. Flink가 켜져 있으면 fixture 이벤트·리소스·결정의
  `relatedPipelineId`는 `null`이다(`app.ts`).

링크(`correlation/rules.ts`):

| 관계 | 선언 label (0.95) | label이 없을 때 이름 키 (0.6, 모호하면 0.3) | 현재 라이브 입력 |
|---|---|---|---|
| `topic-feeds-job` | 잡의 `beluga.io/source-topic` | 양쪽 이름의 첫 비일반 토큰 | 없음 |
| `job-writes-table` | 잡의 `beluga.io/sink-table` | 잡: 같음; 테이블: 마지막 점 세그먼트에서 | Flink 잡 그래프, 이름 키만 |
| `table-served-by-catalog` | 테이블의 `beluga.io/trino-catalog` | 테이블: 첫 점 세그먼트에서 | 없음 |
| `dag-triggers-job` | DAG의 `beluga.io/triggers-job` | 첫 비일반 토큰 | 없음 |

label이 가리키는 대상이 정확히 하나가 아니면 링크가 없고 이름 추측으로 대신하지 않는다. label 비교와 이름
키는 대소문자를 무시한다. 모호함은 어느 한쪽에 후보가 둘 이상인 경우다. 라이브 Flink 잡은 잡마다 따로
correlate하며 `BELUGA_FLINK_JOB_NAME_PREFIX`(`beluga-`)를 먼저 떼고 label은 비어 있다.

## 최소 End-to-End 파이프라인: Shop CDC

배포되는 주문 파이프라인과 차트의 실제 이름이다.

| 단계 | 실제 엔티티 | 선언 위치 | Manager가 보여 주는 것 |
|---|---|---|---|
| 원천 테이블 | PostgreSQL 데이터베이스 `shop`, 테이블 `public.orders` | `gitops/charts/beluga-data/files/shop-schema.sql` | Iceberg 테이블의 선언 upstream 노드 `postgres.public.orders`만 |
| 커넥터 | deployment `streaming/debezium-connect`의 Kafka Connect 커넥터 `shop-cdc`(slot `beluga_shop_slot`, publication `dbz_publication`), Job `debezium-register-shop`이 등록 | `gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml` | deployment는 `Resource`로 표시; 커넥터와 task 상태는 없음 |
| 토픽 | `cdc.shop.public.orders`(`KafkaTopic` `cdc-shop-orders`) | `templates/03-source-topics.yaml` | 선언 upstream 노드 `kafka.cdc.shop.public.orders`만 |
| Flink 잡 | `beluga-cdc_orders`, consumer group `flink-cdc-orders-group` | `files/flink-sql/cdc_orders.sql` | 라이브 `Pipeline`과 `PipelineJob`; 선언 노드 `flink.cdc_orders` |
| Iceberg 테이블 | Flink 이름 `lakekeeper.lake.orders`; Trino 이름 `iceberg.lake.orders`; warehouse `lake` | 같은 파일 | `entity.id`가 `table-lakekeeper-lake-orders`인 stage; `DataAsset` `asset-table-iceberg.lake.orders` |

`templates/`와 `files/`는 `gitops/charts/beluga-data/` 아래다. 커넥터는 `public.customers`(토픽
`cdc.shop.public.customers`, 잡 `beluga-cdc_customers`, 테이블 `lake.customers`)와 `public.cdc_heartbeat`도
수집한다.

Manager는 파이프라인 엔티티 `table-lakekeeper-lake-orders`와 데이터 자산 `asset-table-iceberg.lake.orders`를
결합하지 않는다. 두 id의 catalog 이름이 다르다. 원천, 커넥터, 토픽은 라이브 Pipeline에 연결되지 않는다.

### 읽기 전용 검증 절차

**이 문서를 작성하면서 아래 절차를 실행하지 않았다.** 실행 중인 클러스터가 필요하다. 저장소 루트에서 실행한다.

1. 루트 `AGENTS.md`대로 격리 kubeconfig를 만든다.

   ```bash
   kubectl --kubeconfig .kube/config config view --minify --flatten > /tmp/beluga-kubeconfig.yaml
   export KUBECONFIG=/tmp/beluga-kubeconfig.yaml
   ```

2. `bash tests/02-ingest-cdc.sh`: 커넥터와 task `RUNNING`, CDC 토픽 존재, replication slot 활성, shop
   generator가 쓰는 동안 토픽 end offset 증가.
3. `bash tests/03-stream-iceberg.sh`: Lakekeeper 실행, `RUNNING` Flink 잡 1개 이상, 중복 잡 없음. 잡 이름은
   확인하지 않는다.
4. `MANAGER_LAKEKEEPER_LIVE=1 bash tests/30-manager-lakekeeper-assets.sh`(gateway가 `127.0.0.1`이 아니면
   `BELUGA_GATEWAY_IP` 설정): 비관리자로 로그인해 Manager의 schema·table 수를 Lakekeeper와 비교하고
   `lake.orders`가 아니라 `silver_shop.orders`를 읽는다.
5. `https://manager.local.beluga.internal`에 로그인해 화면으로 보거나, 그 세션의 bearer 토큰으로 호출한다.

   | 요청 | 코드상 기대값 |
   |---|---|
   | `GET /api/v1/health` | `components.flink`, `components.lakekeeper`가 `live` |
   | `GET /api/v1/pipelines` | `beluga-cdc_orders` 파이프라인, `table-lakekeeper-lake-orders`로 가는 `job-writes-table` 링크(`name-convention`, 0.6), `healthy` 또는 `stale`(마지막 commit이 compaction이면 `unknown`)인 Iceberg stage |
   | `GET /api/v1/data-assets/asset-table-iceberg.lake.orders` | `governance.upstream`에 `postgres.public.orders`, `kafka.cdc.shop.public.orders`, `flink.cdc_orders` |
   | `GET /api/v1/resources?namespace=streaming&pageSize=100` | `debezium-connect`라는 `Workload` |

6. SQL Lab에서 `SELECT max(updated_at) FROM iceberg.lake.orders`를 실행해 원천과 비교한다.

5단계의 `GET /api/v1/pipelines` 결과를 검사하는 기존 테스트는 없다. `tests/33-pipeline-e2e.sh`
(`PIPELINE_E2E=1`)는 주문 1건을 `shop-cdc`, 토픽, `iceberg.lake.orders`까지 추적한다. 행을 삽입·수정·삭제하므로
읽기 전용이 아니며 Manager를 호출하지 않는다.
