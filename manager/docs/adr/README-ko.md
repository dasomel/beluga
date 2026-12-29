# 아키텍처 결정 기록 (ADR)

> 2026-10-15: 이 디렉터리에서 번호만 쓴 `#N` 이슈는 기존 beluga-manager 번호이며 beluga #239-#260으로 이전되었습니다(#4는 현재 #241, #23 #248, #24 #249, #25 #250, #29 #251; [매핑](https://github.com/dasomel/beluga/issues/239#issuecomment-6186301298) 참고).

이슈 #4(기술스택/아키텍처 tracking)를 위한 인덱스. 정합성 확인: 아래 ADR-0001~0003은 ADR-0002·ADR-0003을
작성하며 서로 교차 검토했고 충돌은 발견되지 않았다 — ADR-0002의 npm workspace/TypeScript 결정은
ADR-0001의 프론트엔드 선택을 전제로 하고, ADR-0003의 컴포넌트 구성 전체가 ADR-0001의 React 선택을
전제로 한다.

| ADR | 제목 | 상태 | 결정일 |
|---|---|---|---|
| [0001](0001-frontend-technology-ko.md) | 프론트엔드 기술 선정 | 승인됨 — React + TypeScript + Vite, 정적 SPA | 2026-09-21 (2026-09-19 배포된 구현으로부터 소급 기록) |
| [0002](0002-backend-api-technology-ko.md) | 백엔드/API 기술 선정 | 승인됨 — TypeScript/Node.js, npm workspace, Hono + `@hono/zod-openapi` | 2026-09-21 |
| [0003](0003-ui-design-system-ko.md) | UI 디자인 시스템 & 컴포넌트 전략 | 승인됨 — shadcn/ui(Radix+Tailwind, vendored), WCAG 2.2 AA 목표 | 2026-09-21 |
| [0004](0004-hierarchical-data-asset-api-ko.md) | 계층적 Data Asset API — Catalog → Schema → Table → Column | 승인됨(방향) — Phase 1 구현됨(PR #120: 추가형 catalog/namespace/`parentId`, 기본은 flat 목록 유지); OPA 노드 필터링·`childCount`·실사용자 rollout은 아직 gate | 2026-09-24 |
| [0005](0005-deployment-gitops-integration-ko.md) | Beluga와의 배포 및 GitOps 통합 | beluga ADR-0005(모노레포 통합)로 대체됨; 원래 제안됨 — 설계 방향만 | 2026-10-01 |
| [0006](0006-safe-actions-ko.md) | 안전한 운영 조치(Safe Actions) — 제어된 운영 조치 모델 | 제안됨 — 설계 제안; 2단계 미리보기/실행 프레임워크; 인증·인가가 필수 선행 조건; Phase 1은 미리보기 전용, 첫 실행 조치는 Airflow DAG 트리거; Flink 조치는 보류 | 2026-10-07 |
| [0007](0007-observability-integration-ko.md) | 관측성 통합(Observability Integration) — 메트릭, 로그 및 이벤트 | 제안됨 — 설계 제안; 무저장 어댑터 모델, Grafana Explore 딥링크 우선, 성능 저하 상태 폴백 | 2026-10-07 |
| [0008](0008-gitops-argocd-integration-ko.md) | ArgoCD 기반 GitOps 통합 — 배포 및 동기화 가시성 모델 | 제안됨 — 설계 제안; 읽기 전용 ArgoCD 상태 어댑터(ArgoCD v3.5.0); 인증·인가 필수 선행 조건; 좁은 읽기 전용 계정; ADR-0005(패키징)를 보완 | 2026-10-07 |
| [0009](0009-sso-change-requests-via-git-pr-ko.md) | Git PR 기반 SSO 변경 요청 — 제어된 선언적 SSO 구성 편집 모델 | 롤아웃 ④까지 구현됨(ADR의 "Implementation summary" 참고); 소유자 측 ruleset은 아직 열려 있음 — 편집 가능 필드는 `allowedGroups`(flink, filer) 하나이며 APISIX가 소비; SPA PKCE + bearer JWT; 프로세스 내 `admins` 인가; GitHub App 기반 Git PR; ArgoCD 동기화 가시성 | 2026-10-17 |
| [0010](0010-domain-api-versioning-ko.md) | Domain API 버전 관리 | 승인됨 — breaking 변경은 `/api/v2`로; 새 enum 값은 호환; `make validate`의 OpenAPI 스냅샷 diff로 강제; `/api/v1` 지원 기간은 미정 | 2026-12-28 |

## ADR-0001~0003으로 아직 닫히지 않는 것

이슈 #4 자체의 완료 기준은 "세부 ADR 간 충돌이 없고, 최종 Architecture Diagram 및 ADR index가
문서화되는 것"이다 — 인덱스는 이 파일이고 충돌도 없지만, 이슈 #4는 아직 해결되지 않은 4개의
형제 tracking 이슈도 함께 나열한다: #23(Service Integration Adapter Model), #24(Observability
Integration), #25(Deployment & GitOps Integration; ADR-0005가 답을 제안했으나 Phase 2 전까지 열려 있음), #29(API Contract & Domain Model). 이들은 아직
열려 있다.

## 새 ADR 추가하기

0001-0003에서 이미 확립된 형식(Context, Decision Drivers, Considered Options, Decision Outcome,
Consequences, Open Questions)을 따르고, 이 저장소의 이중언어 문서 규약에 따라 영문과 `-ko` 파일을
함께 추가한다. 이 인덱스와 그 한국어 짝 파일에서 새 파일을 링크한다.
