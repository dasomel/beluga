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
분류 삭제/하향과 보존 삭제/단축은 버전 증가와 무관하게 거부한다. 예외는 아래 승인 기록이 있는 `pii` -> `internal` 하향과 일 단위 보존 단축뿐이다.
데이터 계약은 `contracts/<name>.json`에 둔다. 베이스의 `contracts/` 아래 `.json`(`apis/`, `intake/run-record.schema.json` 제외)은 하위 디렉터리까지 모두 비교하며, 작업 트리에서 이 게이트가 읽지 않는 위치의 `.json`은 실패한다.

릴리스 증적 번들의 `contracts.json`(#78)은 릴리스 커밋의 모든 계약 파일(경로, 종류, id, 버전, SHA-256)을 나열한다.
승인·시험 여부는 주장하지 않는다. `contracts/`에는 계약, `observed-*.json`, `README.md`만 둘 수 있고 다른 파일이나
심볼릭 링크는 `make validate`의 번들 드라이런이 실패시킨다(자세한 내용은 [개발 문서](../docs/development-ko.md)).

## 정책 약화 승인 기록

승인은 [`policies/contract-approvals.json`](../policies/contract-approvals.json)에, 그 약화를 담은 **같은 PR**에서 기록을 목록 끝에 추가한다.
기록 하나는 변경 하나에만 묶인다. 아래는 형식 예시이며 실제 승인이 아니다.

```json
{"schema": "beluga-contract-approvals/v1", "approvals": [
  {"contract": "contracts/<name>.json", "contractId": "<ODCS id>", "field": "column-classification",
   "column": "<column>", "from": "pii", "to": "internal",
   "approver": "<GitHub login>", "reason": "<사유>", "date": "YYYY-MM-DD"}
]}
```

- `field`: `column-classification`(`column` 필수), `table-classification`(제품 분류, `column` 없음), `retention`(`column` 없음, `from`/`to`는 정수 일수).
  마지막 `pii` 컬럼을 낮추면 컬럼과 테이블, 두 기록이 필요하다.
- 승인 가능한 것은 `pii` -> `internal`과 일 단위 보존 단축뿐이다. 분류/보존 삭제, 비교 불가, 알 수 없는 분류, 이름 변경 의심, `id`나 registry 대상이 바뀐 계약은 거부된다.
- 베이스보다 **새로 추가된** 기록만 효력이 있다. 베이스에 있는 기록은 감사 이력이며 같은 변경이 다시 생겨도 승인하지 않는다(새 기록이 필요하다).
  기존 기록의 수정, 삭제, 재정렬, 완전히 같은 기록의 반복은 실패한다(append-only). 뒤처진 브랜치는 베이스를 병합/리베이스해야 한다.
- 실제 변경과 일치하지 않는 새 기록, 같은 변경에 대한 새 기록 두 개, 누락/미지/중복 키, 빈 사유, 잘못된 날짜나 미래 날짜(UTC 기준), 이메일 주소, 심볼릭 링크는 실패한다. 이 게이트가 읽는 JSON(계약, 승인 파일)은 배열/객체 중첩이 32단계를 넘으면 실패한다.
- `reason`은 글자나 숫자가 10자 이상이어야 한다(문장 부호, 공백, 보이지 않는 문자는 세지 않는다). `date`는 2026-01-01 이후, UTC 오늘 이전이다.
- 승인한 변경을 되돌릴 때는 **기록을 남긴다**. 단순 `git revert`는 기록까지 지워 실패한다. `git revert -n <커밋>` 뒤
  `git checkout HEAD -- policies/contract-approvals.json`으로 파일을 복원하고, 계약 `version`은 낮추지 않는다.
- main에 승인 기록이 추가된 뒤에는 그 기록이 없는 이전 릴리스 태그의 검증 재실행이 실패한다. 대신 할 일은 [RELEASING-ko.md](../RELEASING-ko.md) 참고.
- `approver`는 GitHub 로그인이며 형식만 검사한다. 저장소에는 CODEOWNERS가 없고 계약 `owner`는 팀 이름일 수 있어 목록 대조는 하지 않는다.
  **이 기록은 절차적 통제이지 신원 증명이 아니다.** 승인자가 실제로 승인했는지는 PR 리뷰가 확인한다.
- 적용된 승인은 출력과 호환성 보고서의 `approvedPolicyChanges`에 기록 경로(`...#/approvals/<n>`)로 표시된다.

계약 변경은 버전을 올리고 Git/PR 리뷰에 근거를 남긴다. 스키마 변경의 버전 증가는 위 베이스 호환성
검사가 강제하지만 승인 자체는 강제하지 않는다. DDL과 계약을 동시에 변경하면 DDL 드리프트 검사는
통과할 수 있다(호환성 검사가 버전 증가를 요구한다). 라이브 발행 차단 증거, 품질/SLA 실행, 카탈로그/리니지 가시성,
AsyncAPI 참조, 유효/만료일 및 승인 감사 강제는 #91 후속 범위다. 런타임·권한·정책·이미지 버전은 변경하지 않는다.
