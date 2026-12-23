# Mock REST 응답 계약 드리프트 (#78)

이 디렉터리는 [소스 온보딩 제안서](../../../docs/source-onboarding-and-intake-ko.md)의
4.4절 중 오프라인 OpenAPI 문서 비교만 구현한 fixture다. HTTP 서버나 실제 커넥터는 없다.
`openapi.json`이 선언된 계약이고, `observed-*.json`은 제공자가 변경했다고 가정한
샘플 OpenAPI 문서다. 실제 HTTP 응답에서 스키마를 추론한 결과는 아니다.
stdlib만 사용하므로 제안서의 YAML 대신 JSON 표현을 사용한다.

```sh
python3 scripts/ci/check-api-contract-drift.py
python3 scripts/ci/check-api-contract-drift.py --declared contracts/apis/mock-rest/openapi.json --observed contracts/apis/mock-rest/observed-breaking.json
python3 tests/test_api_contract_drift.py
```

첫 명령은 선택 필드 `description` 추가를 `NON_BREAKING`으로 보고 종료 0,
두 번째는 `name` 삭제와 `id`의 integer → string 변경을 `BREAKING`으로 보고 종료 1이다.
입력 파일 누락·JSON 손상·미지원 스키마는 종료 2다. 보고서는 operation, 응답 상태,
미디어 타입, 중첩 필드 위치를 포함하며 정렬 순서가 고정된다.
`make validate`에서 기본 fixture 비교와 자체 테스트를 실행한다.

## 지원 범위와 판정 정책

- OpenAPI 3.0.x/3.1.x JSON의 경로별 HTTP operation과 응답 스키마를 비교한다.
  `info.title`, `info.version`, 고유 `operationId`, 비어 있지 않은 응답 정의가 필요하다.
- 명시적 `type`, 중첩 `properties`, `required`, 배열 `items`, 로컬
  `#/components/schemas/...` 참조를 지원한다. 3.0의 `nullable`과 3.1의 타입 배열을
  정규화한다. JSON 중복 키·누락 참조·순환 참조를 거부한다.
- 필드 삭제(선택 필드 포함), 타입 변경, 응답 필수 보장 해제, operation 삭제/ID 변경,
  응답 상태 추가/삭제, 미디어 타입 삭제는 파괴적 변경이다. 필드/operation/미디어 타입
  추가와 응답 필수 보장 추가는 비파괴적 변경이다. 이름 변경은 삭제+추가로 탐지한다.
  요청 스키마와는 호환성 방향이 다르므로 이 정책을 요청 검증에 사용하면 안 된다.
- description/title/example/examples/default/deprecated는 비교에서 제외한다.
  `format`, `enum`, `additionalProperties`, 조합 스키마 등 그 밖의 응답 스키마 키워드는
  안전한 판정을 위해 입력 오류로 거부한다. 외부 참조, Path Item/Response 참조도 거부한다.
  이는 전체 OpenAPI 적합성 검증기가 아닌 명시한 응답 스키마 프로파일 검증기다.
  참조되지 않은 components, 요청, 파라미터, 인증, 헤더, 서버 설정은 검증/비교하지 않는다.
- `info.version`은 제공자 계약 버전이며 fixture의 `x-beluga-source`에 소스 revision,
  이슈, 사용 제한을 기록했다. 라이선스는 `info.license`에 있다. 이 메타데이터는
  fixture 설명용이며 검사기가 승인하거나 수집 메타데이터로 전파하지 않는다.

## 남은 범위와 변경 증거

이 fixture는 합성 데이터이며 외부 서비스 호출·인증·페이지네이션·클러스터 설정을
변경하지 않는다. 실제 payload 드리프트 검사, mock HTTP 서비스, 커넥터 생성,
Silver 타입 매핑, 계약 변경 승인 워크플로, 라이선스 제한 집행,
Bronze 격리와 메타데이터 보존은 #77/#78 후속 과제다.
(비 OpenAPI 계약 등록과 버전 상향 규칙은 아래 절에서 구현 범위로 다룬다.)

#29/#60 연결은 현재 이슈 참조, Git diff/커밋, `make validate` CI 로그와
`tests/test_api_contract_drift.py`의 재현 가능한 good/bad fixture 검사로 한정한다.
계약 변경자는 선언/관측 fixture와 기대 분류 테스트를 함께 검토에 제출해야 한다.
자동 기준 버전 선택이나 실제 소스 온보딩/릴리스 승인 워크플로는 구현하지 않았다.

## 비 OpenAPI 계약과 버전 상향 규칙 (#78)

OpenAPI 문서가 없는 API는 `contracts/apis/<source_id>/contract.json`에 수동 등록한 JSON Schema
계약으로 같은 검증기·같은 판정 정책을 쓴다. 합성 예시는 [`../mock-legacy/`](../mock-legacy/)다.

```json
{ "beluga-contract": "json-schema/v1",
  "info": {"title": "...", "version": "1.0.0"},
  "operations": {"<operationId>": {"responses": {"200": {"description": "...", "schema": {"$ref": "#/$defs/Record"}}}}},
  "$defs": {"Record": {"type": "object", "required": ["id"], "properties": {"id": {"type": "integer"}}}} }
```

- 등록 절차: 위 형식으로 파일을 만들고 `observed-*.json` 대응 fixture와 기대 판정을 PR에 함께 제출한다.
  스키마 키워드 프로파일은 OpenAPI 경로와 같고 참조는 `#/$defs/<Name>`만 허용한다.
  `info.version`은 엄격한 `MAJOR.MINOR.PATCH`다. 선언/관측 문서의 형식이 다르면 종료 2다.
- 버전 규칙: `--base-ref <ref>`(또는 `--base-file`, 환경 변수 `API_CONTRACT_BASE_REF`/`API_CONTRACT_BASE_FILE`)로
  이전 계약을 주면 BREAKING 변경에는 `info.version`이 반드시 올라야 하고(종료 1) 내려가는 것은 항상 실패다.
  비파괴적 변경은 상향 불필요(허용)다. 기준 ref에 없는 새 계약은 통과한다. 기준이 없으면 `VERSION: SKIPPED`,
  `--require-base`/`API_CONTRACT_REQUIRE_BASE=1`이면 기준 누락·해석 불가 ref·형식 불일치가 종료 2다.
  CI는 pull request에서 `API_CONTRACT_BASE_REF=origin/<base>`를 환경 변수로만 설정하고, Makefile은 `check-api-contract-drift.py --all`로 모든 `contracts/apis/<dir>/`를 검사한다(기준 ref를 명령줄에 보간하지 않는다). 디렉터리는 평면 구조이며 중첩 파일·인식되지 않는 JSON은 종료 2이고, 잘못된 선언 계약은 모두 경로와 함께 보고된다. 기준 ref에 없는 경로는 같은 `info.title`의 기준 계약, 경로가 사라졌거나 title이 트리에 없는 모든 기준 계약(분기점 기준)에 대해 버전 규칙을 적용하며(title 교환·미끼 우회 차단, 경로와 title을 둘 다 유지하는 경우는 남은 한계), 후계자가 아닌 비교는 `--allow-new-contract <기준 경로>=<새 경로>` 쌍으로만 확인한다([4.4.4절](../../../docs/source-onboarding-and-intake-ko.md)).
- 삭제: 기준 ref가 있으면 분기점의 계약 파일이 사라졌는데 새 경로의 후계 계약(버전 규칙을 만족하거나 `--allow-new-contract` 쌍으로 수용)이 없는 변경은 실패한다(#91). 새 계약 하나는 삭제 하나만 잇는다. 삭제 승인 기록은 없다(4.4.4절).
- 소스 매니페스트의 선택 필드 `apiContract`(`contract`, `operationId`, `version`)는
  `scripts/ci/check-source-onboarding.py`가 계약 파일·operation ID·버전 일치를 검사한다.

여전히 열린 항목: 파괴적 변경 승인 워크플로, 생성형 계약 테스트, operation ID의 릴리스 증적 번들 연결(계약 버전은 번들의 `contracts.json`에 나열된다).
