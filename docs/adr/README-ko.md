# 아키텍처 결정 기록 (ADR)

[English](README.md) | 한국어

이 디렉터리는
[OpenForge Decision Management Standard](https://github.com/dasomel/openforge/blob/main/docs/decision-management.md)에
따라 Beluga 프로젝트의 지속적이고 범부서적인 아키텍처 결정을 기록한다. 일상적인
운영 결함과 근본 원인은 여기가 아니라 [docs/mistakes-log.md](../mistakes-log.md)에
기록한다 — ADR은 "왜 이 지속적인 선택을 했는가"를 기록하고, 실수 로그는 "왜
깨졌고 어떻게 고쳤는가"를 기록한다.

## 인덱스

| ADR | 제목 | 상태 | 날짜 |
|---|---|---|---|
| [ADR-0001](0001-vagrant-k3s-gitops-platform-architecture-ko.md) | Vagrant + k3s + ArgoCD GitOps 플랫폼 아키텍처 | Accepted | 2026-08-09 |
| [ADR-0002](0002-bootstrap-time-random-credential-generation-ko.md) | 부트스트랩 시점 랜덤 자격증명 생성 | Accepted | 2026-08-10 |
| [ADR-0003](0003-beluga-data-platform-plane-ko.md) | Beluga는 데이터 플랫폼 플레인이다 | Accepted | 2026-10-02 |
| [ADR-0004](0004-duckdb-complementary-analytics-engine-ko.md) | DuckDB를 보완적 경량 분석 엔진으로 도입 | Accepted | 2026-10-07 |
| [ADR-0005](0005-consolidate-beluga-manager-into-monorepo-ko.md) | beluga-manager를 beluga 모노레포로 통합 | Accepted | 2026-10-15 |
| [ADR-0006](0006-gateway-sso-oidc-architecture-ko.md) | Keycloak 및 APISIX 게이트웨이 기반 통합 SSO/OIDC 아키텍처 | Accepted | 2026-10-16 |
| [ADR-0007](0007-dbt-core-transformation-layer-ko.md) | 거버넌스 SQL 변환 계층으로 dbt Core 도입 | Accepted | 2026-11-10 |
| [ADR-0008](0008-iceberg-maintenance-service-identity-ko.md) | Iceberg 유지보수 전용 서비스 신원 | Accepted | 2026-11-10 |
| [ADR-0010](0010-manager-lakekeeper-read-identity-ko.md) | Manager Lakekeeper 읽기 전용 신원 | Accepted | 2026-11-12 |
| [ADR-0011](0011-alerting-vmalert-alertmanager-ko.md) | 스토리지/CDC 경보용 vmalert와 Alertmanager | 수락 | 2026-11-13 |
| [ADR-0012](0012-manager-trino-query-history-identity-ko.md) | Manager Trino 쿼리 이력 신원 | Accepted | 2026-11-28 |
| [ADR-0013](0013-postgres-db-roles-epilogue-ownership-ko.md) | db-roles.sql 수기 Epilogue의 소유 경계 | Accepted | 2026-12-04 |
| [ADR-0014](0014-kubernetes-security-baseline-ko.md) | Kubernetes 보안 기준선: 네임스페이스별 정책, Cilium CRD, 단계적 적용 | Proposed | 2026-12-04 |
| [ADR-0015](0015-manager-catalog-governance-and-quality-ko.md) | Manager 카탈로그의 거버넌스 정보와 데이터 검사 결과 | 승인됨 | 2026-12-25 |
| [ADR-0016](0016-central-audit-log-store-ko.md) | 감사 로그 중앙 저장소(VictoriaLogs와 Fluent Bit) | 승인 | 2026-12-27 |
| [ADR-0017](0017-k3s-embedded-etcd-ko.md) | k3s 데이터스토어로 내장 etcd 사용 | 승인 | 2026-12-28 |

## 신규 ADR 추가 기준

표준에 따라, 변경이 아키텍처나 레이어 경계에 영향을 주거나, 신뢰/접근/시크릿/릴리스
경계를 바꾸거나, 의미 있는 트레이드오프가 있는 대안들 중 하나를 의도적으로
선택하는 경우 신규 ADR을 검토한다. 이미 승인된 결정으로 전부 결정되는 통상적인
구현 작업은 신규 ADR이 필요 없다.
