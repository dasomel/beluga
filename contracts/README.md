# 데이터 제품 계약 (#91)

`lake.events_enriched.json`은 기존 [제안서](../docs/data-contract-standard.md)의
첫 정적 구현이다. 사용자별 1분 집계인 Gold 유사 제품이며, 인증된 Gold를 뜻하지 않는다.
`gold_shop.daily_revenue.json`은 대표 Gold 제품(dbt `gold_shop.daily_revenue`, 1.0.0 draft)이다.

각 계약의 `beluga.schemaSource`는 `<경로>#<객체>`이며 registry 항목의 `source#ddl_object`와
같아야 한다. 경로가 리더를 고른다: Flink SQL(`gitops/charts/beluga-data/files/flink-sql/`)은
DDL 파서, `dbt/models/schema.yml`은 한 모델의 컬럼과 `data_type`을 읽는 고정 형태 리더다.
dbt 리더는 `config: contract: enforced: true`를 요구하며 모르는 키·형태에는 fail closed이다.
dbt 계약이 강제되므로 모델 SQL이 선언과 다르면 `dbt build`가 Gold 생성 전에 실패한다
(`make dbt-check`가 오프라인 DuckDB로 증명. 라이브 Trino는 dbt 이미지 재빌드 전까지 미증명).
실행마다 호환성 보고서 `target/contract-compat.json`(분류, 삭제/추가/타입 변경/축소 컬럼, 양쪽 버전)을 쓴다
(시작 시 이전 보고서 삭제, 앞선 검사 실패 시 미작성). 베이스 계약은 경로가 아니라 `id`로 짝지으며,
`id`가 사라진 베이스 계약은 실패한다(폐기는 `status: retired`로 파일 유지). `id`/이름/registry 대상 중복도 실패한다.
표준은 [ODCS v3.2.0](https://github.com/bitol-io/open-data-contract-standard/blob/v3.2.0/schema/odcs-json-schema-v3.2.0.json)으로
고정한다. JSON은 ODCS의 기계 판독 표현이며 YAML 의존성 없이 Python stdlib로 읽는다.
외부 검증 도구나 라이선스/SBOM 검토 대상인 새 의존성을 추가하지 않는다.

```sh
python3 scripts/ci/check-data-contracts.py
python3 scripts/ci/check-data-contracts.py --self-test
make validate
```

검증기는 ODCS 전체 JSON Schema 검증기가 아닌 **Beluga 최소 프로파일**이다.
ODCS 필수 문자열 `apiVersion`, `kind`, `id`, `version`과 Beluga 필수
`status`, `name`, `domain`, 용도/사용 제한, owner, 제품 스키마 및 컬럼 설명/분류를
검사한다. 버전은 `major.minor.patch`, 표준 버전은 `v3.2.0`이어야 한다.
`schema[].properties[]`의 이름/`physicalType`은 스키마 원천과 정확히 일치해야 한다
(`events_enriched`는 [실제 Flink DDL](../gitops/charts/beluga-data/files/flink-sql/events_sessionization.sql)의
`lakekeeper.lake.events_enriched`, `daily_revenue`는 [schema.yml](../dbt/models/schema.yml)의 `daily_revenue`). 순서는 무관하며
추가/삭제/이름/타입 변경과 중복은 실패한다. `logicalType`도 물리 타입과 대조한다.
파서는 현재 DDL의 STRING/BIGINT/TIMESTAMP(3) 및 NOT ENFORCED 기본 키만 지원하고,
새 구문은 명시적으로 확장하기 전까지 실패한다. PK/NULL 보장 대조는 아직 지원하지 않는다.
`--contract <JSON>`으로 다른 fixture를 추가 검사하고, `--root <checkout>`으로 다른 체크아웃의
모든 계약을 검사할 수 있다. 계약 또는 원천 파일이 없거나 JSON이 손상되면 종료 코드 1이다.
self-test는 `tests/fixtures/data-contracts/`의 정상/누락/변조 파일과
추가 변형 및 실제 CLI 오류 경로를 검사한다. `make validate`와 기존 CI validate job에 포함된다.

컬럼/타입의 원천은 DDL이고 소유자·분류·보존·신선도 목표의 원천은
[registry](../policies/data-standards.yaml)다. 계약의 `customProperties`는 원천 및
현재 스트림→집계 lineage를 가리키는 힌트다. 신선도 `PT5M`은 기존 제안서 D8에 따라
단위 변환 없이 기록한다. 품질 규칙은 아직 text 기대값이며 SLA/분류/소유자와 registry 간
일치 검사나 실제 데이터 측정을 이 검증기가 수행하지는 않는다.
(아래 추가 검사 중 소유자/분류/보존 일치는 수행한다. 신선도·품질·SLA 측정은 하지 않는다.)

추가 검사(#91 슬라이스, 자세한 규칙은 [표준 문서](../docs/data-contract-standard-ko.md)):
`customProperties`의 `beluga.registry`가 가리키는 registry 항목과 소유자·컬럼/테이블 분류·보존(`P<n>D`)이
같아야 하고, `authoritativeDefinitions`는 존재하는 `contracts/apis/` 경로만 허용한다(끊긴 링크 실패). `contracts/apis/`는 평면 레이아웃(`<dir>/openapi.json` 또는 `contract.json`과 `observed-*.json`)이며 API 계약 게이트가 중첩 파일을 실패시킨다([4.4.4절](../docs/source-onboarding-and-intake-ko.md)).
git 베이스(`--base-ref`, 환경변수 `CONTRACT_BASE_REF`, 기본 `origin/main`) 대비 새 컬럼은 마이너 이상,
삭제/이름 변경/타입 변경(축소 포함, 확장도 보수적으로 파괴적)은 메이저 증가가 필요하고 버전 하향은 실패한다. 베이스에 없는 계약은 신규다.
베이스를 찾을 수 없으면 로컬은 `SKIPPED`로 통과하고 CI(`CI`/`GITHUB_ACTIONS`)는 실패한다.
분류 삭제/하향과 보존 삭제/단축은 버전 증가와 무관하게 거부한다. 소유자 승인 기록이 정의되어 있지 않아 우회 수단은 없다.
데이터 계약은 `contracts/<name>.json`에 둔다. 베이스의 `contracts/` 아래 `.json`(`apis/`, `intake/run-record.schema.json` 제외)은 하위 디렉터리까지 모두 비교하며, 작업 트리에서 이 게이트가 읽지 않는 위치의 `.json`은 실패한다.

릴리스 증적 번들의 `contracts.json`(#78)은 릴리스 커밋의 모든 계약 파일(경로, 종류, id, 버전, SHA-256)을 나열한다.
승인·시험 여부는 주장하지 않는다. `contracts/`에는 계약, `observed-*.json`, `README.md`만 둘 수 있고 다른 파일이나
심볼릭 링크는 `make validate`의 번들 드라이런이 실패시킨다(자세한 내용은 [개발 문서](../docs/development-ko.md)).

계약 변경은 버전을 올리고 Git/PR 리뷰에 근거를 남긴다. 스키마 변경의 버전 증가는 위 베이스 호환성
검사가 강제하지만 승인 자체는 강제하지 않는다. DDL과 계약을 동시에 변경하면 DDL 드리프트 검사는
통과할 수 있다(호환성 검사가 버전 증가를 요구한다). 라이브 발행 차단 증거, 품질/SLA 실행, 카탈로그/리니지 가시성,
AsyncAPI 참조, 유효/만료일 및 승인 감사 강제는 #91 후속 범위다. 런타임·권한·정책·이미지 버전은 변경하지 않는다.
