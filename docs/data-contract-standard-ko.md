# 기계 집행 가능한 데이터 계약 표준 (제안)

[English](data-contract-standard.md) | 한국어

이슈 #91("데이터 제품 전반에 기계 집행 가능한 Open Data Contract Standard 채택")을 참조한다.

> **상태: 제안(PROPOSAL). 문서 전용.** 이 문서는 매니페스트, DAG, 스크립트, 정책, 레지스트리, `VERSIONS.md` 값을 변경하지 않으며 계약 파일도 추가하지 않는다.
> 저장소에 관한 서술은 커밋 `9f74c2b`에서 읽은 `file:line`을 붙였다. 외부 사실은 `[S#]`로 인용하며
> ([출처](#출처) 참고, 접근일 2026-10-07), 읽은 페이지가 침묵하는 곳은 **읽은 페이지에 없음** 또는
> **공식 권고 없음**으로 적고, 읽지 않은 필드 이름은 사용하지 않는다. **제안**으로 표시한 항목은 구현되지 않았다.

관련 문서: [`medallion-architecture-ko.md`](medallion-architecture-ko.md)(5.1절 스키마 진화), [`data-standards-ko.md`](data-standards-ko.md),
[`pii-classification-enforcement-ko.md`](pii-classification-enforcement-ko.md), [`lineage-and-metadata-quality-ko.md`](lineage-and-metadata-quality-ko.md),
[`data-quality-framework-ko.md`](data-quality-framework-ko.md), [`data-lifecycle-policy-ko.md`](data-lifecycle-policy-ko.md).

## 이 슬라이스에서 구현됨 (#91): 레지스트리 동일성, 링크, 베이스 호환성

`scripts/ci/check-data-contracts.py`(`make validate`가 `--self-test`로 실행; 테스트 `tests/test_data_contracts.py`, fixture `tests/fixtures/data-contracts/`)는 이제 모든 `contracts/*.json`에 대해 다음도 검사한다.

- **레지스트리 동일성(4.2 "CI: equal").** 계약은 `customProperties`의 `beluga.registry`(`policies/data-standards.yaml#<테이블 id>`)로 레지스트리 항목을 지정하며, 링크가 없거나 테이블이 없으면 실패한다. 소유자(`team.members`의 role `owner`), 컬럼 분류, 테이블 분류(`pii` 컬럼이 하나라도 있으면 `pii`, 아니면 `internal`), 보존(`slaProperties` retention의 일 단위 값 대 레지스트리 `P<n>D`)이 레지스트리와 같아야 하며, 불일치는 이유를 밝히며 실패한다(`owner mismatch`, `classification mismatch`, `retention mismatch`). 다른 형태의 보존은 "정의된 변환 없음"으로 실패한다(D8). 레지스트리는 YAML 파서가 아니라 고정 형태 줄 리더(stdlib 전용)로 읽는다. 신선도 동일성은 계속 보류(D8). 레지스트리 컬럼 줄은 따옴표와 후행 주석이 없는 flow 스타일 맵이어야 하며 그 외 줄은 fail closed이고, 계약과 레지스트리의 컬럼 집합은 같아야 한다. 보존 값은 정수여야 한다(`true`, `90.0` 거부). 링크의 fragment(`#...`)와 `contracts/apis/` 밖으로 해석되는 심볼릭 링크는 거부한다. 호환성 비교는 이동하는 베이스 ref 끝과 하므로 오래된 브랜치는 베이스를 머지/리베이스해야 하고, 베이스의 계약이 유효한 JSON이 아니면 실패한다.
- **베이스 호환성(4.3).** 같은 경로 계약의 git 베이스 ref(`--base-ref`, 환경변수 `CONTRACT_BASE_REF`, 기본 `origin/main`) 버전과 컬럼/타입을 비교한다. 구현된 규칙(표준은 규칙을 말하지 않으며 4.3의 보수적 해석이다): 새 컬럼은 마이너 이상, 컬럼 삭제/이름 변경/타입 변경은 메이저 증가가 필요하고 베이스보다 낮은 버전은 항상 실패한다. 베이스에 없는 계약은 신규로 통과한다. 베이스 ref를 해석할 수 없으면 로컬 실행은 `SKIPPED compatibility`를 출력하고 종료 0이며 `CI`/`GITHUB_ACTIONS`가 설정되면 실패한다(CI는 전체 이력을 체크아웃, `.github/workflows/ci.yml`). 테스트는 임시 git 저장소를 만들어 네트워크가 필요 없다.
- **`authoritativeDefinitions` 링크(4.7).** 계약 또는 스키마 객체에서 선택이며, 각 항목은 비어 있지 않은 `type`과 `url`이 필요하고 `url`은 존재하는 `contracts/apis/` 하위 저장소 경로여야 한다(끊긴 링크는 실패, 외부 URL은 검증 없이 신뢰하지 않고 거부). ODCS `type` 어휘는 읽지 않았으므로 비어 있지 않은 텍스트면 허용한다. `contracts/lake.events_enriched.json`에는 링크가 없다: 이 계약은 클릭스트림 이벤트의 Flink 집계이고 `contracts/apis/mock-rest`는 무관한 mock REST 소스(#78)이므로 링크는 의미상 틀리다.

## 이 슬라이스에서 구현됨 (#91): Gold 제품 계약, 발행 전 파괴적 변경 거부

- **대표 Gold 계약.** `contracts/gold_shop.daily_revenue.json`(ODCS v3.2.0, 같은 Beluga 프로파일, `version` 1.0.0, `status` draft)은 dbt Gold 테이블 `gold_shop.daily_revenue`를 기술한다: `order_date DATE`, `order_count BIGINT`, `completed_order_count BIGINT`, `completed_revenue DECIMAL(18,2)`. 타입은 추측이 아니라 빌드된 테이블에서 읽었다(`make dbt-check` 뒤 DuckDB `information_schema.columns`). 소유자, 분류(`internal`), 보존(`P365D` = 365 d), 신선도(`P1D`, `beluga.freshnessTarget`에 기록만 하고 검사하지 않음, D8)는 레지스트리 항목 `iceberg.gold_shop.daily_revenue`에서 왔다. `lake.events_enriched`는 Gold 유사 스트림 집계로 남으며, "대표 Gold" 기준에 대해서는 D7 권고를 이 dbt 제품이 대체한다.
- **계약별 스키마 원천.** `beluga.schemaSource`는 `<경로>#<객체>`이며 레지스트리 항목의 `source#ddl_object`와 같아야 한다(기존 계약은 이제 `...events_sessionization.sql#lakekeeper.lake.events_enriched`를 가리킨다. customProperties만 바뀌고 컬럼은 그대로). 경로가 리더를 고른다: `gitops/charts/beluga-data/files/flink-sql/` 아래 Flink SQL은 기존 DDL 파서, `dbt/models/schema.yml`은 한 모델을 읽는 새 stdlib 고정 형태 리더. 리더는 `config: contract: enforced: true`와 모든 컬럼의 `data_type`(`date`, `bigint`, `integer`, `decimal(p,s)`만)을 요구하고, 그 외 모델/컬럼 키, 따옴표나 주석이 붙은 타입, 탭, 반복된 타입, 없는 모델에는 fail closed이다. 모델 SQL의 `config(...)`가 `contract`를 언급하면(schema.yml을 덮어쓰므로) 실패한다. 레지스트리 id는 `iceberg.<physicalName>`이어야 한다. 하드코딩된 단일 계약은 없어졌고 모든 `contracts/*.json`을 검사한다.
- **축소(narrowing).** 호환성 보고서는 `narrowed` 컬럼(BIGINT에서 INTEGER, 전체/소수/정수 자릿수가 줄어든 DECIMAL)을 다른 `retyped` 컬럼과 구분해 적는다. 둘 다 파괴적이며 메이저 증가가 필요하다. 확장(INTEGER에서 BIGINT, 더 큰 DECIMAL)도 타입 승격이 소비자에게 안전하다는 소유자 규칙이 생기기 전까지 파괴적으로 분류한다.
- **호환성 보고서.** 실행마다 `target/contract-compat.json`(스키마 `beluga-contract-compat/v1`, gitignore, `--report`로 경로 변경)을 쓴다: 계약별 분류(`new`, `unchanged`, `additive`, `breaking`, 베이스가 없으면 `skipped`), 삭제/추가/타입 변경/축소 컬럼, 베이스와 새 버전, 통과/실패와 오류. 게이트 시작 시 이전 보고서를 지우며, 보고서는 호환성 비교가 실행되면(실패해도) 쓰지만 그 전의 프로파일·스키마 원천·레지스트리 검사가 실패하면 쓰지 않는다. CI 산출물로 업로드하지는 않는다.
- **식별자, 이름 변경, 삭제.** 베이스 계약은 파일 경로가 아니라 ODCS `id`로 짝짓는다. 따라서 이름이 바뀐 파일도 베이스와 비교된다(파괴적 변경을 동반한 이름 변경은 여전히 메이저 증가가 필요하고 보고서에 `basePath`가 남는다). `id`가 사라진 베이스 계약은 실패한다: 프로파일에 삭제 메커니즘이 없으므로 제품 폐기는 파일을 `status: retired`로 남겨서 한다. 계약 사이의 `id`, 이름, 레지스트리 대상 중복은 실패한다.
- **dbt build가 Gold 생성 전에 드리프트를 거부.** `daily_revenue`는 `dbt/models/schema.yml`에서 강제 dbt 모델 계약을 가진다. `completed_order_count`는 이제 `cast(... as bigint)`이다: DuckDB는 `sum(integer)`를 HUGEINT로 넓히고 Trino는 BIGINT를 돌려주므로, Trino에서는 무동작이고 이식 가능한 한 타입을 유지한다. 값은 같다(개수는 그 자체가 BIGINT인 `count(*)`를 넘을 수 없다). `make dbt-check`는 프로젝트의 격리 복사본(`dbt/target/gate-contract-*`)에서 부정 빌드 두 개를 더한다: Gold SQL에서 `completed_revenue`를 빼거나 `varchar`로 캐스트한다. 각각 종료 1, `model.beluga.daily_revenue`가 계약 메시지와 함께 `error`, Silver는 빌드, Gold 테스트는 skipped, `information_schema.tables`에 `gold_shop.daily_revenue`가 없어야 한다. 오프라인 Trino parse에는 `contract.enforced: true`가 있어야 한다.

증거 등급: 계약 게이트와 그 테스트는 정적(`make validate`)이다. dbt 계약 거부는 오프라인 DuckDB 빌드로만 증명된다(`make dbt-check`; 로컬에서는 해시 3.12 잠금이 아니라 Python 3.11에 고정 버전 dbt-core 1.12.8/dbt-duckdb 1.11.1/dbt-trino 1.12.0으로 실행, CI는 해시 잠금으로 실행). **라이브 Trino 집행은 증명되지 않았다**: Airflow DAG는 고정된 `beluga-dbt` 이미지를 실행하고 그 이미지에는 이전 dbt 프로젝트가 들어 있으므로, 소유자가 승인한 이미지 재빌드와 digest 갱신(`VERSIONS.md`, DAG 고정값) 및 라이브 `tests/27-dbt-medallion.sh` 실행 전까지 라이브 빌드는 계약 없이 돈다. Iceberg 타입에 대한 dbt-trino의 타입 비교는 관측하지 않았다. `contract.enforced`이면 dbt-trino 1.12.0은 단일 CTAS 대신 `__dbt_tmp` relation에 타입이 지정된 `CREATE TABLE`과 `INSERT`로 테이블을 만든다(기본 `on_table_exists=rename`에서 라이브 Gold 테이블은 성공 뒤에만 교체된다). 이는 D-DBT-7과 다른 Iceberg 쓰기 패턴이며 라이브로 증명되지 않았다. Trino에서 계약 타입 검사는 기본 타입 이름만 비교하므로(`data_type_code_to_name`이 파라미터를 버림) DECIMAL 정밀도/스케일 변경은 dbt-trino 런타임이 아니라 CI 계약 게이트가 잡는다.

아직 열려 있음: 보존 외 SLA 약화(신선도), nullable/`required`/키 변경(프로파일에 없음), 카탈로그(OpenMetadata) 및 리니지 가시성, 품질/SLA 검증, AsyncAPI 참조, 라이브(Trino) 발행 게이트 증거와 라이브 스키마 비교, 승인/상태 수명주기 검사, 신선도 동일성.

## 이 슬라이스에서 구현됨 (#91): 승인 없는 policy-breaking 변경 거부

`scripts/ci/check-data-contracts.py`는 `id` 또는 `beluga.registry` 대상이 같은 모든 베이스 계약과 분류·보존도 비교한다. 따라서 새 id, id 교체, 파일 재생성으로 피할 수 없다. 다음은 **버전 증가와 무관하게** 거부한다.

- 컬럼 분류 삭제 또는 하향(허용되는 변경은 `internal`에서 `pii`뿐이며, 알 수 없는 분류는 fail closed);
- 제품 분류 하향(마지막 `pii` 컬럼 삭제 포함);
- `pii` 컬럼을 삭제하면서 더 낮은 분류의 컬럼을 추가(이름 변경과 구분할 수 없으므로 fail closed). 그런 추가 없이 `pii` 컬럼을 삭제하고 다른 `pii` 컬럼이 남으면 일반 파괴적 변경 규칙을 따른다;
- 보존 삭제 또는 단축. 단위 `d`의 정수 값이고 나머지 항목이 같을 때만 비교하며, 그 밖의 차이(연 단위 등 다른 단위, `element`·`driver` 추가)는 "비교 불가"로, 항목이 바뀌지 않은 경우가 아니면 실패한다.

**승인 기록(2026-12-23 소유자 결정).** 분류를 `pii`에서 `internal`로 낮추거나 일 단위 보존을 단축하는 변경은, 승인자·사유·날짜를 담은 기록을 같은 PR에서 [`policies/contract-approvals.json`](../policies/contract-approvals.json)에 추가한 경우에만 허용한다. 형식과 예시는 [`contracts/README.md`](../contracts/README.md)에 있다.

- 기록 하나는 변경 하나에 묶인다: 계약 경로와 `id`, `field`(`column`을 동반하는 `column-classification`, `table-classification`, `retention`), 정확한 `from`과 `to`. 따라서 마지막 `pii` 컬럼을 낮추려면 컬럼 기록과 테이블 기록이 모두 필요하다.
- 베이스보다 새로 추가된 기록만 승인 효력이 있다. 베이스의 기록은 감사 이력이며 append-only(수정, 삭제, 재정렬은 실패)이고, 같은 변경의 이후 반복을 승인하지 않는다. 실제 변경과 일치하지 않는 새 기록은 실패한다.
- 승인 불가: 삭제되었거나 비교 불가한 보존·분류, 알 수 없는 분류, 이름 변경 의심, `id`나 registry 대상이 베이스와 다른 계약(교체, 신규, 재생성).
- **승인한 변경을 되돌릴 때는 기록을 남겨야 한다.** 단순 `git revert`는 기록까지 지워 실패한다. `git revert -n <커밋>` 뒤 `git checkout HEAD -- policies/contract-approvals.json`을 실행하고 계약 `version`은 낮추지 않는다.
- 베이스에 기록이 추가된 뒤에는 그 기록이 없는 이전 릴리스 태그의 검증 실행이 실패한다. 대신 할 일은 [RELEASING-ko.md](../RELEASING-ko.md)를 참고한다.
- 기록은 엄격히 검사한다(정확한 키, 글자나 숫자 10자 이상의 사유(문장 부호, 공백, 보이지 않는 문자는 제외), 2026-01-01부터 UTC 오늘까지의 실제 날짜, GitHub 로그인, 이메일 주소 금지). `approver`는 목록과 대조하지 않는다. 저장소에 CODEOWNERS가 없고 계약 `owner`는 팀 이름일 수 있다. **이는 절차적 통제이며 신원 증명이 아니다.** 승인자는 PR 리뷰가 확인한다.
- 이 게이트가 읽는 JSON(계약과 승인 파일)의 배열/객체 중첩은 최대 32단계다.
- 호환성 보고서는 적용된 기록을 경로와 함께 `approvedPolicyChanges`에 나열한다.

한계(정적 검사만): 계약이 없는 테이블은 대상이 아니다. 두 번의 머지로 나눈 하향(컬럼 삭제 후 다른 이름으로 재추가)이나 `id`와 registry 대상이 모두 새로운 제품으로 옮긴 경우는 연결하지 못한다. 베이스가 head 자신인 실행(`main` push)은 비교할 것이 없다. 기존 컬럼 이름을 재사용한 이름 변경은 탐지하지 못한다.

**비교 대상 파일.** 데이터 계약은 `contracts/<name>.json`이다. 베이스에서는 `contracts/` 아래의 모든 `.json`(하위 디렉터리 포함, 이름은 NUL 구분으로 읽음)을 비교한다. 다른 게이트가 읽는 `contracts/apis/`와 `contracts/intake/run-record.schema.json`은 제외한다. 이름이나 내용이 UTF-8이 아니거나 JSON으로 읽을 수 없으면 파일을 밝히며 실패한다. 작업 트리에서 하위 디렉터리에 있거나 확장자 대소문자가 다른 그 밖의 `.json`은 이 게이트가 읽지 않으므로 실패한다.

## 1. 목적과 이슈 매핑

| 이슈 #91 인수 기준 | 절 | 상태(이 브랜치) |
|---|---|---|
| 대표 Gold 데이터 제품에 버전이 있는 기계 판독 가능 계약이 있다 | 4.1, 4.6 | 구현: `contracts/gold_shop.daily_revenue.json` 1.0.0(draft) |
| 파괴적 스키마 변경이 게시 전에 거부된다 | 4.3, 4.4 | 정적 및 오프라인 빌드로 증명(계약 게이트, DuckDB의 dbt 계약). 라이브 Trino는 dbt 이미지 재빌드와 digest 갱신 전까지 미증명 |
| 품질/SLA 기대치가 계약에 대해 검증된다 | 4.4 | 열림(품질은 계약이 아니라 dbt 테스트로 실행) |
| 계약 메타데이터가 카탈로그에서 보이고 리니지와 연결된다 | 4.5 | 열림 |
| API/이벤트/데이터 계약이 호환되지 않는 정의의 중복 없이 연관된다 | 4.7 | 부분(저장소 링크만, 해당 링크는 아직 없음) |
| 계약 이력과 승인이 감사 가능하다 | 4.8 | 부분(Git/PR 이력, 정책 약화에 대해서만 승인 기록) |

이슈 참고 링크 정정: `github.com/datacontract/datacontract-specification` 링크는 **Data Contract Specification**이며, 그 README는 ODCS v3.1.0 출시와 함께 폐기(deprecated)되었다고 밝힌다
(지원은 2026년 말까지 계속된다고 명시) [S1]. Open Data Contract Standard는 `github.com/bitol-io/open-data-contract-standard`에서 관리된다 [S2].

## 2. 현재 상태 (검증됨)

- 저장소에는 **데이터 계약이 없다**: `datacontract`, `odcs`, `data contract`, `asyncapi` 검색에서 계약 파일이 나오지 않으며, `docs/critical-interfaces-inventory.md:78`은 공식 계약 산출물
  (OpenAPI, Avro/Protobuf 레지스트리, 호환성 SLA, 폐기 일정)이 "이 저장소에 수립되지 않았다"고 밝힌다.
- **가장 가까운 산출물: 데이터 표준 레지스트리.** [`policies/data-standards.yaml`](../policies/data-standards.yaml)은 테이블별 `owner`, `classification`, `description`, `retention`, `freshness`와
  컬럼별 `description`, `classification`을 담고(`:25-28`), `make validate`의 `scripts/ci/check-data-standards.py`가 정적으로 검사한다(`Makefile:68`). 버전, 소비자 목록, 품질 규칙, 사용 조건, 호환성 검사가 없으며,
  스스로 헤더에서 Git 레지스트리이지 런타임 상태가 아니라고 밝힌다(`check-data-standards.py:29-31`).
- **스키마의 단일 진실 원천**은 Git의 DDL이다(`gitops/charts/beluga-data/files/flink-sql/*.sql`, `shop-schema.sql`); `lake.events_enriched`는 유일한 Gold 유사 테이블(`medallion-architecture.md` 4절)로 컬럼 5개,
  보존 `P90D`, 최신성 `PT5M`이다(`policies/data-standards.yaml:98-112`).
- 계약이 모순되어서는 안 되는 **집행 원천**: `policies/resources.yaml`의 접근(Trino OPA와 PostgreSQL grant로 컴파일됨), PII 문서의 분류, 품질 문서의 품질 게이트. 현재 파이프라인 게이트는 없다(`medallion-architecture.md` 4절).
- CI 도구는 해시 고정된 PyYAML만 있는 Python이다(`requirements-ci.txt`, `.github/workflows/ci.yml:57`에서 `--require-hashes`로 설치). 검증기 의존성을 추가하려면 저장소의 의존성 고정 및 라이선스 검토가 필요하다(`policies/license-policy.yaml:1-7`).

### 표준이 문서화한 것 (게시된 페이지에서 읽음 [S2-S8])

- 현재 버전: 저장소는 **v3.2.0**이라 밝히고; `apiVersion` 필드의 기본값이 `v3.2.0`이며; `kind`는 `DataContract`여야 한다 [S2, S3]. 읽은 페이지가 설명하는 절: fundamentals, schema, context, references, data quality, support, pricing, team, roles, service-level agreement, infrastructure/servers, custom properties, authoritative definitions, tags, variables [S4]. 라이선스 Apache-2.0 [S2].
- Fundamentals 필드: `apiVersion`, `kind`, `id`, `name`, `version`, `status`(예시 `proposed`, `draft`, `active`, `deprecated`, `retired`), `tenant`, `domain`, `description`(purpose, limitations, usage의 컨테이너), `tags`, `customProperties`, `authoritativeDefinitions`; `dataProduct`는 v3.1.0부터 폐기 [S3].
- 스키마 객체: `name`, `id`, `logicalType`, `physicalType`, `physicalName`, `description`, `businessName`, `deprecated`, `tags`, `authoritativeDefinitions`, `synonyms`, `customProperties`, `dataGranularityDescription`, `quality`. 스키마 속성은 추가로: `classification`, `criticalDataElement`, `primaryKey`, `primaryKeyPosition`, `required`, `unique`, `partitioned`, `semanticType`, `transformSourceObjects`, `transformLogic`, `transformDescription`, `enum`, `examples` 등 [S5].
- 품질: 규칙 `type`은 `text`, `library`, `sql`, `custom`; 차원 `accuracy`, `completeness`, `conformity`, `consistency`, `coverage`, `timeliness`, `uniqueness`; 비교 연산자 `mustBe`, `mustNotBe`, `mustBeGreaterThan`, ...; `severity`, `scheduler`/`schedule`, `engine`(예시 `soda`, `greatExpectations`) [S6].
- SLA: `property`, `value`, `unit`, `element`, `driver`를 가진 `slaProperties` 항목; 속성 이름 `availability`, `throughput`, `errorRate`, `generalAvailability`, `endOfSupport`, `endOfLife`, `retention`, `frequency`, `latency`, `timeToDetect`, `timeToNotify`, `timeToRepair`; `latency`는 "freshness보다 선호됨" [S7].
- Team: `members`(`username`, `role`(예시 owner, data steward), `dateIn`, `dateOut`, `replacedByUsername`)를 가진 `team` [S8]. 별도 **roles** 절의 필드는 **읽은 페이지에 없었다**.
- **읽은 페이지에서 찾지 못한 것:** 호환성 또는 파괴적 변경 규칙, 리니지 절, 유효 시작일 필드, OpenAPI/AsyncAPI와의 매핑, `classification` 값 어휘. 각각에 대해 **공식 권고 없음**을 주장하며,
  아래 제안은 Beluga 규칙을 정의하고 그렇게 표시한다. 저장소의 JSON Schema는 표준을 정의하지 않고 "버그가 있을 수 있는" 동반 자료로 설명된다 [S4].

## 3. 인수 기준 대비 격차

| ID | 격차 |
|---|---|
| G1 | 계약 형식, 파일 위치, 예시가 없다 |
| G2 | 호환성 분류나 검사가 없다; 비교할 기준선이 없다 |
| G3 | 게시 게이트가 없다(그리고 현재 Silver/Gold 게이팅 자체가 없다) |
| G4 | 진실 중복 위험: 분류, 소유자, 보존, 최신성이 이미 레지스트리에 있으며 계약이 이와 모순될 수 있다 |
| G5 | 카탈로그/리니지 연결이 없다(OpenMetadata는 선택적; 기록된 리니지 없음) |
| G6 | Git 이력 외 승인 추적이 없다; 상태 수명주기가 없다 |
| G7 | 데이터 계약과 API/이벤트 정의 간 관계가 없다(둘 다 없음: `critical-interfaces-inventory.md:78`) |

## 4. 제안 (제안)

### 4.1 ODCS v3.2.0을 선호 형식으로 채택

- 계약 파일: `contracts/<domain>.<product>.yaml`(제안 경로), `apiVersion: v3.2.0`, **데이터 제품**당 파일 하나(Gold 우선). `dataProduct`는 사용하지 않는다(폐기됨) [S3].
- 버전 결정은 소유자가 고정한다(D1): `v3.2.0`을 고정하고 업그레이드할 때마다 업스트림을 재확인한다; 표준 자체 버전 간 호환 동작은 **읽지 않았다**.
- 레지스트리는 모든 테이블의 테이블 단위 거버넌스 기준선으로 남고, 계약은 제품 단위의 더 풍부한 인터페이스다. 이 제안은 어떤 도구, SDK, CLI도 채택하지 않는다(평가한 것 없음; 먼저 라이선스/SBOM 검토 필요).

### 4.2 필드 매핑 (사실당 단일 원천)

| 사실 | 권위 있는 원천 | ODCS 필드(검증된 이름) | 규칙 |
|---|---|---|---|
| 테이블 스키마(이름, 타입, 키, required) | Git의 DDL | `schema[].name`, `physicalName`, 스키마 속성(중첩 키 이름은 읽지 않음), `primaryKey`, `required`, `unique` | CI: 계약이 DDL과 같음 |
| 분류 | 레지스트리, `resources.yaml`이 집행 | 속성 `classification`, 객체 `tags` | CI: 레지스트리와 같음; 읽은 페이지에서 ODCS는 값 어휘를 정의하지 않으므로 Beluga 값 `internal`, `pii`를 그대로 사용 |
| 소유자 / steward | 레지스트리(`owner`, D-PII-3부터 필수인 `steward`) | `role`을 가진 `team.members[]` | CI: 같음 |
| 보존 | 레지스트리 | `slaProperties`의 속성 `retention` | CI: 레지스트리 `retention`과 같음(아래 일 단위 규칙만 사용) |
| 최신성 목표 | 레지스트리 `freshness` | `slaProperties`의 속성 `latency` | D8이 기간 변환을 정의하기 전까지 동일성 검사는 **활성화하지 않음**(`PT5M`에서 `latency` 값과 단위로의 변환은 미검증: 분 단위 표기는 읽은 페이지에서 확인되지 않음); 그때까지는 값을 기록하고 수동 검토 |
| 품질 기대치 | 규칙 파일([`data-quality-framework-ko.md`](data-quality-framework-ko.md)) | `quality[]`(`type`, `dimension`, `severity`, `schedule`) | 규칙 id를 참조하며 복사하지 않음 |
| 수명주기 상태, 유효/만료 | 계약 | `status`; `slaProperties`의 `endOfSupport`, `endOfLife`; 유효 시작일: 읽은 필드 없음, `customProperties` 사용(D3) | 상태 전이는 4.8 |
| 사용 조건 / 제한 | 계약 `description`(purpose, limitations, usage) | `description` | 텍스트 전용 |
| 소비자 접근 | `policies/resources.yaml` | 없음: 계약은 의도된 소비자 롤을 **나열**할 수 있으나 집행은 정책에 남는다 | CI: 나열된 롤은 이미 grant를 가져야 하며; 계약은 grant를 만들 수 없다 |
| 리니지 | 레지스트리 `derived_from`([`lineage-and-metadata-quality-ko.md`](lineage-and-metadata-quality-ko.md)) | 속성 `transformSourceObjects`(힌트로), 링크용 `authoritativeDefinitions` | CI: 레지스트리와 일관; 두 번째 리니지 원천 없음 |

보안 설계: 계약은 **서술적이며 제한적일 뿐**이다. 접근을 부여하거나, 분류를 낮추거나, 마스킹을 완화할 수 없다; 기존 grant 없이 소비자 롤을 나열하거나 레지스트리보다 낮게 컬럼을 분류하면 CI가 실패한다.

변환 규칙(제안, D8): `P<n>D` 형태의 레지스트리 기간은 `value: <n>`, `unit: d`와 같다(`d`는 SLA 페이지에 나열됨 [S7]). 그 밖의 형태(`P1Y`, `PT5M`, 혼합)는 **정의된 변환이 없으며**(일 이외의 단위 표기는 읽은 페이지에서 확인되지 않음), 소유자가 정의하기 전까지 CI는 이에 대한 동일성 검사를 거부해야 한다. 4.6의 예시(`P90D`에서 `90 d`)는 예시이며 검증기에 대해 검증되지 않았다.

### 4.3 호환성 분류 (Beluga 규칙; 읽은 페이지에서 ODCS는 정의하지 않음)

| 게시된 계약에 대한 변경 | 분류 | 규칙(메달리온 5.1과 정렬) |
|---|---|---|
| 새 nullable 속성 | additive | 검토된 변경으로 허용; 마이너 버전 |
| 속성을 `deprecated`로 표시 | deprecated | 허용; 소비자에게 통지; 폐기 기간 이전에는 제거 불가(기간 길이는 소유자 결정, D4) |
| 제거, 이름 변경, 타입 변경, nullable에서 `required`로, `unique`/키 강화 | breaking | 이전 것과 나란히 새 메이저 버전/테이블 이름을 게시하지 않는 한 거부 |
| 폐기 기간 이후 제거 | removed | 새 메이저 버전의 일부로서만 허용 |
| 분류 하향, 보존 단축 또는 SLA 약화 | policy-breaking | 기록된 소유자 승인 없이는 거부(자동 아님) |

### 4.4 검증 지점

- **CI(`make validate`), 제안:** 계약 파일의 스키마 유효성(라이선스/고정 검토 후에만 ODCS JSON Schema를 쓰며 [S4]에 따라 동반 자료로 취급; 그렇지 않으면 저장소 내 최소 구조 검사), 계약 대 DDL, 계약 대 레지스트리/`resources.yaml`(4.2),
  이전 릴리스 버전에 대한 호환성(4.3). 픽스처의 의도적 파괴적 변경은 실패해야 한다.
- **게시 게이트(런타임), 제안:** Gold 테이블을 게시하는 파이프라인 태스크가 실제 Iceberg 스키마(Trino `information_schema`)를 계약과 비교하고 계약의 품질 규칙([`data-quality-framework-ko.md`](data-quality-framework-ko.md) 4.3절)을 실행한다;
  불일치나 critical 규칙 실패는 게시를 차단한다. 이는 메달리온 작업의 Silver/Gold 게이팅이 필요하며, 그 전에는 CI 검사만 가능하다.
- **SLA 검사:** 최신성과 보존 목표를 리니지 문서(해당 문서 4.4절)의 측정값과 라이프사이클 정책에 비교한다.

### 4.5 카탈로그와 리니지 연결

OpenMetadata가 활성이면 reconcile 잡(다른 제안 참고)이 계약(`id`, `version`, `status`, 파일 링크)을 테이블에 붙인다. 계약과 리니지의 연결은 레지스트리 간선을 쓰며 계약은 자체 리니지를 갖지 않는다.
OpenMetadata 1.13.3(갱신 전 확인 범위; 현재 핀은 2.1.1이며 재확인하지 않음)에 네이티브 계약 엔티티가 있는지는 이 문서를 위해 **확인하지 않았다**.

### 4.6 대표 Gold 제품

제안하는 첫 계약: `lake.events_enriched`(컬럼 5개; 분류 `internal`; 보존 `P90D`; 최신성 `PT5M`; 값은 `policies/data-standards.yaml:98-112`). 위에서 검증한 필드 이름만 사용한
예시 골격이며(주석으로 표시한 두 키 제외), `id`는 한 번 생성하고 타입의 값 어휘는 파일을 추가하기 전에 확인해야 한다:

```yaml
apiVersion: v3.2.0
kind: DataContract
id: <generated-uuid>
name: events-enriched
version: 1.0.0
status: draft
description:
  purpose: <owner text>   # key name to be confirmed: page describes purpose/limitations/usage only
team:
  members:
    - username: <owner>
      role: owner
schema:
  - name: events_enriched
    physicalName: lake.events_enriched
    properties:   # nesting key name to be confirmed against the schema page
      - name: user_id
        classification: internal
      # window_start, window_end, event_count, total_duration_ms follow the DDL
slaProperties:
  - property: retention
    value: 90
    unit: d
```

메달리온 제안은 이 테이블의 이름을 바꾸므로(`gold_web.user_activity_1m`), 그때 계약의 `physicalName`은 **새 메이저 버전**으로 바뀌어야 하며, 이것이 유용한 첫 호환성 테스트가 된다.

### 4.7 API, 이벤트, 데이터 계약의 연관

OpenAPI(#78)나 AsyncAPI 정의가 존재하면 데이터 계약은 `authoritativeDefinitions`로 이를 참조하며 스키마를 복사하지 않는다; OpenAPI/AsyncAPI와 ODCS 필드 간 매핑은 **읽은 페이지에 문서화되어 있지 않으므로**(공식 권고 없음)
필드 수준의 대응은 지명된 하나의 진실 원천에 대해 CI가 검사하는 Beluga 규칙이다. 현재 OpenAPI/AsyncAPI 정의는 없다. Kafka 전송 스키마는 레지스트리 범위 밖이다(`docs/data-standards.md`);
이에 계약을 둘지는 소유자 결정이다(D5).

### 4.8 이력과 승인

Git 이력과 풀 리퀘스트 리뷰가 감사 추적이다; `status`는 `draft -> active -> deprecated -> retired`([S3] 예시의 이름)를 따르며 각 전이는 승인자를 명시한 검토된 커밋에 담긴다. `status: active`인 계약은
버전 증가 없이 변경할 수 없다(CI). 생성된 산출물(문서 페이지, 호환성 보고서)은 CI 출력이며 수작업으로 편집하지 않는다.

## 5. 검증 및 테스트 아이디어

| 테스트 | 유형 | 통과 조건 |
|---|---|---|
| `events_enriched` 계약이 DDL과 같음 | 정적 | DDL에만 컬럼이 추가되면 실패 |
| 파괴적 변경 픽스처(삭제/이름 변경/타입 변경) | 정적 부정 | 거부 |
| 추가적 변경 픽스처 | 정적 | 마이너 버전 증가와 함께 통과 |
| 계약의 분류가 레지스트리보다 낮음 | 정적 부정 | 거부 |
| `resources.yaml`에 grant 없이 나열된 소비자 롤 | 정적 부정 | 거부 |
| 버전 증가 없이 `active` 계약 편집 | 정적 부정 | 거부 |
| Gold 게시 전 라이브 스키마 불일치 | 라이브 | 게시 차단 |
| 보존(일 단위 `P<n>D`)이 레지스트리와 같음 | 정적 | 통과; 불일치 시 실패(최신성 동일성은 보류, D8 참고) |

## 소유자 결정 사항

| ID | 결정 | 권고 |
|---|---|---|
| D1 | ODCS `v3.2.0` 고정 | 예, 업그레이드 시 재검증 |
| D2 | 계약 파일을 레지스트리에서 생성할지 CI 동일성 검사와 함께 수작업 작성할지 | Gold는 수작업 작성, 공유 필드는 CI 동일성 |
| D3 | 유효 시작일 기록 위치(읽은 필드 없음) | `customProperties`, 만료는 `endOfSupport`/`endOfLife` |
| D4 | 제거 전 폐기 기간 | 공식 권고 없음; 소유자가 정함 |
| D5 | Kafka 전송 스키마에 대한 계약 | 레지스트리 범위가 확장될 때까지 보류 |
| D6 | 외부 ODCS 도구/CLI 채택 | 지금은 아니오; CI 검사가 생긴 뒤 라이선스/SBOM 검토와 함께 평가 |
| D7 | 대표 제품 | `lake.events_enriched` |
| D8 | `P<n>D` 이외의 기간에서 SLA 단위로의 변환(최신성 `PT5M`에서 `latency`로의 매핑 포함) | 지금은 일 단위 형태만; 나머지는 소유자가 정의 |

## 후속 구현 작업 (순서대로)

1. 완료: `events_enriched` 계약이 있는 `contracts/`와 `scripts/ci`의 최소 구조 검증기. 테스트: 잘못된 픽스처 실패.
2. `resources.yaml` 외 완료: 계약 대 스키마 원천(Flink DDL 또는 dbt `schema.yml`), 계약 대 레지스트리. 테스트: 위의 부정 픽스처 실패.
3. 태그가 아닌 git 베이스 ref 대비로 완료, 축소를 구분해 표시. 테스트: 파괴적/추가적/축소 픽스처.
4. 부분: 호환성 보고서 생성(`target/contract-compat.json`). 문서 페이지 없음, CI 산출물 업로드 없음.
5. 부분: `gold_shop.daily_revenue`가 강제 dbt 계약을 가져 드리프트 시 `dbt build`가 Gold 생성 전에 실패(오프라인 DuckDB 증명). 라이브는 dbt 이미지 재빌드와 digest 갱신 뒤 `tests/27` 필요. 라이브 Iceberg 스키마 비교는 만들지 않았다.
6. 계약 메타데이터의 OpenMetadata 연결(활성 시). 테스트: 테이블에 계약 id/버전이 보임.
7. 부분: 분류 하향과 보존 단축의 승인 기록은 CI에서 검사한다. 남음: 상태 수명주기. 테스트: 버전 증가 없는 `active` 편집이 실패.

## 출처

모두 접근일 2026-10-07.

| ID | 출처 |
|---|---|
| S1 | Data Contract Specification README (폐기 공지): https://github.com/datacontract/datacontract-specification |
| S2 | Open Data Contract Standard 저장소: https://github.com/bitol-io/open-data-contract-standard |
| S3 | ODCS, Fundamentals: https://bitol-io.github.io/open-data-contract-standard/latest/fundamentals/ |
| S4 | ODCS, 문서 인덱스: https://bitol-io.github.io/open-data-contract-standard/latest/ |
| S5 | ODCS, Schema: https://bitol-io.github.io/open-data-contract-standard/latest/schema/ |
| S6 | ODCS, Data Quality: https://bitol-io.github.io/open-data-contract-standard/latest/data-quality/ |
| S7 | ODCS, Service-Level Agreement: https://bitol-io.github.io/open-data-contract-standard/latest/service-level-agreement/ |
| S8 | ODCS, Team: https://bitol-io.github.io/open-data-contract-standard/latest/team/ |
