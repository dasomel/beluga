# 정적 컬럼 lineage (#88)

저장소의 실제 SQL과 dbt 모델을 분석하는 오프라인 도구다. SQL 파서는 stdlib만 쓰고 dbt 프로젝트
설정을 읽을 때만 PyYAML(`requirements-ci.txt`)이 필요하다. dbt도 Jinja 엔진도 필요 없으며 SQL을
실행하거나 클러스터·카탈로그에 접근하지 않는다. 기존
[lineage 제안](lineage-and-metadata-quality.md)의 L4에 대한 제한된 첫 구현이다.
별도의 lineage 레지스트리는 없으며 `policies/data-standards.yaml`은
거버넌스 메타데이터 원천으로 그대로 유지한다. 해당 레지스트리나 소비자의
계약을 변경하지 않는다. 그 레지스트리의 테이블 수준 선언형 계보(L1,
`derived_from`/`transport_sources`, D-PII-3)와 이 보고서는 서로를 읽지 않는다.

```sh
python3 scripts/ci/check-column-lineage.py > /tmp/column-lineage.json
python3 scripts/ci/check-column-lineage.py --output docs/generated/column-lineage.json
python3 scripts/ci/check-column-lineage.py --check
python3 tests/test_column_lineage.py
python3 tests/test_column_lineage_dbt.py
```

`make validate`는 테스트와 커밋된 보고서의 재생성 일치 검사를 실행한다.
`--check`는 입력 누락, SQL 변경, 보고서 누락/변조 시 종료코드 1을 반환한다.
미지원 SQL은 정상적인 분석 결과인 `unknown`으로 기록하므로 그 자체로 검사를
실패시키지 않는다. 파싱 불가능한 입력이나 파일 오류는 실패한다.
`--root`로 fixture 저장소를 지정할 수 있고 `--output`은 보고서 경로를 지정한다.

## 범위와 해석

- 입력: `gitops/**/*.sql`, `sql/**/*.sql` 전체(경로 정렬). YAML/Python/shell에
  내장된 SQL과 Helm 렌더 결과는 읽지 않는다. 현재 Trino 뷰 파일은 없다.
- dbt 입력: `dbt_project.yml`의 `model-paths` 아래 `.sql` 모델. 해석에 쓰는 `dbt_project.yml`,
  `profiles.yml`, properties YAML, `macros/generate_schema_name.sql`도 입력 해시에 포함한다
  (schema.yml 설명만 고쳐도 보고서를 재생성해야 한다). 아래 [dbt 모델 해석](#dbt-모델-해석) 참고.
- 지원: Flink `INSERT INTO … SELECT`, 선택적인 대상 컬럼 목록,
  Trino `CREATE [OR REPLACE] VIEW … AS SELECT`, 명시적/간단한 암시적 별칭,
  단순 산술/CASE 표현식, 평면 JOIN의 한정된 컬럼 참조, CAST/REPLACE,
  SUM/COUNT/MIN/MAX/AVG, COALESCE/NULLIF, UPPER/LOWER/TRIM/ABS/ROUND,
  TUMBLE_START/END. GROUP BY 집계의 출력 값 참조도 추출한다. `count(*)`는 컬럼 값을 읽지 않으므로
  sources가 빈 resolved 출력이다.
- 소스 스키마는 같은 파일의 일반 `CREATE TABLE` DDL에서만 확인한다.
  커넥터 테이블을 물리적 Kafka/PostgreSQL 엔터티로 추측해 변환하지 않는다.
  대상 INSERT의 위치 매핑은 DDL 순서 또는 명시적 컬럼 순서에 따른다.
- CTE(dbt 모델은 예외, 아래 참고), 하위 쿼리, UNION 등 집합 연산, OVER 윈도 함수, 테이블 함수,
  NATURAL/USING JOIN, `*`, 알 수 없는 함수/컬럼, 모호한 비한정 JOIN 컬럼,
  누락된 스키마/대상 이름, 컬럼 개수 불일치는 사유를 붙여 `unknown`으로 남긴다.
  부분적으로만 해석된 출력 컬럼의 sources는 비워 완전한 매핑으로 오인하지 않게 한다.
- 이 도구는 지원 SQL 부분집합의 **출력 값 의존성** 분석이다. WHERE/JOIN ON/
  GROUP BY/HAVING의 행 선택 의존성, SQL 유효성·타입 검증, 마스킹의 안전성은
  보장하지 않는다. 범용 SQL 파서가 아니므로 지원 범위 확대 시 fixture가 필요하다.

## dbt 모델 해석

항상 운영(`trino`) 타깃 기준으로, 프로젝트가 실제로 쓰는 Jinja 형태만 해석한다.

- `{# #}` 주석, `{% if target.name == 'ci' %}…{% endif %}`(else/중첩 태그 없는 블록은 제거),
  리터럴 인자의 `ref('model')`·`source('group','table')`, `{{ dbt.type_string() }}`,
  sources.yml의 `… if target.name == 'ci' else '리터럴'`.
- 모델 스키마는 `dbt_project.yml`의 `+schema`, database는 `profiles.yml`의 trino 출력에서 온다.
- 비재귀 CTE는 입력 컬럼까지 평탄화한다. `*`는 CTE나 ref한 모델에만 확장한다(sources.yml의 컬럼 목록은
  일부일 수 있으므로 source에 대한 `*`는 unknown). 윈도 함수 컬럼은 unknown이며 출력에 참조될 때만
  영향을 준다. 따라서 silver의 `row_number()` 중복 제거(WHERE `row_rank = 1`)는 행 선택 의존성으로,
  다른 WHERE처럼 추적하지 않는다.
- fail-closed: 그 밖의 Jinja, 알 수 없는 ref/source, ref/source/CTE가 아닌 테이블 직접 참조, 이름을 바꾸는
  모델 config(`alias`, `schema` 등), 달라진 `generate_schema_name`, 허용 목록(`dbt_lineage.py`의 `MACROS`:
  현재 프로젝트의 스키마·감사 매크로)에 없는 macro/materialization/generic test 정의는 사유가 붙은
  `unknown`이고 하위 모델로 전파된다. `models:` 루트나 다른 패키지의 설정, 해석하지 않는 최상위 설정
  (`dispatch` 등), 다른 `+` 설정, packages/dependencies.yml, snapshot, Python 모델, `dbt_project.yml`
  누락은 생성 자체가 실패한다. 타입·단위 단어(`date`, `day`, `timestamp` 등)는 타입/interval 위치에서만
  키워드로 보며 그 밖에는 컬럼 참조로 취급해 선언이 없으면 unknown이다. 한 변환이 unknown이어도 해석된
  컬럼은 영향 보고서와 민감도 검사에 계속 포함된다.
- 데이터셋 이름: 상류 Flink 잡이 `lakekeeper.lake.orders`로 쓰는 테이블을 dbt는 `iceberg.lake.orders`로
  읽는다. 둘 다 웨어하우스 `lake`이므로 `iceberg` 카탈로그를 `lakekeeper`로 통일한다
  (`scripts/lineage/dbt_lineage.py`의 `CATALOG_ALIASES`). 따라서 모델 대상은
  `lakekeeper.silver_shop.orders`, `lakekeeper.gold_shop.daily_revenue`이고
  `policies/column-lineage-sources.yaml`이 이를 레지스트리 id에 연결한다.
- unknown dbt 모델을 허용 목록에 넣는 경우 `statement_sha256`은 정규화 문장이 아니라 모델 파일 원본
  바이트(SQL 주석 안의 Jinja도 렌더되기 때문)와 `dbt_project.yml`, `profiles.yml`, properties YAML을
  함께 묶은 sha256이다.

## JSON 계약과 현재 증거

[생성 보고서](generated/column-lineage.json)는 `version: 1`,
`extractor_version: 2`, `source: static`, confidence와 입력 파일의 SHA-256을
포함한다. Git 이력과 해시가 분석 입력 버전을 식별하며 실행 시간은 넣지 않아
재생성이 결정적이다. 추출 의미가 바뀌면 `extractor_version`을 올린다.

각 transformation은 `path`, 파일 내 1부터 시작하는 `statement`, `target`,
`status`, `reasons`, `columns`를 갖는다. 각 column은 `target_column`, 정규화한
`expression`, `sources: [{dataset, column}]`, `status`, `reasons`를 갖는다.
상수 출력은 resolved이면서 sources가 빈 배열일 수 있다. 변환 전체가 unknown이면
변환 수준의 reasons를, 특정 출력이 unknown이면 해당 컬럼의 reasons를 확인한다.
관계는 sources 각 항목에서 transformation.target/column.target_column으로 향한다.

현재 CDC customers/orders, events sessionization, dbt silver/gold의 24개 출력 컬럼이 resolved다.
shop-schema의 시드용 중첩 VALUES INSERT…SELECT는 unknown이다. 단순 VALUES
INSERT와 DDL은 변환으로 세지 않지만 모든 입력 파일의 해시는 보관한다.
정상·별칭·CAST·JOIN·집계·따옴표/주석 fixture와 미지원·누락·변조 fixture가 있다.

## 영향 보고서와 민감도 전파 검사

보고서의 기계 판독 JSON만 읽는 두 정적 도구가 있다(클러스터·카탈로그 접근 없음).

```sh
python3 scripts/column_lineage_impact.py --column cdc_customers_source.email --rename contact --format markdown
python3 scripts/column_lineage_impact.py --column kafka_clickstream.duration_ms --type BIGINT   # JSON(기본)
python3 scripts/ci/check-column-lineage-sensitivity.py
python3 tests/test_column_lineage_impact.py
```

- **영향 보고서** `scripts/column_lineage_impact.py`: 변경되는 소스 컬럼(`<dataset>.<column>`,
  선택적으로 `--rename NEW` 또는 `--type NEW`; 이름은 보고서의 데이터셋 이름이어야 한다. 예: `cdc_customers_source.email`이며 `postgres.public.customers.email`처럼 레지스트리 id도 `policies/column-lineage-sources.yaml`에 매핑된 것만 해석되고 결과의 `resolved_as`에 표시된다. 매핑·보고서에 없는 이름은 종료코드 2)에서 전이적으로 의존하는 모든 하위 컬럼을 깊이, 해석된
  경로, 표현식, 파일/구문 번호와 함께 나열한다(상태는 `known`). 깊이 1은 직접 참조, 그 이상은 상위
  출력을 통한 전이 영향으로 표시한다. 보고서는 unknown 출력의 sources를 비우므로 어떤 컬럼이 거기로
  흐르는지 알 수 없다. 그래서 unknown 변환/컬럼은 **항상** `unresolved - cannot rule out impact`로
  명시 나열하고 조용히 버리지 않는다. 출력은 정렬되고 시각이 없어 결정적이다(JSON/Markdown). 보고서에
  없는 컬럼, 잘못된 형식, `--rename`과 `--type` 동시 지정, 읽을 수 없는 보고서는 종료코드 2다.
- **민감도 전파 검사** `scripts/ci/check-column-lineage-sensitivity.py`(`make validate`에서
  보고서 `--check` 뒤에 실행; 자체적으로도 `check-column-lineage.py`와 같은 재생성 비교로 보고서 최신성을 검증해 낡거나 변조된 보고서는 실패하고, `transformations`가 빈 보고서도 실패): 보고서를 `policies/data-standards.yaml`의 컬럼 분류와 합친다. 순서는
  `metadata.classifications`(`internal` < `pii`)이며 가장 낮은 등급이 아니면 민감하다. 연결 규칙은
  `policies/column-lineage-sources.yaml`에 선언한다(Flink 커넥터 로컬 테이블은 레지스트리 데이터셋이
  아니므로 이름 추측 없이 레지스트리 테이블/transport에 매핑; 매핑이 없으면 레지스트리 `ddl_object`
  일치만 쓴다). 실패 사유 코드: `sensitivity-downgrade`(민감 소스가 더 낮은 분류의 하위 컬럼으로 흐름),
  `target-undeclared`(분류 선언 없는 하위 컬럼), `source-unclassified`(소스 컬럼 분류 없음),
  `unresolved-unreviewed`, `unresolved-sensitive`, `allowlist-stale`, `allowlist-invalid`,
  `source-map-invalid`. **fail-closed 규칙**: 보고서는 unknown 출력의 sources를 비우므로 pii 컬럼이 그
  경로로 흐르는지 알 수 없다. 따라서 모든 미해석(unknown) 경로는 대상 분류와 무관하게 실패하며,
  `policies/column-lineage-sources.yaml`의 `unresolved_allowlist`에 명시 검토 항목(`path`+`target`
  [+`column`], `statement_sha256`, `reviewed: true`, 비어 있지 않은 `reason`)이 있을 때만 통과한다(`note:`로 출력).
  항목은 검토한 **정확한 문장**에 고정된다: `statement_sha256`은 추출기가 보는 정규화 문장(주석·공백 제거,
  키워드·식별자는 ASCII 문자만 소문자, 따옴표·달러 인용(`$$..$$`, `$tag$..$tag$`) 토큰은 원문; `scripts/lineage/sql_lineage.py`의 `statement_hash`)의 sha256이다.
  리뷰어는 문장을 검토한 뒤 `python3 scripts/ci/check-column-lineage-sensitivity.py --print-hashes`가 출력하는
  값을 붙여 넣는다(실패 메시지에도 해시가 나온다). 검토한 문장과 정확히 같은 중복 문장(같은 파일·대상)은
  해시가 같으므로 그 항목이 함께 덮는다. 해시가 없거나 형식이 틀리면 `allowlist-invalid`, 같은
  파일·대상에 다른 문장을 하나 더 추가(예: 중첩 `INSERT ... SELECT`)하거나 검토한 문장을 수정하면 해시가
  달라져 해당 엣지는 `unresolved-unreviewed`, 옛 항목은 `allowlist-stale`로 실패해 재검토가 강제된다.
  보고서에 나타나지 않는(해시가 맞는 엣지가 없는) 낡은 항목은 `allowlist-stale`로 실패하고, 민감 레지스트리 테이블을 향한 항목은 허용 목록에
  있어도 `unresolved-sensitive`로 실패한다. 현재 허용 항목은 shop-schema의 시드용 `orders`
  (리터럴 시드 행과 대상 테이블 자체만 읽음, 파일 확인) 하나다.
  한계: 지원 SQL의 출력 값 의존성만 본다(행 선택·마스킹 안전성 아님). 보고서에 없는 미지원
  SQL은 보지 못하며, 대상 테이블 수준 분류는 기존 D-PII-3 검사가 계속 담당한다. 라이브 클러스터 증거 아님.

## PR 영향 요약 (#19)

PR의 `validate` job은 `make column-lineage-pr-impact`(`scripts/ci/column-lineage-pr-impact.py`)를 실행해 job
summary(`$GITHUB_STEP_SUMMARY`)에만 결과를 쓴다. PR 코멘트나 추가 권한은 없고, 영향이 있어도 실패하지 않는다.
merge-base(base, head)와 head의 커밋된 lineage 보고서 및 그 입력 SQL을 git 객체에서 읽어 비교한다.

- 변경 컬럼: `CREATE TABLE` 컬럼 추가/삭제/정의 변경, 테이블 옵션 변경(전 컬럼), 변환의 표현식/소스 변경,
  `FROM`/`JOIN`/`WHERE`/`GROUP BY`/`DISTINCT` 변경(대상 전 컬럼), `CREATE TABLE` 컬럼 순서 변경(위치가 바뀐
  컬럼; 위치 기반 `INSERT ... VALUES`가 순서에 의존한다). 주석·공백 변경은 무시한다.
- 하위 영향은 base와 head 양쪽 보고서에서 `column_lineage_impact.py`로 추적하므로 삭제된 컬럼의 소비자도 나온다.
- 원천 DB와 CDC 연결: `policies/column-lineage-sources.yaml`이 커넥터 데이터셋에 매핑한 레지스트리 테이블의 원천이
  SQL DDL(shop-schema의 `orders`, `customers`)이면, 같은 이름의 컬럼끼리 연결해 PostgreSQL 컬럼 변경을 Flink와
  dbt까지 추적한다. 이 연결은 선언에 근거하며 Debezium 설정을 해석한 것이 아니다. 매핑이나
  `policies/data-standards.yaml`을 읽을 수 없으면 `Cannot determine`이다.
- `Cannot determine`: base 사용 불가, 보고서 없음/stale, 보고서에 없는 변경 SQL(dbt macro/seed 포함),
  분석하지 않는 문장(`ALTER`, `SET`, `USE` 등)의 변경·중복·순서 이동, 영향 받는 테이블을 읽는 분석 대상 밖 문장
  (바뀌지 않았어도 해당; `CREATE MATERIALIZED VIEW` 등), 파이프라인 파일 변경, 미해석 변환.
- 파이프라인 파일: `gitops/**`의 YAML/Helm 템플릿 중 Debezium 커넥터(`io.debezium.`, `table.include.list`),
  `KafkaConnector`, `FlinkSessionJob`, lineage SQL 파일 이름 또는 그 SQL의 Kafka topic을 담은 파일. 내용은
  분석하지 않으므로 컬럼과 무관한 변경(같은 파일의 ACL 등)도 `Cannot determine`이 된다.
- 검사하지 않는 범위(요약에도 표시): Helm values(`flink.sqlJobsEnabled` 등), producer 스크립트, Airflow DAG,
  Superset 정의, 저장소 밖 소비자.
- dbt: 모델 SQL은 토큰이 하나라도 바뀌면 그 모델의 전 컬럼을 변경으로 본다. `sources.yml`의 컬럼/식별자 선언과
  모델 contract/config 변경도 비교한다. 바뀐 모델 SQL이나 source 선언에서 변경 컬럼을 끌어낼 수 없거나(주석·설명만
  바뀐 경우 포함), `dbt_project.yml`/`profiles.yml`/macro/seed가 바뀌면 `Cannot determine`이다.
  값 edge가 없는 변경 컬럼(추가만 된 것 제외)은 그 테이블을 다른 변환이 읽거나(필터·조인·그룹 사용을 배제할 수
  없음), 분석된 변환의 출력이 아니면(소비자를 알 수 없음) `Cannot determine`이다. 분석 자체가 예외로 끝나면(import한
  lineage 모듈의 문법 오류 포함) step 로그에 traceback과 고정 문구 경고를 남기고 종료코드는 0이다.
  하위 추적은 값 lineage뿐이라 필터·중복 제거가 `count(*)` 같은 하위 집계에 주는 행 집합 영향은 추적하지 않는다. 컬럼 변경이 있을 때 head 보고서에 unresolved가 하나라도 있으면
  (현재 shop-schema의 `orders` 시드 문장 포함; 민감도 검사의 허용 목록은 적용하지 않는다) 목록은 하한값이다.
- Exposure: `dbt/models/**`의 표준 `exposures:` 중 `depends_on`의 `ref`/`source`가 변경되었거나
  그 하위(전이적)인 데이터셋을 가리키는 것을 나열한다. 보고서가 모르는 이름은 `Cannot determine`, 선언이 없으면 `none declared`.

로컬 실행: `BASE_SHA=$(git rev-parse origin/main) HEAD_SHA=$(git rev-parse HEAD) make column-lineage-pr-impact`
(전체 40자 SHA, 커밋된 내용만 비교).

남은 #88 범위: source-to-Gold 전체 경로, 런타임/OpenLineage, OpenMetadata/카탈로그 표시,
수동 override 감사, BI/API/지표/데이터 제품 의존성, 질의 가능한 제공 API(위 CLI는 로컬 파일 도구일
뿐 서비스가 아니다). 현재 JSON 내보내기와 위 도구는 이 기능들의 완료를 의미하지 않는다.
