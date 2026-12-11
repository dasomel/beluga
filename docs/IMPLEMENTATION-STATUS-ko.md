# 구현 상태

Last verified: 2026-09-14 against `main`; 관측성, Manager, dbt, evidence 경로 항목은 2026-12-11에 `main` `a808cfc` 기준으로 재확인했다(정적 코드 읽기, 라이브 실행 없음)

이 문서는 default branch에 실제 구현된 capability를 기록하며 production-readiness 선언이나 roadmap이 아닙니다.

## 구현됨

- Vagrant 기반 4 VM k3s 환경과 ArgoCD GitOps bootstrap.
- Kafka/KRaft + Debezium CDC, Flink, Iceberg/Lakekeeper, SeaweedFS S3, Trino, Superset, Airflow, CloudNativePG, Keycloak/OpenLDAP, OPA/OpenFGA, VictoriaMetrics/Grafana observability와 vmalert·Alertmanager alerting([ADR-0011](adr/0011-alerting-vmalert-alertmanager-ko.md))으로 구성된 data platform.
- APISIX service gateway 및 internal TLS/identity boundary.
- `dbt/`의 dbt Core transformation layer([ADR-0007](adr/0007-dbt-core-transformation-layer-ko.md)).
- 2026-10-15부터 `manager/`에 있는 Beluga Manager(policy compiler, Domain API, 웹 콘솔, [ADR-0005](adr/0005-consolidate-beluga-manager-into-monorepo-ko.md)); `beluga-platform` 차트가 배포하며 자체 상태는 [manager/docs/IMPLEMENTATION-STATUS-ko.md](../manager/docs/IMPLEMENTATION-STATUS-ko.md)에 있다.
- Clickstream/CDC 중심 end-to-end 검증 자산과 `tests/`의 real-state verification script.
- Code-owned diagnostic tool, risk class, isolated kubeconfig, canonical invocation digest, mutation/egress/privileged 요청의 deny-before-executor, bounded evidence를 갖춘 read-only Operations Agent security PoC.
- Operations Agent contract를 지속 검증하는 permanent CI.

## 부분적 / experimental

- Beluga는 personal/learning-scale project이며 production-ready를 주장하지 않습니다.
- Operations Agent는 현재 제한된 read-only diagnostic profile입니다. Role-specific inspector, Agent Graph, live incident RCA 평가, production-value 측정은 후속 범위입니다.
- 일부 resource-heavy component와 동작은 host memory profile 및 실제 cluster에 의존합니다.

## 주장하지 않음

- Autonomous data mutation, privileged remediation, unrestricted external-egress agent execution은 활성화되어 있지 않습니다.
- Render/static test 성공만으로 live data platform 동작을 증명했다고 취급하지 않습니다.

## Evidence

- `README.md`
- `VERSIONS.md`
- `scripts/`
- `gitops/`
- `tests/`
- `manager/`
- `agents/operations-agent.md`, `scripts/agent/operations_agent.py`, `configs/operations-agent-policy.json`, `tests/13-operations-agent-security.py`
- `.github/workflows/operations-agent-security.yml`
- PR #118 (`eee97cf7d5574735fbbc7824f86eda39e3ed07ff`)
