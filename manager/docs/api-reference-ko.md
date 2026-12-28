# API 레퍼런스

> 2026-10-15: 이 문서에서 번호만 쓴 `#N` 이슈는 기존 beluga-manager 번호이며, 열린 이슈는 beluga #239-#260으로 이전되었습니다(예: #1은 현재 #239, #12는 #242; [매핑](https://github.com/dasomel/beluga/issues/239#issuecomment-6186301298) 참고).

Beluga Manager Domain API는 통합 오픈소스 플랫폼 구성요소(Kafka, Flink, Iceberg, Trino, Airflow, Superset 및 Kubernetes)에 대한 통합 RESTful 인터페이스를 제공합니다. 개별 OSS의 원시 관리 인터페이스 대신 플랫폼 수준의 도메인 추상화(Services, Pipelines, Data Assets, Resources, Events, Decisions, Policies)를 노출합니다.

English version: [api-reference.md](api-reference.md)

## 실시간 런타임 API 규약

문서와 실제 코드의 불일치(drift)를 방지하기 위해, 이 레퍼런스는 요청/응답 스키마를 수동으로 중복 기술하지 않습니다. 권위 있는 최신 OpenAPI 3.1.0 규격은 소스 코드의 Zod 스키마(`@hono/zod-openapi`)로부터 직접 생성되어 Domain API 프로세스 런타임에 제공됩니다:

- **로컬 기본 URL**: `http://localhost:8787` (기본 포트이며 `PORT` 환경 변수로 재정의 가능, 선택적 `LISTEN_HOST`는 바인드 주소(기본값은 모든 인터페이스, `npm run dev:api`는 `127.0.0.1`); [`packages/domain-api/src/server.ts`](../packages/domain-api/src/server.ts) 참조)
- **대화형 Swagger UI**: `http://localhost:8787/api/v1/docs` (`@hono/swagger-ui` 기반 서빙)
- **기계 판독 가능한 OpenAPI 3.1 JSON**: `http://localhost:8787/api/v1/openapi.json`

Domain API 서버를 로컬에서 실행하는 방법:

```bash
npm run dev:api
```

Domain API를 연동하거나 확장하는 개발자는 `http://localhost:8787/api/v1/docs`를 통해 정확한 페이로드 구조, 파라미터 요구사항, 필드 유효성 검증 제약 조건 및 대화형 요청 테스트를 확인해야 합니다.

## 핵심 리소스 그룹

Domain API는 엔드포인트를 `/api/v1` 아래 12개의 리소스 그룹으로 구성합니다. 라우트 구현체는 [`packages/domain-api/src/routes/`](../packages/domain-api/src/routes/)에 위치합니다:

| 리소스 그룹 | 기본 경로 | 설명 | 엔드포인트 |
|---|---|---|---|
| **Health** | `/api/v1/health` | Domain API 프로세스 자체의 헬스 및 버전 검사 (업스트림 상태는 프록시하지 않음) | `GET /api/v1/health` |
| **인증** | `/api/v1/me` | 인증된 호출자의 검증된 신원과 정규화된 그룹 | `GET /api/v1/me` |
| **Services** | `/api/v1/services` | 통합 OSS 플랫폼 서비스의 종합 뷰, 헬스 상태 및 Capability 카테고리 | `GET /api/v1/services`<br>`GET /api/v1/services/{id}` |
| **Pipelines** | `/api/v1/pipelines` | 스트리밍, 연산, 레이크하우스, 쿼리 엔진에 걸쳐 상관관계가 맺어진 종단간 데이터 파이프라인 토폴로지 및 단계 실행 상태 | `GET /api/v1/pipelines`<br>`GET /api/v1/pipelines/{id}` |
| **Data Assets** | `/api/v1/data-assets` | 쿼리 컨텍스트 및 스토리지 메타데이터를 포함한 플랫폼 데이터 자산 (카탈로그, 스키마, 테이블, 토픽) | `GET /api/v1/data-assets`<br>`GET /api/v1/data-assets/{id}`<br>`GET /api/v1/data-assets/{id}/query-context` |
| **Query History** | `/api/v1/query-history` | Adapter 가시성 범위의 query snapshot이며 영구 이력이 아닙니다. 기본 응답은 opt-in Trino adapter를 설정하기 전까지 503입니다(Trino/Lakekeeper 섹션 참조). bearer 토큰이 필요하지만 호출자별 인가가 없으므로 이력은 인증된 모든 호출자가 공유하는 Manager 서비스 자격 증명의 가시 범위이며, 그래서 adapter를 켤 때 명시적 확인이 필요합니다. adapter 사용 시 `sql`은 기본으로 마스킹됩니다(문자열/숫자 리터럴과 주석 치환). 큰따옴표 식별자와 비ASCII 숫자는 마스킹되지 **않으며** PII를 포함할 수 있고, `BELUGA_TRINO_HISTORY_SQL=none`은 SQL을 원문 그대로 반환합니다. 주입한 테스트 stub은 받은 SQL을 그대로 반환합니다. | `GET /api/v1/query-history?page=1&pageSize=20` |
| **Resources** | `/api/v1/resources` | Kubernetes 워크로드와 Job (라이브 원천은 Deployment, StatefulSet, Job을 나열하며 Pod는 없음; 원천이 없으면 fixture) | `GET /api/v1/resources`<br>`GET /api/v1/resources/{id}` |
| **Events** | `/api/v1/events` | 플랫폼 타임라인 이벤트, 상태 전이 및 운영 알림 (최신순 정렬) | `GET /api/v1/events` |
| **Decisions** | `/api/v1/decisions` | 읽기 전용 System-1 자동화 운영 판단 투영(projection) | `GET /api/v1/decisions`<br>`GET /api/v1/decisions/{id}` |
| **Policies** | `/api/v1/policies` | 컴파일된 Beluga 플랫폼 접근 제어 정책, 역할 정의 및 바인딩 투영 | `GET /api/v1/policies`<br>`GET /api/v1/policies/{id}` |
| **SSO** | `/api/v1/sso` | 선언된 GitOps 단일 로그인(SSO) 구성 (realm, issuer 및 엔드포인트 인증 모드: `gateway-oidc`, `app-oidc`, `none`) | `GET /api/v1/sso`<br>`POST /api/v1/sso/change-requests`<br>`GET /api/v1/sso/change-requests?status=open`<br>`GET /api/v1/sso/change-requests/contract`<br>`GET /api/v1/sso/change-requests/{id}`<br>`POST /api/v1/sso/change-requests/{id}/cancel` |
| **Alerts** | `/api/v1/alerts` | Alertmanager가 전달한 경보, Watchdog heartbeat, 클러스터 내부 webhook 수신(별도 토큰) | `GET /api/v1/alerts`<br>`GET /api/v1/alerts/heartbeat`<br>`POST /api/v1/alerts/alertmanager` |

### 라우트 세부사항

- **현재 사용자 (`/api/v1/me`)**: 검증된 bearer-token principal에서 `{ sub, name?, groups }`를 반환합니다. `name`은 있으면 `preferred_username`이며, `groups`는 access token의 최상위 그룹을 정규화한 값입니다. 인증이 필요합니다.
- **Health (`/api/v1/health`)**: [`packages/domain-api/src/routes/health.ts`](../packages/domain-api/src/routes/health.ts)에 정의됨. `{ status: "healthy", version: string }`을 반환합니다. 컨테이너 헬스체크 및 liveness/readiness 프로브에 사용됩니다.
- **Services (`/api/v1/services`)**: [`packages/domain-api/src/routes/services.ts`](../packages/domain-api/src/routes/services.ts)에 정의됨. `type`(예: `kafka`, `flink`, `trino`) 및 `status`(`healthy`, `degraded`, `stale`, `unknown`, `unavailable`) 필터링을 지원합니다. 레지스트리는 등록된 `type`으로 호출 대상을 먼저 선택하고, `status`는 헬스 조회 후 필터링합니다. 유효하지만 등록된 어댑터가 없는 type은 호출 없이 빈 목록을 반환합니다. 선택된 어댑터가 실패해도 HTTP 200을 유지하며 `unknown` 항목과 현재 페이지의 해당 항목에 대한 경고를 반환합니다. 제외된 어댑터는 경고를 만들지 않습니다.
  - **호환성 (#258)**: 모든 Service는 기존 `keyMetrics` 배열의 마지막 항목으로 `{ "name": "Compatibility", "value": <판정>, "unit": null }`을 싣습니다(스키마가 unit이 있으면 빈 문자열을 허용하지 않아 `null`). Service 스키마와 OpenAPI 문서에는 필드를 추가하지 않았습니다. 레지스트리는 어댑터가 보고한 `version`을 [`packages/domain-api/src/compat/supportMatrix.ts`](../packages/domain-api/src/compat/supportMatrix.ts)의 매트릭스와 비교하며, 매트릭스의 `pinned`는 저장소 루트 `VERSIONS.md`와 같습니다(`tests/support-matrix-drift.test.ts`가 검사). 판정: `supported` = 감지 버전이 지원 범위 안이고 테스트됨, `untested` = 범위 안이지만 테스트되지 않음, `unsupported` = 지원 범위 밖, `unknown` = 매트릭스 항목 없음, 버전 미보고, 해석 불가 버전, 어댑터 실패/타임아웃. 지원 범위는 현재 고정 버전 하나뿐이라(더 넓은 범위는 오너 결정) 다른 버전은 모두 `unsupported`입니다. 판정은 **`status`를 절대 바꾸지 않습니다**: 헬스와 호환성은 독립입니다. 감지 버전이 매트릭스의 capability 최소 버전에 못 미치면 그 capability는 `capabilities`에서 빠지며, 아직 그런 최소 버전을 선언한 항목이 없어 현재 제거되는 것은 없습니다. 어댑터가 보낸 `Compatibility` 지표는 버립니다. Kubernetes 워크로드 어댑터(`KUBE_API_*`)는 `version: null`을 보고하므로 라이브 Trino, Airflow, Lakekeeper, Kafka, Superset, Kubernetes, observability 항목은 `unknown`이고, 라이브 버전을 보고하는 것은 Flink REST 어댑터뿐입니다.
  - **D-COMPAT-3 (오너가 볼 결정, #258)**: `Compatibility`는 예약된 `keyMetrics` 이름이며, `value`는 `supported`, `untested`, `unsupported`, `unknown` 넷 중 하나이고 어댑터가 공급할 수 없습니다. 이는 자유 형식 필드 안의 사실상 계약입니다: OpenAPI 문서는 `keyMetrics`를 name/value/unit 문자열로만 설명하며 예약 이름이나 네 값을 표현할 수 없으므로, 클라이언트는 스키마에서 이 계약을 추론해서는 안 됩니다. 버전은 엄격하게 해석합니다: 네 번째 숫자 부분, 뒤따르는 텍스트, 알 수 없는 접미사(예: `-premium`), 고정 버전보다 적은 숫자 부분(`1.20.0` 대비 `1.20`)은 `unknown`이고, 프리릴리스(`-rc1`, `-b1`, `-0.1`)는 그 프리릴리스 자체가 테스트되지 않았다면 `unsupported`입니다. UX 영향(UI 변경 없음): Services 화면은 이제 모든 서비스에 상세 블록을 항상 표시합니다(`주요 지표: Compatibility <판정>`). 지표 이름과 값은 한국어 UI에서도 영어입니다. stub 모드에서 버전이 있는 모든 서비스가 `supported`로 보이는 것은 fixture가 `VERSIONS.md`에 고정되어 있기 때문일 뿐이며 라이브 증거가 아닙니다. 탈출구: Service에 타입이 있는 `compatibility` 필드를 두는 것은 공개 API 변경이므로 오너 승인이 필요합니다.
  - **행별 근거 (#675)**: 고정 버전의 `supported`는 "이 저장소가 배포하는 버전"이라는 뜻이며, 어댑터를 그 버전에서 검증했다는 뜻이 아닙니다. 라이브 버전을 보고하는 것은 Flink뿐이며, 저장소에 기록된 근거는 다음과 같습니다.
    - `svc-flink` 2.3.1: 2026-12-28 Vagrant 클러스터에서 관리자 로그인으로 게이트웨이를 거쳐 라이브로 확인했습니다. 어댑터는 버전 2.3.1, TaskManager 1개, 슬롯 3개, 실행 중인 작업 3개를 보고했고, `/api/v1/pipelines`는 세 작업을 healthy로 표시했습니다. 장애 상태는 확인하지 않았습니다. fixture는 여전히 Flink 1.20.0 REST API를 따르며, 1.20.0은 이제 `unsupported`로 판정됩니다.
    - `svc-trino` 484, `svc-airflow` 3.4.0, `svc-iceberg`(Lakekeeper) v0.15.1, `svc-kafka` 4.3.2, `svc-superset` 6.1.0, `svc-kubernetes` v1.36.7, `svc-observability`(Grafana) 13.3.2: 고정 버전뿐입니다. 이 서비스 항목은 라이브 버전을 보고하지 않습니다(판정 `unknown`, stub fixture에서는 `supported`).
    - Trino 쿼리 이력 어댑터와 Lakekeeper 카탈로그 어댑터는 서비스 어댑터가 아니어서 버전을 감지하지 않고 판정도 없습니다. 쿼리 이력 어댑터와 fixture는 Trino 483 `BasicQueryInfo`를 따르며, 고정 버전은 484이고 484에서 비어 있지 않은 이력을 확인한 기록은 없습니다.
- **Pipelines (`/api/v1/pipelines`)**: [`packages/domain-api/src/routes/pipelines.ts`](../packages/domain-api/src/routes/pipelines.ts)에 정의됨. 집계 `status` 필터링을 지원합니다. 단일 파이프라인 조회 시 연결된 상류/하류 스테이지 정보를 포함합니다. 각 파이프라인은 읽기 전용 `correlationLinks` 배열(기본값 `[]`)도 포함하며, 서비스 간 타입 링크를 표현합니다: `source`/`target`(`kind` + `id`), `relation`(`topic-feeds-job` = Kafka 토픽→Flink 작업, `job-writes-table` = Flink 작업→Iceberg 테이블, `table-served-by-catalog` = Iceberg 테이블→Trino 카탈로그, `dag-triggers-job` = Airflow DAG→작업), `confidence`(0~1), `method`(`declared-label` 0.95, `name-convention` 0.6, `ambiguous-name-convention` 0.3), `evidence`. 링크는 [`correlation/rules.ts`](../packages/domain-api/src/correlation/rules.ts)가 결정론적으로 생성하며, 존재하지 않는 대상을 가리키는 선언이나 일치하는 키가 없는 쌍은 추측하지 않고 링크를 만들지 않습니다(unknown). `method`가 `declared-label`이 아닌 모든 링크는 사실이 아니라 추정이며, 모호성은 양쪽에서 계산하고 `prod`, `raw` 같은 일반 접두어는 키로 쓰지 않습니다. stage에는 해당 upstream 객체를 가리키는 선택 필드 `entity`(`kind`, `id`, `name`)가 올 수 있으며, `id`는 correlation 엔티티 id와 같아 토폴로지 노드가 자기 stage를 찾는다(D-MCAT-8).
- **Data Assets (`/api/v1/data-assets`)**: [`packages/domain-api/src/routes/dataAssets.ts`](../packages/domain-api/src/routes/dataAssets.ts)에 정의됨. `status`, `kind`(`catalog`, `schema`, `table`, `topic`), `parentId` 필터링을 지원합니다. `parentId`는 해당 자산의 직계 자식(catalog -> schema -> table)만 반환하며, 알 수 없는 `parentId`는 빈 목록이고, 생략하면 기존처럼 전체 flat 목록입니다(최상위 catalog는 `kind=catalog`). 자산은 선택적 구조화 계층 필드 `catalog`, `namespace`(순서 있는 segment), `parentId`, `path`(조상 이름)를 가지며, 호환성을 위해 `name`/`id`는 기존 flat·opaque 형태를 유지합니다. 상세 조회 시 컬럼 정의(`isPartition`은 파티션 컬럼 표시)와 샘플 쿼리 컨텍스트를 제공하며, catalog/schema 상세의 `childCount`는 노드 단위 인가 필터링이 구현되기 전까지 항상 `null`입니다(ADR-0004 D7/D9). 라이브 카탈로그 소스에서는 테이블 상세가 선택 필드 `governance`(D-DQC-1, [ADR-0015](https://github.com/dasomel/beluga/blob/main/docs/adr/0015-manager-catalog-governance-and-quality-ko.md))도 가집니다: 담당 팀, 데이터 관리 팀, 민감도, 설명, 보존 기간, 신선도 목표, 컬럼, 그리고 `distance`가 붙은 전이적 `upstream`/`downstream` 계보입니다. `basis: "declared"`는 측정값이 아니라 이미지 빌드 때 `policies/data-standards.yaml`에서 복사한 값이라는 뜻이며, 레지스트리에 선언되지 않은 테이블에는 이 필드가 없습니다. `BELUGA_DBT_QUALITY_ENABLED`이면 테이블 상세에 `quality`(D-DQC-3, `basis: "measured"`)도 있습니다: 마지막으로 기록된 실행의 dbt 검사 상태입니다. `pass`는 기대한 모든 검사(이미지 빌드 때 dbt 프로젝트에서 만든 목록)가 신선도 목표의 1.5배보다 오래되지 않은 실행에서 통과해야 합니다. 아니면 `fail`이거나, `reason`(`no_tests`, `no_run`, `stale_run`, `future_run`, `tests_not_run`, `unexpected_tests`(이 이미지가 모르는 검사가 실행에 있음, 즉 dbt 이미지가 더 새로움), `source_unavailable`)이 붙은 `unknown`입니다. Trino 장애는 오류가 아니라 `unknown`이 됩니다.
- **Resources (`/api/v1/resources`)**: [`packages/domain-api/src/routes/resources.ts`](../packages/domain-api/src/routes/resources.ts)에 정의됨. `namespace` 및 `kind`(`Namespace`, `Workload`, `Pod`, `Service`, `Endpoint`, `Job`, `PersistentVolumeClaim`) 필터링을 지원합니다. `PersistentVolumeClaim` 리소스는 선택 필드 `capacity`, `storageClass`를 가질 수 있으며, 알 수 없으면 생략하고 다른 kind에는 추정해 채우지 않습니다. `logsUrl`은 `Job`을 포함한 모든 kind에서 외부 링크일 뿐이며 Manager는 로그를 저장하지 않습니다.
- **Events (`/api/v1/events`)**: [`packages/domain-api/src/routes/events.ts`](../packages/domain-api/src/routes/events.ts)에 정의됨. 주의: Event 모델에는 헬스 `status` 필드가 없으며, `severity`(`info`, `warning`, `error`)로 필터링합니다. 이벤트는 Kubernetes Event와 Service/Job 장애를 구분하는 선택 필드 `source`(`kubernetes`, `service`, `job`)를 가질 수 있으며, `source`가 없으면 출처 미상이므로 클라이언트는 이를 권위 있는 값으로 취급하거나 추측해서는 안 됩니다.
- **Decisions (`/api/v1/decisions`)**: [`packages/domain-api/src/routes/decisions.ts`](../packages/domain-api/src/routes/decisions.ts)에 정의됨. `decision` 판단 결과 필터링을 지원합니다.
- **Policies (`/api/v1/policies`)**: [`packages/domain-api/src/routes/policies.ts`](../packages/domain-api/src/routes/policies.ts)에 정의됨. `role` 필터링을 지원합니다.
- **SSO (`/api/v1/sso`)**: [`packages/domain-api/src/routes/sso.ts`](../packages/domain-api/src/routes/sso.ts)에 정의됨. 선언된 GitOps OIDC 인증 구성(`realm`, `issuer`, `issuerHost`, `endpoints[]`)을 반환합니다. `gitops/values/sso.yaml`의 선언적 구성이며(D-MSSO-1, D-MSSO-5), Stage 2에서는 읽기 전용입니다(D-MSSO-2). 구성 파일이 잘못되었거나 유효하지 않으면 503을 반환합니다.

## 인증과 SSO 소스 (D-MSSO-6, D-MSSO-12)

원천: [ADR-0009](adr/0009-sso-change-requests-via-git-pr.md). 코드: [`src/auth/`](../packages/domain-api/src/auth/), [`adapters/sso/githubSsoAdapter.ts`](../packages/domain-api/src/adapters/sso/githubSsoAdapter.ts).

**인증.** 모든 `/api/v1/*` 라우트는 `Authorization: Bearer <JWT>`가 필요합니다(익명은 `WWW-Authenticate`와 함께 401 `UNAUTHENTICATED`). 이 헤더만 신뢰하며 쿠키와 전달된 신원 헤더는 무시합니다. 토큰은 realm JWKS로 검증합니다(`jose` 6.2.18): 알고리즘은 `RS256`으로 고정(`none`, `HS*` 거부), payload `typ`은 `Bearer`여야 하고(Keycloak access token; ID/refresh 토큰 거부), `iss`는 정확히 일치, `aud`는 `OIDC_AUDIENCE`를 **포함**해야 하며(`azp`만으로는 불충분), `exp`와 `sub`가 필수이고 `exp`/`nbf`에 30초 시계 오차를 허용합니다. 알 수 없는 `kid`는 30초에 한 번만 JWKS를 다시 조회합니다(키 회전, 폭주 방지). JWKS를 가져올 수 없으면 401이나 200이 아니라 503 `SERVICE_UNAVAILABLE`입니다. 공개 라우트: `/api/v1/health`(프로브 대상, 상태와 버전만), `/api/v1/openapi.json`, `/api/v1/docs`(계약만, 플랫폼 데이터 없음). OpenAPI 문서에 `bearerAuth` 스킴이 선언됩니다.

**웹 콘솔.** 웹 앱이 `Bearer` 토큰을 보내기 전까지 `AUTH_MODE=oidc` 이미지는 SPA에서 사용할 수 없으므로 웹 로그인 변경과 함께 배포합니다. 로컬 개발은 `AUTH_MODE=disabled`를 명시해야 합니다(compose가 설정).

**인가.** `requireGroup('admins')`([`auth/middleware.ts`](../packages/domain-api/src/auth/middleware.ts))는 이후 쓰기 라우트용 deny-by-default 게이트입니다: principal 없음 401, 그룹 없음 403 `FORBIDDEN`. 그룹은 검증된 토큰의 `groups` 클레임에서만 얻으며, Keycloak 전체 경로는 정규화됩니다(`/admins`는 `admins`). 클레임이 없거나 타입이 틀리면 그룹이 없는 것으로 봅니다. 최상위 그룹만 인정합니다: `/admins`와 `admins`는 `admins`이고 `/x/admins` 같은 하위 그룹 경로는 버립니다. `beluga-manager` 클라이언트의 Keycloak "Group Membership" 매퍼는 `full.path = true`, 토큰 클레임 이름 `groups`, access token 포함으로 설정해야 합니다(D-MSSO-7a). 쓰기 라우트는 [SSO 변경 요청](#sso-변경-요청-d-msso-8-d-msso-9-d-msso-11-롤아웃-3)에 설명되어 있습니다.

| 변수 | 기본값 | 의미 |
|---|---|---|
| `AUTH_MODE` | 모든 환경에서 `oidc` | `oidc` 또는 `disabled`. `disabled`는 명시했을 때만 동작하며 `NODE_ENV=production`에서는 기동 실패. |
| `OIDC_ISSUER` | 없음(`oidc`에서 필수) | 정확한 `iss`, `https`, 끝 슬래시 없음. 예: `https://sso.local.beluga.internal/realms/beluga`. JWKS: `<issuer>/protocol/openid-connect/certs`. |
| `OIDC_AUDIENCE` | `beluga-manager` | `aud`가 포함해야 하는 값. Keycloak 클라이언트에 해당 audience mapper가 필요합니다. |
| `NODE_EXTRA_CA_CERTS` | 미설정 | Node 프로세스 설정(앱이 읽지 않음): JWKS와 GitHub TLS 검증이 통과하도록 내부 CA가 담긴 PEM 번들 경로. 코드에서 TLS 검증을 끄지 않습니다. |
| `SSO_SOURCE` | production 외 `file`, production은 **없음** | `github` 또는 `file`. production에서 미설정이면 기동 실패(file로 조용히 대체하지 않음). |
| `SSO_CONFIG_FILE` | 개발 기본값 | `SSO_SOURCE=file`(로컬 개발) 전용 파일 경로. |
| `BASE_DOMAIN` | production 외 `local.beluga.internal`, production은 `OIDC_ISSUER`(`https://sso.<baseDomain>/...`)에서 파생, 불가하면 기동 실패 | `sso.yaml`의 라벨 host를 FQDN으로 만드는 플랫폼 도메인(`host: flink` -> `flink.<BASE_DOMAIN>`, `issuerHost: sso`와 생략된 `issuer` -> `sso.<BASE_DOMAIN>` / `https://sso.<BASE_DOMAIN>/realms/<realm>`). 기존 FQDN 형식(`host: flink.local.beluga.internal`, 명시 `issuer`)도 선언 그대로 받아들이며, 두 형식은 같은 `/api/v1/sso` 응답을 만든다(D-DOM-2/3). 한 파일은 한 형식만 써야 하며 섞으면 스키마 오류다. 명시 `BASE_DOMAIN`은 유효한 다중 라벨 DNS 이름이어야 하고, 파생에 쓰는 `OIDC_ISSUER`는 정확히 `https://sso.<baseDomain>/realms/<realm>`이어야 한다. 아니면 기동 실패. |

**GitHub 읽기 소스(`SSO_SOURCE=github`).** `GET /api/v1/sso`는 인증 없는 GitHub REST API(시간당 60회 한도)로 `dasomel/beluga`의 `main` 브랜치 `gitops/values/sso.yaml`을 읽습니다. 저장소·경로·브랜치는 서버 상수이며 설정으로 바꿀 수 없습니다. head 커밋을 먼저 확정한 뒤 그 커밋에서 파일을 읽으므로 `commitSha`와 `blobSha`는 항상 일치합니다. 결과는 60초 캐시되고, 이후 조건부 요청 1회(`If-None-Match`, 304면 재사용)로 재검증하며 `main`이 움직였을 때만 파일을 다시 읽습니다. 실패한 갱신 뒤에는 TTL(60초)이 지나기 전까지, 한도 응답(`x-ratelimit-remaining: 0`인 403 또는 429)이면 `x-ratelimit-reset`/`Retry-After`까지(최대 1시간) GitHub를 다시 호출하지 않습니다. 전송 실패(네트워크, 타임아웃, 한도, 5xx) 시 마지막 정상 값을 `source.stale: true`와 `source.staleReason`으로 마지막 확인 후 최대 10분간 반환하고 그 뒤는 503입니다. `main`의 YAML/스키마 위반은 가리지 않고 503이며, 무효 커밋 SHA를 기억하므로 `main`이 다른 커밋으로 넘어갈 때까지(한도에 걸린 동안에도, 이전 정상 값이 아니라) 503을 유지합니다. source는 `{ kind: "github", repo, path, ref: "main", commitSha, blobSha, fetchedAt, loadedAt(= fetchedAt, 호환용), stale }`이고, `file` 소스는 `{ kind: "git-file", path, loadedAt }`을 유지합니다.

## SSO 변경 요청 (D-MSSO-8, D-MSSO-9, D-MSSO-11; 롤아웃 3)

원천: [ADR-0009](adr/0009-sso-change-requests-via-git-pr-ko.md). 코드: [`routes/ssoChanges.ts`](../packages/domain-api/src/routes/ssoChanges.ts), [`sso-change/editEngine.ts`](../packages/domain-api/src/sso-change/editEngine.ts), [`store/ssoChangeStore.ts`](../packages/domain-api/src/store/ssoChangeStore.ts). 스키마: `gitops/charts/beluga-platform/files/manager-db/migrations/0001_sso_change.sql`(monorepo root)(단일 원천, 차트의 마이그레이션 Job이 `manager_owner`로 적용).

| 라우트 | 목적 | 주요 오류 |
|---|---|---|
| `POST /api/v1/sso/change-requests?dryRun=true` | 미리보기: `{endpoint, allowedGroups, reason?}`를 검증하고 `{endpoint, patch, before, after, baseBlobSha, sourceCommitSha, diff}`를 반환. 응답 전에 `previewed` 감사 행을 기록 | 400, 401, 403, 422 `PATCH_REJECTED` / `NO_EFFECTIVE_CHANGE`, 503 |
| `POST /api/v1/sso/change-requests` + `Idempotency-Key`(소문자 hex 32자) + 본문의 `baseBlobSha` | 제출: PR을 열고 머지는 하지 않음. 201과 레코드를 반환(재전송은 200) | 409 `STALE_BASE` / `OPEN_REQUEST_EXISTS` / `IDEMPOTENCY_KEY_COLLISION`(키의 브랜치가 이전 요청 것: 새 키로 재시도) / `REQUEST_NOT_ACTIVE`(PR 생성 중 취소됨, PR은 닫힘), 422 `IDEMPOTENCY_MISMATCH`, 502 `GIT_WRITE_FAILED` / `GIT_WRITE_UNKNOWN`, 503 |
| `GET /api/v1/sso/change-requests/{id}` | 현재 레코드 | 404, 503 |
| `GET /api/v1/sso/change-requests/contract` | 편집 폼이 제공할 수 있는 것: `{editableEndpoints, field: "allowedGroups", requiredGroups: ["admins"], availableGroups, current: {endpoint: groups \| null}, sourceCommitSha, baseBlobSha, gitWriterConfigured}`(`main`에서 읽음). 감사 대상 아님 | 401, 403, 503 |
| `GET /api/v1/sso/change-requests?status=open` | `{items}`: 단계가 `submitted`, `pr_open`, `unknown_recovering`, `merged`인 요청을 최신순으로 최대 20개. `status`는 필수이며 `open`만 허용 | 400, 401, 403, 503 |
| `POST /api/v1/sso/change-requests/{id}/cancel` 본문 `{reason?}`(최대 500자) | 열린 PR을 닫고 잠금을 해제: 요청은 `failed`가 되며 감사 detail에 `cancelledBy`가 남음. 브랜치는 그대로 둠 | 404, 409 `REQUEST_NOT_ACTIVE`, 409 `REQUEST_IN_FLIGHT`(120초보다 어린 `submitted` 행은 아직 PR을 만드는 중일 수 있음), 502 `GITHUB_UNAVAILABLE`(PR을 닫지 못함. 요청은 활성으로 남고 `close_failed` 이벤트를 기록), 503(`GIT_WRITER_UNCONFIGURED`, `AUDIT_UNAVAILABLE` 포함: `{cancel: "requested"}` 감사 이벤트를 GitHub 호출 전에 먼저 삽입하며(D-MSSO-18g) 실패하면 GitHub를 호출하지 않음) |

모든 쓰기의 검사 순서: bearer(401), `admins` 그룹(403, 최선 노력의 `denied` 감사 행, 503으로 바뀌지 않음), `SSO_WRITE_ENABLED`(503 `CONSUMER_NOT_DEPLOYED`), 감사 저장소 연결(503 `AUDIT_UNAVAILABLE`), 그다음 본문 검증(400/422). 게이트는 본문 검증보다 먼저 실행되므로 관리자가 아닌 호출자는 본문에 대해 아무것도 알 수 없습니다.

**편집 계약.** 클라이언트는 문서가 아니라 패치를 보냅니다. 편집 가능한 것은 `flink`, `filer`(서버 상수)의 `allowedGroups`뿐입니다. 목록이 비었거나, 문자열이 아니거나, 중복이거나, `[a-z0-9-]+`가 아니거나, `policies/groups.yaml`(`sso.yaml`과 같은 커밋에서 읽음)에 없는 그룹이 있거나, `admins`가 없으면 422 `PATCH_REJECTED`. 집합이 같으면(순서만 달라도) 422 `NO_EFFECTIVE_CHANGE`. 파일은 `yaml` Document API로 편집해 주석과 순서를 보존하며, 기준 텍스트가 변경 없이 왕복되고 두 파싱 결과의 유일한 차이가 그 엔드포인트의 `allowedGroups`일 때만 수용합니다.

**동시성.** 제출 트랜잭션은 `pg_advisory_xact_lock`을 잡은 뒤 멱등 키와 활성 요청을 검사합니다. `file_path`의 부분 유니크 인덱스(단계 `submitted`, `pr_open`, `unknown_recovering`)가 최후 방어선입니다. `STALE_BASE`는 현재 `main`의 `sso.yaml` blob SHA(제출 시점에 캐시 없이 해석)를 `baseBlobSha`와 비교하며, 오래된 제출에는 DB 행을 쓰지 않습니다. 이미 아는 키의 재전송은 `main`이 이동한 뒤에도 저장된 레코드를 반환합니다. 멱등 페이로드 해시는 `{endpoint, allowedGroups}`를 제출된 순서 그대로 해시합니다.

**감사 저장소.** 전용 CNPG 클러스터 `manager-db`. Manager는 `manager_writer`로 접속합니다(`sso_change_event`는 INSERT/SELECT만, UPDATE/DELETE/TRUNCATE 없음. `sso_change_requests`는 SELECT/INSERT/UPDATE). TLS는 `MANAGER_DB_SSL_CA_FILE` 기준 verify-full입니다. `GET /api/v1/health`는 마지막 프로브 결과로 `components.auditStore`(`ok`, `unavailable`, `unknown`, `not-configured`)를 기다리지 않고 보고하며 `status`는 바꾸지 않습니다. DB가 내려가도 `GET` 라우트는 계속 동작합니다.

**Git writer (D-MSSO-15, D-MSSO-19).** 제출과 취소는 `GitWriter` / `GitChangeOps` 인터페이스([`sso-change/gitWriter.ts`](../packages/domain-api/src/sso-change/gitWriter.ts)) 뒤의 GitHub App 클라이언트([`sso-change/githubApp.ts`](../packages/domain-api/src/sso-change/githubApp.ts))를 사용합니다. GitHub App Secret이 없으면 writer가 없으므로 제출·취소는 DB·GitHub 호출 전에 503 `GIT_WRITER_UNCONFIGURED`로 답하고 reconciler도 돌지 않습니다. 클라이언트는 `node:crypto`로 RS256 JWT(`iat` = 현재-60초, `exp` = 현재+540초)를 서명하고, 이를 installation 토큰으로 교환해 만료 5분 전까지 메모리에만 캐시하며, 키·JWT·토큰을 로그에 남기거나 반환하지 않습니다. `createChangePr`는 브랜치 기준으로 멱등입니다(이미 있는 ref, 이미 같은 파일, 이미 있는 PR을 모두 수용). `^sso/(flink|filer)-[0-9a-f]{12}$` 밖의 브랜치와 `gitops/values/sso.yaml` 외의 경로는 거부하며 머지 호출이 없습니다. 파일 쓰기의 409/422는 conflict, 그 밖의 4xx(401/403/404)는 rejection, 타임아웃·5xx·레이트 리밋·전송 오류는 `unknown`(reconciler가 복구)입니다. 레이트 리밋 응답은 `x-ratelimit-reset` / `Retry-After`(최대 1시간)까지 모든 GitHub 호출을 멈춥니다.

**Reconciler (D-MSSO-18).** 인프로세스 루프(`SSO_RECONCILE_INTERVAL_MS`마다, 단일 비행)이며 감사 저장소와 writer가 모두 구성될 때만 시작합니다. 모든 전이는 읽은 단계에 대한 compare-and-set(`UPDATE ... WHERE id = $1 AND stage = $expected`, 이벤트는 같은 트랜잭션에서 삽입)이므로, 진 쪽은 조용한 no-op이 되어 두 번째 레플리카나 경합하는 취소가 이중 전이를 일으킬 수 없습니다. 120초보다 오래된 `submitted`와 `unknown_recovering`: 결정적 브랜치에서 PR을 찾으면 `pr_open`, 브랜치만 있으면 멱등 writer를 다시 실행, 둘 다 없으면 `failed`(`not found on GitHub`). `pr_open`: 머지되면 `merged`(머지 커밋 포함), 머지 없이 닫히면 `rejected`. `merged`는 `beluga-platform`과 `beluga-data` 둘 다에서 `status.sync.status`가 `Synced`이고 `status.sync.revision`이 머지 커밋과 같거나 그 이후(GitHub compare)일 때만 `applied`가 됩니다. 그 밖의 경우(`OutOfSync`, 읽을 수 없는 Application, `behind`/`diverged`)는 `merged`에 머뭅니다(D-MSSO-17). 요청이 없는 열린 `sso/*` PR은 PR 번호당 한 번만 로그에 남기고 채택하지 않습니다. 틱은 레플리카 간 DB 임대(D-MSSO-18b) 아래에서만 실행되고, 그 사이 취소된 요청을 위해 만들어진 PR은 다시 닫히며(D-MSSO-18c), 복구는 브랜치로 찾은 PR을 요청 시각 5분 전 이후에 만들어진 경우에만 채택하고(D-MSSO-19a), SIGTERM에서는 진행 중인 틱을 최대 10초 기다립니다(D-MSSO-18d). GitHub·ArgoCD 오류는 로그에 남기고 다음 틱에 재시도하며 단계를 바꾸지 않습니다.

**ArgoCD 리더 (D-MSSO-16).** Application은 ArgoCD 계정이 아니라 Manager 자신의 ServiceAccount(Role: 두 Application에 대한 `get`만)로 Kubernetes API를 통해 읽습니다. 프로젝티드 토큰 파일은 호출마다 다시 읽습니다. `KUBE_API_*` 세 파일이 없으면 리더가 없고 `merged` 요청은 `merged`에 머뭅니다.

`GET /api/v1/health`는 추가로 `components.gitWriter`와 `components.argocdReader`(`configured` / `unconfigured`)를 보고하며, 실제 호출은 하지 않고 `status`에도 영향을 주지 않습니다.

`components`는 upstream 도달성이 아닌 연결 구성을 보고합니다. `flink`와 `lakekeeper`는 `stub` 또는 `live`, `trinoQueryHistory`는 `disabled` 또는 `live`입니다. `fixtures`는 기본 fixture 구성에서 `stub`, 일부 개요 소스만 연결되면 `partial`입니다. Kubernetes 서비스/이벤트/리소스, Flink 파이프라인, 감사 DB 결정 기록, 빌드 정책 projection이 모두 연결되어야 `live`입니다. 이 값은 fixture 사용 여부이며 upstream 도달성을 증명하지 않습니다. 웹 콘솔은 `stub`과 `partial` 모두에서 "픽스처 데이터" 배지를 표시합니다.

`KUBE_API_URL`, `KUBE_API_TOKEN_FILE`, `KUBE_API_CA_FILE`을 모두 설정하면 Flink 외 7개 서비스 항목은 Kubernetes 읽기 API로 상태를 조회합니다. Flink REST 어댑터는 별도 설정을 유지합니다. Trino는 analytics의 coordinator/worker Deployment를 합산하며 차트 workerEnabled 조건부 worker가 없으면 desired 복제본에 더하지 않습니다. Superset은 analytics, Airflow는 orchestration, Lakekeeper는 lakehouse를 사용합니다. Kafka는 streaming의 Strimzi Kafka Ready 조건을 사용하며 ready/desired 단위는 브로커 복제본이 아닌 CR입니다. Kubernetes는 `/readyz`를 조회합니다. Observability는 차트에 Grafana Service selector만 있고 workload 구현이 없어 unavailable과 `not deployed`를 표시합니다. 복제본 준비 상태는 쿼리/데이터 경로 검증이 아니며 버전은 권위 있는 조회 전까지 null입니다. 접근 거부·연결/시간 초과는 unknown, 없는 workload는 unavailable입니다.

이벤트는 위 네 namespace의 core/v1 Events와 beluga-platform/beluga-data ArgoCD Application의 현재 health/sync 문제 관측을 합칩니다. namespace당 최대 100개씩 5페이지의 제한된 표본을 정렬하고 최신 100개를 반환합니다. Kubernetes 리소스 참조는 `kubernetes:<namespace>/<kind>/<name>`이며 fixture 리소스 목록과의 일치를 주장하지 않습니다. ArgoCD 시각은 조회 시점입니다. 일부 소스 실패는 봉투 warnings(`UPSTREAM_UNAVAILABLE`)에 소스 이름을 표시하며 성공한 소스 결과는 빈 목록이어도 200으로 반환합니다. 모든 소스가 실패할 때만 표준 500 오류 봉투를 반환하며 fixture로 대체하지 않습니다. Kubernetes 참조는 inventory 링크 없이 표시합니다. Deployment 준비 수는 관측 generation의 ready/updated/available 복제본 최솟값입니다. 전체 deadline은 실제 요청을 중단합니다(workload/events 기본 2.5초, ArgoCD 기본 5초). Kubernetes 설정이 없으면 이벤트와 Flink 외 서비스는 fixture를 유지합니다. 토큰/CA는 요청마다 다시 읽고 watch·Secret 조회·변경은 하지 않습니다.

| 변수 | 기본값 | 의미 |
|---|---|---|
| `SSO_WRITE_ENABLED` | `false` | 플랫폼 소비자(롤아웃 2a)가 라이브로 통과한 뒤에만 `true`. `true`/`false` 외의 값은 기동 실패. |
| `MANAGER_DB_HOST` | 미설정 | 미설정이면 감사 저장소 없음(쓰기 라우트는 503 `AUDIT_UNAVAILABLE`). 설정하면 아래 네 변수가 필수. |
| `MANAGER_DB_PORT` / `MANAGER_DB_NAME` / `MANAGER_DB_USER` | `5432` / 필수 / 필수 | 접속 대상과 writer 롤. |
| `MANAGER_DB_PASSWORD_FILE` | 필수 | writer 비밀번호 파일(새 연결마다 읽으므로 Secret 교체가 재시작 없이 반영). |
| `MANAGER_DB_SSL_CA_FILE` | 필수 | CNPG CA 번들. 인증서와 호스트명을 검증하며 끄는 스위치는 없음. |
| `GITHUB_APP_ID` / `GITHUB_APP_INSTALLATION_ID` | 미설정 | 숫자만(Secret `manager-github-app`에서, optional). 두 값과 읽을 수 있는 키 파일이 있어야 writer가 연결되고, 그 외에는 미구성(값 없는 로그 한 줄). |
| `GITHUB_APP_PRIVATE_KEY_FILE` | 미설정 | 마운트된 GitHub App의 `private-key.pem`. 기동 시 한 번 읽으며 로그에 남기지 않음. |
| `KUBE_API_URL` / `KUBE_API_TOKEN_FILE` / `KUBE_API_CA_FILE` | 미설정 | 셋 모두 있으면 ArgoCD 리더 활성(D-MSSO-16). URL은 순수 `https` origin이어야 하며(아니면 기동 실패), 토큰 파일은 호출마다 다시 읽음. |
| `SSO_RECONCILE_INTERVAL_MS` | `30000` | Reconciler 주기, 최소 `5000`. |

## Upstream Adapter: Flink (opt-in, 읽기 전용)

기본값에서 Domain API는 stub fixture를 제공하며 upstream 호출을 하지 않습니다. `BELUGA_FLINK_REST_URL`을 설정하면 Flink adapter([`packages/domain-api/src/adapters/flink/`](../packages/domain-api/src/adapters/flink/), 이슈 #16/#35/#41)가 활성화되며, 잘못된 값은 기동 시점에 실패합니다.

| 변수 | 기본값 | 의미 |
|---|---|---|
| `BELUGA_FLINK_REST_URL` | 미설정(adapter 비활성) | Flink JobManager REST origin (예: `http://flink-cluster-rest.streaming:8081`). `http`/`https`여야 하며 경로와 내장 자격증명은 허용되지 않습니다. |
| `BELUGA_FLINK_TIMEOUT_MS` | `2000` | 요청별 deadline, 1~30000 사이 정수. 요청을 낸 시점부터 시작하므로 동시성 슬롯 대기 시간도 포함됩니다. |
| `BELUGA_FLINK_CACHE_TTL_MS` | `5000` | 완전한 pipeline snapshot(및 `/overview` 결과)을 재사용하는 시간, 1000~60000 정수(기본 5000). `0`(재사용 없음)을 포함해 1000 미만 값은 `BELUGA_FLINK_ALLOW_NO_CACHE=true`를 함께 설정하지 않으면 기동 시 거부됩니다. 경고: 캐시가 없으면 인증된 호출자 누구나(`AUTH_MODE=disabled`면 모든 호출자) 동시성 상한까지 JobManager를 몰아칠 수 있습니다(fake upstream 기준 초당 약 3000회 측정). TTL은 0보다 크게 유지하세요. 동시 호출 합치기는 유지됩니다. |
| `BELUGA_FLINK_ALLOW_NO_CACHE` | 미설정 | 정확히 `true`로 설정하면 `BELUGA_FLINK_CACHE_TTL_MS`를 1000 미만으로 허용합니다. 권장하지 않습니다. |
| `BELUGA_FLINK_SNAPSHOT_BUDGET_MS` | `5000` | snapshot 1회를 구성하는 전체 시간 예산, 1~60000 정수. 초과하면 대기 중 요청을 abort하고 그때까지 읽은 job을 `PARTIAL` 경고와 함께 반환합니다(`/jobs/overview`조차 못 받으면 `UPSTREAM_UNAVAILABLE`). |
| `BELUGA_FLINK_MAX_CONCURRENCY` | `8` | 모든 route를 합친 JobManager 진행 중 요청의 전역 상한, 1~32 정수. |
| `BELUGA_FLINK_MAX_QUEUE` | `64` | 동시성 슬롯을 기다리는 요청의 최대 개수, 0~1024 정수. 가득 차면 이후 요청은 즉시 거부됩니다(서비스 health `unknown`, 목록/단건은 `UPSTREAM_UNAVAILABLE` / 503). |
| `BELUGA_FLINK_JOB_NAME_PREFIX` | `beluga-` | 이름 규약 correlation 전에 Flink job 이름에서 제거하는 접두어(`beluga-cdc_orders`는 `cdc_orders`로 비교). |

활성화 시 동작:

- `GET /overview`, `GET /jobs/overview`, `GET /jobs/{jobid}`만 호출합니다([Flink 1.20 REST API](https://nightlies.apache.org/flink/flink-docs-release-1.20/docs/ops/rest_api/)). 클라이언트에는 변경성 요청이 존재하지 않습니다.
- `GET /api/v1/services`의 `svc-flink`는 adapter가 제공합니다(version/key metrics는 `/overview`에서, `endpoint`는 노출하지 않음). `GET /api/v1/pipelines`는 **라이브 Flink pipeline만** 반환합니다(Flink job 하나당 Pipeline 하나, id `pl-flink-<jid>`). stub pipeline은 섞지 않습니다.
- JobManager 부하: `GET /api/v1/pipelines`와 `GET /api/v1/pipelines/{id}`는 하나의 공유 snapshot에서 제공됩니다. 동시 호출은 하나의 구성을 공유(단일 비행)하고 완전한 결과는 `BELUGA_FLINK_CACHE_TTL_MS` 동안 재사용됩니다. 구성 1회는 `/jobs/overview` 1회 + 최대 100개의 `/jobs/{jobid}`(초과 job은 `TRUNCATED` 경고와 함께 제외되며 id로도 조회되지 않음)이고 snapshot 예산, 전역 동시성 상한, 대기열로 제한됩니다. 따라서 요청 수나 서로 다른 id 수와 무관하게 upstream 비용은 TTL당 구성 1회 이하입니다(thrash될 수 있는 id별 캐시는 없음). 일시적 실패(대기열 포화, timeout, 연결 불가)는 절대 캐시하지 않으며, 실제 upstream 오류 응답(HTTP 오류, 예상 밖 본문)만 있는 snapshot은 최대 1초(TTL이 더 짧으면 그만큼) 재사용합니다. Domain API는 bearer 토큰을 요구합니다(`AUTH_MODE=disabled` 제외). 이 제한은 호출자가 일으킬 수 있는 부하를 줄일 뿐 없애지는 않습니다.
- Pipeline id는 `pl-flink-<Flink job id>`(32자리 hex `jid`)입니다. 다른 job에 의존하지 않지만 Flink는 job을 다시 제출하면 새 `jid`를 부여하므로 그때 id가 바뀝니다. `GET /api/v1/pipelines/{id}`에는 `warnings` 필드가 없으므로 불완전한 객체를 깨끗한 200으로 반환하지 않고, (a) JobManager를 전혀 읽을 수 없을 때(연결 불가, timeout, 대기열 포화, 오류/잘못된 응답) 또는 (b) job은 있지만 `/jobs/{jobid}` 상세를 읽지 못해 sink stage와 correlation 링크가 빠질 때(목록 route는 같은 job을 `PARTIAL` 경고와 함께 반환) `503 SERVICE_UNAVAILABLE`을 반환합니다. snapshot을 정상적으로 읽었고 해당 job이 없을 때와 이 형식이 아닌 id(upstream 호출 없음)에만 404입니다.
- route 간 참조: stub event, resource, decision은 라이브 pipeline에 없는 stub pipeline id(예: `pl-lakehouse-ingest`)를 가리키므로 어댑터가 켜져 있는 동안 그 `relatedPipelineId`는 `null`로 반환됩니다. 해당 route의 다른 필드는 그대로 stub 데이터이며, 그 링크를 따라가던 클라이언트는 관련 pipeline을 얻지 못합니다.
- 실패는 route에 오류로 전파되지 않습니다. JobManager에 연결할 수 없거나 timeout이면 서비스 health는 `unknown`, pipeline 목록은 비어 있고 `UPSTREAM_UNAVAILABLE` 경고가 붙으며, HTTP 5xx는 `degraded`, 잘못된/예상 밖 JSON은 `unknown`입니다. 일부 `/jobs/{jobid}` 조회만 실패하면 job은 그대로 반환되고 `PARTIAL` 경고가 붙습니다(sink 테이블 누락). 최대 100개 job만 읽고(`TRUNCATED` 경고), 2 MiB를 넘는 응답 본문은 스트리밍 중에 거부합니다.
- Flink job 상태에서 도메인 상태로의 매핑(알 수 없는 상태는 `unknown`/`unknown`, failed task가 있는 `RUNNING`은 `degraded`, `failureReason`에는 상태 이름만 담고 exception 텍스트는 담지 않음):

| Flink 상태 | Pipeline/stage status | Job `lastRun.result` |
|---|---|---|
| `RUNNING` | `healthy` | `running` |
| `FINISHED` | `healthy` | `succeeded` |
| `RESTARTING`, `FAILING` | `degraded` | `unknown` |
| `FAILED` | `unavailable` | `failed` |
| `CANCELED`, `SUSPENDED` | `unavailable` | `unknown` |
| `INITIALIZING`, `CREATED`, `RECONCILING`, `CANCELLING`, 그 외 | `unknown` | `unknown` |

- Correlation: Flink REST는 Kafka topic도 label도 노출하지 않으므로 `topic-feeds-job` 링크는 만들지 않습니다. job graph의 `IcebergSink` 정점이 보고하는 sink 테이블을 `iceberg-table` 엔티티로 추가하고 기존 name-convention 규칙으로 연결합니다(`method` `name-convention`, confidence 0.6, Flink job-graph 정점이 `evidence`에 추가됨). Flink 어댑터만으로는 Iceberg stage가 `unknown`입니다. Lakekeeper 원천과 `BELUGA_FLINK_SINK_WAREHOUSES`를 설정하면 Lakekeeper snapshot 메타데이터로 상태를 정합니다(`healthy`, `stale`, `unavailable`, `unknown`). Trino는 조회하지 않습니다. 모든 라이브 Pipeline의 `correlation.method`는 `inferred`입니다.

## Upstream Adapter: Trino 쿼리 이력, Lakekeeper 카탈로그 (opt-in, 읽기 전용)

위 Flink adapter와 독립적입니다: 각 adapter는 자신의 변수로만 켜지며 어떤 조합(없음, 하나, 전부)도 동작합니다. 이슈 #17, #36. 아래 모든 항목은 **기본값이 꺼짐**입니다: 환경 변수가 없으면 Domain API는 fixture를 제공하고 `GET /api/v1/query-history`는 503을 반환합니다. 코드: [`packages/domain-api/src/adapters/upstream/`](../packages/domain-api/src/adapters/upstream/)(연결은 `config.ts`, `server.ts`에서 호출).

**설정 오류 정책(Flink adapter와 동일): fail-fast.** `BELUGA_TRINO_ENABLED=true` 또는 `BELUGA_LAKEKEEPER_ENABLED=true`인데 관련 값이 없거나 잘못되면(`BELUGA_TRINO_BASE_URL="not a url"` 같은 잘못된 URL, 토큰 누락, 확인(ack) 누락, 잘못된 숫자) `BELUGA_FLINK_REST_URL=nope`와 마찬가지로 변수 이름을 알려 주는 `ConfigError`로 기동이 실패합니다(값은 출력하지 않음). adapter를 조용히 비활성화하거나 잘못된 값 대신 기본값을 쓰지 않습니다. 불리언은 정확히 `true` 또는 `false`만 허용합니다(미설정/빈 값 = false, `TRUE`, `1`, `yes`는 거부). 정수는 범위 안의 10진수 숫자만 허용합니다: `BELUGA_UPSTREAM_TIMEOUT_MS` 1-30000, `BELUGA_UPSTREAM_MAX_CONCURRENT` 1-32, 모든 `*_CACHE_TTL_MS` 0-600000. `*_TOKEN_FILE`도 기동 시 검증합니다: 파일이 존재하고 일반 파일이며 읽을 수 있고 유효한 비어 있지 않은 토큰을 담고 있어야 하며, 아니면 변수 이름만 밝히고(파일 내용은 절대 출력하지 않음) 기동이 실패합니다. 누구나 읽을 수 있는 파일은 경고만 로그에 남깁니다. 기동 후에도 호출마다 파일을 다시 읽으므로 토큰 교체가 동작합니다. `ConfigError`는 `Configuration error: ...` 한 줄로 출력되고 프로세스는 종료 코드 1로 끝나며(스택 트레이스 없음) Flink adapter도 같습니다. 설정하지 않은 변수는 아래 기본값을 씁니다.

| 변수 | 의미 |
|---|---|
| `BELUGA_TRINO_ENABLED=true` | Trino query-history adapter 활성화. |
| `BELUGA_TRINO_BASE_URL` | Coordinator origin. 예: `https://trino.local.beluga.internal`. |
| `BELUGA_TRINO_TOKEN_FILE` / `BELUGA_TRINO_TOKEN` | Bearer 토큰(마운트된 파일을 권장하며 호출마다 다시 읽으므로 재시작 없이 교체 가능). 아래 client-credentials 소스를 쓰지 않으면 필수. |
| `BELUGA_TRINO_TOKEN_ENDPOINT` / `BELUGA_TRINO_CLIENT_ID` / `BELUGA_TRINO_CLIENT_SECRET` | 상호 배타적인 대체 토큰 소스로, 아래 Lakekeeper reader와 같은 계약입니다(세 변수 모두 필요, client_credentials/openid, 제한 시간과 프로세스 내 갱신). 배포 차트는 전용 `manager-query-history` 신원을 쓰므로 이력은 그 신원의 가시 범위(실제로는 자기 쿼리만)입니다. |
| `BELUGA_TRINO_USER` | 선택적 `X-Trino-User` 헤더. Trino 483에서 필수가 아니며([client protocol](https://trino.io/docs/483/develop/client-protocol.html)), bearer 토큰 사용 시 identity는 토큰에서 결정됩니다. |
| `BELUGA_TRINO_HISTORY_ACK=shared-service-credential` | 이력이 서비스 자격 증명의 가시 범위이며 모든 호출자가 공유한다는(bearer 토큰은 필요하지만 호출자별 authz 없음) 필수 확인. 없으면 `ConfigError`로 기동이 실패합니다. |
| `BELUGA_TRINO_HISTORY_SQL=literals\|none` | 기본 `literals`: `sql`의 문자열/숫자 리터럴을 `?`로 바꾸고 주석을 제거합니다. `none`은 SQL을 원문 그대로 반환합니다. 마스킹은 최선 노력 방식이며 보안 경계가 아닙니다. |
| `BELUGA_DBT_QUALITY_ENABLED=true` | 테이블 상세에 마지막 dbt 검사 결과를 표시합니다(D-DQC-2). Lakekeeper source가 필요하며 없으면 기동이 실패합니다. |
| `BELUGA_DBT_QUALITY_BASE_URL` | Coordinator origin. 고정된 문장 하나로 `iceberg.gold_shop.dbt_run_audit`를 읽고, 결과는 60초, 실패는 10초 동안 재사용합니다. |
| `BELUGA_DBT_QUALITY_TOKEN_ENDPOINT` / `_CLIENT_ID` / `_CLIENT_SECRET`(또는 `_TOKEN_FILE` / `_TOKEN`) | 토큰 소스로 `BELUGA_TRINO_*`와 같은 계약입니다. 이 테이블만 조회할 수 있는 신원을 쓰십시오(차트: `manager-quality-reader`). |
| `BELUGA_LAKEKEEPER_ENABLED=true` | Lakekeeper catalog source 활성화. |
| `BELUGA_LAKEKEEPER_BASE_URL` | origin만 지정하며 `BELUGA_LAKEKEEPER_BASE_PATH`(기본 `/catalog`)가 뒤에 붙습니다. |
| `BELUGA_LAKEKEEPER_WAREHOUSES` | 쉼표로 구분한 `warehouse` 또는 `catalogName=warehouse`. 각 항목이 catalog 노드가 됩니다(이름은 `query-context`에서 쓰는 Trino catalog 이름과 같아야 합니다). |
| `BELUGA_LAKEKEEPER_TOKEN_FILE` / `BELUGA_LAKEKEEPER_TOKEN` | 사전 발급 bearer 토큰. client credentials를 설정하지 않으면 필수. |
| `BELUGA_LAKEKEEPER_TOKEN_ENDPOINT` / `BELUGA_LAKEKEEPER_CLIENT_ID` / `BELUGA_LAKEKEEPER_CLIENT_SECRET` | 상호 배타적인 대체 토큰 소스. 세 변수 모두 필요. client_credentials/openid, 1500ms 제한, redirect 거부, 응답 64KiB 제한, 만료 전 single-flight 갱신. 전용 secretKeyRef를 쓰고 공유 자격은 사용하지 않음. |
| `BELUGA_LAKEKEEPER_NAMES_ONLY` | 기존 opt-in 통합의 기본 false. 배포 차트는 true로 데이터 자산에 이름/수·구조 필드만 제공하고 metadata load·columns/location/properties를 제외. |
| `BELUGA_FLINK_SINK_WAREHOUSES` | 선택, Lakekeeper source 필요: 쉼표로 구분한 `flinkCatalog=warehouse`(차트: `lakekeeper=lake`). 라이브 Flink 파이프라인의 싱크 테이블 신선도를 켠다(D-MCAT-8). 싱크 테이블마다 `LoadTable ?snapshots=refs`를 한 번 호출하고 현재 스냅샷 시각과 연산만 읽는다. stage 상태: healthy(임계값 안 데이터 커밋), stale, unavailable(테이블 없음), unknown(컴팩션, 매핑 없음, 카탈로그 읽기 실패. 목록 경고 `SINK_FRESHNESS_UNAVAILABLE`). 결과는 30초 캐시. |
| `BELUGA_SINK_FRESHNESS_STALE_AFTER_MS` | 이 시간보다 오래 데이터 커밋이 없으면 `stale`(기본 900000, 60000-86400000). |
| `BELUGA_LAKEKEEPER_CACHE_TTL_MS` | 성공한 카탈로그 목록/상세를 재사용하는 시간(기본 5000, `0` = 재사용 없이 single-flight만). |
| `BELUGA_TRINO_HISTORY_CACHE_TTL_MS` | 성공한 Trino 이력 snapshot을 재사용하는 시간(기본 5000, `0` = single-flight만). 페이지네이션은 upstream 요청을 바꾸지 않으므로 캐시 키는 하나입니다. |
| `BELUGA_UPSTREAM_NEGATIVE_CACHE_TTL_MS` | 실제 upstream 실패(unreachable, 401/403, 5xx, malformed)를 재시도하지 않고 기억하는 시간(기본 2000, `0`이면 비활성). 자체 timeout과 과부하 차단은 기억하지 않습니다. |
| `BELUGA_UPSTREAM_MAX_CONCURRENT` | upstream별 동시 in-flight 요청 최대치(기본 8, 대기 가능 64건, 초과 요청은 503으로 차단). |
| `BELUGA_UPSTREAM_TIMEOUT_MS` | 호출별 timeout(기본 2500). |
| `BELUGA_UPSTREAM_ALLOW_INSECURE_BEARER=true` | loopback이 아닌 호스트(예: 클러스터 내부 ClusterIP)로 평문 `http` 위에서 bearer 토큰 전송을 허용. 기본은 거부(`ConfigError`로 기동 실패). |

**Upstream 계약.** Trino: `GET /v1/query`는 `List<BasicQueryInfo>`(`queryId`, `state`, `query` 등)를 반환하며 `@ResourceSecurity(AUTHENTICATED_USER)`로 인증된 identity 기준으로 필터링됩니다([`QueryResource.java`](https://github.com/trinodb/trino/blob/483/core/trino-main/src/main/java/io/trino/server/QueryResource.java), [`BasicQueryInfo.java`](https://github.com/trinodb/trino/blob/483/core/trino-main/src/main/java/io/trino/server/BasicQueryInfo.java), 태그 483). **이 endpoint는 문서화된 client protocol이나 483 web-interface 페이지에 없으며 Web UI의 backing endpoint이므로 Trino 버전 간에 바뀔 수 있습니다.** 이력은 coordinator가 아직 보관 중인 항목이며 upstream 순서 그대로이고 최대 1000건만 매핑하며, upstream이 더 많이 반환하면 모든 페이지에 `HISTORY_TRUNCATED` 경고가 붙습니다(`meta.total`은 upstream 전체가 아니라 노출된 행 수). Iceberg REST: [`rest-catalog-open-api.yaml`](https://github.com/apache/iceberg/blob/main/open-api/rest-catalog-open-api.yaml)(`/v1/config`, `/v1/{prefix}/namespaces[?parent=&pageToken=&pageSize=]`, `/namespaces/{ns}`, `/namespaces/{ns}/tables`, `/namespaces/{ns}/tables/{table}`; 다단계 namespace는 `%1F`로 연결). Lakekeeper는 이를 `/catalog` 아래에서 제공합니다([concepts](https://docs.lakekeeper.io/docs/latest/concepts/)).

**동작.**
- GET 전용(예외: dbt 품질 reader의 고정 SQL 한 문장 `POST /v1/statement`. `nextUri`는 경로만 쓰고 origin은 설정값을 씀), timeout, 응답 크기 제한(스트리밍 중 **바이트 단위**로 적용, 기본 5 MiB, 초과 시 chunked 본문도 스트림 취소, 본문을 소비하지 않는 모든 응답(2xx 아님, 선언 크기 초과, abort)도 취소해 소켓을 반환하며 실제 HTTP 서버로 검증), redirect 거부(redirect가 bearer 토큰을 다른 곳으로 전달할 수 있음). 매핑한 필드만 읽으므로 `LoadTableResult`의 `config`/`storage-credentials`(발급된 스토리지 자격 증명)는 응답에 나가지 않습니다.
- 실패 유형(`unreachable`, `timeout`, `401`, `403`, `404`, `5xx`, 잘못된 JSON/형태)은 route로 throw되지 않습니다. 이력과 data-asset 목록/상세/query-context는 부분 데이터 없이 **503** `SERVICE_UNAVAILABLE`을 반환하며, 401/403 메시지는 upstream이 Manager의 서비스 자격 증명을 받아들이지 않았음을 알립니다. 자산에 대한 upstream 404는 404로 매핑됩니다. 로그에는 실패 유형과 HTTP 상태만 남습니다.
- live source의 Data Assets: `parentId`를 생략하면 루트를 반환하되 `kind=table/schema`는 정확한 전체 수를 위한 제한된 재귀 목록을 반환합니다(namespace 큐 1000개, 깊이 32, 자산 약 10000개, 연산 6초 제한; 잘림은 503). catalog의 `parentId`는 최상위 namespace를 `schema` 노드로, schema의 `parentId`는 중첩 namespace(`schema`)와 `table` 노드를 반환하며, 그 외/알 수 없는 `parentId`(레거시 fixture id 포함)는 빈 목록입니다. upstream 페이지는 `page`/`pageSize` 분할 전에 모두 가져오며(목록당 upstream 페이지 최대 10개, 초과 시 `LISTING_TRUNCATED` 경고) 자산 `id`는 ADR-0004 D4를 따르고 `name`은 flat `namespace.table` 형태를 유지합니다. `status`는 `unknown`입니다(REST catalog는 객체별 헬스를 보고하지 않음). names-only가 false일 때 테이블 상세는 현재 schema(Iceberg 타입 이름, `required` -> `nullable`, `doc` -> `comment`, 파티션 소스 컬럼 -> `isPartition`), `location`, `Iceberg v<format-version>`(`write.format.default`가 있으면 병기), snapshot 수, 마지막 갱신, partition spec을 매핑합니다.
- **경로 안전성.** 디코딩 후 빈 문자열, `.`, `..`이거나 제어 문자(NUL, namespace 구분자 `0x1F` 포함) 또는 `/`, `\`를 포함하는 asset id segment는 id 파싱 단계에서 거부되어(404/빈 목록) upstream에 도달하지 않습니다. 같은 종류의 upstream 제공 namespace/table 이름은 노출하지 않으며, upstream이 준 `prefix`는 보수적인 이름 문자 집합만 허용하고, HTTP client는 URL 파서가 정규화할 경로(`..`, `%2E%2E` 모두 dot segment)를 가진 요청을 보내지 않으므로 요청은 `/catalog/v1/<prefix>/...` 밖으로 나갈 수 없습니다.
- **요청 증폭.** 동일한 동시 요청은 **두 upstream 모두**(Lakekeeper 카탈로그 목록/상세와 `/v1/config`, Trino 이력 snapshot) single-flight로 합쳐지고 성공 결과는 짧은 TTL 동안 재사용됩니다. 실제 upstream 실패는 잠시 기억하며(negative cache), 자체 timeout과 과부하 차단은 캐시하지 않습니다. 캐시는 LRU이며 상한이 있습니다: adapter당 최대 100개 항목, 총 weight 20000(자산, 컬럼 또는 이력 행), 한 목록은 upstream 페이지 10개(목록당 1000건, 초과 시 `LISTING_TRUNCATED` 경고)로 제한됩니다. 잘못된/알 수 없는 catalog/레거시 id는 캐시 앞에서 응답하므로 슬롯을 차지하지 않습니다. 캐시 weight 계산은 살아 있는 항목에 대해서만 바뀌며(로드 대기 중 퇴출된 항목은 합계를 바꿀 수 없음), 호출자들이 값을 공유하므로 캐시된 값은 deep-freeze됩니다. upstream별 동시성 상한과 제한된 대기 큐가 초과 부하를 503으로 차단하며, 각 data-asset 인바운드 요청에는 전체 deadline(약 8초, 큐 대기와 모든 페이지 포함)이 있습니다. 운영은 OIDC 인증과 게이트웨이 rate limit을 사용합니다. 여러 호출자의 서로 다른 `parentId`가 동시성 상한까지 upstream 호출을 만들 수 있고, 한 목록이 deadline 안에서 최대 2 x 10 페이지 요청을 낼 수 있습니다. 실사용 배포는 OIDC 모드를 유지하십시오.
- **Query history 마스킹 한계.** 마스킹은 문자열/숫자 리터럴 치환과 주석 제거만 합니다. 큰따옴표 식별자(테이블/컬럼/사용자 이름 등)는 그대로 남아 PII를 포함할 수 있고, 비ASCII(유니코드) 숫자는 마스킹되지 않습니다.
- **인가 공백(ADR-0004 D7).** Lakekeeper는 호출 주체, 즉 최종 사용자가 아닌 Manager의 서비스 자격 증명을 인가하며, Manager는 사용자별로 노드를 필터링하지 않습니다. 따라서 live hierarchy 목록은 모두 `NODE_AUTHZ_NOT_ENFORCED` 경고를 포함하고 `childCount`는 `null`로 유지됩니다. 단일 asset 상세 응답에는 warnings 필드가 없어 이 표식이 없습니다(미해결 owner 질문).

**자격 증명(운영).** Manager는 Kubernetes Secrets API를 읽지 않습니다. 배포가 사전 발급 토큰 또는 전용 client credential을 주입하며, 후자는 코드에서 단기 토큰으로 교환합니다. upstream마다 least-privilege 읽기 전용 권한의 전용 Keycloak client를 사용하십시오(Trino: 정책이 허용하는 범위의 query 목록만, Lakekeeper: OpenFGA에서 지정 warehouse에 대한 읽기 전용). Manager는 admin 토큰을 사용해서는 **안 됩니다**. 토큰은 로그에 남기거나 응답에 되돌리지 않습니다. 최종 사용자 identity 전파(token exchange/위임 토큰)는 구현되지 않았으며 미해결 owner 질문입니다.

**Lakekeeper 소유자 결정 (#372, 2026-11-12).** [ADR-0010](https://github.com/dasomel/beluga/blob/main/docs/adr/0010-manager-lakekeeper-read-identity-ko.md)은 아래 토큰/가시성 질문을 배포된 names-only reader에 대해 해결합니다: 전용 manager-catalog-reader, audience lakekeeper, subject svc-manager-catalog-reader, warehouse lake describe만 사용합니다. 인증된 모든 사용자에게 그룹 게이트/최종 사용자 위임 없이 같은 이름/수를 제공합니다. 목록 경고는 호환성을 위해 유지합니다. UI는 domain-api만 호출합니다. components.lakekeeper=live는 연결 구성이며 overview 503은 unavailable로 표시하고 fixture로 대체하지 않습니다. fixtures=live에는 Lakekeeper를 포함한 모든 overview 소스가 필요합니다. 풍부한 metadata와 Trino 이력 질문은 이 결정 밖입니다. Secret 회전은 bootstrap + Keycloak sync + Manager 재시작 순서입니다.

**미해결 owner 질문.** (1) 토큰 모델: Manager가 upstream마다 어떤 Keycloak client/service account를 쓰는지, 실제 사용자 rollout 전에 최종 사용자 identity 전파(token exchange)가 필요한지. (2) `NODE_AUTHZ_NOT_ENFORCED` 경고와 함께 서비스 자격 증명의 가시 범위를 노출해도 되는지(ADR-0004 Open Question 3), 단일 asset 상세에도 같은 표식이 필요한지. (3) 신뢰된 운영자 그룹 밖에서 활성화하기 전에 query history를 호출자별로 제한하거나 정책으로 마스킹해야 하는지. (4) Trino `/v1/query`는 문서화되지 않은 Web UI endpoint입니다: 이 결합을 수용할지, Trino client로 `system.runtime.queries` 테이블을 쓰는 방식으로 옮길지. (5) upstream 401/403을 503에 합치는 대신 전용 `FORBIDDEN`/`UPSTREAM_FORBIDDEN` 에러 코드를 둘지. (6) Lakekeeper warehouse 이름과 Trino catalog 이름의 매핑은 탐색이 아니라 설정입니다.

**증거 상태.** spec에서 유도한 계약 테스트만 있습니다(`packages/domain-api/tests/upstream-*.test.ts`). live에서 기록한 payload가 아닙니다. 인증된 흐름은 **live에서 검증하지 않았습니다**.


## SQL 편집기 연결 (D-MSQL-1, opt-in)

Manager는 SQL을 실행하지 않습니다. `GET /api/v1/data-assets/{id}/query-context`는 `sqlEditorUrl`을 반환합니다.
브라우저 SQL 편집기(Superset SQL Lab)로 가는 링크이며 UI가 보여주는 읽기 전용 `sampleSql`과 `catalog`,
`schema`, `new=true`, 설정 시 `dbid`를 싣습니다. `autorun`은 절대 넣지 않으며 사용자가 편집기에서 SQL을 확인하고
그 편집기의 권한으로 실행합니다. 설정이 없으면 `sqlEditorUrl`은 `null`입니다. `trinoUiUrl`은 유지되지만 Trino 웹
UI는 클러스터·쿼리 상태만 보여주며 SQL을 실행할 수 없습니다. 같은 응답의 `sqlHistoryUrl`(D-MQH-4)은 편집기의
사용자별 쿼리 이력이며 `BELUGA_SQL_EDITOR_URL` 경로 아래에 `history/`를 붙여 만듭니다(끝 슬래시가 없으면 먼저 붙이고
기준 URL의 query string은 버림), 예: `https://superset.local.beluga.internal/sqllab/history/`. 설정이 없으면 `null`입니다.
`GET /api/v1/query-history`는 Manager 자체 서비스 신원으로 Trino를 조회하고 Trino는 호출자 자신의 쿼리만
돌려주므로(ADR-0012 D-MQH-1) 그 스냅샷은 보통 비어 있습니다. 그래서 쿼리 워크스페이스 이력 패널이 이 링크를 보여줍니다.
링크는 쿼리 컨텍스트에 실리므로 테이블 컨텍스트가 로드된 뒤에만 보입니다. "SQL Lab에서 열기"는 모든 Manager 사용자에게
보이지만, Superset 역할에 SQL Lab과 해당 데이터베이스 접근이 있는 사용자(엔지니어·분석가·관리자, D-SSQL-1/2)만
그곳에서 SQL을 실행할 수 있습니다.

| 변수 | 의미 |
|---|---|
| `BELUGA_SQL_EDITOR_URL` | 편집기의 절대 http(s) 기준 URL, 예: `https://superset.local.beluga.internal/sqllab/`. 자격증명·fragment 불가, 잘못된 값은 `ConfigError`로 기동 실패. 미설정 시 `sqlEditorUrl: null`. |
| `BELUGA_SQL_EDITOR_DB_ID` | 데이터베이스를 미리 선택하도록 `dbid`로 넘기는 선택적 양의 정수. Superset 6.1 SQL Lab의 `sql` 딥링크는 기본 데이터베이스로 대체하지 않으므로 없으면 데이터베이스가 선택되지 않은 채 열립니다. `BELUGA_SQL_EDITOR_URL`이 필요합니다. |

## 경보

원천: [ADR-0011 D-ALERT-34](https://github.com/dasomel/beluga/blob/main/docs/adr/0011-alerting-vmalert-alertmanager-ko.md)(차트 쪽)와
[`routes/alerts.ts`](../packages/domain-api/src/routes/alerts.ts). Manager는 Alertmanager의 내부 포털 수신자이며,
경보 상태·silence·inhibition의 권위는 계속 Alertmanager다.

- **D-MALERT-1 — 인테이크 인증.** `POST /api/v1/alerts/alertmanager`는 콘솔 JWT가 아니라 자체 bearer 토큰으로
  인증한다. 토큰은 요청마다 `ALERT_INTAKE_TOKEN_FILE`(부트스트랩 Secret `alertmanager-portal-receiver`의 `token` 키,
  Alertmanager는 같은 키를 `credentials_file`로 읽는다)에서 읽는다. SHA-256 다이제스트를 상수 시간으로 비교하며,
  파일이 없거나 읽을 수 없거나 32자 미만이면 503 `ALERT_INTAKE_UNCONFIGURED`로 답하고 인증을 끄지 않는다.
  `X-Forwarded-For`, `Forwarded`, `X-Real-IP`(APISIX가 붙임)가 있으면 일반 404로 답한다. 인테이크는 클러스터
  안에서만 닿으며 `manager-alert-intake-ingress` NetworkPolicy가 Alertmanager 파드로 제한한다. 인증은 본문을 읽기
  전에 한다.
- **D-MALERT-2 — 페이로드.** Alertmanager webhook `version: "4"`, 본문 최대 1 MiB(413 `PAYLOAD_TOO_LARGE`),
  경보 1-200개. 각 경보의 `fingerprint`는 16자리 hex, `alertname`은 필수이며 timestamp는 RFC 3339여야 한다.
  잘못된 식별자·상태·시각은 400 `VALIDATION_ERROR`다. 저장되는 map은 최대 64개(키 128자, 값 4096자)이며 초과 항목과
  긴 값은 경보별로 결정적으로 축약한다. 손실이 있으면 `annotations.beluga_truncated: "true"`로 표시하므로 한 경보가
  batch 전체를 버리지 않는다. 응답은 `{ data: { stored, heartbeats } }`.
- **D-MALERT-3 — 저장.** manager-db의 `alert_occurrence`, `alert_heartbeat` 테이블(마이그레이션
  `0002_alerts.sql`, 감사 저장소와 같은 `manager_writer` 롤·풀, 컬럼 단위 권한). `(fingerprint, startsAt)` 키로
  멱등 upsert하며 해소된 행은 다시 열지 않는다. Alertmanager가 그룹 병합으로 `startsAt`을 앞당기거나 해소를
  놓쳤으면 같은 fingerprint의 이전 firing 행을 같은 트랜잭션에서 닫는다. `Watchdog`은 경보 목록이 아니라
  하트비트를 갱신한다(해소된 Watchdog은 세지 않는다). 정리는 인테이크 때 최대 시간당 한 번: `ALERT_RETENTION_DAYS`
  (기본 30, 1-365)보다 오래된 해소 행과 그동안 재전달되지 않은 firing 행. manager-db가 없거나 다운이면
  503 `ALERT_STORE_UNAVAILABLE`.
- **D-MALERT-4 — 조회와 콘솔.** `GET /api/v1/alerts?state=active|resolved|all&severity=critical|warning|info|unknown&page=&pageSize=`
  (기본 `all`, firing 먼저 그다음 `startsAt` 최신순)와 `GET /api/v1/alerts/heartbeat`(`state` `ok` / 1800초 후 `stale` / `never`)는 일반 콘솔
  인증을 쓴다. alerts와 heartbeat 모두 이벤트와 같이 로그인한 사용자 누구나 읽을 수 있으며 권한은 넓히지 않는다. 12시간 재전달되지 않은 firing
  경보는 `stale: true`(루트 `repeat_interval`은 4시간). `runbookUrl`은 http(s)일 때만 반환한다. 콘솔 **플랫폼 경보**
  화면이 1분마다 갱신해 보여 준다.
- `GET /api/v1/health`의 `components.alertIntake`는 토큰 경로와 저장소가 모두 연결되면 `configured`다(파일 자체는
  요청마다 읽는다).

| 변수 | 의미 |
|---|---|
| `ALERT_INTAKE_TOKEN_FILE` | 인테이크 토큰 파일의 절대 경로. 미설정 = 인테이크 503 `ALERT_INTAKE_UNCONFIGURED`, 상대 경로는 시작 실패. 차트는 `observability.alertmanager.portal.enabled`일 때만 설정한다. |
| `ALERT_RETENTION_DAYS` | 해소·무전달 행 보존 일수, 1-365, 기본 30. |

## 공통 규약

### 페이지네이션

모든 목록(collection) 엔드포인트는 표준 쿼리 파라미터를 지원합니다:

- `page`: 1부터 시작하는 페이지 번호 (정수, 최소값 1, 기본값 `1`).
- `pageSize`: 페이지당 항목 수 (정수, 최소값 1, 최대값 100, 기본값 `20`).

모든 목록 응답은 페이지네이션 메타데이터를 포함하는 Envelope 구조로 감싸집니다:

```json
{
  "data": [ ... ],
  "meta": {
    "total": 42,
    "page": 1,
    "pageSize": 20
  }
}
```

> **중요**: `meta.total`은 쿼리 필터가 적용된 전체 페이지에 걸친 총 항목 수를 나타냅니다. 카탈로그 전체 테이블 수 등 KPI 집계나 전체 개수가 필요한 호출자는 현재 페이지의 항목 수만 담고 있는 `data.length`가 아니라 반드시 `meta.total`을 읽어야 합니다.

### 응답 Envelope 및 부분 실패(Partial-Failure) 경고

[ADR-0002](adr/0002-backend-api-technology.md)의 부분 실패 원칙에 따라, 특정 개별 업스트림 서비스가 저하(degraded)되거나 도달 불가능하더라도 전체 API 요청을 실패시키지 않습니다. 정상 응답 가능한 데이터를 반환하면서 저하 상태는 `warnings` 배열을 통해 전달합니다:

```json
{
  "data": [ ... ],
  "meta": {
    "total": 5,
    "page": 1,
    "pageSize": 20
  },
  "warnings": [
    {
      "code": "DEGRADED",
      "message": "Service 'Kafka' status is degraded",
      "serviceId": "svc-kafka"
    }
  ]
}
```

모든 구성요소가 정상(`healthy`)인 경우 `warnings` 배열 키는 응답에서 생략됩니다.

### 일관된 에러 구조

모든 엔드포인트는 유효성 검증 실패(400), 리소스 없음(404), 서버 오류(500)에 대해 일관된 에러 Envelope을 공유합니다:

```json
{
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "Query parameter 'page' must be greater than or equal to 1"
  }
}
```

정의된 에러 코드는 다음과 같습니다:
- `VALIDATION_ERROR` (HTTP 400): 요청 파라미터나 바디가 스키마 유효성 검증에 실패함.
- `NOT_FOUND` (HTTP 404): 요청한 식별자의 리소스가 없거나 매칭되는 라우트가 없음.
- `INTERNAL_ERROR` (HTTP 500): 서버 내부 오류. 상세 예외 추적 정보는 보안 누출 방지를 위해 응답 바디에서 제외되고 서버 로그에만 기록됩니다.
- `UNAUTHENTICATED` (HTTP 401): bearer 토큰이 없거나 형식이 틀리거나 만료되었거나 그 밖에 유효하지 않음(모든 실패가 같은 바디를 공유하며 오라클이 없음).
- `FORBIDDEN` (HTTP 403): 인증은 되었으나 필요한 그룹이 아님(쓰기 게이트, D-MSSO-7).
- SSO 변경 요청([SSO 변경 요청](#sso-변경-요청-d-msso-8-d-msso-9-d-msso-11-롤아웃-3)): `CONSUMER_NOT_DEPLOYED`, `AUDIT_UNAVAILABLE`, `GIT_WRITER_UNCONFIGURED`, `SERVICE_UNAVAILABLE`(503), `PATCH_REJECTED`, `NO_EFFECTIVE_CHANGE`, `IDEMPOTENCY_MISMATCH`(422), `STALE_BASE`, `OPEN_REQUEST_EXISTS`, `IDEMPOTENCY_KEY_COLLISION`, `REQUEST_IN_FLIGHT`(409), `GIT_WRITE_FAILED`, `GIT_WRITE_UNKNOWN`, `GITHUB_UNAVAILABLE`(502), `REQUEST_NOT_ACTIVE`(409).
- 경보([경보](#경보)): `ALERT_INTAKE_UNCONFIGURED`, `ALERT_STORE_UNAVAILABLE`(503), `PAYLOAD_TOO_LARGE`(413).
- `SERVICE_UNAVAILABLE` (HTTP 503): 필요한 업스트림 서비스(예: `query-context`의 Trino)가 사용 불가, 타임아웃이거나 endpoint가 없습니다. `NOT_FOUND`와 구분되며 클라이언트는 재시도할 수 있습니다.

### Locale-Neutral 페이로드

모든 Domain API 응답, 도메인 모델, 엔티티 식별자 및 상태 토큰은 엄격하게 언어 중립적(locale-neutral)입니다. 한국어(`ko-KR`) 또는 영어(`en-US`) 번역과 날짜/숫자 서식 변환은 전적으로 웹 프론트엔드에서 담당합니다. [개발 가이드 — 다국어](development-ko.md#다국어) 섹션을 참조하십시오.


### 개요 소스 (#365)

`/resources`는 기존 Kubernetes 클라이언트로 analytics/lakehouse/orchestration/streaming의 Deployment·StatefulSet·Job을 조회합니다. 앞의 두 종류는 Workload, Job은 Job으로 표시하며 ID는 Kubernetes 이벤트 참조와 같습니다. 컬렉션당 100개씩 최대 5페이지를 읽습니다. 일부 실패·잘림은 warnings, 전체 inventory 실패는 fixture 대체 없이 500입니다. 연관 이벤트 실패 시 inventory를 보존하고 경고합니다. CPU/메모리와 로그 URL은 null이며 메트릭 소스가 없어 사용량 보고 수는 0입니다. KUBE_API_* 미설정이면 리소스는 stub을 유지합니다.

`/decisions`는 MANAGER_DB_* 설정 시 기존 감사 저장소의 append-only sso_change_event 최신 1000행을 읽습니다. 선택적 audit 필드는 stage/requestId/endpoint를 보존합니다. System-1 진단이 아니므로 기존 result에는 ABSTAIN/NO_TELEMETRY, confidence 0, 근거·입력 신호 없음, provider manager-audit-db를 표시합니다. 이 audit source가 연결된 경우 목록과 상세 모두 인증되지 않은 요청은 401, 검증된 principal이 `admins` 그룹에 속하지 않으면 403을 반환합니다. stub decisions 경로의 기존 동작은 유지됩니다. UI는 감사 기록 라벨과 원래 stage를 보여주며 403에는 중립적인 admins 전용 안내를 표시합니다. DB 실패·시간 초과는 fixture 대체 없이 500이며 DB 미설정이면 stub입니다. 1000행에 도달하면 TRUNCATED 경고를 반환합니다. 최근 표본이므로 전체 이력 건수가 아닙니다.

환경 변수로 조립한 서버의 `/policies`는 실제 루트 policies/ 선언을 기존 컴파일러로 변환한 빌드 projection을 읽습니다. 선언/컴파일러 변경 뒤 manager에서 `npm run generate:overview-policy`를 실행하고 빌드합니다. drift 테스트는 projection을 재생성하고 GitOps Rego/SQL 생성 구간과 비교합니다. 런타임 컴파일러 의존성 추가 없이 생성 모듈이 기존 Docker TypeScript 빌드에 포함됩니다. 버전·산출물 해시는 내용을 식별하고 epoch evaluatedAt은 배포 관측 시각이 없다는 뜻입니다. 저장소 정합성이 ArgoCD의 실제 배포 리비전을 증명하지는 않습니다. createApp() 테스트 팩토리 기본값은 fixture를 유지합니다.

리소스와 결정은 API 인스턴스마다 list/detail이 공유하는 5초 snapshot을 사용합니다. 동시 조회를 합치고 실패한 조회는 재시도합니다. 리소스 상세는 inventory 자체가 불완전할 때만 500이며 이벤트 경고만 있으면 미발견 404를 유지합니다. 감사 표본이 1000행 상한에 도달한 경우에도 미발견 ID의 부재를 증명할 수 없으므로 결정 상세는 500을 반환합니다.

리소스 inventory는 `application/json;as=Table;v=v1;g=meta.k8s.io`와 `includeObject=None`으로 조회합니다. Kubernetes 1.36 printer 열 이름으로 판정합니다: Deployment `Ready`/`Up-to-date`/`Available`, StatefulSet `Ready`, Job `Status`. 상태 열이 없으면 `unknown`입니다. StatefulSet의 업데이트/generation 정보는 이 projection에 없습니다. 복제본 0과 suspended Job은 `healthy`이며 선택적 `statusDetail`에 `scaled to zero` / `suspended`를 보존합니다. Table 전송에는 spec/pod template/환경변수가 없지만 RBAC list 권한은 기술적으로 해당 정보 읽기도 허용합니다. 열 계약: [Kubernetes 1.36 printers](https://github.com/kubernetes/kubernetes/blob/v1.36.0/pkg/printers/internalversion/printers.go).

## API 버전 관리와 도메인 범위

### 현재 방식

- 모든 라우트 경로는 `/api/v1`로 시작한다([`routes/`](../packages/domain-api/src/routes/)). 다른 버전과 버전
  협상은 없다.
- OpenAPI `info.version`은 `0.1.0`이다([`app.ts`](../packages/domain-api/src/app.ts)). 올리는 규칙은
  **정해지지 않았다(not decided)**.
- 지금까지의 변경은 추가 방식이었다: 새 경로, 새 선택 필드(`PipelineStage.entity`, `Event.source`, Data Asset
  계층 필드), 기본값이 있는 새 배열(`jobs`, `correlationLinks`, `capabilityCategories`). 새 enum 값도 추가했다
  (`ResourceKind`, `ErrorCode`). 새 enum 값이 breaking인지는 **정해지지 않았다**.
- 웹 콘솔은 `@beluga-manager/domain-api/schema`의 타입을 쓴다. 두 이미지는 차트에서 따로 고정하므로 콘솔은
  이전 API가 보내지 않는 필드에 대한 fallback을 둔다.

### 게이트가 거부하는 것

저장소의 계약 게이트 `scripts/ci/check-api-contract-drift.py --all`(`make validate`에서 실행)은
`contracts/apis/` 아래 계약**만** 검사한다. 현재는 원천 연동 mock인 `mock-rest`, `mock-legacy`다.
**Domain API는 검사하지 않는다.** 이 계약들에서는 계약 버전을 올리지 않은 다음 변경을 거부한다: operation,
응답, media type, 필드 제거; 타입 또는 `operationId` 변경; `required` 보장 상실; 새 응답 상태 추가. 버전을
낮추면 항상 실패한다. 요청 호환성은 검사하지 않는다.

Domain API에는 기준 계약도 이전 리비전과의 diff도 없다. 현재 실패하는 경우는 다음이다.

- [`openapi-document.test.ts`](../packages/domain-api/tests/openapi-document.test.ts): 경로 집합이나 메서드 집합
  변경, 문서화된 응답 코드 변경, 일부 enum·필드 단언.
- 호출부나 테스트된 동작이 깨질 때의 `npm run typecheck`와 테스트.

어떤 테스트와 호출부도 읽지 않는 응답 필드의 제거·이름 변경은 이 검사를 통과한다.

### Breaking 변경과 제거

기록된 규칙은 [ADR-0004 D6](adr/0004-hierarchical-data-asset-api.md)뿐이며 Data Asset API에 대한 것이다:
`/api/v1`을 그 자리에서 바꾸고 API와 콘솔을 함께 배포한다. 변경이 나가기 전에 실제 외부 소비자가 생기면
`/api/v2`를 쓴다. 플랫폼 전체의 breaking 변경 정책, deprecation 표시, 지원 기간, 제거 절차는
**정해지지 않았다**.

### 도메인 범위 (이슈 #251)

| 요청된 도메인 | 현재 스키마 |
|---|---|
| Platform | **`Platform` 엔티티 없음.** `Service` 목록, `GET /api/v1/health`의 `components`, 콘솔의 선언 기반 구성 뷰(`packages/web/src/views/platformComposition.ts`)가 일부를 담당 |
| Service | `Service` |
| Resource | `Resource` |
| DataCatalog | `DataAsset`(`kind` `catalog`, `schema`, `table`, `topic`) |
| Pipeline | `Pipeline` |
| Job | `Pipeline` 안의 `PipelineJob`만; `/jobs` 라우트 없음 |
| Event | `Event` |
| Health | `HealthStatus`: `healthy`, `degraded`, `stale`, `unknown`, `unavailable` |
| User/Role | `CurrentUser`(`/api/v1/me`); `PolicyProjection` 안의 role·group 요약. 사용자 관리 엔티티 없음 |

스키마는 [`packages/domain-api/src/schema/`](../packages/domain-api/src/schema/)에 있다. 서비스별 메타데이터는
`Service.keyMetrics`와 `capabilities`에 담는다. 에러와 부분 실패는 [공통 규약](#공통-규약)에 설명돼 있다.
OSS → 도메인 매핑은 [아키텍처 문서](architecture-ko.md#oss-api--도메인-모델-매핑)를 참고한다.
