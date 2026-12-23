# 데이터 리니지와 메타데이터 품질 통제 (제안)

[English](lineage-and-metadata-quality.md) | 한국어

이슈 #19("데이터 리니지와 메타데이터 품질 통제 수립")를 참조한다.

> **상태: 제안(PROPOSAL), 일부 구현됨**([구현됨](#구현됨-2026-12-08-l1-선언형-계보와-steward-d-pii-3), [L1b](#구현됨-2026-12-08-l1b-선언-간선을-원천과-대조-d-pii-4), [작업 2](#구현됨-2026-12-21-작업-2-정적-거버넌스-보고서) 참고).
> 제안 절들은 매니페스트, DAG, 스크립트, 정책, `VERSIONS.md` 값을 변경하지 않았다.
> 저장소에 관한 서술은 커밋 `9f74c2b`에서 읽은 `file:line`을 붙였다. "라이브" 서술은 2026-10-07에 읽기 전용
> `kubectl`로 확인한 값이며, 그 밖의 런타임 사실은 **라이브 미검증**으로 표시한다. 외부 사실은 `[S#]`로 인용하며
> ([출처](#출처) 참고, 접근일 2026-10-07), 업스트림이 침묵하는 곳은 **공식 권고 없음** 또는
> **읽은 페이지에 없음**으로 적는다. **제안**으로 표시한 항목은 구현되지 않았다.

## 구현됨 (2026-12-08): L1 선언형 계보와 `steward` (D-PII-3)

후속 작업 1을 **`layer`를 빼고** 마쳤다(`layer`는 메달리온 Q1을 기다린다). 이 문서의 나머지는 원래 제안이며 기록으로
남긴다. 그 안의 "현재 상태"와 "다섯 테이블" 서술은 커밋 `9f74c2b` 기준이다.

- [`policies/data-standards.yaml`](../policies/data-standards.yaml)은 테이블마다 `steward`(팀 식별자, 현재 `data-platform`)를
  요구하고 계보를 선언한다: 각 테이블과 새 `transport_sources` 목록의 각 항목(Kafka 토픽 `cdc.shop.public.customers`,
  `cdc.shop.public.orders`, `events.clickstream`; Flink 잡 `cdc_customers`, `cdc_orders`, `events_sessionization`)은
  `root: <사유>` 또는 `derived_from: [<id>]` 중 하나를 갖는다. 루트는 PostgreSQL 테이블 3개(기록 시스템)와 clickstream
  토픽(생성기가 생산)이다. Flink 잡과 Flink·dbt가 만드는 테이블은 루트가 될 수 없다. dbt 출력 `silver_shop.orders`와 `gold_shop.daily_revenue`를 등록했으므로(컬럼은
  `dbt/models/schema.yml`에서 읽음) `public.orders -> cdc.shop.public.orders -> cdc_orders -> lake.orders -> silver_shop.orders -> gold_shop.daily_revenue`
  사슬이 선언된다.
- `scripts/ci/check-data-standards.py`(`make validate`)는 `steward` 누락, 선언되지 않은 id, 순환, `root`와 `derived_from`이
  둘 다 없거나 둘 다 있는 노드, `name`이 `evidence` 파일에서 따옴표로 둘러싼 온전한 토큰이나 `name:`/`topicName:` 값이 아닌 전송 노드, `iceberg.<+schema>.<모델>`이 아닌 dbt 등록 id, 그리고
  [`pii-classification-enforcement-ko.md`](pii-classification-enforcement-ko.md)(구현됨 절)의 PII 전파 규칙 위반에서 실패한다.
  각 경우를 자체 테스트 픽스처가 다룬다.
- 하지 않은 것: `layer`, 거버넌스 보고서(작업 2, 이후 완료: [아래](#구현됨-2026-12-21-작업-2-정적-거버넌스-보고서)), 런타임·OpenMetadata 계보(L2, L3), 그리고 #88의 정적 컬럼 계보 보고서([`column-lineage.md`](column-lineage.md), Flink SQL 대상 L4의 첫 슬라이스)와의 연결(전파 검사는 그 보고서를 읽지 않는다). 증거 등급: 정적.

## 구현됨 (2026-12-08): L1b 선언 간선을 원천과 대조 (D-PII-4)

D-PII-3의 한계 "틀렸지만 존재하는 간선은 통과한다"를 저장소에서 정적으로 도출할 수 있는 간선으로 좁혔다.
`scripts/ci/check-data-standards.py`의 `derived_edge_errors`(`make validate`)가 세 곳을 스캔해 간선을 도출하고, 대상 노드의
`derived_from`이 그것과 **같아야** 한다(빠진 간선도, 남는 간선도 실패).

| 대상 노드 | 스캔 경로 | 도출 원천 |
|---|---|---|
| Flink 잡 `<name>`(모든 `flink_job` 전송 노드) | `gitops/charts/beluga-data/files/flink-sql/<name>.sql` | `INSERT ... SELECT`가 읽는 릴레이션: `FROM`/`JOIN` 항목, 서브쿼리, 윈도 형태 `TABLE(TUMBLE(TABLE t, ...))`. Kafka 커넥터 테이블은 `'topic'`을 통해 `kafka_topic` 전송 노드로, 파일의 Iceberg 카탈로그의 `<catalog>.<db>.<table>`은 `iceberg.<db>.<table>`로 풀린다 |
| 스키마 원천이 Flink SQL 파일인 테이블 | 같은 파일 | 그 테이블로 `INSERT INTO` 하는 파일의 잡 |
| dbt 모델 테이블 | `dbt_models` 스키마 원천의 모델 디렉터리(`dbt/models/`) 아래 `*.sql`과 `*.yml`, 그리고 `dbt/dbt_project.yml` | 리터럴 `ref()`와 `source()`(속성 파일로 풀고 `target.name == 'ci'` 분기는 운영 값 사용. dbt처럼 `-- depends_on:` 주석 안의 ref도 센다)와 원시 `schema.table` / `catalog.schema.table` 릴레이션 |
| Debezium `topic.prefix` 아래의 `kafka_topic` | `gitops/charts/beluga-data/templates/*.yaml`의 heredoc JSON 본문(`json.loads`로 디코드) | `table.include.list` 항목의 `postgres.<schema>.<table>` |

도출된 간선이 가리키는 그 밖의 노드는 그 간선을 나열해야 한다(그 노드의 다른 간선은 선언 전용).

**실패 폐쇄.** 파서가 "이해하지 못하는 모든 것"을 일반적으로 거부하는 것은 아니다. 아래의 특정 구문을 (파일과 구문을
밝히며) 거부하고, 나열된 형태만 받아들인다. 여기에도 없고 파싱도 하지 않는 구문은 "남은 한계"에 적었다.

- Flink 파일: 모든 SQL 힌트 `/*+ ... */`(테이블의 `'topic'`을 덮어쓸 수 있다). SQL 안의 모든 `properties.bootstrap.servers`
  (클라이언트 옵션은 차트의 `__KAFKA_CLIENT_OPTIONS__`에서만 온다). `SET`, `RESET`, `CREATE CATALOG`, `CREATE DATABASE`,
  `CREATE [TEMPORARY] TABLE`, `INSERT` 이외의 문(뷰, 함수, `USE`, statement set). `CREATE TABLE ... AS`(CTAS)와 `... LIKE`.
  두 번 정의된 테이블(대소문자만 다른 이름이나 `TEMPORARY` 재정의 포함). 두 번째 카탈로그, 또는
  `type`/`catalog-type`/`warehouse`가 `iceberg`/`rest`/`lake`가 아닌 카탈로그. `kafka`/`upsert-kafka`가 아닌 커넥터,
  `'topic-pattern'`, `'topic'`이 정확히 하나가 아닌 경우. 커넥터 테이블도 파일 카탈로그의 테이블도 아닌 릴레이션.
  `flink_job` 전송 노드가 없는 Flink SQL 파일, 또는 그 반대. `templates/14-flink-jobs.yaml`의 모든
  `properties.bootstrap.servers`는 `beluga-kafka-kafka-bootstrap[.streaming.svc.cluster.local]:<port>`여야 한다.
- Flink·dbt 쿼리: `FROM` 절이 끝나기 전, 그 절의 괄호 깊이에 있는 모든 콤마. 절은 `WHERE`, `HAVING`, `UNION`, `INTERSECT`,
  `EXCEPT`, `GROUP BY`, `ORDER BY`(Trino와 Flink 모두에서 예약어이고 `.` 뒤가 아닌 경우), 닫는 괄호, 문 끝에서만 끝난다.
  `LIMIT`, `QUALIFY`, `WINDOW`, `MINUS` 등은 절을 끝내지 않으므로, 그런 이름의 별칭·컬럼 뒤의 콤마도 실패한다(Flink의
  `WINDOW w1 AS (...), w2` 절도 실패). `FROM TABLE(<윈도 함수>(TABLE t, ...))` 안이 아닌 모든 `TABLE` 키워드(`TABLE t`는
  `FROM` 없이 `t`를 읽는 쿼리다). `LATERAL`, `UNNEST`, `VALUES`. 쿼리 맨 앞의 한 번이 아닌 `WITH`(CTE는 쿼리 전체 범위이며
  범위를 따로 계산하지 않는다). 따옴표나 점이 든 CTE 이름. 가릴 테이블과 같은 이름의 CTE(Flink 커넥터 테이블, dbt는 모든
  모델·소스 테이블·등록 테이블 이름).
- dbt Jinja(Jinja와 같은 방식으로 왼쪽부터 렉싱하며 모델과 매크로 경로가 같은 렉서를 쓴다. 식 안의 `{#`는 그 식에 속하고,
  태그는 따옴표 문자열과 괄호 밖의 `}}`/`%}`에서만 끝나므로 문자열 안의 `'%}'`가 태그를 일찍 끝내지 못한다). 실패: 다른 문을
  담지 않은 `{% if target.name == 'ci' %} ... {% endif %}`
  (`-`/`+` 수식자 허용) 이외의 모든 문(그 내용인 CI 시드 배선은 버리고, `else`/`elif`/`raw`/중첩 태그는 실패). 따옴표 문자열
  안을 포함해 태그 안 어디든, 또는 SQL에 남은 Jinja 구분자(`{{`, `}}`, `{%`, `%}`, `{#`, `#}`). 닫히지 않은 태그나 문자열. 리터럴 `ref('m')`, `source('s', 't')`, 인자 없는 `dbt.type_*()` 이외의 모든 식(`var()`,
  `env_var()`, `run_query()`, `adapter.*`, 매크로, `ref()` 키워드 인자는 실패). 존재하지 않는 모델에 대한 `ref()`. 한 부분짜리
  원시 릴레이션.
- dbt 프로젝트 표면:
  - 매크로 경로: 파일에는 `{% macro <name> %} ... {% endmacro %}` 블록과 Jinja 주석만 있을 수 있고, `<name>`은 현재 존재하는
    9개(`generate_schema_name`과 `dbt_run_audit*`/`dbt_audit_literal` 8개) 중 하나여야 한다. 그 밖의 최상위 블록(`materialization`,
    `test`, `snapshot`, `call`, `set`, `docs` 등), 최상위 `{{ ... }}`, 중첩되거나 닫히지 않은 매크로, `{% raw %}`, `.sql`이 아닌
    파일은 실패한다. 따라서 `ref`, `source`, `dbt.type_*` 디스패치 구현(`default__`/`trino__`/`duckdb__type_*`)의 재정의는
    실패한다. 파일은 모델과 같은 따옴표·괄호 인식 렉서로 읽으며, 따옴표 문자열 안(또는 태그 안 어디든)의 Jinja 구분자, 닫히지
    않은 태그나 문자열, 짝이 맞지 않는 괄호는 실패한다. 따라서 `_a='%}{#'` 같은 기본 인자가 `{% macro %}` 태그를 일찍 끝내고
    주석을 열어 다음 매크로 앞에 둔 블록을 숨길 수 없다.
  - 매크로 본문(D-PII-6): 허용된 각 매크로의 시그니처와 본문(Jinja 주석 제거, 공백 축약)의 sha256이
    `DBT_REVIEWED_MACRO_BODIES`의 검토된 값과 같아야 하므로, 본문을 고치면 검사기를 함께 고치기 전까지 실패한다. 검토된 본문이
    하는 일: `generate_schema_name`은 사용자 지정 스키마를 그대로(없으면 `target.schema`) 돌려준다. `dbt_run_audit_relation`은
    `api.Relation.create`로 상수 `<target.database>.gold_shop.dbt_run_audit`을 만든다. 기록 훅 매크로 3개는 그 스키마와 테이블을
    만들고 `results`에서 노드마다 실행 메타데이터 한 행을 넣는다(`env_var` 값은 따옴표 리터럴을 내는 `dbt_audit_literal`을
    통해서만). `dbt_run_audit_purge`는 `dbt_run_audit_retention_days()`보다 오래된 감사 행을 지운다(#18. 검토된
    유일한 `delete`이며 그 매크로의 SQL 전체가 감사 릴레이션과 그 기준 시각에 대한 것이어야 한다). 어느 것도 다른
    테이블을 읽지 않는다. 해시와 별개로 본문은 다음에서 실패한다: `set`/`if`/`elif`/`else`/`for`/`do`
    이외의 Jinja 문(따라서 `{% call statement() %}` 실패), 현재 본문이 쓰는 호출 이외의 호출(따라서 `ref`, `source`, `var`,
    `run_query`, `adapter.*`, `load_relation`, 다른 매크로 실패), 첨자나 괄호 식을 거친 호출(`adapter['get_relation'](...)`,
    `(adapter.get_relation)(...)`), 문자열 키 첨자나 `attr` 필터, 감사용 `api.Relation.create` 이외의 `adapter`, `api`,
    `context`, `builtins`, `modules`, `exceptions`, `graph` 참조, 다른 인자의 `api.Relation.create`, `dbt_audit_literal()` 밖의
    `env_var()`, 점이 든 식별자 조각이나 SQL 키워드를 담은 Jinja 문자열(`'lake.' ~ 'customers'`), 그리고 Jinja 밖 SQL 텍스트의
    점 표기 릴레이션, 대상이 `{{ dbt_run_audit_relation() }}`가 아닌 `insert into`/`create table`/`create schema`, 그 밖의 읽기나
    DDL/DML 키워드. `generate_schema_name`은 정의되어 있어야 하고(dbt 내장은 `target.schema`를 앞에 붙이며 위 스키마 규칙은
    이를 모델링하지 않는다) 같은 매크로를 두 번 정의할 수 없다.
  - 시드(D-PII-6): `seed-paths`(기본 `seeds`, 기본이 아닌 경로 포함) 아래 모든 파일은 `.csv`여야 하고(그곳의 YAML 속성
    파일은 실패), 모델 속성 파일의 `seeds:` 블록도 실패하므로 시드 설정은 `dbt_project.yml`의 `seeds.<project>`에서만 오며,
    그곳에서 `alias`, `database` 등 다른 키는 이미 실패한다. 각 시드의 `enabled`와 `schema`는 dbt가 설정 트리를 맞추는
    방식대로 fqn `[project, *folders, seed name]`을 따라 가장 깊은 일치가 이기도록 해석하므로, 같은 이름 폴더 아래 시드 이름과
    같은 키도 적용된다(한 수준에 `x`와 `+x`가 함께 있으면 실패). 모델 `+schema` 조회도 같은 fqn 규칙
    (`[project, *folders, model name]`)을 따른다. `enabled: false`이거나 정확히 `"{{ target.name == 'ci' }}"`인
    시드는 CI 픽스처이며 프로덕션에서 아무것도 만들지 않는다(현재 시드 2개). 그 밖의 시드는 `iceberg.<schema>.<seed>`를 만든다:
    스키마는 리터럴(또는 CI 스위치의 프로덕션 분기)이어야 하고, 노드가 등록되어(따라서 분류를 가지고) `root`를 선언해야 하며,
    그 시드에 대한 `ref()`는 도출 간선이다. 다른 `enabled` 값은 실패한다.
  - 테스트 경로: `tests/generic` 밖의 단일 `.sql` 테스트만 허용하며 `store_failures`가 없어야 한다. Jinja는 같은 렉서로 읽는다:
    모든 문은 실패하고, 식은 리터럴 `ref()`/`source()`/`dbt.type_*()`와 `enabled`(`target.name == 'ci'` 또는 불리언)·`severity`
    (`'error'`/`'warn'`)만 가진 `config()`뿐이다. 따라서 `store_failures`, `schema`, `alias`, `materialized`, 훅, `run_query`,
    `var`, 매크로는 실패한다. SQL은 `SELECT`/`WITH` 쿼리 하나여야 하고(dbt가 하위 쿼리로 실행하므로 쓸 수 없다), 리터럴과 따옴표
    식별자 밖 어디든 DML/DDL 단어(`insert`, `update`, `delete`, `merge`, `create`, `drop`, `alter`, `truncate`, `grant`,
    `revoke`, `call`, `execute`, `copy`, `unload`)가 있어도 실패하므로 `with x as (...) insert into ...`가 모양만으로 통과하지 않는다. 모델 속성
    파일(일반 테스트 `config:`)이나 `dbt_project.yml` 어디든 있는 `store_failures`는 실패한다.
  - 스냅숏·analysis 경로 아래의 모든 파일. `packages.yml`, `dependencies.yml`, `package-lock.yml`, `dbt_packages/`.
  - 속성 YAML(D-PII-6 리뷰): dbt는 모든 리소스 경로의 속성 파일을 파싱하며, dbt-core 1.9+는 그 어느 파일의 `snapshots:`
    항목으로도 스냅숏을 만든다(YAML 스냅숏은 테이블을 쓴다). 시드·테스트·매크로·스냅숏·analysis 경로는 이미 YAML 파일을
    거부하고, dbt 프로젝트 디렉터리 아래 그 밖의 모든 `.yml`/`.yaml`(`dbt_project.yml`, `profiles.yml`, clean target인
    `target`/`logs` 제외)은 현재 쓰는 최상위 키 `version`, `models`, `sources`만 가질 수 있다. 따라서 `snapshots`, `seeds`,
    `unit_tests`, `exposures`, `semantic_models`, `metrics`, `saved_queries`, `groups`, `analyses`, `macros`는 실패 폐쇄하며,
    `model-paths`는 파싱하는 모델 디렉터리 하나와 정확히 같아야 한다.
  - 확장자(D-PII-6 리뷰): dbt는 파일 확장자를 대소문자 구분 없이 맞추지만 이 게이트의 탐색은 모두 소문자 glob이다. dbt
    프로젝트 아래(`target`/`logs` 출력 디렉터리 밖) 파일 중 확장자를 소문자로 바꾸면 dbt가 파싱하는 확장자(`.sql`, `.py`,
    `.yml`, `.yaml`, `.csv`, `.md`)이지만 소문자가 아닌 파일은 실패 폐쇄한다(`leak.SQL`, `snap.YML`. 현재 없음). 따라서 위
    규칙의 "`.yml`/`.yaml`", "`.sql`"은 모든 경우를 덮는다. 모델 경로에는 `.sql`, `.yml`, `.yaml`, `.md` 파일만 둘 수 있고
    (`{% docs %}` 블록은 아무것도 쓰지 않으며 `.py`는 Python 모델로 실패), 그 밖의 파일은 실패한다. dbt가 이름으로 무시하는
    파일(`.`, `#`, `~` 접두사)도 스캔하므로 dbt보다 엄격하다. Flink SQL과 Debezium 템플릿에는 이 규칙이 필요 없다:
    `14-flink-jobs.yaml`은 고정된 잡 목록에 대해 `.Files.Get`(정확한 이름)으로 `files/flink-sql/<job>.sql`만 읽고, 파싱하는
    `templates/*.yaml` 이외의 `gitops/` 아래 파일에 있는 `connector.class`는 이미 실패한다(Helm이 렌더할 `templates/x.YAML`도
    덮인다).
  - `dbt_project.yml`: 프로젝트가 현재 쓰는 15개 이외의 최상위 키(`dispatch`, `vars`, `analysis-paths`, `snapshot-paths`,
    `docs-paths`, `query-comment`, `on-run-start` 등은 실패). `models`, `seeds`, `data_tests` 아래에는 프로젝트 자신의 이름만
    있어야 하고, 그 아래 모든 키는 `+`가 있든 없든 허용된 설정 키(models: `materialized`, `schema`, `enabled`; seeds: `enabled`,
    `schema`, `column_types`; data_tests: `severity`)이거나 해당 경로 아래에 실제로 있는 폴더여야 한다(`alias`, `+alias`,
    `database`, `sql_header`, 훅은 실패). 한 폴더에 `schema`와 `+schema`가 함께 있으면 모호하므로 실패한다.
  - 속성 파일에서 `alias`, `schema`, `database`, `materialized`, `sql_header`, 훅을 가진 모델 수준 `config:`(모델 SQL의
    `config()`는 이미 실패). 모델 속성은 허용 목록으로 검사한다(D-PII-6 리뷰): 모델 항목에는 `name`, `description`, `columns`,
    `data_tests`/`tests`, `config`, `meta`, `docs`, `tags`, `access`, `group`, `contract`, `constraints`,
    `deprecation_date`만 둘 수 있으므로(어느 것도 모델이 쓰는 릴레이션을 바꾸지 않는다. `constraints`와 `contract`는 같은
    릴레이션에 DDL 제약을 더한다) `versions`/`latest_version`은 실패하고(버전 모델은 자체 config·alias·schema로
    `<model>_v<N>`을 만든다. 현재 쓰지 않는다), 모델 수준 `config:`에는 `enabled`, `tags`, `meta`, `docs`, `persist_docs`,
    `contract`, `access`, `group`만 둘 수 있다(따라서 `catalog_name`, `properties`, 증분 설정, `grants`는 실패). 컬럼 항목
    (`columns[]`, 컬럼 `config:` 포함)은 검사하지 않는다: 컬럼을 설명·테스트할 뿐 모델이 쓰는 릴레이션을 바꿀 수 없다. Python 모델(`models/**/*.py`). 프로젝트나 모델 디렉터리 어디든 있는 `pre-hook`/`post-hook`.
    검토된 D-DBT-16 감사 훅 4개가 아닌 `on-run-end`.
- Debezium: 설정을 `json.loads`로 디코드하므로(이스케이프한 키나 키 순서로 설정을 숨길 수 없다) 중복 키는 실패한다. 현재
  shop 커넥터가 쓰는 키 허용 목록 밖의 모든 키(`transforms`, predicates, `topic.naming.strategy`,
  `snapshot.select.statement.overrides`, 컬럼 필터, 사용자 정의 스냅숏 클래스)가 실패하며, PostgreSQL 커넥터가 아닌 클래스,
  `postgres-main-rw.database.svc.cluster.local`/`5432`/`shop`이 아닌 `database.hostname`/`database.port`/`database.dbname`, 리터럴이 아닌
  `table.include.list` 항목, `INSERT INTO <table> (<columns>) VALUES (<리터럴, NOW(), CURRENT_TIMESTAMP>)`(선택적으로
  `ON CONFLICT ... DO UPDATE SET c = EXCLUDED.c`)가 아니거나 토픽이 계보 노드인 테이블에 쓰는 `heartbeat.action.query`도
  실패한다. `templates/02b-shop-seed.yaml`은 `/sql/schema.sql`(루트의 DDL)을 같은 호스트와 데이터베이스에 적용해야 하고, 그 안의
  `-p` 포트는 모두 `5432`여야 한다.
- 커버리지: 파싱하는 `templates/*.yaml` 이외의 `gitops/` 아래 파일에 있거나, 파싱하는 파일에서 디코드된 heredoc JSON 본문
  밖에 있는 `connector.class`(대소문자 무관, `connector\u002eclass`, `connector\x2eclass`, `connector\056class` 표기 포함)는
  실패한다. 파싱된 heredoc 본문 밖 `gitops/` 아래 어디서든(대소문자 무관) `kind: KafkaConnector`, `kind: KafkaConnect`,
  `kind: KafkaMirrorMaker`/`KafkaMirrorMaker2`(다음 표기 중 하나로 쓴 경우: 블록 `kind: KafkaConnector`(목록 항목
  `- kind: ...`나 값이 다음 줄에 있는 경우 포함), JSON `"kind": "KafkaConnector"`, 플로 `{kind: KafkaConnector, ...}`, 따옴표
  친 키나 값, `!!str` 태그. 그 밖의 형태는 "남은 한계" 참고), `strimzi.io/use-connector-resources` 어노테이션, `io.debezium.` 클래스 이름,
  `org.apache.kafka.connect.mirror` 클래스 이름도 실패한다(Strimzi `KafkaConnector`는 클래스를 `connector.class`가 아니라
  `spec.class`에 적는다). 플랫폼은 Debezium을 heredoc 훅이 등록하는 일반 Deployment로 실행하므로 현재 이 중 어느 것도 없다.
  `derived_from`을 선언한 모든
  `kafka_topic`은 파싱된 Debezium 커넥터가 만들거나 Flink 잡이 써야 하므로, 커넥터를 `.tpl`이나 `files/*.json`으로 옮겨도
  토픽의 커버리지가 조용히 빠지지 않는다.

실제 저장소 결과: 루트가 아닌 선언 간선 10개(Flink 잡 3, Flink 테이블 3, dbt 모델 2, CDC 토픽 2)가 모두 정확히 도출되며,
레지스트리는 고칠 것이 없었다.

**남은 한계**(선언 전용, 파싱하지 않음, 또는 범위 밖):

- 루트는 선언 전용이다: PostgreSQL 테이블 3개와, 파싱하지 않는 `clickstream-producer.py`가 생산하는 `events.clickstream`.
  Debezium 하트비트 토픽 `cdc.shop.public.cdc_heartbeat`는 아무도 읽지 않아 계보 노드가 아니다.
- 검사는 테이블 수준이다. 덮인 간선이 무엇을 나르는지는 검사하지 않는다: 선언된 간선 안의 컬럼 수준 주입(예: PII 값을 다른
  이름의 컬럼에 복사)은 이름 기반 전파 규칙으로만 잡히며, 이름을 바꾸면 잡히지 않는다(L4, #88).
- 스캔하는 원천 밖의 쓰기 주체는 범위 밖이다. Flink SQL 파일, dbt 프로젝트, Debezium heredoc만 스캔하므로, 다른 쓰기 주체가
  만든 간선은 빠진 간선으로도 PII 전파로도 잡히지 않는다: Airflow DAG 안의 SQL(예: `lake.customers`에서 gold 테이블로
  `INSERT ... SELECT` 하는 `TrinoOperator`), Flink jar 잡(`files/flink-sql/*.sql`에 없는 모든 잡), 임시(ad-hoc) Trino 쓰기(Trino
  CLI, Superset SQL Lab 등 어떤 클라이언트에서든 `INSERT`, CTAS, `MERGE`). 이들은 접근 통제와 리뷰로만 제한된다.
- dbt 매크로 본문(D-PII-6): 허용된 매크로 본문을 바꾸면 이제 실패하고(해시 고정), 위의 릴레이션 구문은 고정값을 갱신해도
  실패한다. 여전히 열려 있는 것: 고정값은 본문이 검토된 본문임을 증명할 뿐이며, 그 본문이 하는 일은 읽어서 확인했다. 감사 훅은
  `gold_shop.dbt_run_audit`(실행 메타데이터, 계보 노드 아님)에 쓴다. 점이나 키워드 없이 조각으로 조립한 릴레이션
  (`'lake' ~ '.' ~ 'customers'`, 또는 `['lake', 'people'] | join('.')`. 감사 insert가 따옴표 리터럴 안의 릴레이션 이름을 만들
  때 `join`을 쓰므로 허용한다)이나 변수에 담은 릴레이션은 구문 스캔만으로는 탐지하지 않으며 고정값만 거부하므로, 해시를
  갱신하는 리뷰어는 본문을 읽어야 한다. 시드: 프로덕션 시드는 `dbt_project.yml`에서만 해석한다. 프로덕션 타깃 이름이 `ci`가
  아니라고 가정하며(DAG가 `--target trino`를 넘기지만 여기서 검사하지 않는다), 오케스트레이터 명령의 CLI `--vars`,
  `--select`/`--exclude`, `--store-failures` 플래그는 범위 밖이다(스캔하는 원천 밖의 쓰기 주체). 단일 테스트의 SQL은
  릴레이션을 파싱하지 않는다(읽기만 한다). exposures는 파싱하지 않는다(아무것도 쓰지 않는다).
- 텍스트를 나중에 조립하거나 디코드하는 의도적인 난독화는 탐지하지 않는다: 렌더 시점에 `connector.class`, 클래스 이름,
  Kafka Connect `kind`를 조립하는 Helm 식(예: `printf "%s.%s" "connector" "class"`, `kind: {{ printf "Kafka%s" "Connector" }}`),
  큰따옴표 값 안의 YAML 이스케이프(`"Kafka\x43onnector"`), YAML 복합 키(`? kind`), 블록 스칼라(`kind: >-` 다음 줄에 값), 앵커·별칭(`kind: *k`)은 텍스트 스캔을 통과한다. 허용된 dbt 매크로
  본문 안의 Jinja 문자열 기법은 본문을 파싱해서가 아니라 본문 고정값(D-PII-6)으로 잡는다(위 참고). (모든 태그에서 문자열 안의 Jinja 구분자와, 리터럴
  `ref()`/`source()`/`dbt.type_*()` 이외의 모든 모델 식은 이미 실패한다.) Trino나 Flink에서 유효하지 않은 SQL은 그 자체로
  거부하지 않는다(런타임에 실패한다).
- Kafka: `templates/*.yaml`의 Debezium 커넥터 JSON만 파싱한다. 애플리케이션이 쓰는 토픽은 Flink 잡이 쓸 때만 덮이며, 루트
  토픽의 생산자는 신뢰한다.
- 가정: 허용된 옵션의 모든 Flink Iceberg 카탈로그와 dbt `database`는 Trino가 `iceberg`로 제공하는 Lakekeeper 웨어하우스다
  (dbt id 규칙과 같은 가정). Debezium 토픽은 `<prefix>.<schema>.<table>`이다(기본 명명. 이를 바꾸는 설정은 모두 허용 목록 밖).
  기대하는 소스 호스트·데이터베이스와 Kafka bootstrap 이름은 검사기의 상수이며, 시드와 Flink 잡 템플릿과 대조한다.

테스트: 검사기의 간선 자체 테스트 픽스처 162개(정상 4개, 부정 158개: 위의 규칙, 네 차례 D-PII-4/D-PII-5 리뷰의 우회 각각, 빠지거나
남는 간선, 도출되는 루트, 매크로 본문·시드·단일 테스트·모델 속성·속성 파일·확장자 대소문자에 대한 D-PII-6 사례 47개, 그중 18개는 리뷰에서 나옴)와 실제 파일 사본을 변형하는
`tests/test_data_standards_lineage_edges.py`(`make validate`에 포함): `lake.customers`를 조인하는 silver 모델은 빠진 간선으로
실패하고, 선언하면 PII 전파로 실패한다. 리뷰의 우회를 실제 파일에 적용하면 실패 폐쇄한다(하위 사례 54개). 실제 매크로 본문,
시드 설정, 테스트에 대한 D-PII-6 편집은 실패 폐쇄하며(하위 사례 27개: 앞의 18개는 모두 origin/main 검사기가 통과시켰고, 리뷰
사례 5개는 첫 D-PII-6 커밋 `f44cc77`이 통과시켰다(매크로 2개는 해시 고정을 빼면). 자체 `schema`/`alias`를 가진 버전 모델은
`89d2900`과 그 이전 모든 커밋이, 속성 파일의 YAML 스냅숏은 `211c969`와 그 이전 모든 커밋이, `.SQL` 모델과 `.YML` 스냅숏은 `27c7bf6`과 그 이전 모든 커밋이 통과시켰다), 등록된 프로덕션
시드는 루트일 때만 통과한다. 증거 등급: 정적.

## 구현됨 (2026-12-21): 작업 2, 정적 거버넌스 보고서

후속 작업 2를 **정적** 보고서로 마쳤다. `scripts/ci/check-governance-report.py`가
[`docs/generated/governance-report.json`](generated/governance-report.json)을 생성한다. 출력 값은 모두
[`policies/data-standards.yaml`](../policies/data-standards.yaml)과 `contracts/*.json`에서만 나오며, 손으로 유지하는 값은 없다.
생성 과정은 전송 노드의 `evidence` 파일도 읽지만, `lineage_errors`로 검증할 뿐 보고서 내용으로 쓰지 않는다.

- 레지스트리 id마다 항목 하나(테이블 8개와 전송 노드 6개 모두, id 순 정렬): `kind`, `owner`, `steward`, `classification`,
  `retention`, `freshness_target`(레지스트리 `freshness`), `freshness_status: not-measured`, `column_count`. 전송 노드는
  레지스트리에 owner, steward, retention, freshness, 컬럼을 선언하지 않으므로 그 값은 `null`이다.
- `lineage`: `root`(선언된 사유가 있으면), 직접 `derived_from`, 전이적 `upstream` 집합과 그 `upstream_roots`, 직접
  `downstream`. 사슬 `postgres.public.orders -> kafka.cdc.shop.public.orders -> flink.cdc_orders -> iceberg.lake.orders ->
  iceberg.silver_shop.orders -> iceberg.gold_shop.daily_revenue`가 해석되며, `gold_shop.daily_revenue`의 루트는
  `postgres.public.orders` 하나뿐이다.
- `contracts`: `beluga.registry`가 그 항목을 가리키는 모든 계약의 ODCS `id`, `name`, `version`, `status`, 경로
  (`check-data-contracts.py`의 `contract_registry_id`로 읽음).
- `inputs`: 레지스트리와 각 계약의 SHA-256. 그 파일의 어떤 편집(주석 포함)도 커밋된 보고서를 낡게 만든다.
- 실패 폐쇄: `check-data-standards.py`의 레지스트리 파서와 계보 검사(`load_policy`, `lineage_errors`: 선언되지 않은 id,
  순환, `root`/`derived_from` 누락, 전송 노드 증거)를 `importlib`로 재사용하며, 오류가 하나라도 있으면 생성을 멈춘다.
  `beluga.registry`가 없거나, 알 수 없는 id 또는 전송 노드 id를 가리키는 계약은 실패한다. `--check`(`make validate`에서
  컬럼 계보 검사 옆)는 커밋된 파일이 없거나 새로 렌더한 결과(정렬된 키, 안정된 순서)와 다르면 실패한다. 재생성:
  `python3 scripts/ci/check-governance-report.py --output docs/generated/governance-report.json`.
- 테스트: `tests/test_governance_report.py`(`make validate`에 포함), 임시 사본에서 실행: 모든 레지스트리 id가 보고되고, 위 사슬이
  해석되며, 레지스트리 링크가 알 수 없거나 없는 계약은 실패하고, 레지스트리 편집은 재생성 전까지 `--check`를 실패시키며,
  선언되지 않은 `derived_from` id와 순환이 드러나고, 출력은 실행과 체크아웃 경로가 달라도 바이트 단위로 같다.

증거 등급: **정적**(선언된 메타데이터). 런타임 계보(잡이 실제로 읽고 쓰는 것, L2/L3), 최신성(상태는 항상
`not-measured`이며 측정은 작업 4), Lakekeeper 대비 스키마 드리프트(작업 3), 소비자(레지스트리 밖의 하위 독자는 알지 못함)는
증명하지 **않는다**. 아직 릴리스 증거에 첨부하지 않았고, 4.6절의 "마지막 스키마 검사"는 포함하지 않는다.

관련 문서: [`medallion-architecture-ko.md`](medallion-architecture-ko.md)(5.1, 5.2, 6절), [`data-standards-ko.md`](data-standards-ko.md),
[`data-lifecycle-policy-ko.md`](data-lifecycle-policy-ko.md)(2.6절, 카탈로그 메타데이터), [`pii-classification-enforcement-ko.md`](pii-classification-enforcement-ko.md),
[`data-quality-framework-ko.md`](data-quality-framework-ko.md), [`data-contract-standard-ko.md`](data-contract-standard-ko.md).

## 1. 목적과 이슈 매핑

| 이슈 #19 인수 기준 | 절 |
|---|---|
| 필수 메타데이터 계약이 문서화된다 | 2.1, 4.1 |
| 대표적인 종단 간 리니지가 보인다 | 2.2, 2.4, 4.2 |
| 스키마 변경이 문서화된 정책에 따라 감지되고 처리된다 | 2.1, 4.3 |
| 오래되었거나 고아가 된 메타데이터를 식별하고 조정할 수 있다 | 4.5 |
| 데이터셋 소유권, 분류, 최신성을 질의할 수 있다 | 2.3, 4.4, 4.6 |

## 2. 현재 상태 (검증됨)

### 2.1 존재하는 메타데이터: Git 레지스트리, 정적 전용

- [`policies/data-standards.yaml`](../policies/data-standards.yaml)은 테이블별로 `owner, classification, description, retention, freshness`를, 컬럼별로 `description, classification`을 요구한다
  (`:25-28`); `retention`/`freshness`는 ISO-8601 기간이다(`:30`). 5개 테이블이 등록되어 있으며(`:33-112`) 모두 `owner: data-platform`, `freshness: PT5M`이다.
- `scripts/ci/check-data-standards.py`(`make validate`의 일부, `Makefile:68`)는 미등록 `CREATE TABLE`, 오래된 레지스트리 항목, 필드 누락, 잘못된 분류에서 실패한다. 스스로 레지스트리가 "런타임 카탈로그 상태가 아니다"라고 밝힌다
  (`check-data-standards.py:29-31`). 이것이 저장소의 유일한 스키마 변경 감지기이며 **Git DDL과 Git 레지스트리**를 비교할 뿐 실행 중인 카탈로그는 비교하지 않는다.
- 최신성은 선언된 목표일 뿐이다: 저장소의 어떤 잡, DAG, 쿼리도 이를 측정하지 않는다(레지스트리와 그 검사기 밖에서 `freshness` grep: 일치 없음). `docs/data-standards.md`는 물리적 집행이 함의되지 않는다고 밝힌다.
- 레지스트리에는 `steward`, 레이어/네임스페이스, 업스트림, 스키마 버전 필드가 없다.

### 2.2 존재하는 리니지: 기록된 것 없음

- 읽은 파일 기준 실제 데이터 경로: PostgreSQL `shop` -> Debezium 토픽 `cdc.shop.public.{customers,orders}` -> Flink SQL(`cdc_customers.sql`, `cdc_orders.sql`) -> Lakekeeper를 통한 Iceberg `lake.customers`/`lake.orders`;
  `events.clickstream` -> Flink SQL(`events_sessionization.sql`) -> `lake.events_enriched`; Trino가 Iceberg를 읽고; Superset이 Trino를 읽는다(여기서 재검증하지 않음). Airflow는
  `gitops/charts/beluga-data/files/dags/iceberg_maintenance.py`만 실행한다(`events_enriched`와 `orders`에 `optimize`, `events_enriched`에 `expire_snapshots`, `:30`, `:44`).
- 저장소 어디에도 OpenLineage 설정이 없다(언급은 `medallion-architecture.md` 6절과 데이터와 무관한 설계 계보 메모뿐). `medallion-architecture.md`는 이미 리니지 도구를 이 이슈에 배정한다.
- 레지스트리 범위는 Kafka 토픽과 커넥터 로컬 Flink 테이블을 설계상 제외한다(`docs/data-standards.md`, "Scope"); 따라서 토픽 리니지 노드는 별도 선언이 필요하다(4.2).

### 2.3 카탈로그 계층: OpenMetadata

- 선택적(`openmetadata.enabled: false` 기본, `values.yaml:58-59`; `README.md:65,78-79`에 따라 48GB 이상 프로파일에서만 활성). **라이브:** `governance` 네임스페이스에서 `openmetadata`와 `opensearch`(1.13.3, 갱신 전 관찰; 현재 핀은 2.1.1/3.10.1이며 재관찰하지 않음)가 실행 중이며, 어떤 네임스페이스에도 이름에 `ingest`가 들어간 파드는 없다.
- 저장소에는 수집(ingestion) 워크플로, 리니지 워크플로, 분류 동기화가 정의되어 있지 않다(`11-openmetadata.yaml`은 서버, 검색, OIDC 로그인, 네트워크 정책만 배포). 라이브 카탈로그에 엔티티가 있는지는 **라이브 미검증**이다(API 토큰 미사용).
- Lakekeeper는 Iceberg REST 카탈로그이며 테이블 존재와 스키마의 권위다(`06-trino.yaml:10-16`, Flink `CREATE CATALOG lakekeeper`). OpenMetadata는 그 메타데이터의 두 번째 사본이 되며 현재 동기화되지 않는다.

### 2.4 업스트림이 문서화한 것 (도구 선택지)

| 기능 | 업스트림 진술 | Beluga에 대한 결과 |
|---|---|---|
| OpenMetadata 리니지 생성 | 쿼리 로그 리니지 워크플로, 수집 중 뷰 리니지, UI 수동 리니지, dbt, CSV 쿼리 로그; 해당 페이지의 지원 서비스: BigQuery, Snowflake, MSSQL, Redshift, Clickhouse, PostgreSQL, Databricks [S1] | Trino와 Iceberg는 **그 목록에 없다**; Trino 커넥터 페이지는 별도로 `Lineage`와 `Column-level Lineage`를 나열하지만 얻는 방법은 밝히지 않는다 [S2]. 의존하기 전에 테스트 실행으로 확인한다 |
| OpenMetadata OpenLineage 커넥터 | Kafka 또는 Kinesis에서 OpenLineage 이벤트를 소비; OpenLineage 1.7.0까지 통합; Airflow와 Spark 설정 문서화; Flink 언급 없음; 파이프라인 상태, 소유자, 태그 미지원 [S3] | Airflow 이벤트에는 사용 가능한 런타임 경로가 있고 Flink에는 문서화된 경로가 없다 |
| Flink용 OpenLineage | Flink 1.x 통합은 "Flink SQL을 지원하지 않는다"; Flink 2.x는 Flink 네이티브 리니지 인터페이스(FLIP-314)를 쓰고 잡 코드 변경이 필요 없으며 Flink SQL을 지원한다 [S4] | Beluga는 #757에서 Flink 2.3.1로 옮겼다(2026-10 평가는 2.x 커넥터가 없어 1.20을 유지); 잡은 SQL이다. Flink 2.x 네이티브 리니지를 여기서 쓸 수 있는지(OpenLineage/Marquez 연동)는 평가하지 않았고 배포된 것도 없다 |
| Airflow용 OpenLineage | Airflow 2.7+용 네이티브 프로바이더 [S5] | Beluga는 Airflow 3.4.0을 쓴다(`VERSIONS.md:36`); 3.x 지원은 **읽은 페이지에 명시되어 있지 않다**; 유일한 DAG는 유지보수이며 데이터 리니지를 만들지 않는다 |
| Iceberg 최신성 원천 | Trino는 `committed_at`, `snapshot_id`, `parent_id`, `operation`, `summary`가 있는 `"<table>$snapshots"`를 노출한다 [S6] | 새 인프라 없이 카탈로그에서 최신성을 계산할 수 있다 |

## 3. 인수 기준 대비 격차

| ID | 격차 | 기준 |
|---|---|---|
| G1 | 메타데이터 계약이 레지스트리 필드로만 존재; steward/레이어/업스트림 없음; 런타임에 질의 불가 | 계약, 질의 가능 |
| G2 | 기록된 리니지가 어디에도 없음; 문서화된 1.x 통합으로는 Flink SQL이 OpenLineage를 내보낼 수 없음 | 종단 간 리니지 |
| G3 | 스키마 변경이 정적으로만 감지됨(Git DDL 대 Git 레지스트리); 실행 중 카탈로그 드리프트 검사 없음 | 스키마 변경 |
| G4 | 최신성은 선언(`PT5M`)만 되고 측정되지 않음 | 최신성 |
| G5 | 레지스트리, Lakekeeper/Iceberg, OpenMetadata 간 조정 없음; 고아/오래된 항목 보고서 없음 | 오래됨/고아 |

## 4. 제안 (제안)

원칙: **Git은 거버넌스 필드(owner, steward, classification, retention, 최신성 목표, 선언된 리니지)의 권위이고, Lakekeeper/Iceberg는 물리적 존재와 스키마의 권위이며, OpenMetadata는 파생된 뷰다.**
조정은 분류를 완화하거나 접근을 부여하지 않는다([`pii-classification-enforcement-ko.md`](pii-classification-enforcement-ko.md) 참고).

### 4.1 필수 메타데이터 계약

| 필드 | 수준 | 상태 |
|---|---|---|
| `owner`, `classification`, `description`, `retention`, `freshness` | 테이블 | 존재 |
| `description`, `classification` | 컬럼 | 존재 |
| `steward` | 테이블 | **구현됨**(필수, D-PII-3) |
| `layer` (`bronze|silver|gold`, 메달리온 기준) | 테이블 | 제안; 메달리온 Q1이 결정되기 전까지 현재 `lake` 네임스페이스는 `legacy` |
| `derived_from` (레지스트리 테이블 id 또는 선언된 전송 원천의 목록) | 테이블 | **구현됨**(D-PII-3; 또는 `root: <사유>`) |
| 스키마 | 테이블 | DDL에서 도출(존재); 버전 번호는 여기서 제안하지 **않으며** 계약([`data-contract-standard-ko.md`](data-contract-standard-ko.md))에 속한다 |

같은 필드가 데이터 계약에 공급되며, 계약은 이를 재정의해서는 안 된다.

### 4.2 리니지

- **L1, 선언된 리니지(첫 산출물).** 테이블별 `derived_from`과 작은 `transport_sources` 목록(데이터셋이 아닌 노드로서의 Kafka 토픽과 Flink 잡 이름). 정적 검사가 참조된 모든 id의 존재를 확인한다. 등록된 테이블 8개 모두(원래 제안은 5개로 셌다)에 순환 검사와 함께 **구현됨(D-PII-3)**.
  런타임 도구 없이 5개 테이블 전부의 테이블 단위 리니지를 제공하며 Flink 1.20 SQL에서도 동작한다.
- **L2, 카탈로그 가시성.** OpenMetadata가 활성일 때 reconcile 잡이 L1 간선을 푸시한다(리니지 API 또는 UI가 지원하는 경로; API 엔드포인트는 **읽은 페이지에 문서화되어 있지 않으므로** [S1] 구현 전에 2.1.1 기준으로 확인해야 한다).
- **L3, 런타임 이벤트(선택).** Airflow OpenLineage 프로바이더에서 OpenMetadata의 OpenLineage 커넥터로, Airflow 3.4.0 지원이 확인된 뒤에만 [S3, S5]. Flink 런타임 리니지는 SQL을 지원하는 Flink 버전을 기다린다 [S4].
- **L4, 컬럼 단위 리니지:** 여기서는 범위 밖(이슈 #88).
- 메달리온 정렬: 메달리온 6절의 레이어 id와 `_batch_id`/스냅샷 id 증거는 Bronze가 생기면 L1 간선에 붙는다.

### 4.3 스키마 변경 정책

- 정적: 기존 검사기가 Git의 DDL에 대한 게이트로 유지된다.
- 라이브 드리프트(제안): `iceberg.lake.*`의 `information_schema.columns`(Trino 경유; `information_schema`와 `$snapshots` 메타데이터 테이블로 한정된 **새로운** 읽기 전용 Trino 주체가 필요하다. 적합한 기존 롤이 없고 `engineers`를 재사용해서는 안 되며, 별도의 컴파일러 규칙과 소유자 결정 D7이 필요하므로 접근이 암묵적으로 넓어지지 않는다)를 레지스트리와 비교한다. 컬럼 추가: 경고이며 리뷰 내에 레지스트리 갱신 필요.
  컬럼 삭제, 이름 변경, 타입 변경: 실패이며 메달리온 5.1(Silver는 검토된 변경을 통한 추가만, Gold의 파괴적 변경은 새 테이블 또는 버전 필요) 및 데이터 계약의 호환성 분류와 정렬된다.
- 전파 기대치: Flink 소스 테이블과 싱크 DDL은 고정된 컬럼 목록을 선언하므로(`cdc_customers.sql:26-44` 소스, `:46`부터 싱크), 원천 데이터베이스에 컬럼이 추가되어도 Flink DDL, Iceberg 테이블, 레지스트리가 함께
  바뀌기 전까지는 **전파되지 않는다**. 이는 사고가 아니라 기대되는 동작으로 명시해야 한다.

### 4.4 최신성

- 테이블별로 `"lake.<table>$snapshots"` [S6]에서 `now() - max(committed_at)`을 측정해 레지스트리 `freshness`와 비교한다.
- 주의: `optimize`(Airflow, 매시간)도 스냅샷을 만든다(`gitops/charts/beluga-data/files/dags/iceberg_maintenance.py:30`); 압축이 오래된 테이블을 가리지 않도록 검사는 `operation`으로 필터링해야 한다. `operation` 값은 구현 전에 Iceberg 문서로 확인해야 한다(이 문서를 위해 읽지 않음).
- 선언된 목표를 넘는 알림 유예는 소유자 결정이다(D3).

### 4.5 오래되었거나 고아가 된 메타데이터, 조정

3자 비교, 보고만 한다(자동 삭제 없음):

| 발견 | 의미 | 조치 |
|---|---|---|
| Lakekeeper/Trino에 있고 레지스트리에 없음 | 미분류 테이블 | 차단으로 보고; Trino에서는 이미 기본 거부 적용(PII 문서 참고) |
| 레지스트리에 있고 Lakekeeper에 없음 | 오래된 레지스트리 항목 | DDL은 현재도 CI가 실패시킴; 라이브 검사가 보고 |
| OpenMetadata에 있고 Lakekeeper에 없음 | 고아 카탈로그 엔티티 | 보고; 제거는 `data-lifecycle-policy.md` 2.6절을 따름(soft 대 hard 삭제는 그 문서의 소유자 결정 D12) |
| Git과 OpenMetadata 간 소유자/분류 불일치 | 드리프트 | Git으로 OpenMetadata를 덮어씀 |

### 4.6 거버넌스 검토용 노출

릴리스 증거에 다른 인벤토리처럼 첨부되는, 읽기 전용으로 생성된 보고서(JSON)로 테이블별 owner, steward, classification, 선언된 리니지, 최신성 상태, 마지막 스키마 검사를 나열한다. OpenMetadata가 활성이면
같은 필드가 거기서도 보인다. 질의 가능한 새 거버넌스 테이블은 제안하지 **않는다**.

## 5. 검증 및 테스트 아이디어

| 테스트 | 유형 | 통과 조건 |
|---|---|---|
| `derived_from` id 존재 / 순환 없음 | 정적, `make validate` | 끊어진 id에서 실패(**구현됨**, D-PII-3 픽스처) |
| `derived_from`이 Flink SQL·dbt·Debezium 커넥터 JSON에서 도출한 간선과 같음 | 정적, `make validate` | 빠지거나 남는 간선에서 실패, 파싱 못 한 모든 구문에서 실패 폐쇄(**구현됨**, D-PII-4 픽스처와 실제 파일 변형) |
| `steward`/`layer`가 없는 레지스트리 테이블 | 정적 부정 | 실패(**`steward`는 구현됨**, `layer`는 아직) |
| 테스트 Iceberg 테이블에 컬럼 추가 | 라이브 | 드리프트 검사가 추가 경고를 보고; 컬럼 삭제는 실패를 보고 |
| 테스트 테이블의 Flink 잡 중지 | 라이브 | 선언된 목표와 유예 이후 최신성 상태가 stale이 됨 |
| Lakekeeper에서 테스트 테이블 삭제 | 라이브 | 오래된 레지스트리 항목으로 보고; OpenMetadata 고아 보고(활성 시) |
| 대표 리니지 `postgres.public.customers -> iceberg.lake.customers` | 정적 및 OpenMetadata(활성 시) | 보고서와 카탈로그에 간선 존재(**보고서 부분 구현됨**, 작업 2; 카탈로그는 아님) |

## 소유자 결정 사항

| ID | 결정 | 권고 |
|---|---|---|
| D1 | 선언된(Git) 리니지를 첫 산출물로 수용 | 예; 런타임 리니지는 나중에 |
| D2 | Git과 OpenMetadata가 다를 때 리니지의 권위 | Git |
| D3 | 선언된 `PT5M`을 넘는 최신성 알림 유예 | 공식 권고 없음; 소유자가 정함 |
| D4 | Airflow 3.4.0에서 Airflow OpenLineage 추진 | 프로바이더 지원이 확인된 뒤에만 |
| D5 | 고아 OpenMetadata 엔티티: 보고만 또는 제거 | 보고만 |
| D6 | 이 이슈를 위해 모든 프로파일에서 OpenMetadata가 필요한가 | 아니오; 보고서는 OpenMetadata 없이 동작 |
| D7 | 라이브 드리프트와 최신성 검사용 새 읽기 전용 Trino 주체 생성(`information_schema`, `$snapshots`만) | 예, `engineers`에서 파생되지 않는 전용 롤로; 품질 문서의 D2도 승인될 때만 품질 러너 롤과 공유 |

## 후속 구현 작업 (순서대로)

1. **`layer`를 빼고 완료(D-PII-3).** 레지스트리와 검사기에 `steward`, `layer`, `derived_from`, `transport_sources` 추가. 테스트: 부정 픽스처 실패.
2. **완료(2026-12-21, 정적).** 레지스트리로부터 거버넌스 보고서 생성(owner, classification, 리니지, 최신성 목표). 테스트: 보고서가 모든 레지스트리 id(테이블 8개, 전송 노드 6개)를 나열.
3. Trino `information_schema`를 통한 라이브 스키마 드리프트 검사. 테스트: 위의 컬럼 추가/삭제 케이스.
4. `operation` 필터를 둔 `$snapshots` 기반 최신성 검사. 테스트: 잡 중지 케이스.
5. 3자 조정 보고서. 테스트: 테이블 삭제 케이스.
6. OpenMetadata reconcile 잡(라벨, 소유자, steward, 리니지 간선, 활성 시). 테스트: 2.1.1에서 간선이 보임.
7. Airflow 3.4.0의 Airflow OpenLineage 프로바이더 지원 평가. 테스트: 샘플 DAG 이벤트가 OpenMetadata에 도착.

## 출처

모두 접근일 2026-10-07.

| ID | 출처 |
|---|---|
| S1 | OpenMetadata, How lineage is produced: https://docs.open-metadata.org/latest/how-to-guides/data-lineage/workflow |
| S2 | OpenMetadata, Trino connector: https://docs.open-metadata.org/latest/connectors/database/trino |
| S3 | OpenMetadata, OpenLineage connector: https://docs.open-metadata.org/latest/connectors/pipeline/openlineage |
| S4 | OpenLineage, Flink integration: https://openlineage.io/docs/integrations/flink/ |
| S5 | OpenLineage, Airflow integration: https://openlineage.io/docs/integrations/airflow/ |
| S6 | Trino 483, Iceberg connector (`$snapshots`): https://trino.io/docs/483/connector/iceberg.html |
