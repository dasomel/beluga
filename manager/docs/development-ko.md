# 개발 가이드

Frontend와 Backend 기술 선택은 아래에 연결한 ADR에 기록되어 있으며, 워크스페이스 구조 절은 현재 구현된 내용을 설명합니다.

## 현재 기반

- 사용자 문서를 English와 Korean 파일로 분리
- 아키텍처 문서
- GitHub Issue 중심 개발
- GitHub Actions CI 기반
- MVP부터 English/Korean i18n 지원
- `make verify`를 통한 저장소 소유 결정론적 검증

## 애플리케이션 구조

beluga 모노레포의 `manager/` 디렉터리는 `packages/` 아래의 npm workspace로 구성되어 있습니다.

```text
manager/
├── packages/
│   ├── web/              # Frontend (React 19 + Vite SPA)
│   ├── domain-api/       # Backend / Domain API (Hono + @hono/zod-openapi)
│   └── policy-compiler/  # Beluga 정책 컴파일러 및 policyctl CLI
├── docs/
│   └── adr/              # 아키텍처 결정 기록 (ADR)
└── (CI: 모노레포 루트의 ../.github/workflows/manager-ci.yml, manager-images.yml)
```

### 워크스페이스 패키지

- `packages/web` (`@beluga-manager/web`): Vite와 Tailwind CSS 기반의 React 19 싱글 페이지 애플리케이션(SPA)입니다. Overview, Services, Pipelines, Data Assets, Operations, Policy 뷰로 구성된 Beluga Manager 웹 콘솔을 제공합니다. 기술 선택은 [ADR-0001](adr/0001-frontend-technology-ko.md) 및 [ADR-0003](adr/0003-ui-design-system-ko.md)을 따릅니다.
- `packages/domain-api` (`@beluga-manager/domain-api`): Node.js 및 Hono 기반의 백엔드 Domain API 서비스로, `@hono/zod-openapi`를 사용하여 REST 엔드포인트와 스키마 정의를 제공합니다. 로컬 fixture 기반의 도메인 리소스(서비스, 파이프라인, 데이터 자산, 이벤트)를 제공하고, 공유 도메인 스키마 정의(`./schema`)를 내보내며, System-1 의사결정 제공자 경계(`src/decision/`)를 포함합니다. 기술 선택은 [ADR-0002](adr/0002-backend-api-technology-ko.md)를 따릅니다.
- `packages/policy-compiler` (`@beluga-manager/policy-compiler`): 정책 선언 컴파일러 및 `policyctl` CLI입니다. Zod를 통해 Beluga 플랫폼 YAML 정책 선언을 검증하고 Keycloak 설정, Trino OPA Rego 정책, PostgreSQL DDL/role 아티팩트로 컴파일하며, 정책 drift를 검사합니다.

아키텍처 및 기술 결정 사항은 [아키텍처 결정 기록 (ADR)](adr/README-ko.md) ([ADR-0001](adr/0001-frontend-technology-ko.md), [ADR-0002](adr/0002-backend-api-technology-ko.md), [ADR-0003](adr/0003-ui-design-system-ko.md))에 기록되어 있습니다.

## 로컬 개발

Node.js 22 이상을 사용하고 `manager/` 디렉터리(npm workspace 루트, beluga 저장소 루트에서 `cd manager`)에서 워크스페이스 의존성을 설치합니다.

```bash
npm install
```

별도 터미널 두 개에서 각각 `manager/`를 기준으로 Frontend와 Domain API를 실행합니다.

```bash
# 터미널 1: Vite Frontend — http://localhost:5180
npm run dev

# 터미널 2: Domain API — http://localhost:8787 (tsx watch)
npm run dev:api
```

한 터미널에서 둘 다 실행하려면 `npm run dev:all`(`scripts/dev-all.mjs`, 추가 의존성 없음)을 사용합니다. `dev:all`은 항상 고정 포트 5180/8787(CORS와 `config.json`이 요구)을 사용하며 자식 프로세스 환경에서 `PORT`를 제거하므로 `PORT` 재정의는 무시됩니다. Ctrl-C/SIGTERM은 두 프로세스 트리를 모두 종료합니다. 자식 프로세스가 스스로 종료하면 다른 쪽도 중지하고 0이 아닌 코드로 종료하지만, `tsx watch`는 API가 크래시해도(예: `EADDRINUSE`) 종료하지 않고 파일 변경을 기다렸다 재시작하므로 API 크래시 후에도 `dev:all`은 계속 실행됩니다.

**D-MDEV-1: `dev:api`는 인증을 끈 채 실행됩니다.** `AUTH_MODE`가 없으면 `oidc`로 간주되어 `OIDC_ISSUER`가 필요하므로, 단순 `tsx watch`는 로컬에서 시작되지 않습니다. 그래서 루트 `dev:api` 스크립트가 `NODE_ENV=development AUTH_MODE=disabled LISTEN_HOST=127.0.0.1`을 설정합니다(셸 환경 변수 접두사, macOS/Linux, cross-env 없음). 개발 전용이며 loopback 전용입니다. 선택적 `LISTEN_HOST` 환경 변수(기본값은 그대로 모든 인터페이스, 컨테이너와 동일)를 `127.0.0.1`로 설정해 인증 없는 API가 LAN에서 접근되지 않게 합니다. Vite dev 서버도 loopback 전용입니다(`host: 'localhost'`, D-MDEV-3). 의도적으로 노출하려면 `npm run dev -- --host`를 씁니다. `start`와 `start:dist`는 그대로이고, `NODE_ENV=production`에서는 여전히 `AUTH_MODE=disabled`를 거부합니다. 우회 방법: `AUTH_MODE=oidc`와 `OIDC_ISSUER`를 직접 지정해 `npm run dev --workspace=packages/domain-api`를 실행합니다.

`http://localhost:5180`에 접속합니다. Frontend는 `packages/web/public/config.json`의
`apiBaseUrl`을 읽으며 기본값은 `http://localhost:8787`입니다. API의 현재 CORS 설정은
Frontend 출처 `http://localhost:5180`을 허용하므로 이 호스트명을 사용하고 5180 포트를
비워 두어야 합니다. 두 서버 모두 `PORT`로 포트를 변경할 수 있지만, API 포트를 바꾸면
`apiBaseUrl`도 수정해야 하며 Frontend 출처를 바꾸면 API의 CORS 설정도 수정해야 합니다.

Domain API는 `packages/domain-api/src/stub-data/`의 서비스, 파이프라인, 데이터 자산,
이벤트 및 Kubernetes 리소스 fixture를 제공합니다. 이 fixture 기반 UI/API 개발에는 실행 중인 Beluga 플랫폼이나
Docker/Podman 서비스가 필요하지 않습니다. 이 데이터로 실제 upstream discovery나
correlation을 검증할 수는 없습니다. API 문서는 `http://localhost:8787/api/v1/docs`에서
확인할 수 있습니다.

**D-MDEV-2: mock/실제 경계가 런타임에 드러납니다.** `GET /api/v1/health`는 시작 시 실제로 연결된 어댑터를 기준으로 `components.flink`, `components.lakekeeper`(`stub` | `live`)와 `components.trinoQueryHistory`(`disabled` | `live`), `components.fixtures`(이벤트, 리소스, decisions, policies, Flink 외 서비스, 현재 항상 `stub`)를 보고합니다(기본값은 모두 stub/disabled). 어느 컴포넌트든 `stub`인 동안 웹 헤더에 "픽스처 데이터" 배지가 표시되어 fixture가 실제 상태로 오인되지 않습니다. [API 레퍼런스](api-reference-ko.md)를 참조하세요.

Operations에서 이벤트 타임라인, Kubernetes 리소스 목록, Decisions (System-1) 권고를 전환할 수 있습니다. Decisions는 `/api/v1/decisions`의 고정 telemetry fixture projection을 사용합니다. 확신도는 advisory/uncalibrated로 표시되며 자동 조치는 실행하지 않습니다. ABSTAIN 항목에는 locale-neutral abstain code의 현지화된 설명이 표시됩니다. 리소스 행은
관련 이벤트, 서비스, 파이프라인으로 이동합니다. 리소스를 참조하는 이벤트에는 해당 리소스가
강조 표시된 목록으로 이동하는 pill이 표시됩니다. 리소스의 `logsUrl`이 있을 때만 새 탭에서
로그를 열며, 관측성 endpoint가 설정되지 않아 fixture에서는 null입니다. Manager는 로그를
저장하지 않습니다. fixture는 실제 Kubernetes discovery를 수행하지 않습니다.

## 컨테이너 기반 로컬 스택 (Docker / Podman)

`compose.yaml`은 기존 `packages/*/Dockerfile` 이미지로 Domain API와 웹 콘솔을 컨테이너로 실행합니다.
Beluga 플랫폼, 자격 증명, 시크릿이 필요하지 않습니다.

```bash
make dev-up      # 이미지 빌드, 시작, 두 헬스체크 통과까지 대기
make dev-down    # 컨테이너와 네트워크 중지 및 제거

# Podman: make dev-up COMPOSE="podman compose"   (v2 compose provider; macOS Podman 6.1.4로 검증)
```

| 서비스 | URL (호스트, 루프백 전용) | 헬스체크 |
|--------|---------------------------|----------|
| web (nginx, uid 101) | `http://localhost:5180` | `GET /` |
| domain-api (node, uid 1000) | `http://localhost:8787` (`/api/v1/health`, `/api/v1/docs`) | `GET /api/v1/health` |

- **포트 고정**: 웹 번들은 `apiBaseUrl: http://localhost:8787`을 포함하고 API의 CORS는
  `http://localhost:5180`만 허용하므로 호스트 포트는 5180과 8787이어야 합니다(미리 비워 두세요).
- **지원 형태**: `docker compose`와 `podman compose`(v2 provider)만 지원합니다. `up --wait`가 필요하므로 `podman-compose`는 지원하지 않습니다. 2026-10-29 macOS의 Podman 6.1.4(applehv machine, docker-compose v5.6.1 provider)로 `upstreams` 프로필까지 검증했습니다. Linux Podman은 미검증입니다. Podman pull이 "incorrect username or password"로 실패하면 docker-compose provider가 낡은 Docker Desktop 자격 증명을 넘기는 것이므로, 베이스 이미지를 먼저 `podman pull`합니다.
- **특권 포트**: nginx는 `cap_drop: ALL` 상태의 uid 101로 `:80`에 바인딩하며 compose가 네임스페이스 sysctl `net.ipv4.ip_unprivileged_port_start=0`을 설정합니다(Docker는 이미 기본값이 0이고, Podman은 1024를 유지해 bind가 EACCES로 실패합니다).
- **개발 환경 인증**: compose는 `NODE_ENV=development`와 `AUTH_MODE=disabled`를 명시합니다(`AUTH_MODE` 미설정은 `oidc`이며 `production`은 `disabled`를 거부). 로컬 스택은 인증 없이 동작하므로 loopback 밖으로 노출하지 마십시오.
- **클러스터 인증**: `AUTH_MODE=oidc`, `OIDC_ISSUER`, 선택적 `OIDC_AUDIENCE`, `SSO_SOURCE=github`, 그리고 내부 CA 번들(마운트한 파일)을 가리키는 `NODE_EXTRA_CA_CERTS`가 필요합니다. JWKS와 GitHub 호출이 Node 신뢰 저장소로 TLS를 검증하기 때문입니다. [API 레퍼런스](api-reference-ko.md#인증과-sso-소스-d-msso-6-d-msso-12) 참조.
- **환경 변수**: API의 `PORT`, 인증·SSO 소스 설정, 그리고 기본 비활성인 선택적 upstream adapter 설정을 읽습니다: `BELUGA_FLINK_*`(Flink), `BELUGA_TRINO_*`(쿼리 이력; bearer 토큰과 `BELUGA_TRINO_HISTORY_ACK` 필요), `BELUGA_LAKEKEEPER_*`(카탈로그; bearer 토큰과 `BELUGA_LAKEKEEPER_WAREHOUSES` 필요), `BELUGA_DBT_QUALITY_*`(dbt 검사 결과; 카탈로그와 토큰 소스 필요), 공통 `BELUGA_UPSTREAM_*`. 의미, 기본값, fail-fast 규칙은 [API 레퍼런스](api-reference-ko.md)를 참조하세요. 기본 스택은 이 중 아무것도 설정하지 않으며 시크릿이나 `.env` 파일도 없습니다. 아래 선택적 가짜 upstream 구성은 더미 토큰(`dev-dummy-token`, 시크릿 아님)을 compose 환경 변수로 전달합니다.
- **보안 설정**: 두 컨테이너 모두 non-root, 읽기 전용 루트 파일시스템, 모든 capability 제거,
  `no-new-privileges`로 실행됩니다.
- **Mock과 실제 연동**: 기본값(`make dev-up`)에서 Domain API는 stub adapter 레지스트리와
  `packages/domain-api/src/stub-data/` 픽스처를 사용하므로 이 스택은 픽스처 기반 UI/API 동작만 확인합니다.
  선택적 upstream adapter(Flink, Trino 쿼리 이력, Lakekeeper 카탈로그)는 해당 변수를 설정하지 않으면 꺼져 있으며,
  이 스택에서는 아래 [가짜 upstream](#가짜-upstream)만 변수를 설정합니다. 실행 중인 Beluga 플랫폼과의 연동은
  어느 모드도 검증하지 않습니다.
- 코드 변경 후에는 `make dev-up`을 다시 실행해 재빌드하고, 핫 리로드는 위의 `npm run dev` 방식을 사용하세요.

### 가짜 upstream

`packages/domain-api/dev/mock-upstreams.mjs`는 선택적 adapter가 읽는 세 upstream을 흉내 내는 의존성 없는 Node 서버로, Beluga 클러스터 없이 adapter를 실행해 볼 수 있습니다. 고정된 더미 데이터를 제공하고(Flink는 `packages/domain-api/tests/fixtures/flink-1.20/`의 녹화 픽스처를 재사용하고, Trino·Lakekeeper는 `packages/domain-api/dev/mock-upstreams/`의 명세 기반 형태를 사용), `GET`만 허용하며(다른 메서드는 405), Trino와 Lakekeeper는 `Authorization` 헤더가 `Bearer dev-dummy-token`이 아니면 401로 응답합니다. Flink adapter는 자격 증명을 보내지 않으므로 가짜 Flink도 인증을 요구하지 않습니다. 토큰은 더미 리터럴이며 시크릿이 아닙니다. 가짜 서버를 실제 서비스에 연결하거나 실제 토큰을 함께 쓰지 마십시오.

| Upstream | 기본 주소 | Adapter 변수 |
|----------|-----------|--------------|
| Flink | `127.0.0.1:8781` | `BELUGA_FLINK_REST_URL` |
| Trino 쿼리 이력 | `127.0.0.1:8780` | `BELUGA_TRINO_ENABLED`, `BELUGA_TRINO_BASE_URL`, `BELUGA_TRINO_TOKEN`/`BELUGA_TRINO_TOKEN_FILE`(또는 `BELUGA_TRINO_TOKEN_ENDPOINT` + `_CLIENT_ID` + `_CLIENT_SECRET`), `BELUGA_TRINO_HISTORY_ACK=shared-service-credential` |
| Lakekeeper 카탈로그 | `127.0.0.1:8782` (base path `/catalog`) | `BELUGA_LAKEKEEPER_ENABLED`, `BELUGA_LAKEKEEPER_BASE_URL`, `BELUGA_LAKEKEEPER_WAREHOUSES=beluga_lake`, `BELUGA_LAKEKEEPER_TOKEN`/`BELUGA_LAKEKEEPER_TOKEN_FILE` |

컨테이너 없이 `manager/`에서 실행합니다(호스트 프로세스는 루프백을 쓰므로 `BELUGA_UPSTREAM_ALLOW_INSECURE_BEARER`가 필요 없습니다):

```bash
npm run dev:upstreams                       # 터미널 1: 8780-8782의 가짜 upstream
(set -a; . packages/domain-api/dev/mock-upstreams.env; set +a; npm run dev:api)   # 터미널 2: 이를 가리키는 Domain API
```

[`packages/domain-api/dev/mock-upstreams.env`](../packages/domain-api/dev/mock-upstreams.env)에 변수(`NODE_ENV=development`, `AUTH_MODE=disabled` 포함)와 토큰 파일 방식이 들어 있습니다. 저장소의 토큰 파일 `packages/domain-api/dev/mock-upstreams/dev-token`은 모드 0644라서 `*_TOKEN_FILE`을 쓰면 시작 시 world-readable 경고가 로그에 남지만, 더미이므로 정상입니다.

compose에서는 `upstreams` 프로파일이 `mock-upstreams` 컨테이너(Domain API Dockerfile과 같은 `node` 이미지, non-root, 읽기 전용 루트 파일시스템, 모든 capability 제거, `no-new-privileges`, 게시 포트 없음)를 시작하고, `compose.upstreams.yaml`이 `domain-api`를 이쪽으로 향하게 합니다. compose 서비스 이름은 루프백이 아니므로 이 override는 `BELUGA_UPSTREAM_ALLOW_INSECURE_BEARER=true`를 설정합니다. 두 가지를 함께 사용하며 `make dev-up`은 바뀌지 않습니다:

```bash
docker compose -f compose.yaml -f compose.upstreams.yaml --profile upstreams up --build --wait -d
docker compose -f compose.yaml -f compose.upstreams.yaml --profile upstreams down --remove-orphans
```

`curl http://localhost:8787/api/v1/pipelines`, `/api/v1/query-history`, `/api/v1/data-assets`로 확인합니다. 토큰이 틀리면 쿼리 이력과 데이터 자산이 503(adapter의 저하 동작)으로 응답합니다. `packages/domain-api/tests/upstream-mock-server.test.ts`가 `npm test`에서 실제 adapter를 가짜 서버에 대해 실행합니다.

**이것이 증명하는 것**: adapter 연결(환경 변수 계약, 요청 경로, bearer 헤더, 응답 파싱, 401 시 저하)뿐입니다. 실제 Flink, Trino, Lakekeeper의 동작(버전, 인가, 페이지네이션, vended credential, 지연)은 증명하지 **않으며**, 이는 실행 중인 플랫폼에 대한 통합 증거가 필요합니다.

## 로컬 검증

로컬과 CI에서 동일한 baseline을 실행합니다.

```bash
make verify
```

기반 검증은 저장소 구조와 문서를 다룹니다.

- `make lint` — Python verifier와 regression test의 syntax를 compile-check합니다.
- `make test` — 잘못된 repository fixture가 실제 non-zero로 실패하는 경우를 포함한 verifier regression test를 실행합니다.
- `make audit` — 프로덕션 의존성 취약점 및 라이선스 정책 검증을 실행합니다.
- `make verify` — lint + test + 필수 파일, bilingual 문서 쌍, README language switcher, local Markdown link, GitHub workflow 구조를 현재 checkout에서 검증합니다.

CI는 application workspace에 대해 `npm run typecheck`, `npm test`, `npm run build`도 실행합니다.
루트 Vitest 프로젝트는 `packages/policy-compiler`, `packages/domain-api`, `packages/web`을
포함합니다.
`npm run build`는 workspace의 타입을 검사하고 웹 프로덕션 번들을 빌드합니다.

실제 Kafka/Flink/Iceberg/Trino/Airflow 동작, correlation 정확성, authentication 등 upstream integration은 실제 서비스에 대한 integration/runtime evidence가 별도로 필요합니다. `make verify`는 그 영역까지 증명한다고 주장하지 않습니다.

### 스키마 범위 Trino 정책 그랜트 (#95)

`policies/resources.yaml`은 선택적 `schemaGrants`도 받습니다. 각 항목은
`catalog: iceberg`, 정확한 SQL 식별자만 담은 비어 있지 않은 `schemas`, `roles`,
명시적 `operations` 목록(`schemaOperationSchema` 참고)을 요구합니다. 와일드카드,
빈 스키마 집합, 미지원 오퍼레이션·카탈로그·롤, 중복 스키마-오퍼레이션은 거부합니다.
선언된 스키마 안의 현재·미래 테이블명에만 적용되며 PostgreSQL 스키마·테이블 권한을
생성하지 않습니다.

Manager 개요는 선언된 스키마 오퍼레이션을 해당 카탈로그의 `schema.*` 권한으로
투영하며 컴파일러의 읽기/변경 분류를 사용합니다. 정책 변경 뒤
`npm run generate:overview-policy`로 `overviewPolicy.generated.ts`를 재생성합니다.
이 행은 선언 요약이며 라이브 배포 상태가 아닙니다.

`policies/data-standards.yaml`을 바꾼 뒤에는 `npm run generate:data-standards`로
`dataStandards.generated.ts`를 재생성합니다(D-DQC-1). 하지 않으면 `tests/data-standards-drift.test.ts`가 실패합니다.

`RenameTable`은 `resource.table`과 `targetResource.table` 양쪽을 검사합니다.
양쪽 카탈로그가 일치하고 두 스키마 모두 **같은** 선언 항목의 집합 안에 있어야 합니다.
별도 항목의 권한을 합쳐 이름 변경을 허용하지 않습니다.
`CreateViewWithSelectFromColumns`는 원본 테이블, `CreateView`는 목적지를 검사합니다.

스키마 그랜트는 `ExecuteQuery`, iceberg 카탈로그 탐색, `information_schema` 조회도
제공합니다. 배포된 Trino는 OPA batch endpoint가 아니라 `/trino/allow`에서 후보별
`FilterSchemas`·`FilterTables`·`FilterColumns`를 평가합니다. 출력 메타데이터는 명시적
오퍼레이션 목록을 따릅니다. 별도 SELECT 권한이 있는 테이블은 읽기 권한자와 스키마
권한자의 교집합에만 정확한 테이블 단위 탐색을 허용하고, 뷰 생성자에게는 원본 뷰 검사도
허용합니다. 원본 스키마명은 보이지만 그 안의 다른 테이블·컬럼은 노출하지 않습니다.

`transformers` 롤·그룹은 양방향 모두 상속이 없습니다. admins는 기존 engineer/analyst
권한을 유지하고 dbt 출력 권한을 얻지 않습니다. `silver_shop`·`gold_shop` 스키마 생성과
테이블·뷰 작업, 그 밖에서는 `lake.orders` 읽기만 허용합니다. 생성되는 PostgreSQL 롤은
데이터 그랜트가 없는 NOLOGIN입니다. LDAP 멤버십(`svc-dbt` → `transformers`), Keycloak
realm 롤·그룹 매핑, 서비스 계정 클라이언트는 인증 매니페스트가 별도로 구성해야 합니다.
컴파일러 산출물만으로 실제 서비스가 설정되지는 않습니다.

오프라인 검증(OPA가 없으면 Vitest의 의미 검증 사례는 건너뜁니다):

```bash
cd manager
npm test --workspace=packages/policy-compiler
npm run typecheck --workspace=packages/policy-compiler
npm run policyctl -- compile "$PWD/../policies" --out /tmp/beluga-policy
opa check --strict /tmp/beluga-policy/trino.rego
```

샌드박스가 tsx CLI IPC 소켓을 금지하면
`node --import tsx packages/policy-compiler/bin/policyctl.ts compile "$PWD/../policies" --out /tmp/beluga-policy`를 사용합니다.
OPA 평가는 입력에 대한 정책 판단을 증명하며, 실제 dbt/Trino SQL 호출 순서·LDAP 그룹
조회·information_schema 연동을 증명하지 않습니다. Phase B 런타임 완료 판정에는 배포된
서비스에서의 검증이 필요합니다.

### 웹 로그인 (OIDC Authorization Code + PKCE)

웹 앱은 Keycloak으로 로그인하고 모든 Domain API 요청에 `Authorization: Bearer <access_token>`을
붙입니다(ADR-0009 D-MSSO-6, 결정 D-MLOGIN-1..5는 코드 주석). 설정은 런타임 `/config.json`의
선택적 `oidc` 섹션입니다.

```json
{
  "apiBaseUrl": "https://manager.example/api",
  "oidc": {
    "issuer": "https://sso.local.beluga.internal/realms/beluga",
    "clientId": "beluga-manager",
    "redirectPath": "/auth/callback",
    "scope": "openid profile email groups"
  }
}
```

- `oidc` 섹션이 없으면 로그인이 비활성입니다(로컬 개발). 헤더에 "로그인 비활성" 배지가 표시되고
  요청에 자격 증명이 붙지 않습니다. 필수 값은 `issuer`뿐이며 나머지는 위 값이 기본값입니다.
- 라이브러리: `oidc-client-ts` `3.5.0` 정확 핀(Apache-2.0, 직접 구현 대신 선택; PKCE `S256`,
  `state`, `nonce`를 항상 전송). Keycloak 클라이언트 `beluga-manager`는 public 클라이언트여야
  하며 정확한 redirect URI `https://<manager 호스트>/auth/callback`과 manager 출처를 web origin
  (discovery/토큰 요청의 CORS)으로 등록해야 합니다. 실제 realm에 대한 Keycloak 설정은 *미검증*입니다.
- 토큰은 메모리에만 둡니다(D-MLOGIN-1). 새로고침하면 "로그인" 버튼을 한 번 눌러야 합니다. 진행 중
  PKCE 상태만 `sessionStorage`를 쓰며 `localStorage`는 쓰지 않습니다. 갱신은 Keycloak이 public
  클라이언트에 refresh token을 발급할 때만 동작하며(*미검증*), 아니면 access token 만료 시 세션이 끝납니다.
- HTTP 401은 세션을 지우고 만료 안내와 함께 로그인 화면을 보여 줍니다(API가 유효한 토큰을 계속
  거부할 때의 루프를 피하려고 자동 리다이렉트는 하지 않음). HTTP 403은 세션을 유지하고 해당 뷰에
  권한 없음 패널을 보여 줍니다. 둘 다 재시도하지 않습니다.
- `/auth/callback`은 `AuthProvider`가 `location.pathname`으로 처리하며, nginx는 일반 `try_files`
  폴백으로 `index.html`을 내줍니다.
- 웹 컨테이너의 액세스 로그에는 클라이언트 주소, 시각, 메서드, 쿼리 문자열을 뺀 경로, 프로토콜,
  상태 코드, 바이트 수, user agent, `X-Forwarded-For`를 남기며 `Referer`는 남기지 않습니다. 기본
  형식을 쓰면 콜백의 인가 코드가 파드 로그에 남습니다. 이 조치는 액세스 로그에만 적용됩니다. nginx
  에러 로그는 해당 요청에서 `error` 수준 메시지가 나면(예: `index.html` 누락이나 읽기 불가, 너무 큰
  요청 본문) 쿼리를 포함한 요청 줄 전체와 referrer를 그대로 덧붙입니다. 정상 콜백에서는 그런 메시지가
  나지 않습니다. 에러 로그 줄은 민감 정보로 다루세요.
- 콜백의 `state`가 이 탭의 `sessionStorage`에 없으면("No matching state found in storage": 브라우저
  뒤로 가기로 Keycloak 페이지에 돌아간 경우, 콜백 URL을 새로고침하거나 북마크로 연 경우, 다른 탭에서
  로그인을 마친 경우, 로그인 화면을 15분 넘게 띄워 둬 오래된 상태가 정리된 경우) 로그인을 한 번
  자동으로 다시 시작합니다. Keycloak SSO 쿠키가 있어 입력 없이 왕복합니다(D-MLOGIN-5).
  `sessionStorage` 표식(`beluga:login-retry`, 5분 창)이 루프를 막아, 두 번째 불일치에서는 안내 문구와
  수동 로그인 버튼을 보여 줍니다. 다른 콜백 오류는 기존 오류 화면을 그대로 씁니다. 단, 라이브러리가 state를
  먼저 확인하므로 state가 이미 소비된 IdP `error=` 콜백(새로고침)도 한 번의 제한된 재시도를 탑니다.
- 이미지 템플릿(`packages/web/nginx.conf`, `envsubst`로 렌더링)은 CSP(`script-src`는 인라인 테마
  부트스트랩만 SHA-256 해시로 허용), `Referrer-Policy: no-referrer`(콜백 URL에 인가 코드가 있음),
  `nosniff`를 설정합니다. `connect-src`는 컨테이너 변수 `CSP_CONNECT_SRC`(기본 `'self'`)에서
  오며, `'self'`에 issuer 출처(Domain API 출처가 다르면 그것도)를 더해 지정합니다. 예:
  `-e CSP_CONNECT_SRC="'self' https://sso.local.beluga.internal"`. `/config.json`과 일치해야 합니다.
  실제 `nginx:alpine` 컨테이너로 헤더와 콜백 폴백을 확인했고, 브라우저에서의 실제 Keycloak 로그인은
  여기서 *검증하지 않았습니다*.
- *미검증, 배포 PR에서 처리*: Keycloak `beluga-manager` 클라이언트 자체(public 클라이언트, `groups`
  클라이언트 스코프, web origin, `aud`에 `beluga-manager`를 넣는 audience 매퍼)는 이 변경에서 만들거나
  확인하지 않았습니다.
- `/config.json`은 기동 시 검증합니다. `oidc` 키가 있으면 `https` `issuer`, 비어 있지 않은 `clientId`,
  `/`로 시작하는 `redirectPath`가 필요하며, 아니면 조용히 로그인이 꺼지는 대신 설정 오류 화면을 보여
  줍니다. `CSP_CONNECT_SRC`는 엔트리포인트 스크립트가 검증하며(`'self'`와 `http(s)://host[:port]`만 허용)
  잘못된 값이면 컨테이너 기동이 실패합니다.

### 웹 테스트 전략 (issue #30)

`packages/web` 테스트는 Vitest의 **Node** 환경(`packages/web/vitest.config.ts`)에서 실행됩니다 —
뷰 테스트는 클릭을 시뮬레이션하는 대신 `react-dom/server#renderToStaticMarkup`으로 렌더링한
HTML 문자열을 검증합니다. 로그인 흐름만 예외로, `jsdom`과 `@testing-library/react`는 devDependency이며
실제 DOM 이벤트가 필요한 파일만 `// @vitest-environment jsdom` 독블록으로 선택합니다
(`src/App.auth.test.tsx`, `src/auth/*.test.ts`). 웹 테스트만
실행하려면 `npm test -- --project @beluga-manager/web`을 사용합니다.

커버리지 계층:

- **순수 함수/단위 테스트** — 테스트 대상 모듈과 같은 위치에 `*.test.ts` 하나씩
  (`catalogSql.test.ts`, `decisionLabels.test.ts`, `eventNavigation.test.ts`,
  `safeExternalUrl.test.ts`, `i18n/` 헬퍼 등). 가장 빠르고 촘촘한 계층이며, 정적 렌더링으로는
  닿지 않는 분기(예: 클릭이 `OperationsView`를 어느 섹션으로 전환시키는지)를 여기서 검증합니다.
- **뷰/컴포넌트 테스트** — `src/views/` 아래 뷰마다 `*.test.tsx` 하나씩(`OverviewView`,
  `ServicesView`, `PipelinesView`, `ArchitectureView`, `OperationsView`, `DataCatalogView`,
  `QueryWorkspaceView`, `PolicyView`). 각 테스트는 `vi.mock`과 `vi.hoisted` fixture 객체로
  `../api/hooks`를 모킹해 케이스별로 쿼리 결과를 제어한 뒤 `renderToStaticMarkup`으로 렌더링합니다.
  커버리지는 뷰마다 다릅니다: 서버 쿼리를 쓰는 대부분의 뷰는 `en-US`에서 로딩/에러/빈 상태/정상
  상태를, 뷰당 최소 1개의 한국어 로케일 케이스와 함께 검증합니다(모든 상태를 한국어로 반복하지는
  않습니다). `QueryWorkspaceView`는 서버 쿼리도 로딩/에러/빈 상태도 없어서, 대신 렌더링 변형(기본
  preset, 호출자가 제공한 `initialSql`, 카탈로그 출처 breadcrumb)과 한국어 케이스 1개를 검증합니다.
  Fixture는 `domain-api` stub data(`packages/domain-api/src/stub-data/`, 해당 패키지가 `./schema`만
  공개 export로 노출하므로 stub-data 모듈을 그대로 import할 수 없어 벗어나 있는 영역)를 그대로 복사한
  것이 아니라 같은 스키마 모양으로 직접 작성한 리터럴이며, 특정 분기를 검증하려고 stub 값과 의도적으로
  다르게 만든 경우도 있습니다 — 예를 들어 `OperationsView.test.tsx`는 "로그 보기" 링크를 렌더링하려고
  리소스에 `https://` `logsUrl`을 부여합니다(stub의 동일 리소스는 `logsUrl: null`입니다). 아래 여정
  테스트의 fixture도 컬럼 개수가 이 여정과 무관하므로 stub의 7개 대신 3개로 줄였습니다.
- **핵심 여정(critical journey) 테스트** — `catalogToQueryJourney.test.tsx`는 "카탈로그 → 테이블 →
  쿼리" 여정을 재구현이 아니라 실제 production 함수 체인으로 end-to-end 검증합니다: `DataCatalogView`의
  "쿼리에서 열기" 버튼이 실제로 호출하는 함수인 `handleOpenInQuerySelection`을 실제 `onSelectQuery`
  spy와 함께 호출해 전달된 SQL/table 값을 검증한 뒤, 그 결과를 App.tsx가 `query` 탭을 연결할 때 쓰는
  실제 함수인 `mapCatalogQueryTargetToWorkspaceProps`에 그대로 넣고 `QueryWorkspaceView`를 렌더링해
  SQL과 카탈로그 출처 breadcrumb를 검증합니다. 두 함수 모두 이 체인을 클릭 시뮬레이션(jsdom 부재로
  불가능) 없이도 테스트할 수 있도록 production 코드에서 export되었습니다.
- **알려진 공백**: seed 가능한 prop 없이 `onClick`만으로 상태가 바뀌는 상호작용(예: `OperationsView`의
  이벤트/리소스/결정 탭 전환 중 `initialResourceId`/`initialEventId`로 seed되지 않는 부분)은 이
  테스트 계층에서 구동할 수 없습니다 — 탭 버튼 자체의 존재만 검증하고, 내부 선택 로직은 별도로
  단위 테스트합니다. 이 공백을 메우려면 jsdom/testing-library 도입이 필요하며, 이번 작업 범위에는
  포함하지 않았습니다.

모든 웹 fixture는 직접 작성한 결정론적(deterministic) 데이터이며 네트워크 접근이 필요 없어, issue
#30의 air-gapped 요건을 만족합니다.

### 의존성 취약점 및 라이선스 정책 검증

Beluga Manager는 프로덕션 의존성(`--omit=dev`)에 대해 보안 및 라이선스 컴플라이언스 품질 게이트를 적용합니다.

1. **의존성 취약점 검증** (`scripts/ci/check-dependency-vulnerabilities.mjs`):
   - 설치된 lockfile에 대해 `npm audit --omit=dev --json`을 실행합니다.
   - `high` 또는 `critical` 심각도의 취약점이 발견되면 실패합니다. 정보성(info), 낮음(low), 보통(moderate) 취약점은 요약에 기록되나 실패 처리되지 않습니다.
   - [`policies/vulnerability-exceptions.json`](../policies/vulnerability-exceptions.json)에 등록된 검토 완료된 시한부(time-boxed) 예외는 억제(suppress)합니다.
2. **라이선스 정책 검증** (`scripts/ci/check-license-policy.mjs`):
   - `package-lock.json`으로 확인된 실제 설치된 `node_modules` 프로덕션 의존성을 검사합니다.
   - 선언된 라이선스를 [`policies/license-policy.json`](../policies/license-policy.json)의 승인 목록(`0BSD`, `Apache-2.0`, `BSD-2-Clause`, `BSD-3-Clause`, `CC0-1.0`, `ISC`, `MIT`)과 대조합니다.
   - 미승인, 누락, 파싱 불가능한 라이선스는 실패 처리되며, 정책 파일 내 검토된 예외가 있는 경우에만 허용됩니다.
   - 매 실행 시 합성 픽스처를 이용한 자체 테스트(self-test)를 실행하여 검증 로직의 회귀를 방지합니다.

#### 로컬 실행 방법

```bash
# 취약점 및 라이선스 정책 검증 동시 실행:
make audit
# 또는
npm run audit

# 개별 실행:
node scripts/ci/check-dependency-vulnerabilities.mjs
node scripts/ci/check-license-policy.mjs
# 라이선스 인벤토리 JSON 출력:
node scripts/ci/check-license-policy.mjs --json
```

#### 취약점 예외 등록 방법

업스트림 업데이트로 즉시 해결하기 어려운 high/critical 취약점(오탐, 샌드박스 환경 격리, 패치 대기 등)이 있는 경우, [`policies/vulnerability-exceptions.json`](../policies/vulnerability-exceptions.json)에 시한부 검토 예외를 등록합니다.

```json
[
  {
    "advisoryId": "GHSA-xxxx-xxxx-xxxx",
    "package": "example-pkg",
    "reason": "런타임에서 호출되지 않는 경로이며, 이슈 #XX에서 패치 추적 중",
    "reviewedBy": "security-team",
    "expiresAt": "2026-12-31"
  }
]
```

모든 필드(`advisoryId`, `package`, `reason`, `reviewedBy`, `expiresAt`)가 필수입니다. 만료일(`expiresAt`)이 과거 날짜이면 영구적 침묵을 방지하기 위해 검증이 실패합니다. 예외는 명시된 `advisoryId`에만 정확히 매칭됩니다 — npm audit이 advisory id 없이 via 체인 참조만 보고한 findings는 와일드카드로 매칭되지 않고 항상 실패하며, 해당 패키지의 모든 high/critical finding을 의도적으로 억제하려면 `"advisoryId": "*"`를 명시해야 합니다.

#### 라이선스 정책 예외 등록 방법

승인 목록에 없는 라이선스를 사용하는 의존성이 필요한 경우, [`policies/license-policy.json`](../policies/license-policy.json)의 `exceptions` 배열에 검토 완료된 예외를 추가합니다.

```json
{
  "approvedLicenses": [
    "0BSD",
    "Apache-2.0",
    "BSD-2-Clause",
    "BSD-3-Clause",
    "CC0-1.0",
    "ISC",
    "MIT"
  ],
  "exceptions": [
    {
      "package": "example-pkg",
      "license": "Custom-License",
      "reason": "허용적 조건 검토 완료 및 사용 승인",
      "reviewedBy": "legal-security",
      "expiresAt": "2026-12-31"
    }
  ]
}
```

만료된 예외는 자동으로 실패 처리됩니다.

## 컨테이너 이미지 (GHCR)

`../.github/workflows/manager-images.yml`이 `packages/domain-api/Dockerfile`, `packages/web/Dockerfile`(컨텍스트 `manager/`)을 빌드한다. PR은 `linux/amd64`를 `ubuntu-26.04`, `linux/arm64`를 `ubuntu-24.04-arm`에서 각각 네이티브로 빌드하고 push하지 않는다. 별도 Compose runtime smoke 잡은 amd64에서 유지한다. 빌드 제한 시간은 20분, Compose smoke는 15분이다.

`main` push와 `main`에서의 수동 실행만 `ghcr.io/dasomel/beluga-manager-domain-api`, `ghcr.io/dasomel/beluga-manager-web`을 게시한다. 각 네이티브 빌드는 `provenance: mode=max`, `sbom: true`를 유지해 digest로 push하고, 이미지·플랫폼별 digest artifact를 올린다(보존 1일). 이미지별 merge 잡(제한 시간 10분)은 해당 이미지의 digest만 내려받아 `docker buildx imagetools create`로 두 전체 index를 병합하며 attestation manifest를 보존한다. QEMU는 사용하지 않는다. 이전 arm64 에뮬레이션에서 Node/npm이 비결정적으로 충돌하거나 멈췄기 때문이다.

merge 잡은 최종 index를 불변 digest로 검사하고 아래 출력의 **두 플랫폼 키 모두**에 비어 있지 않은 `.SLSA`·`.SPDX` 객체가 있어야 summary를 기록한다.

```sh
reference='ghcr.io/dasomel/beluga-manager-web@sha256:<merged-index-digest>'
docker buildx imagetools inspect "$reference"
docker buildx imagetools inspect "$reference" --format '{{json .Provenance}}'
docker buildx imagetools inspect "$reference" --format '{{json .SBOM}}'
```

각 JSON 객체에는 `linux/amd64`와 `linux/arm64`가 있어야 하며, 각각 provenance(`SLSA`)와 SBOM(`SPDX`)을 담아야 한다. 빌드 설정만 신뢰하지 않고 병합 뒤 attestation을 확인한다. Docker의 [분산 빌드 패턴](https://docs.docker.com/build/ci/github-actions/multi-platform/#distribute-build-across-multiple-runners)과 [inspect 레퍼런스](https://docs.docker.com/reference/cli/docker/buildx/imagetools/inspect/)를 참고한다.

태그는 `sha-<40자 커밋 SHA>`뿐이다(`latest` 없음). merge 잡 summary의 `digest (pin charts by this)` 줄은 유지하며 **최종 멀티플랫폼 index digest**를 출력하므로 차트는 그 digest로 고정한다. 첫 게시 뒤 소유자가 각 GHCR 패키지 visibility를 public으로 바꿔야 한다(수동 작업).

## OpenForge 상태 발행

모노레포 통합(루트 `docs/adr/0005`) 이후 manager는 별도 OpenForge 포트폴리오 항목을
갖지 않는다. `policy-compiler` 역량은 저장소 루트 `.openforge/status.json`의 `beluga`
프로젝트 항목으로 보고되며 루트 `.github/workflows/openforge-status.yml`이 발행한다.
발행 규칙은 루트 `docs/development-ko.md`를 따른다.

## 다국어

사용자에게 보이는 모든 문자열은 translation key를 사용해야 합니다. 새로운 UI 문자열을 추가할 때 English와 Korean 번역을 함께 추가합니다. API/Domain 객체는 특정 언어에 종속되지 않도록 합니다.

웹 앱은 localStorage의 `beluga_locale`에 저장된 지원 언어를 먼저 복원한 뒤
`navigator.language`를 확인합니다. 한국어 태그는 `ko-KR`, 영어와 미지원 언어는 `en-US`를
사용합니다. 수동 선택만 저장합니다. 저장소를 사용할 수 없거나 접근이 차단되면 다음 로드에서
브라우저 언어를 사용하며, 현재 세션의 언어 변경은 계속 가능합니다.
누락된 번역은 영어, 그다음 점으로 구분된 번역 키로 대체합니다. 웹 Vitest 테스트는 영어와
한국어의 중첩 키 집합이 동일한지 검사합니다. 리소스 이름과 식별자는 그대로 유지합니다.
날짜·숫자·백분율 서식은 `packages/web/src/i18n/format.ts`에서 처리하며, 복수형을 고려한 카운트 문자열은 `packages/web/src/i18n/interpolate.ts`의 `interpolateCount`로 지원합니다(영어 카운트 키는 `{count} row(s)`처럼 `(s)` 접미사를 명시적으로 사용합니다). 사용자 대상 UI 문자열 하드코딩 방지는 `packages/web/src/i18n/hardcodedStringGuard.ts` AST 가드를 통해 검증됩니다.

### 새 언어(Locale) 추가

Beluga Manager에 새로운 언어를 추가하는 절차:

1. **Locale 타입 추가**: `packages/web/src/i18n/translations.ts`의 `Locale` 유니언 타입에 새 locale 식별자(예: `'ja-JP'`)를 추가합니다.
2. **번역 카탈로그 등록**: `packages/web/src/i18n/translations.ts`의 `translations` 객체에 새 언어의 번역 카탈로그를 정의합니다. TypeScript가 컴파일 타임에 모든 locale 간 키 일치 여부를 강제하므로 `Translations` 인터페이스 구조와 완전히 일치해야 합니다.
3. **언어 감지 및 유지 로직**: 브라우저 언어 감지, localStorage 키(`beluga_locale`), fallback 및 영속화 로직은 `packages/web/src/i18n/locale.ts`(`getInitialLocale`, `persistLocale`)에 위치합니다. 브라우저 언어 태그를 새 locale로 자동 매핑하려면 `getInitialLocale`을 함께 갱신합니다.
4. **검증**:
   - `npm test`를 실행하여 번역 키 일치 검사(`packages/web/src/i18n/getTranslations.test.ts`), locale 감지/유지 테스트(`packages/web/src/i18n/locale.test.ts`), 보간 테스트(`packages/web/src/i18n/interpolate.test.ts`), 서식 테스트(`packages/web/src/i18n/format.test.ts`), 하드코딩 검사(`packages/web/src/i18n/hardcodedStringGuard.test.ts`)를 확인합니다.
   - `npm run typecheck`를 실행하여 컴파일 타임에 누락된 번역 키가 없는지 타입 검사를 수행합니다.

## 문서 파일 규칙

사용자에게 제공하는 Markdown 문서는 언어별로 별도 파일을 사용합니다.

- English: `<name>.md`
- Korean: `<name>-ko.md`

예:

- `README.md` / `README-ko.md`
- `docs/architecture.md` / `docs/architecture-ko.md`
- `docs/development.md` / `docs/development-ko.md`
- `docs/api-reference.md` / `docs/api-reference-ko.md`
- `docs/troubleshooting.md` / `docs/troubleshooting-ko.md`

English 파일명을 기본 이름으로 사용하고 Korean 파일에는 `-ko.md` suffix를 사용합니다. 두 문서는 의미와 구조를 동일하게 유지합니다.

English version: [development.md](development.md)
