English | [한국어](README-ko.md) · [Architecture / 아키텍처](docs/architecture-ko.md) · [API Reference / API 레퍼런스](docs/api-reference-ko.md) · [Troubleshooting / 트러블슈팅](docs/troubleshooting-ko.md)

# Beluga Manager

> Beluga Data Platform을 위한 통합 Control Plane

> Beluga Manager는 [beluga](https://github.com/dasomel/beluga/blob/main/README-ko.md) 모노레포의 `manager/` 디렉터리에 있습니다(기존 `dasomel/beluga-manager` 저장소에서 통합, [ADR-0005](https://github.com/dasomel/beluga/blob/main/docs/adr/0005-consolidate-beluga-manager-into-monorepo-ko.md) 참고). 이 문서의 모든 명령은 `manager/`에서 실행합니다(`cd manager && npm install`). 별도로 clone할 필요가 없습니다.

Beluga Manager는 Beluga Data Platform의 통합 진입점입니다. 개별 오픈소스 구성요소의 API를 통합하여 하나의 Domain Model, Control Plane, 사용자 경험을 제공합니다.

Beluga Manager는 **OSS 모음 Portal이 아닙니다.** Kafka, Flink, Iceberg, Trino, Airflow 등 각 구성요소가 자신의 리소스에 대한 authoritative source로 남고, Manager는 각 API를 연계하여 Pipeline, Data Asset, Service, Operations와 같은 Beluga 플랫폼 개념으로 통합합니다.

## 왜 Beluga Manager인가?

Kafka, Flink, Iceberg, Trino, Airflow 같은 OSS는 각각 훌륭한 기능과 전문 UI/API를 제공합니다. 문제는 하나의 Data Platform을 실제로 운영할 때 발생하는 **서비스 사이의 연결과 운영 맥락**입니다.

Beluga Manager는 다음 질문에 하나의 화면과 Domain으로 답하는 것을 목표로 합니다.

- 어떤 Pipeline이 어떤 Kafka Topic, Flink Job, Iceberg Table과 연결되어 있는가?
- 특정 Data Asset은 어느 Catalog/Schema/Table에 있고 어떤 Query Context를 가지는가?
- 플랫폼을 구성하는 서비스가 정상인지, 어떤 Capability를 제공하는가?
- 하나의 장애가 어떤 Service/Job/Data Asset에 영향을 주는가?

즉, 개별 OSS UI를 다시 만드는 것이 아니라 **OSS API를 조합해 하나의 Data Platform 경험을 제공**합니다.

## 아키텍처

```text
                        Beluga Manager
                              │
                  Unified Domain / API
                              │
       ┌──────────────┬───────┼────────┬──────────────┐
       ↓              ↓       ↓        ↓              ↓
    Kafka           Flink   Iceberg   Trino         Airflow
      API             API      API      API            API
       └──────────────┴───────┴────────┴──────────────┘
                              │
                    Beluga Data Platform
```

Manager는 각 OSS의 UI나 데이터를 무분별하게 복제하지 않고 authoritative API를 조합합니다. 필요한 관계 정보는 Discovery/Correlation 계층에서 연결하고, 성능을 위한 Cache와 최소한의 Correlation Index만 사용합니다.

## 핵심 Domain

### Pipeline

서로 다른 서비스의 리소스를 하나의 데이터 흐름으로 표현합니다.

```text
Source / CDC
    ↓
Kafka Topic
    ↓
Flink Job
    ↓
Iceberg Table
    ↓
Trino / Query
```

Pipeline Domain은 각 OSS의 관계를 correlation하여 하나의 운영 단위로 제공합니다.

### Data Asset

Iceberg와 Trino의 metadata를 기반으로 Catalog, Schema, Table, Column, Partition, Location, Query Context 등을 하나의 Data Asset으로 제공합니다.

### Service

Kafka, Flink, Iceberg, Trino, Airflow 등의 서비스를 단순 설치 목록이 아니라 Streaming, Processing, Lakehouse, Query, Orchestration 등의 Platform Capability로 표현합니다.

### Operations

Resource, Event, Health, Log, Dependency 등의 운영 정보를 통합하여 문제 발생 시 여러 OSS UI를 순차적으로 확인하지 않고 원인과 영향을 탐색할 수 있도록 합니다.

## 통합 원칙

- 각 OSS의 authoritative API를 사용합니다.
- OSS API 모델을 그대로 Frontend에 노출하지 않고 Beluga Domain Model로 변환합니다.
- Resource 이름, identifier, topic, table, job, namespace 등 실제 값은 번역하지 않습니다.
- Backend API는 locale-neutral로 유지합니다.
- 추정된 correlation과 authoritative 관계를 구분합니다.
- OSS API 장애나 stale cache 상태를 명확히 표현합니다.
- 특정 OSS 버전에 과도하게 결합되지 않도록 Adapter와 Capability 모델을 사용합니다.
- 전문 기능이 필요한 경우 원래 OSS UI/API로 context를 유지한 채 이동할 수 있습니다.

## 다국어

Beluga Manager는 MVP부터 다국어를 기본 지원합니다.

- `en-US` — English
- `ko-KR` — 한국어
- 브라우저 언어 자동 감지
- 사용자가 직접 언어 선택
- 선택 언어 유지
- locale-neutral API
- 날짜/시간/숫자 locale 처리

## 초기 MVP

첫 번째 Vertical Slice는 다음 경로입니다.

```text
Kafka → Flink → Iceberg → Trino
```

초기 구현 범위:

- Unified Service API
- Service discovery
- Cross-service correlation
- Pipeline Domain API
- Pipeline topology view
- Service health/status
- stale/degraded 상태 표현
- 실패 resource에 대한 event/log drill-down

초기 단계에서는 광범위한 mutation 기능을 넣지 않고 **read-only 통합 경험을 먼저 검증**합니다.

## 현재 상태

🏗️ **read-first 컨트롤 플레인 구현됨; 라이브 업스트림 연동은 부분적.** 2026-10-15부터 Manager는 beluga 모노레포의 `manager/`에 있으며(beluga ADR-0005, 모노레포 루트의 `docs/adr/0005-consolidate-beluga-manager-into-monorepo-ko.md`), `beluga-platform` 차트가 배포한다(`manager-domain-api`, `manager-web`, 호스트 `manager.<baseDomain>`). 기능별 증거는 [docs/IMPLEMENTATION-STATUS-ko.md](docs/IMPLEMENTATION-STATUS-ko.md)를 본다.

```text
Policy 선언 → compiler (`packages/policy-compiler`)                        구현됨
   ↓
Unified Domain API (`packages/domain-api`, Hono + OpenAPI, OIDC bearer)   구현됨
   ↓
Discovery / Correlation (규칙 기반 declared-label / name-convention)        부분
   ↓
Kafka → Flink → Iceberg → Trino Vertical Slice                            부분: opt-in Flink, Lakekeeper,
                                                                           Trino query-history adapter;
                                                                           Kafka adapter 없음
   ↓
Data Asset / Query / Operations / Alerts / SSO 화면 (`packages/web`)        구현됨 (read-first)
```

Domain API의 업스트림 adapter는 opt-in이며 기본값은 꺼짐이다(켜지 않으면 로컬 fixture를 제공한다). `beluga-platform` 차트는 Flink adapter를 켜고, 차트 값에 따라 Lakekeeper·Trino adapter를 켠다. 콘솔의 유일한 쓰기 경로는 Git PR로 제출되는 SSO 변경 요청([ADR-0009](docs/adr/0009-sso-change-requests-via-git-pr-ko.md))이며, `POST /api/v1/alerts/alertmanager`는 Alertmanager webhook을 받는다.

### Policy Compiler

Beluga Data Platform의 policy compiler를 위한 TypeScript 프로젝트입니다. YAML policy 선언을 Keycloak, Rego, PostgreSQL DDL 산출물로 컴파일하며, [Integration Model](#integration-model)에서 언급한 Beluga-owned metadata / 인가(authorization) 계층에 해당합니다.

```bash
npm install
```

```bash
npm run dev           # Beluga Manager 웹 콘솔 개발 서버 실행 (Vite)
npm run build         # 프로덕션 SPA 번들 빌드
npm test              # 테스트 1회 실행
npm run test:watch    # watch 모드로 테스트 실행
npm run typecheck     # 타입 체크만 실행
npm run policyctl     # policy compiler CLI 실행
```

프로젝트 구조:

- `packages/policy-compiler/` - policy compiler (`src/`, CLI는 `bin/`, `tests/`)
- `packages/domain-api/` - Domain API (Hono)
- `packages/web/` - 웹 콘솔 (React + Vite)
- `tests/` - 저장소 수준 테스트

## 문서

- [English README](README.md)
- [Architecture / 아키텍처](docs/architecture-ko.md)
- [Development Guide / 개발 가이드](docs/development-ko.md)
- [API Reference / API 레퍼런스](docs/api-reference-ko.md)
- [Troubleshooting / 트러블슈팅](docs/troubleshooting-ko.md)
- [Contributing / 기여 가이드](CONTRIBUTING-ko.md)
- [Security / 보안 정책](SECURITY-ko.md)

## License

Apache License 2.0. See [LICENSE](LICENSE).
