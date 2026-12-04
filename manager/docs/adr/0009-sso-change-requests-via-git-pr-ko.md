# ADR-0009: Git PR 기반 SSO 변경 요청 — 선언적 SSO 구성의 제어된 편집

- **상태**: 롤아웃 ④까지 구현됨("구현 요약" 참조). 소유자 쪽 ruleset은 아직 열려 있다. 최초 제안 2026-10-17.
- **날짜**: 2026-10-17
- **이슈**: 기록된 이슈 없음(*미검증*).
- **관련**: [ADR-0002](0002-backend-api-technology-ko.md)(Domain API, Hono; D-MSSO-7은 이 ADR의 OPA 결정에 대한 명시적 예외), [ADR-0006](0006-safe-actions-ko.md)(Safe Actions, 0절 필수 선행 조건), [ADR-0008](0008-gitops-argocd-integration-ko.md)(읽기 전용 ArgoCD 계정), beluga 루트 `docs/adr/0006-gateway-sso-oidc-architecture.md`(Gateway SSO/OIDC, 레포 루트)(D-SSO-1..4; manager의 ADR-0006과 다른 계열), `AGENTS.md`(도메인 레지스트리, 독립 리뷰 게이트).
- **의사결정자**: dasomel

표기 규칙: **현재 상태**는 관측한 사실만 적습니다(파일/심볼 또는 실행한 명령, 근거 일자 2026-10-17, beluga `main` `76500d5`). 그 외는 설계 의도입니다. 수치는 *제안값*입니다. 외부 사실은 공식 URL을 인용하거나 *미검증*으로 표기합니다.

결정 ID: Stage 2 코드(PR #283에서 병합)가 이미 D-MSSO-1..5를 사용합니다(`config.ts`, `adapters/sso/ssoAdapter.ts`, `routes/sso.ts`, `schema/sso.ts`, `web/src/views/SsoView.tsx`). 본 ADR은 **D-MSSO-6**부터 이어가며 D-MSSO-14는 개정 2에서, D-MSSO-15~19는 롤아웃 ④와 함께 신설했습니다. `GET /api/v1/sso`는 PR #283부터 `main`에 있습니다.

## 배경

`gitops/values/sso.yaml`은 단일 선언적 SSO 원천(beluga D-SSO-1)이며 두 ArgoCD Application이 소비하고(`valueFiles: ../../values/sso.yaml`) 둘 다 `selfHeal: true`입니다. 현재 SSO를 바꾸는 방법은 이 파일을 손으로 고치는 것뿐입니다. 소유자는 Manager가 편집을 제공하되 **Git 풀 리퀘스트로 영속화**하기로 결정했습니다(`main` 직접 커밋 아님, 클러스터 ConfigMap 아님). 병합은 사람이, 반영은 ArgoCD가 합니다.

**소유자 결정(2026-10-17)**: Manager에서 편집 가능한 SSO 설정은 **"접근 허용 그룹"** 하나입니다. 게이트웨이 보호 엔드포인트(mode `gateway-oidc`)별 신규 필드 `allowedGroups`(Keycloak 그룹명 배열)를 둡니다. 첫 반복은 **`flink`와 `filer`만** 엽니다(D-MSSO-8). 편집은 **APISIX가 이 필드를 실제로 소비하게 된 뒤에만** 엽니다(롤아웃 ②a). 설계 비평(REVISE)에서 이전 편집 필드인 `app-oidc` 엔드포인트의 `protectedPathPrefixes`는 어떤 차트 템플릿도 읽지 않아, 편집해도 파일만 바뀌고 동작은 바뀌지 않는다는 점이 드러나 그 계약을 삭제했습니다.

### 현재 상태(관측)

| 사실 | 근거 |
|---|---|
| Domain API에는 인증이 없고, `createApp`은 `/api/*`에 origin `http://localhost:5180` CORS만 등록한다. | `manager/packages/domain-api/src/app.ts`(`createApp`, `cors(...)`). |
| Stage 2(읽기 전용 `GET /api/v1/sso`)는 병합됐다(PR #283). 쓰기 라우트는 없고 어댑터는 로컬 파일을 읽는다. | `manager/packages/domain-api/src/routes/sso.ts`, `adapters/sso/ssoAdapter.ts`; 코드 주석 D-MSSO-2 "Mutations (Stage 3) will be handled via GitOps pull requests". |
| `gitops/` 아래에 Manager Deployment, Application, 라우트가 없다. | `git grep -il "domain-api\|beluga-manager" -- gitops` 결과 없음. |
| `sso.yaml`에는 아직 `allowedGroups`가 없다. 엔드포인트: `flink`, `filer`, `catalog-ui`(`gateway-oidc`); `argocd`, `trino`, `superset`, `airflow`, `openmetadata`(`app-oidc`); `catalog-api`, `s3`(`none`). | `gitops/values/sso.yaml`. |
| `protectedPathPrefixes`를 소비하는 것은 `gateway-oidc` 라우트 셋뿐이며 `app-oidc`를 읽는 템플릿은 없다. | `git grep -n protectedPathPrefixes -- gitops/charts scripts`는 `gitops/charts/beluga-data/templates/10-apisix-route.yaml`(14-16, 184, 281, 345행)만 반환. |
| 각 `gateway-oidc` 라우트는 `openid-connect`(`scope: "openid profile email"`, `set_userinfo_header: false`)와 `X-Userinfo`·`X-Access-Token`·`X-ID-Token`을 지우는 `proxy-rewrite`를 쓴다. 그룹 검사는 없다. APISIX는 3.17.0. | `10-apisix-route.yaml`(lakekeeper-ui, filer, flink 블록); `VERSIONS.md`(APISIX 행). |
| `apisix-gateway` Keycloak 클라이언트의 `defaultClientScopes`에 `groups` 스코프가 이미 있다. | `gitops/charts/beluga-platform/templates/keycloak-clients.yaml:277`. |
| realm 그룹은 `analysts`, `engineers`, `admins`(정책 원천)이며 Keycloak에서는 LDAP 기반이다. 테스트 사용자: `beluga-admin`(admins), `beluga-engineer`(engineers), `beluga-analyst`(analysts). | `policies/groups.yaml`; `templates/keycloak-group-mapper.yaml`; `templates/keycloak-users.yaml`(`USERS`). |
| `scripts/ci/check-gateway-sso.py`는 차트를 렌더해 모든 `gateway-oidc` 엔드포인트에 헤더 정리된 `openid-connect` 라우트가 있는지 감사하고, `tests/20-gateway-sso.sh`는 엔드포인트별 로그인 흐름의 라이브 검증이다. | `scripts/ci/check-gateway-sso.py`(docstring, `audit_gateway_routes`); `tests/20-gateway-sso.sh`. |
| OPA는 네임스페이스 `iam`의 Deployment `opa`(`replicas: 1`)이고 정책은 ConfigMap `opa-policies`(`trino.rego`, `kafka.rego`)에서 오며, 어떤 변경이든 `checksum/policies` 어노테이션이 Pod를 롤링한다. **Manager용 정책 패키지는 없다.** | `gitops/charts/beluga-platform/templates/opa.yaml`(`replicas` 30행, `checksum/policies` 41행). |
| CNPG 오퍼레이터 1.30.0은 부트스트랩 스크립트가 클러스터 전역에 설치한다(매니페스트 적용, `cnpg-system`의 `cnpg-controller-manager` 롤아웃 대기). 기존 클러스터 `postgres-main`(네임스페이스 `database`, `instances: 1`, `storage.size: 5Gi`)은 `beluga-data` 소속이다. | `scripts/gitops/01-argocd-bootstrap.sh:482,515`; `VERSIONS.md`(CNPG 행); `gitops/charts/beluga-data/templates/02-cnpg.yaml`. |
| Keycloak 26.7.1. realm import는 최초 기동 1회뿐이라 기존 클러스터의 클라이언트는 Sync 훅 Job `keycloak-clients`(네임스페이스 `iam`)가 교정한다. | `VERSIONS.md`; `templates/keycloak-clients.yaml` 머리 주석; beluga D-SSO-3. |
| `beluga-platform`은 `platform-system`/`iam`에 배포하고 `beluga-data`는 별도 Application이며 둘 다 `selfHeal: true`다. | `gitops/apps/beluga-platform.yaml`, `templates/00-namespaces.yaml`. |
| 머지에는 PR head SHA의 `independent-review` 상태가 필요하며, 이를 required로 지정할지는 소유자 몫이다. | `AGENTS.md`(독립 리뷰 게이트). |

### 외부 참고 자료(2026-10-17 열람)

- GitHub App 설치 토큰 — <https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-an-installation-access-token-for-a-github-app>: "The installation access token will expire after 1 hour."
- GitHub App JWT — <https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-a-json-web-token-jwt-for-a-github-app>: 만료는 "must be no more than 10 minutes into the future".
- OPA REST API(D-MSSO-7 후속용) — <https://www.openpolicyagent.org/docs/rest-api>: 정의되지 않은 문서는 HTTP 200에 **`result` 키 없이** 응답한다.
- GitHub contents API — <https://docs.github.com/en/rest/repos/contents>: 파일 갱신에는 `sha`("the blob SHA of the file being replaced")가 필요하다. 오래된 `sha`가 어떤 상태 코드를 반환하는지는 문서에 없다(409와 422가 모두 나열됨): *미검증*이므로 쓰기 호출의 409/422를 모두 충돌로 취급한다.
- 열람하지 않음, *미검증*, 구현 시 확인: Keycloak PKCE/클라이언트 설정, 26.7.1의 realm JWT 알고리즘과 JWKS 경로; `groups` 클레임 이름과 그룹 값이 `admins`인지 `/admins`인지; GitHub git-refs/compare 엔드포인트; GitHub ruleset(`refs/heads/sso/*` 대상 지정과 bypass 목록); CNPG 선언적 롤과 생성 Secret(<https://cloudnative-pg.io/documentation/1.30/> 해당 페이지 미열람); CNPG 오퍼레이터가 `platform-system`을 감시하는지.
- D-MSSO-14가 쓰는 APISIX 3.17.0 플러그인 동작(`openid-connect`가 사용자 정보를 `ctx.external_user` 또는 `X-Userinfo` 헤더에 저장, `claim_schema`, `required_scopes`, `authz-keycloak`, access 단계의 `serverless-post-function`)은 조정자의 조사에서 온 것으로 여기서는 *미검증*이며, **구현 전에 3.17.0 소스로 재확인**한다.

## 결정 동인

1. ADR-0006 0절을 그대로 적용한다: 토큰 검증 전에는 변경 라우트 금지, 액션별 인가, bearer 전용 자격증명, confused-deputy 대응, 멱등성, 감사.
2. SSO 상태는 Git으로만 바뀐다. Manager는 병합·클러스터 수정·동기화를 하지 않는다.
3. 무엇을 편집할 수 있는지는 UI가 아니라 서버가 강제한다. SSO 구성은 보안 경계다.
4. 실패 시 닫힘: 신원, 정책, 감사 중 하나라도 의심되면 쓰기를 거부한다.
5. 필드는 실행 중인 컴포넌트가 소비하고 테스트가 효과를 증명할 때만 편집 가능하다.

## 검토한 대안

1. **Manager가 `main`에 직접 커밋** — 기각: 리뷰와 독립 리뷰 게이트를 건너뛴다.
2. **Manager가 클러스터의 ConfigMap/Application을 패치** — 기각: `selfHeal`이 조용히 되돌리고(`docs/mistakes-log.md`, 2026-08-25 항목) Git을 우회한다.
3. **Git 쓰기에 개인 액세스 토큰(PAT)** — 기각: 자격증명이 개인 계정에 귀속되고 장기 토큰이다(fine-grained PAT는 단일 레포로 범위를 좁힐 수 있음을 인정한다). GitHub App은 설치 단위 신원이며 토큰이 1시간짜리다.
4. **bearer JWT 대신 게이트웨이 세션 인증(APISIX)과 전달된 신원 헤더** — 쓰기 경로에는 기각: Domain API가 헤더를 검증할 수 없다. beluga D-SSO-2가 헤더를 정리하는 이유가 위조 가능성이다.
5. **공유 `postgres-main`에 감사 테이블(이전 개정)** — 기각: Manager(`beluga-platform`)가 다른 Application 네임스페이스의 Secret과 `pg_hba` 로그인을 필요로 하고, 롤 SQL이 `policyctl` 생성 블록 옆 `db-roles.sql`에 들어가며, ArgoCD는 Application 간 순서를 보장하지 않는다. 전용 클러스터로 대체(D-MSSO-11).
6. **첫 반복부터 OPA 정책으로 인가** — 보류: `opa-policies`를 바꾸면 단일 OPA 레플리카가 롤링되어(`replicas: 1`, `checksum/policies`) Trino·Kafka 인가가 끊길 수 있다. `replicas >= 2`가 선행되어야 한다(D-MSSO-7 탈출구).
7. **`app-oidc` 엔드포인트의 `protectedPathPrefixes` 편집 개방(이전 개정)** — 기각: 소비하는 템플릿이 없다(현재 상태).
8. **APISIX 내장 기능으로 그룹 검사** — `openid-connect`의 `claim_schema`: 기각(실패 시 403이 아닌 401이고 배열 "contains" 검사를 지원하지 않음, *미검증*). `required_scopes`: 기각(스코프는 그룹이 아니며 세션/리다이렉트 흐름에 맞지 않음). `authz-keycloak`: 기각(토큰/UMA 리소스 인가용으로 브라우저 세션 흐름에 부적합). 채택: D-MSSO-14.
9. **SPA PKCE + bearer JWT, 프로세스 내 인가, GitHub App PR, 전용 CNPG 감사(채택)** — D-MSSO-6..14.

## 결정

### D-MSSO-6 인증 — 공개 PKCE 클라이언트, bearer JWT(RS256)

- Keycloak realm `beluga`에 새 **공개** 클라이언트 `beluga-manager`(Authorization Code + PKCE, redirect URI `https://manager.<baseDomain>/*`)를 둔다. D-SSO-3이 `apisix-gateway`에 한 것처럼 `keycloak-clients` Job을 확장해 멱등하게 만든다. PKCE와 클라이언트 설정 이름은 26.7.1 기준 *미검증*.
- Domain API는 모든 `/api/v1/sso/change-requests*` 라우트에서 `Authorization: Bearer`를 검증한다: realm JWKS 서명(캐시, 내부 CA 신뢰), **알고리즘을 `RS256`으로 고정**(`none`, `HS*` 포함 그 외는 거부; realm이 RS256으로 서명하는지는 *미검증*), `iss`가 정확히 `https://sso.local.beluga.internal/realms/beluga`(`sso.yaml`에서), `aud`에 `beluga-manager` 포함, `exp`/`nbf`에 작은 허용 오차(*제안값*: 30초). 쿠키는 자격증명으로 받지 않으므로 CSRF는 해당 없다(ADR-0006 0절 3항).
- 인증이 구성되지 않으면 라우트는 열리지 않고 503으로 응답한다.

### D-MSSO-7 인가 — 프로세스 내, 기본 거부(ADR-0002 예외)

- **첫 반복**: Domain API가 쓰기를 직접 인가한다. 쓰기(`preview`, `submit`)는 **검증된** JWT의 `groups` 클레임에 `admins`가 있을 때만 허용하고 그 외는 모두 **403**이다. 그룹 목록은 검증된 토큰에서만 읽으며 요청 본문이나 헤더는 쓰지 않는다. 단위 테스트: 허용, `groups` 없음, 잘못된 타입, 빈 목록, 그룹명 변형(`admins` vs `/admins`, 실제 토큰 기준), 변조·만료 토큰. 인가는 미리보기뿐 아니라 제출 시에도 다시 평가한다.
- **예외 기록**: ADR-0002 결정 3은 세부 인가를 OPA에 위임한다. 본 ADR은 첫 반복에 한해 의도적으로 벗어난다. Rego 패키지를 추가하면 단일 OPA 레플리카가 롤링되기 때문이다(검토한 대안 6).
- **탈출구(후속, 일정 없음)**: OPA가 `replicas >= 2`로 돌고 `opa.yaml` args/checksum 롤링이 안전해진 뒤 검사를 OPA(`data.beluga.manager.sso.allow_write`, 정의되지 않았거나 불리언이 아닌 결과 = 거부, 도달 불가 = 503)로 옮긴다. 라우트 수준 계약(403/503)은 바뀌지 않는다.

### D-MSSO-8 편집 계약 — 서버 강제, 필드 하나

서버는 클라이언트가 보낸 문서가 아니라 **패치**(엔드포인트 이름과 새 `allowedGroups` 목록)로 변경을 계산한다. 주석과 순서를 보존해 YAML을 편집하고(라이브러리는 구현 시 선정, *미검증*) 결과를 다시 파싱해, 기준 파일과의 **유일한 차이**가 `flink`, `filer` 중 하나의 `allowedGroups`가 아니면 **422**로 거부한다.

| 엔드포인트 | 편집 가능 | 잠금 |
|---|---|---|
| `flink`, `filer`(`gateway-oidc`) | `allowedGroups` | 나머지 전부: `name`, `host`, `mode`, `clientId`, `protectedPathPrefixes`, `bypassPathPrefixes`, `redirectPath`, `logoutPath` |
| `catalog-ui`(`gateway-oidc`) | 첫 반복에서는 없음 | 모든 필드. 같은 호스트의 `catalog-api`는 게이트웨이를 우회(mode `none`, Lakekeeper 자체 토큰과 OpenFGA가 인가)하므로 UI만 막는 것은 보호가 약하다. API 경로도 그룹 인지 통제로 덮을 때만 연다(*향후 조건*). |
| `argocd`, `trino`, `superset`, `airflow`, `openmetadata`(`app-oidc`) | 없음 | 모든 필드 |
| `catalog-api`, `s3`(`none`) | 없음 | 모든 필드 |

불변식(각각 422와 필드 단위 메시지로 거부):
1. `allowedGroups`는 비어 있지 않고, 문자열만, 중복 없음.
2. 모든 항목이 `policies/groups.yaml`에 존재(`sso.yaml`과 같은 blob-SHA 규율로 `main`에서 읽음).
3. `admins`는 항상 포함(잠금 방지: 편집하는 admins가 접근을 잃지 않게).
4. 어떤 엔드포인트의 다른 필드도, 다른 파일도 바뀌지 않는다. 대상 경로는 서버 상수 `gitops/values/sso.yaml`이며 클라이언트가 고를 수 없다.
5. **미리보기는 의미 비교만 한다**: `allowedGroups` 집합의 전후만 비교하며, 집합이 같으면 **422**("유효 변경 없음")로 응답한다. Manager는 helm을 **실행하지 않는다**. 렌더와 계약 검증은 beluga CI(`check-gateway-sso.py`, D-MSSO-9)에서만 한다.

쓰기 라우트는 명시적 설정 스위치(기본 꺼짐)를 켜기 전까지 503 `CONSUMER_NOT_DEPLOYED`로 응답한다. 스위치는 차트 값에 표지가 있어서가 아니라 롤아웃 ②a의 라이브 테스트가 통과한 뒤에만 켠다.

### D-MSSO-9 동시성, stale 판정, 멱등성

- **stale 규칙(단일 정의)**: 미리보기는 미리보기 시점 `main`의 `gitops/values/sso.yaml` blob SHA인 `baseBlobSha`를 반환한다. 제출 시 서버는 현재 `main` HEAD를 풀어 그 커밋의 해당 파일 blob SHA를 읽고, 다르면 **409 `STALE_BASE`**로 응답한다. 무관한 커밋은 미리보기를 stale로 만들지 않으며 HEAD 동일 여부는 검사하지 않는다.
- 브랜치는 blob을 검사한 **같은 커밋 SHA**에서 만들고, 파일 쓰기에는 그 blob SHA를 `sha`로 넘긴다. 쓰기의 409/422는 충돌이다(단계 `failed`, 호출자에 409).
- **현재 상태 테이블 `sso_change_requests`**(UPDATE 허용, D-MSSO-11의 append-only 감사 테이블과 분리): 요청당 한 행 — `id`, `stage`, `file_path`, `endpoint`, `idempotency_key`, `payload_sha256`, `branch`, `pr_number`, `updated_at`. `(file_path) WHERE stage IN ('submitted','pr_open','unknown_recovering')`의 **부분 유니크 인덱스**가 **파일당 활성 요청 1**을 강제하고, 제출 트랜잭션은 확인 후 삽입 전에 상수 키로 `pg_advisory_xact_lock`을 잡는다. 따라서 동시 제출은 PR 하나만 만들고 진 쪽은 **409 `OPEN_REQUEST_EXISTS`**를 받는다.
- **멱등성**: 헤더 `Idempotency-Key` = 소문자 hex 32자(`sso_change_requests`에서 유일). 브랜치 이름은 결정적이다: `sso/<endpoint>-<키 앞 12자>`, 예: 키 `3f9a1c7e5b2d4a8f9c0e1d2b3a4f5e6d`, `flink`이면 `sso/flink-3f9a1c7e5b2d`. 같은 키와 같은 페이로드의 재시도는 기존 기록을 반환하고, 같은 키에 다른 페이로드 해시는 **422 `IDEMPOTENCY_MISMATCH`**다.
- **머지 시점 재검증(M2)**: `main`은 제출과 머지 사이에 움직일 수 있으므로 Manager의 검사는 참고용이다. 그래서 beluga CI가 `sso.yaml`을 건드리는 모든 PR에서 계약을 다시 강제한다: `check-gateway-sso.py`를 `allowedGroups` 불변식(D-MSSO-8의 1-3)과 helm 렌더 검사로 확장한다. 소유자가 브랜치 보호 "머지 전 최신 상태 필수"를 켜면(소유자 확인 질문 3) 머지는 항상 현재 `main` 기준 CI 뒤에 일어난다.

### D-MSSO-10 Git 쓰기 경로 — GitHub App

- `dasomel/beluga`에만 설치한 GitHub App, 권한 Contents(write), Pull requests(write), Metadata(read). Manager는 JWT(최대 10분)를 만들어 사용 시마다 설치 토큰(1시간)으로 교환하고 메모리에만 캐시한다(위 URL). 코드 경로는 `sso/*` 브랜치와 PR만 만들며 **병합 호출이 없다**.
- **키 취급**: 소유자가 `platform-system`에 Secret(App ID, 설치 ID, 개인 키)을 만들고, 키는 kubelet이 파일로 마운트하며(Secret `get`용 `Role`은 쓰지 **않는다**, D-MSSO-15 참조) 브라우저, 로그, 감사 행에 나가지 않는다. 이 Secret은 **DR 및 Kakao 재배포 체크리스트에 추가**한다(Secret은 Git에 없다; `csp/kakao-cloud`가 기존 재배포 경로).
- **피해 범위 제한**: GitHub ruleset으로 App의 bypass와 쓰기를 `refs/heads/sso/*`로 제한해 자격증명이 `main`에 푸시할 수 없게 한다(ruleset 기능은 참고 자료대로 *미검증*). 서버는 이와 별개로 경로를 상수 `gitops/values/sso.yaml`로 고정하고 다른 경로는 거부한다.
- PR 본문과 커밋 트레일러에 `Requested-by: <username> (<sub>)`, 사유(길이 제한, 이스케이프된 텍스트로 렌더), diff, `baseBlobSha`를 남긴다. git 작성자는 App이고 사람은 기록으로 남는다. 이것이 **2차** 감사 기록이다.

### D-MSSO-11 감사 — 전용 CNPG 클러스터, 권한으로 append-only, 실패 시 닫힘

- **저장소**: `beluga-platform`의 `platform-system` 네임스페이스에 Manager 전용 소형 CNPG `Cluster`(*제안* 이름 `manager-db`), `instances: 1`, 작은 PVC(*제안*: 1Gi). CNPG 오퍼레이터는 이미 클러스터 전역으로 실행 중이므로(현재 상태) 새 오퍼레이터는 필요 없다. `platform-system`을 감시하는지는 *미검증*. 생성되는 자격증명 Secret이 Manager와 같은 네임스페이스에 있어 교차 Application Secret·`pg_hba` 문제와 `beluga-data` 의존이 사라진다.
- **테이블**: `sso_change_event`(감사, append-only)와 `sso_change_requests`(현재 상태, D-MSSO-9). 마이그레이션은 훅 Job이 소유자 롤로 수행하고, Manager는 다른 **쓰기 롤**로 동작한다: `sso_change_event`에는 `INSERT`+`SELECT`(및 시퀀스 `USAGE`)만 있고 `UPDATE`, `DELETE`, `TRUNCATE`는 없다. `sso_change_requests`에만 `INSERT`/`SELECT`/`UPDATE`가 있다. 해시 체인은 없다. Manager 자신이 이력을 고쳐 쓰는 것은 막지만 DB 관리자는 막지 못하며, PR 본문이 독립된 두 번째 기록이다. 쓰기 롤과 비밀번호를 CNPG에서 어떻게 선언하는지는 *미검증*.
- **행**(`sso_change_event`): 단계 전이마다 한 행, 수정 없음: `request_id`, `stage`, `actor_sub`, `actor_username`, `endpoint`, `idempotency_key`, `base_blob_sha`, `payload_sha256`, `pr_number`, `pr_url`, `merge_commit_sha`, `reason`, `detail`, `created_at`.
- **단계 열거** = D-MSSO-13 상태 기계 + 인가 결과: `denied`, `previewed`, `submitted`, `pr_open`, `unknown_recovering`, `merged`, `applied`, `rejected`, `failed`.
- **실패 시 닫힘**: `previewed`/`submitted` 행은 어떤 GitHub 호출보다 **먼저** 쓴다. 삽입이 실패하면 요청은 **503 `AUDIT_UNAVAILABLE`**로 거부되고 GitHub에는 아무것도 보내지 않는다. 이후 전이는 백그라운드로 재시도하며, 그 실패가 Git 상태를 바꾸지는 않는다.
- **기동**: DB가 같은 Application에 있어도 Pod가 DB보다 먼저 뜰 수 있다. Manager는 DB 없이 기동한다: `GET` 라우트는 동작하고, 연결 확인이 통과할 때까지 쓰기 라우트는 503이며, readiness는 감사 저장소를 따로 보고한다.

### D-MSSO-12 배포, 읽기 원천, 적용(applied) 판정

- Manager는 `beluga-platform`(네임스페이스 `platform-system`)이 배포하고 APISIX 뒤 **신규 호스트 `manager.<baseDomain>`**(현재 `manager.local.beluga.internal`)로 노출한다. `AGENTS.md` 도메인 레지스트리에 없으므로 롤아웃 ②b가 레지스트리와 `/etc/hosts` 안내에 추가한다. `app.ts`의 localhost 전용 CORS는 해당 origin 허용 목록으로 바꾼다.
- **클러스터의 읽기 원천은 하나(M3)**: `GET /api/v1/sso`와 미리보기 모두 같은 **GitHub 읽기 어댑터**(`main`의 `gitops/values/sso.yaml` blob + 커밋 SHA)를 쓴다. 화면에 **원천 커밋 SHA와 갱신 시각**을 표시해 미리보기가 무엇에 근거하는지 보이게 한다. Stage 2의 파일 어댑터(D-MSSO-1)는 **로컬 개발·테스트용**으로만 유지하며, 어댑터는 설정으로 고르고 클러스터 배포에서 미설정 시 파일 어댑터로 조용히 대체하지 않는다.
- **applied** = `beluga-platform`과 `beluga-data` **두** Application 모두 `status.sync.status`가 `Synced`이고 `status.sync.revision`이 PR의 `mergeCommitSha` **이거나 그 후손**(GitHub compare, *미검증*). ADR-0008이 제안한 계정이 미구현이므로 ArgoCD는 Kubernetes API로 읽는다(D-MSSO-16, 판정 기준 D-MSSO-17).
- **한계**: 무관한 이유로 `OutOfSync`이거나 뒤처진 Application이 있으면 변경이 이미 반영됐어도 요청은 `merged`("병합됨, 적용 대기")에 머문다. UI는 이를 알리고 해당 Application 링크를 보여주며, Manager는 드리프트 원인을 귀속하려 하지 않는다.
- 되돌리기는 정상 리뷰 게이트를 따르는 수동 revert PR이다. Manager의 "revert" 액션은 범위 밖이다.

### D-MSSO-13 요청 수명주기와 UI

```mermaid
stateDiagram-v2
    [*] --> denied: authorization deny (403)
    [*] --> previewed: dryRun accepted
    previewed --> submitted: submit, base not stale
    submitted --> pr_open: branch + PR created
    submitted --> unknown_recovering: timeout during GitHub call
    unknown_recovering --> pr_open: branch and PR found
    unknown_recovering --> submitted: branch only, PR re-created
    unknown_recovering --> failed: nothing found
    submitted --> failed: GitHub or conflict error
    pr_open --> merged: PR merged by a human
    pr_open --> rejected: closed unmerged
    merged --> applied: ArgoCD criterion in D-MSSO-12
    applied --> [*]
    rejected --> [*]
    failed --> [*]
    denied --> [*]
```

- **복구**: `unknown_recovering`에서 reconciler가 결정적 브랜치 이름으로 GitHub를 재조회한다. 브랜치와 PR이 있으면 `pr_open`. **브랜치만 있으면** PR을 다시 만든다(브랜치 기준 멱등). 둘 다 없으면 `failed`. **고아 PR**(PR은 있으나 대응 기록 없음)은 자동 인수하지 않고 로그와 관리자 화면에 보고한다.
- **잠금 해제**: `pr_open`에 걸린 요청(예: 닫지 않고 방치한 PR)은 단일 활성 요청 잠금을 쥔다. 해제는 수동이다: 관리자 전용 `POST /sso/change-requests/{id}/cancel` 또는 소유자 롤의 `sso_change_requests` SQL 절차 문서화. 취소는 **열린 PR을 먼저 닫고** 잠금을 풀며 사유와 함께 `failed` 감사 행을 남긴다. PR 닫기가 실패하면 잠금은 유지되고 실패를 감사 `detail`에 기록하며 502로 응답한다.
- `draft`는 브라우저에만 있고 감사하지 않는다. Manager는 웹훅을 노출하지 않고 GitHub와 ArgoCD를 폴링한다(*제안값*: 30초). SSO 화면은 `main`의 선언 상태를 보여주고, 진행 중 요청은 PR 링크와 단계가 있는 배너로 보여준다. UI는 서버의 편집 계약을 렌더할 뿐 허용 여부를 결정하지 않는다.

### D-MSSO-14 APISIX의 `allowedGroups` 집행(신규, 플랫폼 PR ②a)

- `sso.yaml`의 `gateway-oidc` 엔드포인트에 선택 필드 `allowedGroups: [<group>, ...]`를 추가한다. 필드가 **없을 때만** **그룹 제한 없음**(현재 동작)이므로 채우기 전에는 기존 라우트가 바뀌지 않는다. 빈 목록은 스키마와 `check-gateway-sso.py`가 거부하며 Manager도 쓰지 않는다(D-MSSO-8 불변식 1).
- `gitops/charts/beluga-data/templates/10-apisix-route.yaml`에서 `openid-connect` 뒤, 업스트림 앞에 `serverless-post-function`(access 단계, Lua)을 두어 `openid-connect`가 세션 검증 후 저장한 사용자 정보의 그룹을 읽고, `allowedGroups`와 하나도 겹치지 않으면 **403**으로 응답한다. 원천: `openid-connect`가 직접 설정한 `X-Userinfo` 값(`set_userinfo_header: true` 필요); 3.17.0은 `ctx.external_user`를 설정하지 않는다. 이 라우트의 `proxy-rewrite`는 `X-Userinfo`를 제거하지 **않으며**(rewrite 단계라 Lua보다 먼저 돈다) Lua가 검사 직후 제거한다. **클라이언트가 보낸 `X-Userinfo`는 절대 신뢰하지 않는다**: 3.17.0 소스로 확인했다(`openid-connect.lua`: `rewrite` 시작 시 클라이언트 헤더를 지우고 인증 후에만 `X-Userinfo`를 설정). 렌더 검사가 단계와 순서를 단언한다.
- **회수 지연(알려진 한계)**: `openid-connect`가 사용자 정보를 게이트웨이 세션에 캐시하므로, 그룹에서 사용자를 빼도 세션이 만료되거나 재수립될 때까지 반영되지 않는다. 완화: (a) 게이트웨이 세션 수명 상한(1시간, `allowedGroups`가 있는 라우트에 `session.absolute_timeout: 3600`으로 설정); (b) 즉시 차단 절차: 원천(LDAP)에서 그룹 제거 후 Keycloak 관리 콘솔 또는 Admin API로 해당 사용자 세션을 로그아웃(엔드포인트 *미검증*)하고 다음 요청이 재인증을 요구하는지 확인한다. Keycloak 로그아웃이 APISIX 세션 쿠키를 무효화하는지는 *미검증*이며, 대체 수단은 `APISIX_OIDC_SESSION_SECRET` 교체(전체 세션 무효화, 효과 *미검증*)다. **②a 확인 항목**: Lua 검사가 매 요청 무엇을 읽는지(세션 캐시 사용자 정보 대 새 조회)를 확인해 기록한다.
- `groups` 클레임은 `apisix-gateway` 클라이언트에 `groups` 스코프가 이미 있어(현재 상태) 존재한다. 실제 토큰으로 확인할 것: 클레임 이름; 값 형식(`admins` vs `/admins`); `X-Userinfo`가 base64 인코딩 JSON인지; Keycloak groups 매퍼의 `userinfo.token.claim`이 켜져 있는지(액세스 토큰뿐 아니라 사용자 정보에도 `groups`가 있어야 함).
- CI 계약: `check-gateway-sso.py`는 `allowedGroups`가 있는 모든 엔드포인트가 정확히 그 그룹으로 `openid-connect` 뒤에 검사를 렌더하는지, Lua 허용 테이블(그룹 리터럴 포함)이 `allowedGroups`와 일치하는지 단언한다. **`selfHeal`과 충돌하지 않는 라이브 검증**: ②a PR이 실제 값을 `gitops/values/sso.yaml`에 커밋하고 ArgoCD가 반영한다. 임시 오버라이드는 쓰지 않는다(수동 `kubectl apply`는 되돌려진다). **결정됨(소유자, 2026-10-17)**: 커밋 값은 `flink`와 `filer` 모두 `allowedGroups: [admins, engineers]`이며, `catalog-ui`는 필드 없이 잠근다(그룹 검사 없음, 현행 유지). `tests/20-gateway-sso.sh`는 `flink`에서 `beluga-admin` 200 / `beluga-engineer` 200 / `beluga-analyst` 403, `filer`에서 `beluga-engineer` 200 / `beluga-analyst` 403을 단언한다(403 본문에 `Forbidden: group not allowed`가 있어야 하므로 다른 계층의 403은 통과하지 못한다). 403 증명은 `analysts`가 목록 밖이라는 점에 기대며, engineers는 Flink UI 접근을 유지한다. 구현: Helm 헬퍼 `beluga.ssoGroupGuard`가 `serverless-post-function`(access 단계)을 렌더하고, `allowedGroups`가 있는 라우트는 `set_userinfo_header: true`, `session.absolute_timeout: 3600`(1시간 상한; 키는 3.17.0 스키마에 있음)을 쓰며 `proxy-rewrite`에서 `X-Userinfo` 제거를 뺀다(rewrite 단계가 Lua보다 먼저 돈다). 3.17.0 소스로 확인: `openid-connect`는 `rewrite` 시작 시 클라이언트의 `X-Userinfo`를 지우고 세션 인증 성공 후 base64(JSON userinfo)로 채운다; `ctx.external_user`는 설정되지 않으므로 이 헤더가 원천이다. Lua는 `admins` / `/admins`를 정규화하고, 헤더 없음·base64/JSON 오류·`groups` 없음이면 403으로 닫히며(fail-closed) `X-Userinfo`를 직접 제거한다. Keycloak groups 매퍼는 이미 `full.path: false`, `userinfo.token.claim: true`다. 요청마다 읽는 것은 세션에 캐시된 사용자 정보이며(새 조회 없음) 그래서 위의 회수 지연이 생긴다. 이 사실들의 라이브 확인은 ②a 라이브 실행이 기록하며 여기에는 포함하지 않는다.
- 탈출구: `allowedGroups`를 지우면(또는 `mode: none`) 검사가 사라진다. 비용: 게이트웨이 설정의 Lua, APISIX 업그레이드 시 호환 유지 부담.

### D-MSSO-15 kubelet이 마운트하는 Secret으로 GitHub App 자격 주입(롤아웃 ④)

- `platform-system`의 Secret `manager-github-app`은 소유자가 만들며 Git에 두지 않는다. 키는 `app-id`, `installation-id`, `private-key.pem`. `domain-api`는 `GITHUB_APP_ID`·`GITHUB_APP_INSTALLATION_ID`를 optional `secretKeyRef`로, 개인 키를 파일 `GITHUB_APP_PRIVATE_KEY_FILE=/var/run/secrets/github-app/private-key.pem`(Secret 볼륨, `items`는 `private-key.pem`만, `defaultMode: 0440`, `optional: true`, D-MSSO-15a 참고)로 읽는다. writer는 두 ID가 모두 숫자이고 키 파일을 읽을 수 있을 때만 연결하며, 아니면 `undefined`가 되어 제출·취소는 롤아웃 ③과 똑같이 `503 GIT_WRITER_UNCONFIGURED`로 답하고 조정 루프도 없다. 값 없이 "미구성" 로그 한 줄만 남긴다.
- JWT는 `node:crypto`의 RS256(새 의존성 없음): `iat = now-60`, `exp = now+540`, `iss = App ID`. 설치 토큰(`POST /app/installations/{id}/access_tokens`)은 `expires_at` 5분 전까지 메모리에 캐시한다. 키·JWT·토큰은 로그나 응답에 나가지 않는다.
- **D-MSSO-10과의 차이**: D-MSSO-10은 Secret에 대한 `get` `Role`을 요구했다. 키를 kubelet이 마운트하므로 파드는 **Secret에 대한 Kubernetes API 권한이 필요 없다**. 그런 Role은 없고, `platform-system`의 어떤 `Role`이든 Secret 접근을 주면 `check-manager-github.py`가 실패한다. *비용*: 키 교체는 kubelet 동기화 주기(약 1분)로 반영된다. optional Secret이라 Secret이 없으면 writer가 조용히 꺼진다(`gitWriterConfigured: false`와 헬스로 확인). *탈출구*: Secret을 삭제하고 재시작하거나 `SSO_WRITE_ENABLED`를 `false`로 둔다. writer가 사라지고 읽기는 계속된다.

**D-MSSO-15a 키 파일 모드 0440.** 초안은 `0400`이었으나 그러면 파일 소유자가 root라 kubelet이 fsGroup 읽기 비트를 더해 줄 때만 uid 1000이 읽는다. 키 볼륨은 이제 롤아웃 ③에서 라이브로 검증된 `manager-db-password` 볼륨과 같은 패턴인 `0440` + 파드 `fsGroup: 1000`을 쓴다. `scripts/ci/check-manager-github.py`가 모드 `0440`과 `fsGroup`/`runAsUser` `1000`을 검증하며, `0400`과 `fsGroup` 누락이 실패하는지 자체 시험한다. *비용*: 그룹(gid 1000, Manager 컨테이너뿐)이 키를 읽을 수 있으며 이는 DB 비밀번호와 같은 노출이다. *탈출구*: 필요 없음. `0400`으로 되돌리려면 kubelet 동작을 검증한 뒤에만.

### D-MSSO-16 Kubernetes API로 ArgoCD 읽기(롤아웃 ④)

- ADR-0008의 읽기 전용 ArgoCD 계정이 미구현이므로 `applied` 판정은 Kubernetes API로 두 `Application`을 읽는다. ServiceAccount `manager-domain-api`(`platform-system`, `automountServiceAccountToken: false`); 네임스페이스 `argocd`의 `Role manager-argocd-app-reader`: `argoproj.io` `applications`, 동사 **`[get]`**, `resourceNames` **`[beluga-platform, beluga-data]`**; 이 ServiceAccount에 대한 `RoleBinding`. `list`·`watch`·와일드카드가 없고 다른 Application은 읽을 수 없다.
- 파드는 `automountServiceAccountToken: false`를 유지하고 대신 `/var/run/secrets/kube-api`에 projected 볼륨(`serviceAccountToken`, `expirationSeconds: 3600`, 경로 `token`, 그리고 `kube-root-ca.crt`의 `ca.crt`)을 마운트한다. 환경변수: `KUBE_API_TOKEN_FILE`, `KUBE_API_CA_FILE`, `KUBE_API_URL=https://kubernetes.default.svc`. 코드는 호출마다 토큰 파일을 다시 읽는다(kubelet이 회전시킨다). 파일이 없으면 reader는 `undefined`이고 요청은 `merged`에 머문다.
- 네트워크: `argocd`의 NetworkPolicy는 ArgoCD 파드를 선택할 뿐 API 서버 호출에는 영향이 없다. `platform-system`에는 default-deny가 없어 `kubernetes.default.svc`와 `api.github.com:443`에 허용 규칙이 필요 없다(default-deny를 도입하면 `manager.yaml`의 기존 주석과 함께 다시 본다). *2026-12-04 갱신(D-NP-PS-1):* 이제 `platform-system`에 default-deny가 있고 두 경로 모두 명시 허용된다(`platform-system-kube-apiserver-egress`, `manager-domain-api-github-egress`).
- *비용*: `argocd`의 RBAC 객체를 이제 `beluga-platform`이 소유하며, `argocd`가 보안 기준선 인벤토리에 워크로드 없는 참조 네임스페이스로 나타난다. *탈출구*: `Role`/`RoleBinding`을 제거하면 요청은 `merged`에서 멈춘다. ADR-0008이 들어오면 reader를 바꾸고 이 Role을 없앤다.

### D-MSSO-17 `applied` 판정 기준

**두** Application 모두 `status.sync.status == "Synced"` **이고** `status.sync.revision` R이 GitHub compare `GET /repos/{owner}/{repo}/compare/{mergeCommitSha}...{R}`의 `status`가 `identical` 또는 `ahead`여야 한다. 그 밖(`OutOfSync`, API 오류, `diverged`, `behind`)은 요청을 `merged`에 둔다. D-MSSO-12의 "병합 커밋의 후손" 표현을 확정한 것이다.

### D-MSSO-18 조정 루프(reconciler)

프로세스 내 주기 실행(`SSO_RECONCILE_INTERVAL_MS`, 기본 30000, 최소 5000, 차트는 설정하지 않음), single-flight(틱이 겹치지 않음), 감사 저장소 **와** writer가 모두 구성됐을 때만 시작, 종료 시 정지. 모든 전이는 compare-and-set(`UPDATE ... WHERE id = $1 AND stage = $expected`)이라 두 번째 레플리카나 경합하는 취소가 이중 전이를 만들 수 없고, CAS에 지면 아무 일도 하지 않는다.

- 120초보다 오래된 `submitted`(호출 중 프로세스 사망)와 `unknown_recovering`: 결정적 브랜치로 브랜치와 PR을 조회한다(요청 생성 시각 5분 전 이후에 만들어진 PR만 인정, D-MSSO-19a). PR 있음: `pr_open`. 브랜치만 있음: 멱등한 `createChangePr`(D-MSSO-19)를 다시 실행하며, `unknown_recovering` 행은 먼저 감사되는 `unknown_recovering -> submitted` 전이를 거친 뒤 `-> pr_open`으로 간다(D-MSSO-18e). 둘 다 없음: `failed`(detail `{reason: "not found on GitHub"}`).
- `pr_open`: 병합되면 `merged`(`merge_commit_sha` 기록), 병합 없이 닫히면 `rejected`. `merged`: D-MSSO-17이 참이면 `applied`.
- 기록 없는 열린 `sso/*` PR(고아)은 PR 번호당 한 번 로그만 남기고 채택하지 않는다. GitHub 오류는 로그를 남기고 다음 틱에 재시도하며, 위 규칙 외에는 단계를 바꾸지 않는다.
- *비용*: `replicas: 1`에서 폴링 지연은 최대 한 주기. *탈출구*: writer Secret을 없애면(D-MSSO-15) 루프가 멈춘다.

리뷰 보강(모두 위의 compare-and-set 규칙을 지킨다):

- **D-MSSO-18b 레플리카 간 임대(lease).** 틱은 전용 풀 연결에서 세션 어드바이저리 락 `pg_try_advisory_lock(8240170002)`를 잡은 동안에만 실행된다. `finally`에서 해제하고, 죽은 레플리카는 연결과 함께 락을 잃으며, 락을 못 잡은 틱은 건너뛴다. *비용*: 틱 동안 풀 연결 하나(풀 최대 4). *탈출구*: 락을 쥔 백엔드를 종료한다. 락 키는 `pg_locks`에서 보이는 리터럴이다.
- **D-MSSO-18c 고아 PR 보상.** 제출 라우트나 조정 루프가 PR을 만들었거나 찾았지만 `pr_open` compare-and-set에 졌고 행이 이미 `failed`/`rejected`(그 사이 취소)이면 그 PR은 열린 채 추적되지 않는다. 최선 노력으로 닫고, 행의 현재 단계와 detail `{compensation: "closed_orphan_pr", prNumber}`로 감사 이벤트를 남긴다(닫기 실패 시 `close_orphan_pr_failed`와 로그 한 줄, 제출은 `409 REQUEST_NOT_ACTIVE`로 답한다). *비용*: 드문 경합에서 GitHub 호출 한 번과 감사 행 하나. *탈출구*: PR을 수동으로 닫는다.
- **D-MSSO-18d 정상 종료.** SIGTERM/SIGINT에서 타이머를 멈추고, 진행 중인 틱을 최대 10초 기다린 뒤 종료한다. 남은 일은 다음 틱(이 레플리카든 다른 레플리카든)이 복구한다.
- **D-MSSO-18e 복구 전이.** 브랜치만 있는 복구 경로는 ADR 상태도대로 `unknown_recovering -> submitted -> pr_open` 두 번의 감사되는 compare-and-set 전이를 기록한다. writer 입력은 첫 전이 전에 재구성하므로, 재구성할 수 없는 요청은 단계를 유지한다.
- **D-MSSO-18f 취소와 진행 중 제출.** `updated_at`이 120초보다 어린 `submitted` 행의 취소는 `409 REQUEST_IN_FLIGHT`로 답한다(제출 라우트가 아직 PR을 만드는 중일 수 있음). 나머지는 보상(18c)이 맡는다. *비용*: 정말 멈춘 요청을 취소하려면 최대 120초 기다려야 할 수 있다.
- **D-MSSO-18g 취소 감사 순서(D-MSSO-11, fail-closed).** 취소는 GitHub 호출 전에 행의 현재 단계와 detail `{cancel: "requested", by: <sub>}`인 이벤트를 먼저 삽입한다. 삽입이 실패하면 `503 AUDIT_UNAVAILABLE`로 답하고 GitHub는 호출하지 않는다. *비용*: 취소마다 감사 행 하나가 늘어난다.
- **D-MSSO-18h 오래된 `submitted` 갱신.** 오래된 `submitted` 행을 복구하기 전에 조정 루프는 `submitted -> submitted` compare-and-set으로 `updated_at`을 갱신한다(감사 이벤트 1건, detail `{recovery: "started"}`). 그래서 취소의 진행 중 유예(D-MSSO-18f)가 제한된 쓰기 전체에 걸린다. CAS에 지면 그 행을 건너뛴다. 비용: 복구마다 감사 행 1건. 탈출구: 갱신을 빼고 D-MSSO-18i/18j에 의존한다.
- **D-MSSO-18i 취소의 낙관적 버전.** 취소의 compare-and-set은 읽고 유예를 확인한 행의 `updated_at`(Postgres 텍스트로 비교해 마이크로초 보존, `ChangeRecord.version`)도 같아야 통과한다. 조정 루프의 `submitted -> submitted` 터치(복구 쓰기)가 취소의 읽기와 CAS 사이에 끼어드는 틈을 닫는다. 비용: 갱신과 경합한 취소는 409로 재시도해야 하며, 이미 닫은 PR은 닫힌 채 유지. 탈출구: `expectedVersion` 생략.
- **D-MSSO-18j 종결 레코드 고아 PR 청소.** 매 틱마다 종결(`failed` 또는 `rejected`, D-MSSO-18m) 요청의 브랜치에서 열린 PR을 찾아 닫는다(감사 detail `{compensation:"closed_orphan_pr", source:"sweep"}`). D-MSSO-18c 보상이 유실됐을 때의 백스톱이며, 레코드 없는 PR은 상한이 있는 열린 PR 목록에서 로그만 남긴다. 비용: D-MSSO-18k. 탈출구: 청소 메서드 제거.
- **D-MSSO-18k 레코드 기반 청소.** 청소는 저장소가 구동한다(`listRecentTerminal`: 최근 7일 안에 갱신된 종결 요청을 최근 갱신순으로 틱당 최대 20건). 레코드마다 GitHub에 `head=<owner>:<branch>`로 묻고(D-MSSO-19a `notBefore` 적용), 그래서 5페이지 열린 PR 목록(D-MSSO-19c) 밖의 고아도 닫는다. 레코드는 복제본당 메모리상 10분에 한 번만 다시 묻는다. 비용: 10분당 GitHub 읽기 최대 20회와 고아당 닫기 1회. 창 안에 20건을 넘는 적체가 있으면 가장 오래된 행이 밀린다. 탈출구: 창/배치 상수 조정 또는 PR 수동 종료.
- **D-MSSO-18l head 저장소 가드.** head 저장소가 설정된 `owner/repo`인 PR만 우리 것이다(`listOpenSsoPrs`, `findPrByBranch`, `getPr`). `sso/*` 브랜치 이름을 재사용한 포크 PR은 무시하며 닫거나 채택하지 않는다. head 저장소가 없는 PR(삭제된 포크)도 우리 것이 아니다. 비용: 필드 읽기뿐. 탈출구: 불필요(클라이언트가 돌려주는 범위만 좁힌다).
- **D-MSSO-18m rejected도 청소.** PR을 닫힘(미병합)으로 읽은 뒤 `pr_open -> rejected` CAS 전에 사람이 다시 열면 `rejected`와 열린 PR이 남는다. 청소는 `rejected`를 `failed`와 같게 취급해 닫는다. 비용: 7일 창 안에서 rejected 요청의 PR을 사람이 다시 열면 다시 닫힌다. 탈출구: 청소를 `failed`로 한정.

### D-MSSO-19 멱등한 `createChangePr`

ref 생성(422 "Reference already exists": ref를 읽고 브랜치가 있으면 계속); 브랜치에 `PUT` contents(`sha` = 브랜치의 blob, 첫 쓰기는 `baseBlobSha`; 브랜치 파일이 이미 목표와 같으면 쓰기를 건너뜀); PR 생성 `head=<branch>` `base=main`(422 "A pull request already exists": `<owner>:<branch>`로 조회해 반환). 내용 쓰기의 `409`/`422`는 `GitWriteError` 충돌, `401`/`403`/`404`는 `rejected`, 타임아웃·`5xx`·네트워크 오류는 `unknown`. 커밋 메시지: `chore(sso): <endpoint> allowedGroups via Manager`, 빈 줄, `Requested-by: <username> (<sub>)`. PR 본문에는 요청자, 사유(백틱 제거 후 코드 펜스 안에 렌더), `baseBlobSha`, `sourceCommitSha`, `diff` 블록의 diff가 들어간다. writer는 `^sso/(flink|filer)-[0-9a-f]{12}$`에 맞지 않는 브랜치와 `gitops/values/sso.yaml` 이외의 경로를 거부하며 **병합 호출이 없다**.

- **D-MSSO-19a 브랜치/PR 채택 제한.** 브랜치는 키의 앞 16진수 12자에서 파생되므로 서로 다른 두 키가 같은 브랜치를 가리킬 수 있다. `store.submit`(기존 어드바이저리 락 안)은 브랜치가 이미 어떤 행에 속한 새 키를 `409 IDEMPOTENCY_KEY_COLLISION`으로 거부한다(클라이언트는 새 키로 재시도하고 웹 UI는 키를 다시 만든다). 복구와 취소는 브랜치로 찾은 PR의 `created_at`이 요청 `createdAt`의 5분 전 이후일 때만 채택한다. *비용*: 쌍당 2^48분의 1 충돌은 재시도 한 번을 요구하고, `created_at`을 읽을 수 없는 PR은 채택하지 않는다. *탈출구*: 수동으로 닫거나 채택한다.
- **D-MSSO-19b 전체 기한.** 한 번의 `createChangePr`(모든 호출, 401 재시도, 토큰 갱신 포함)은 60초 예산(`CREATE_PR_DEADLINE_MS`)을 가지며 이는 `submitted` 행의 유예 120초보다 짧다. 초과하면 `unknown` 종류의 `GitWriteError`가 되어 요청은 `unknown_recovering`이 되고 복구된다.
- **D-MSSO-19c 페이지네이션.** 고아 스캔(`listOpenSsoPrs`)은 `Link: rel="next"`를 따라 100개씩 최대 5페이지를 읽는다. 다음 URL은 헤더 값이 아니라 클라이언트가 만든다.
- **D-MSSO-19d 경합에 안전한 내용 쓰기.** 내용 `PUT`이 `409`/`422`이면 브랜치 파일을 다시 읽는다. 목표 내용과 같으면(다른 인스턴스가 같은 변경을 썼음) PR 단계로 계속하고, 아니면 충돌이다.

## API

모든 신규 라우트는 `/api/v1` 아래이며 Stage 2의 `GET /api/v1/sso`가 읽기 쪽이다:

| 라우트 | 목적 | 주요 오류 |
|---|---|---|
| `POST /sso/change-requests?dryRun=true` | 패치를 검증하고 diff와 `baseBlobSha`를 반환(의미 비교, helm 없음); 감사 행을 쓴다 | 400, 401, 403, 422, 503 |
| `POST /sso/change-requests` (`Idempotency-Key`) | 브랜치와 PR을 만들고 기록을 반환 | 401, 403, 409 `STALE_BASE`/`OPEN_REQUEST_EXISTS`, 422, 502, 503 |
| `GET /sso/change-requests/{id}` | 한 요청의 현재 단계 | 401, 403, 404 |
| `POST /sso/change-requests/{id}/cancel` | 관리자: 열린 PR을 닫고 잠금 해제(D-MSSO-13) | 401, 403, 404, 409, 502 |

상태 코드: 401 토큰 무효; 403 `admins` 아님; 503 감사 불가·인증 미구성·소비자 미배포; 502 감사 행 작성 후 GitHub 실패.

```json
{
  "id": "0b6f6f0e-2a3c-4a53-9f1d-0d0c2f4e9a11",
  "stage": "pr_open",
  "endpoint": "flink",
  "patch": { "allowedGroups": ["admins", "engineers"] },
  "baseBlobSha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "sourceCommitSha": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "branch": "sso/flink-3f9a1c7e5b2d",
  "pr": { "number": 0, "url": "https://github.com/dasomel/beluga/pull/0" },
  "mergeCommitSha": null,
  "diff": "--- a/gitops/values/sso.yaml\n+++ b/gitops/values/sso.yaml\n..."
}
```

(자리표시 값이며 실제 SHA나 PR 번호가 아닙니다.)

## 결과

### 긍정적
- 유일한 편집 설정이 게이트웨이에서 실제로 테스트된 효과를 가지며, 접근 축소는 리뷰, 독립 리뷰 게이트, ArgoCD 반영을 거친다.
- Manager에 클러스터 쓰기 자격증명이 없고, 인가와 감사에 Application 간 의존이 없다.
- 편집 계약이 서버 한 곳에 있고 머지 시점에 CI가 다시 검사한다.

### 부정적
- 신규 플랫폼 작업: 게이트웨이 소비자(Lua), Keycloak 클라이언트, 전용 CNPG 클러스터, Manager 배포, 신규 호스트, GitHub App과 그 Secret/Role/ruleset.
- 인가가 프로세스 내에 있어 OPA 후속 전까지 ADR-0002와 다르다.
- 감사 DB나 GitHub가 내려가면 쓰기를 못 한다(의도).
- 계약이 의도적으로 좁고, 필드를 더 여는 것은 동인 5에 따른 별도 결정이다.

## 위험과 완화

| 위험 | 완화 |
|---|---|
| Lua 검사가 그룹을 잘못 읽어 전원이 잠김 | 모든 목록에 `admins` 강제; 목록 없음 = 제한 없음; 라이브 200/403 테스트(tests/20); 복구는 수동 revert PR. |
| 그룹 제거가 게이트웨이 세션 만료 전까지 반영되지 않음 | 세션 수명 상한(*제안값*: 1시간)과 D-MSSO-14의 즉시 차단 절차. |
| 클라이언트가 `X-Userinfo`를 위조 | 신뢰하지 않음: 함수가 `openid-connect`의 덮어쓰기 뒤에 실행되고 CI가 순서를 단언(D-MSSO-14). |
| App 개인 키 탈취 | 좁은 저장소·권한, 쓰기를 `sso/*`로 제한하는 ruleset, 상수 파일 경로, 키 재발급으로 교체(절차 *미검증*). |
| stale PR 머지 | CI 재검증 + "최신 상태 필수" 브랜치 보호(D-MSSO-9). |
| 감사 DB 장애로 모든 편집 차단 | 수용(실패 시 닫힘); 수동 GitOps 편집은 가능. |
| 막힌 활성 요청이 새 요청을 차단 | 관리자 취소 / SQL 절차(D-MSSO-13). |
| `reason` 텍스트로 PR에 Markdown/링크 주입 | 길이 제한, 이스케이프 렌더, 지시로 해석하지 않음. |

## 오너 확인 질문

1. **GitHub App과 Secret을 만들 것인가**(App ID, 설치 ID, 개인 키를 `platform-system`에), 그리고 App 쓰기를 `refs/heads/sso/*`로 제한하는 ruleset을 적용할 것인가?
   - *권고*: 예, 롤아웃 ④ 전에.
2. **Secret을 DR 및 Kakao 재배포 체크리스트에 추가할 것인가?**
   - *권고*: 예, Git에 없다.
3. **`main` 브랜치 보호에서 `independent-review`와 "머지 전 최신 상태"를 요구할 것인가?**
   - *권고*: 쓰기 경로를 켜기 전에 둘 다 예.
4. **ADR-0008과의 순서**: `applied` 판정에는 읽기 전용 ArgoCD 계정이 필요하다.
   - *권고*: 그 계정을 먼저 반영하거나, `applied` 없이(`merged`까지) 출시.
5. **라이브 realm의 `groups` 클레임 이름, `admins` 값 형식, `X-Userinfo` 인코딩, Keycloak groups 매퍼의 `userinfo.token.claim` 설정.**
   - *권고*: 인가 코드와 Lua 검사를 쓰기 전에 실제 토큰과 사용자 정보에서 읽는다.

(2026-10-17 소유자가 답해 제거: ②a 커밋 기본값 — `flink`와 `filer` 모두 `allowedGroups: [admins, engineers]`, `catalog-ui`는 필드 없이 잠금(D-MSSO-14 참조); 편집 가능 필드 — `allowedGroups`만; Manager 네임스페이스 — `platform-system`; 감사 저장소 위치 — 전용 클러스터; 첫 반복 인가 엔진 — 프로세스 내.)

## 소유자 수동 작업(요약, 상세 런북은 후속)

1. Contents/Pull requests write와 Metadata read 권한의 GitHub App을 만들고 `dasomel/beluga`에만 설치한다. 개인 키(PEM)를 발급한다.
2. `platform-system`에 App Secret을 만들고(커밋 금지) DR 및 Kakao 재배포 체크리스트(`csp/kakao-cloud/README.ko.md`)에 추가한다. Manager 파드는 다음 기동 때 Secret을 읽으므로(optional Secret이 없으면 writer만 꺼진 채 뜬다) 만든 뒤 Deployment를 재시작한다:

   ```bash
   kubectl create secret generic manager-github-app -n platform-system \
     --from-literal=app-id=<APP_ID> --from-literal=installation-id=<INSTALLATION_ID> \
     --from-file=private-key.pem=<private-key.pem 경로>
   kubectl rollout restart deployment/manager-domain-api -n platform-system
   ```

3. ruleset과 브랜치 보호를 설정한다. `refs/heads/main` ruleset: PR과 `independent-review` 상태 필수, "머지 전 최신 상태 필수", **App에 대한 bypass 주체 없음**. ruleset은 한 주체에게 특정 브랜치 패턴만 쓰기를 허용할 수 없다: `main` ruleset에 bypass가 없으면 App은 `main`에 직접 푸시할 수 없고 필수 조건을 충족한 PR을 거쳐야만 `main`이 바뀐다. 다만 병합 능력이 사라지는 것은 아니다: `Contents: write`는 병합 API에도 충분하므로 유출된 키로 필수 상태를 충족한 PR을 병합할 수 있다(`independent-review` 상태는 절차적 통제라 쓰기 권한자는 누구나 게시할 수 있다). Manager가 병합하지 않는 것은 권한이 아니라 코드(병합 호출 없음)의 속성이다. 브랜치 생성까지 제한하려면 `refs/heads/sso/**`를 제외한 모든 브랜치에 Restrict creations를 건 브랜치 ruleset을 두고 bypass 목록을 저장소 관리자로 한정한다(Dependabot 같은 다른 자동화도 항목이 필요하다; *미검증*). Secret을 만든 뒤 `tests/25-manager-sso-github.sh --create-pr`로 확인한다: `sso/flink-*` PR 하나를 열고, 재생하고, 취소하며 병합하지 않는다.
4. 신규 호스트 `manager.local.beluga.internal`을 승인한다.

## 롤아웃과 후속 작업

- **① 결정 문서**: 본 ADR(과 한국어판) 리뷰 후 병합. *수용 기준*: head SHA에 대한 독립 리뷰 PASS.
- **②a 플랫폼 소비자(GitOps PR)**: `sso.yaml` 스키마의 `allowedGroups`, `10-apisix-route.yaml`의 Lua 검사, 커밋 기본값, 세션 상한, `check-gateway-sso.py` 계약과 자체 테스트, `tests/20-gateway-sso.sh`의 200/403 케이스. *수용 기준*: `check-gateway-sso.py`가 음성 자체 테스트(검사 누락, 순서 오류, 그룹 불일치)와 함께 통과; 라이브에서 ArgoCD가 커밋 값을 반영한 뒤 레지스트리 호스트(Service만이 아님)에서 `flink`는 `beluga-admin` 200 / `beluga-engineer` 403, `filer`는 `beluga-engineer` 200 / `beluga-analyst` 403; 이 라이브 통과가 Manager 편집 스위치를 켜는 조건이다.
- **②b Manager 배포, 신원, 읽기**: `platform-system`의 Deployment/Application, `manager.<baseDomain>` APISIX 라우트(`AGENTS.md` 레지스트리와 `/etc/hosts` 안내에 추가), `keycloak-clients`를 통한 Keycloak 클라이언트 `beluga-manager`, JWT 검증(RS256 고정), 단위 테스트가 있는 프로세스 내 `admins` 인가, 화면에 원천 SHA/시각을 보여주는 GitHub 읽기 어댑터. *수용 기준*: 게이트웨이를 통한 신규 호스트 로그인; 미인증 401, 비`admins` 403; `GET /sso`가 `main` SHA를 표시.
  - *상태(배포 PR, 사실만)*: `beluga-platform` 차트가 `manager-domain-api`와 `manager-web`(각 replica 1, 네임스페이스 `platform-system`, main f48b2b5에서 게시된 이미지를 digest로 고정, `VERSIONS.md`에 기록), `manager.<baseDomain>`용 `ApisixRoute` `manager`(`/api/*`는 Domain API, 나머지는 SPA, 게이트웨이 `openid-connect` 없음, 두 항목 모두 `limit-req`), 그리고 공개 Keycloak 클라이언트 `beluga-manager`(PKCE `S256`, `directAccessGrants` 끔, `full.path=true`인 클라이언트 전용 `groups` 매퍼와 audience 매퍼, 공유 `groups` 스코프는 의도적으로 미할당)를 realm import와 `keycloak-clients` Job 양쪽에 선언한다. `sso.yaml`에 엔드포인트 `manager`(`app-oidc`)가 있다. SPA 기본 스코프 `groups`는 이 클라이언트에서 `invalid_scope`로 거부되므로 `config.json`은 `openid profile email`을 요청한다. web과 API가 같은 origin이라 `app.ts`의 localhost CORS는 건드리지 않는다. 위 수용 기준(신규 호스트 로그인, 401, 비`admins` 403, `GET /sso`의 `main` SHA 표시)은 이 변경에서 라이브 클러스터로 실행하지 않았다.
- **③ 감사 DB, 멱등성, 미리보기**: 전용 CNPG 클러스터, 마이그레이션, 쓰기 롤, `file_path`·부분 유니크 인덱스·advisory lock이 있는 `sso_change_requests`, 멱등성, stale 판정, 의미 비교 미리보기, PR용 CI 계약과 helm 렌더 검사. *수용 기준*: DB를 내리면 GitHub 호출 없이 쓰기 503; 동시 제출은 활성 요청 하나; 그룹 집합이 같으면 422; 불변식 위반은 422.
- **④ GitHub App 쓰기와 UI**(*상태*: PR #300(코드)과 #301(이미지 핀 8140a06)로 병합, 2026-10-19 Kakao 클러스터에서 라이브 확인("구현 요약" 참조); 소유자의 Secret이 없으면 모두 비활성이다, D-MSSO-15~19 참조): App 어댑터(kubelet이 마운트하는 Secret의 키, Secret Role 없음), 제출, 복구, 취소, 폼, diff 미리보기, 배너, PR·ArgoCD 폴링(Kubernetes API, D-MSSO-16). *수용 기준*: PR은 `sso/*`에서만 생성; 재시도는 같은 기록 반환; 두 Application이 모두 `mergeCommitSha` 이상에서 `Synced`일 때만 `applied`; 무관한 `OutOfSync`는 `merged`에 머문다.

## 구현 요약(2026-10-22)

네 롤아웃 모두 `main`에 병합되었다. 사실만 적으며, 설계 근거는 위 결정 항목에 있다.

| 롤아웃 | PR | 존재하는 것 |
|---|---|---|
| ① 결정 | 본 ADR | D-MSSO-6..14 |
| ②a/②b 소비자·신원·읽기 | #282, #283-#290 | 게이트웨이 `allowedGroups` Lua 검사; Keycloak PKCE 로그인이 있는 `manager.<baseDomain>`; `GET /api/v1/sso` |
| ③ 감사 DB, 미리보기 | #292, #293(핀), #299(`tests/24`) | CNPG `manager-db`, append-only `sso_change_event`, 부분 유니크 인덱스가 있는 `sso_change_requests`, 멱등성, stale 감지, 의미 미리보기 |
| ④ GitHub App 쓰기, UI | #300(코드), #301(핀 8140a06) | 아래 |

**④ 상세(D-MSSO-15..19)**
- domain-api: GitHub App 쓰기 어댑터(`node:crypto` RS256 JWT, 설치 토큰은 만료 5분 전까지 캐시, 머지 호출 없음, 브랜치는 `sso/(flink|filer)-<12 hex>`, 파일은 `gitops/values/sso.yaml`만); Kubernetes API 경유 ArgoCD 리더; 30초 reconciler(단일 실행, Postgres advisory lock 리스, CAS 전이, `submitted`/`unknown_recovering` 복구, `failed`/`rejected` 기록 기반 스윕, 포크 PR 차단 head-repo 가드); 고아 PR을 닫는 보상 처리; 버전 검사 CAS와 409 `REQUEST_IN_FLIGHT` 유예가 있는 취소.
- 라우트: `GET /sso/change-requests/contract`, `GET /sso/change-requests?status=open`, `POST /sso/change-requests/{id}/cancel`; 헬스 컴포넌트 `gitWriter`, `argocdReader`; 오류 코드 `REQUEST_NOT_ACTIVE`, `GITHUB_UNAVAILABLE`, `REQUEST_IN_FLIGHT`, `IDEMPOTENCY_KEY_COLLISION`.
- 웹: contract 기반 관리자 편집 폼, diff 미리보기, 초안당 Idempotency-Key 하나, 30초 폴링 진행 요청 배너, 페이지 안 확인 단계가 있는 취소.
- 차트와 CI: ServiceAccount `manager-domain-api`, Role `manager-argocd-app-reader`(`beluga-platform`·`beluga-data` get만), projected 토큰 볼륨, 선택적 `manager-github-app` Secret 볼륨과 env; `make validate`의 `scripts/ci/check-manager-github.py`; 라이브 `tests/25-manager-sso-github.sh`.
- Secret이 없으면 모두 비활성이다: 제출과 취소는 503 `GIT_WRITER_UNCONFIGURED`, reconciler는 시작하지 않는다.
- 리뷰: Codex 4라운드(취소 대 진행 중 PR, stale-submitted 경합, 버전 검사 취소, rejected/포크/페이지 상한)를 각각 저장소 테스트로 재현해 고쳤고, 독립 opus PASS와 마지막 변경분 PASS를 받았다.

**라이브 증거(Kakao 클러스터, kakao.beluga.internal)**
- 2026-10-18: 쓰기 비활성 상태에서 `tests/20, 22, 23, 24, 25` exit 0; RBAC 프로브: `beluga-platform`·`beluga-data` 200, 다른 Application 403.
- 2026-10-19: 소유자의 App과 Secret으로 `tests/25 --create-pr` exit 0: PR #302 생성(`pr_open`, 브랜치 `sso/flink-90099c76a782`, 파일 1개), 같은 Idempotency-Key가 같은 레코드를 반환, `status=open` 목록 노출, 취소(레코드 `failed`, PR 닫힘, 머지 아님). `main`은 변하지 않았다.
- 라이브 미검증: `merged` → `applied`(실제 머지 필요), 브라우저의 웹 편집 폼, `sso/*` ruleset.
- 2026-10-21: 소유자 요청으로 Kakao 스택을 삭제했다(`tofu apply -refresh-only`, `tofu destroy`, 리소스 32개, state 비어 있음). 감사 DB 내용과 공인 IP 둘은 사라졌다. PR #302는 닫힌 채로 있고 브랜치 `sso/flink-90099c76a782`는 설계대로 남아 있다.
