# ADR-0015: Manager 카탈로그의 거버넌스 정보와 데이터 검사 결과

[English](0015-manager-catalog-governance-and-quality.md) | 한국어

- 상태: Accepted
- 날짜: 2026-12-25
- 소유자: dasomel (2026-12-25 소유자 결정: 둘 다 Manager에 표시하고, 읽기 권한 하나를 허용)

## 배경

배포된 Manager 카탈로그는 이름만 읽는다([ADR-0010](0010-manager-lakekeeper-read-identity-ko.md) D-MCAT-6). 담당자,
민감도, 신선도 목표, 계보, 컬럼 설명은 `policies/data-standards.yaml`에 있고, dbt는 검사 결과를
`gold_shop.dbt_run_audit`에 저장한다([ADR-0007](0007-dbt-core-transformation-layer-ko.md)). OpenMetadata는 32 GB
프로필의 메모리 부족으로 꺼져 있다.

## 결정

### D-DQC-1: 선언 정보는 빌드 시점에 투영한다

레지스트리를 Manager API 이미지에 컴파일해 넣고 `basis: "declared"`인 `governance`로 돌려준다. 인증된 모든 Manager
사용자가 PII 테이블의 컬럼 이름과 설명까지 본다. 행 값은 없으며 원본 파일은 이미 공개 저장소에 있다. 라이브 카탈로그
메타데이터에는 D-MCAT-6이 그대로 적용된다.
비용: 레지스트리 변경은 이미지를 빌드해야 보인다. 탈출구: 레지스트리를 런타임에 읽는 리더.

### D-DQC-2: 검사 결과는 전용 읽기 계정을 쓴다

전용 서비스 계정이 `gold_shop.dbt_run_audit`만 읽는다. 쿼리 이력 계정
([ADR-0012](0012-manager-trino-query-history-identity-ko.md))은 계속 권한이 없으므로, 한쪽 자격 증명이 새도 다른 쪽 권한이
넓어지지 않는다. 이 테이블에는 검사 이름, 상태, 건수만 있고 행 값은 없다. 이를 지원하는 Manager 이미지가 고정되기 전까지
차트 토글은 기본으로 꺼 둔다.
비용: 클라이언트, LDAP 사용자, 그룹이 하나씩 는다. 탈출구: 토글을 끈 뒤 계정을 폐기한다.

### D-DQC-3: "통과"에는 증거가 필요하다

dbt 프로젝트에서 기대되는 검사가 모두 최신 실행에 있고, 모두 통과했고, 실행이 충분히 최근일 때만 `pass`다. 그 외에는
`fail`이거나 이유가 붙은 `unknown`이다. Trino에 닿지 못하면 `unknown`이며 카탈로그 화면은 실패하지 않는다.
비용: dbt 검사를 추가하면 dbt와 Manager 이미지가 모두 반영될 때까지 `unknown`으로 보인다. 탈출구: 의도적으로 두지 않는다.

## 결과

검색, 용어집, 공유 신청은 OpenMetadata가 여전히 선택지다(#81, #85는 열어 둔다). 담당자와 민감도의 원천은 계속 Git이고
Manager는 보여 주기만 한다.
