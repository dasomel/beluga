# ADR-0010: Domain API 버전 관리 — breaking 변경은 /api/v2로

- **상태**: 승인됨
- **날짜**: 2026-12-28
- **이슈**: #251
- **관련**: [ADR-0002](0002-backend-api-technology-ko.md)(Domain API, Hono + `@hono/zod-openapi`), [ADR-0004](0004-hierarchical-data-asset-api-ko.md) D6(이후 변경에 대해 대체).
- **의사결정자**: dasomel

## 배경

Domain API에는 문서화된 버전 정책도, 이전 리비전과의 비교도 없었다. 어떤 테스트와 호출부도 읽지 않는 응답 필드는 제거해도 실패하는 검사가 없었다. ADR-0004 D6은 Data Asset API에 한해 `/api/v1`을 그 자리에서 바꾸는 것을 허용했다.

## 결정 기준

- `/api/v1` 소비자는 Manager 업그레이드 때문에 깨지면 안 된다.
- 규칙은 적어 두는 데서 그치지 않고 기계가 검사해야 한다.
- 추가 방식의 작업은 계속 쉬워야 한다.

## 검토한 선택지

- **A. `/api/v1`을 그 자리에서 변경**하고 API와 콘솔을 함께 배포한다(ADR-0004 D6).
- **B. breaking 변경은 `/api/v2`로** 보내고, 커밋한 OpenAPI 스냅샷의 diff로 강제한다.

## 결정

B안. 소유자가 2026-12-28에 결정한 것은 두 가지다.

1. breaking 변경은 `/api/v2`로 간다.
2. 새 enum 값은 호환 변경이다.

**이 ADR의 나머지 내용(규칙 표의 나머지 포함)은 모두 여기서 정한 기본값이며 소유자 결정이 아니다.**

이 ADR은 이후 변경에 대해 ADR-0004 D6의 "그 자리에서 변경" 허용을 대체한다. D6에 따라 이미 배포한 변경은 그대로 둔다.

### 소비자 규칙

- 소비자는 응답의 알 수 없는 enum 값을 견뎌야 한다.
- 필드 제거는 `/api/v2`에서만 한다. 그 전에는 `/api/v1`에서 `deprecated: true`로 표시한다.

### 동작 방식

- [`openapi.v1.json`](../../packages/domain-api/openapi.v1.json)은 `GET /api/v1/openapi.json`의 커밋된 스냅샷이다. `manager/`에서 `npm run generate:openapi`로 다시 만든다. 스냅샷이 오래되면 vitest 테스트가 실패한다.
- `scripts/ci/check-domain-api-compat.py`(저장소 루트, `make validate`에서 실행)는 `API_CONTRACT_BASE_REF`(비어 있으면 `origin/main`)의 분기점 스냅샷과 현재 스냅샷을 비교한다. `API_CONTRACT_REQUIRE_BASE=1`이면 기준 ref가 없을 때 실패한다. 종료 코드 1은 breaking 변경, 2는 비교 불가다(Git 오류 포함). Git이 기준에 스냅샷이 없음을 증명한 경우에만 최초 도입으로 본다. 기준 변수도 `origin/main`도 없는 실행은 비교를 하지 않으며 그렇게 알린다.
- 생성기의 출력 형태는 먼저 정규화한다. 주석 속성만 더하거나 참조한 스키마를 nullable로 표시하는 `allOf`가 실제 멤버 하나를 감싸면 그 멤버로 읽는다. `null`은 다른 타입·값과 따로 판정한다. 값이 하나인 `enum`(`z.literal`의 출력)은 `const`로 다룬다.
- 기준 시점에 있던 모든 경로를 검사한다. 스냅샷에 들어온 뒤의 `/api/v2` 경로도 포함한다. 새 경로는 자유다.
- 요청과 응답이 함께 쓰는 스키마는 두 방향의 규칙을 모두 만족해야 한다.

### Breaking 변경

| 위치 | Breaking |
|---|---|
| 공통 | 경로·메서드 제거; `operationId` 변경; security 요구사항 또는 security scheme 변경 |
| 응답 | 상태 코드·media type·속성 제거; required 속성을 optional로 변경; `type`·`format` 변경; `null` 새로 허용; `const` 또는 값이 하나인 `enum`의 변경; 기존 값이 하나도 남지 않은 `enum`; 새 `oneOf`/`anyOf` 분기(기존 스키마에 enum/`const` 값이 없던 곳의 enum/`const` 분기 포함); `enum` 키워드 제거; 제약이나 `pattern`의 제거·완화; `additionalProperties` 개방 |
| 요청(파라미터·본문) | 파라미터·본문 속성·media type·본문·`oneOf`/`anyOf` 분기 제거; 새 required 파라미터·속성·본문; optional을 required로 변경; `type`·`format` 변경; enum 값 제거; 새 `enum`/`const` 제한, `const` 또는 값이 하나인 `enum`의 변경; `null` 더 이상 불허; `minLength`, `maxLength`, `minimum`, `maximum`, `exclusiveMinimum`, `exclusiveMaximum`, `minItems`, `maxItems`, `pattern`, `additionalProperties` 제한의 추가·강화 |
| 그 밖의 키워드 | 값이 달라지면 `unrecognised schema change`로 보고한다(fail closed) |

### 호환 변경

| 위치 | 호환 |
|---|---|
| 공통 | 새 경로·메서드; `description`, `title`, `example`, `summary`, `tags`, `deprecated`, `info` 변경 |
| 응답 | 새 상태 코드·media type; 새 속성(optional 또는 required); 새 enum 값(기존 enum/`const` 값 옆의 새 `oneOf`/`anyOf` 분기 포함); 기존 값이 하나라도 남는 enum 값 제거; `oneOf`/`anyOf` 분기 제거; 제약 추가·강화 |
| 요청 | 새 optional 파라미터·속성; 새 media type; 새 enum 값이나 `oneOf`/`anyOf` 분기; required를 optional로 변경; 제약 완화·제거 |

검사기에는 예외 승인 옵션이 없다. 검사기가 거부한 변경은 `/api/v2`로 간다. 검사기의 판정이 틀렸다면 리뷰를 거쳐 검사기를 고쳐야 한다.

### 게이트가 볼 수 없는 것

- 스키마는 그대로인데 동작이나 의미가 바뀌는 경우(예: 단위, 정렬 순서, 기본 필터, 코드에서 하는 검증의 변경).
- OpenAPI 문서가 기술하지 않는 엔드포인트와 응답.
- 기준이 없는 실행: `main`에 push하면 스냅샷을 자기 자신과 비교하므로 게이트는 pull request에서 효과가 있다.

### 정해지지 않은 것

- `/api/v2`가 생긴 뒤 `/api/v1`을 얼마 동안 지원할지.
- `info.version`을 언제 올릴지.

## 결과

- 의도한 breaking 변경은 보안 강화나 계약의 버그 수정이라도 `/api/v2` 또는 리뷰를 거친 게이트 수정이 필요하다.
- 모든 API 변경이 리뷰에서 스냅샷 diff로 보인다.
- 남은 차이: 웹 콘솔은 아직 모든 곳에서 알 수 없는 값을 견디지 못한다. 알 수 없는 `HealthStatus`나 이벤트·경보 severity는 아이콘 컴포넌트를 찾지 못하며, 코드를 읽어 보면 렌더링이 깨지고 해당 화면을 감싸는 error boundary가 없다. 일부 라벨은 빈칸이 된다.

## 열린 질문

- `/api/v1` 지원 기간(위 참조).
