# UI 호환성 기준선

[English](ui-compatibility-baseline.md) | 한국어

이슈 [#28](https://github.com/dasomel/beluga/issues/28) (UI 브라우저/뷰포트 호환성 및 접근성 기준선) 관련. manager ADR-0003이 키보드 탐색·스크린 리더 의미 구조로 인용하는 `dasomel/beluga-manager#28`(보관된 저장소)과는 다른 이슈다.

> **상태: 브라우저/뷰포트 기준선은 2026-12-19 소유자가 확정했다(권장안). 나머지는 저장소 현재 상태의 문서화다.** 문서만 변경. 매니페스트, 스크립트, 테스트는 변경하지 않는다. 저장소에 대한 서술은 이 워크트리에서 읽은 파일 경로를 인용한다. 실행 중인 클러스터에서 관찰한 것은 없다("라이브 미검증").

## 1. 브라우저와 뷰포트 기준선 (2026-12-19 확정)

| 항목 | 확정 값 |
|---|---|
| 브라우저 | 데스크톱 Chrome, Edge, Firefox, Safari의 최근 안정 버전 2개 |
| 뷰포트 | 너비 1280 px 이상 (운영 콘솔; 모바일·태블릿 보장 없음) |
| 확대 | 브라우저 200% 확대에서 사용 가능 (WCAG 2.2 SC 1.4.4 텍스트 크기 조정). SC 1.4.10 리플로는 더 엄격한 별개 기준(너비 320 CSS px, 1280 px에서 400% 확대와 같음)이며 기준선에 포함하지도 점검하지도 않는다 |
| 테마 | 라이트와 다크 모두 |
| 접근성 목표 | WCAG 2.2 AA |

저장소가 이미 말하는 것(이미 결정됨. 위의 브라우저 목록과 뷰포트는 아님):

- WCAG 2.2 AA가 공식 접근성 목표이고 Radix 프리미티브(shadcn/ui, vendored)가 기반이다: `manager/docs/adr/0003-ui-design-system.md` (상태 줄 "shadcn/ui (Radix + Tailwind, vendored), WCAG 2.2 AA target". 결정문은 axe-core 같은 자동 접근성 테스트와 수동 점검이 선택이 아니라 필요하다고 적는다).
- 콘솔은 Keycloak SSO와 APISIX 게이트웨이 뒤에 있는 정적 React + TypeScript + Vite 싱글 페이지 앱이다: `manager/docs/adr/0001-frontend-technology.md`.
- 테마: `manager/packages/web/index.html`이 `localStorage` 키 `beluga_theme`을 읽고 없으면 `light`로 한다.
- SPA 보안 헤더(CSP, `Referrer-Policy`, `nosniff`): `manager/packages/web/nginx.conf`. CSP `style-src`/`font-src`는 `fonts.googleapis.com`/`fonts.gstatic.com`을 허용한다. 실제로 폰트가 거기서 로드되는지, 차단되면 UI가 어떻게 보이는지는 검증하지 않았다.

## 2. 범위: 어떤 UI이고 호환성은 누가 책임지나

| UI | 호스트 (`<name>.<baseDomain>`) | 로그인 처리 | 호환성 책임 | 알려진 브라우저 제한 |
|---|---|---|---|---|
| Beluga Manager | `manager` | 앱 OIDC (SPA, PKCE) | Beluga (이 기준선의 범위) | 1절의 기준선 |
| Airflow | `airflow` | 앱 OIDC | 업스트림 UI | 검증하지 않음. Airflow 사전 요구사항 페이지에 브라우저 지원 명시가 없다(2026-12-15 확인, https://airflow.apache.org/docs/apache-airflow/stable/installation/prerequisites.html). |
| Superset | `superset` | 앱 OIDC | 업스트림 UI | 검증하지 않음. 명시를 찾지 못했다. |
| Trino | `trino` | 앱 OIDC (OAuth2) | 업스트림 UI | 검증하지 않음. Trino 웹 인터페이스 페이지에 지원 브라우저 명시가 없다(2026-12-15 확인, https://trino.io/docs/current/admin/web-interface.html). |
| ArgoCD | `argocd` | 앱 OIDC | 업스트림 UI | 검증하지 않음. |
| Keycloak | `sso` | IdP 자신 | 업스트림 UI | 검증하지 않음. |
| Grafana | `grafana` | 앱 OIDC | 업스트림 UI | Grafana는 Chrome/Chromium, Firefox, Safari, Edge의 현재 버전을 지원한다고 문서화하며 JavaScript가 필요하다(2026-12-15 확인, https://grafana.com/docs/grafana/latest/setup-grafana/installation/). |
| Lakekeeper 카탈로그 UI | `catalog` (`/*` 캐치올, 우선순위 1. API 경로 `/catalog/*`, `/management/*`, `/health`, `/v1/*`는 OIDC 우회) | 게이트웨이 OIDC | 업스트림 UI. 게이트웨이 로그인 리다이렉트는 Beluga 책임 | 검증하지 않음. |
| SeaweedFS filer UI | `filer` | 게이트웨이 OIDC | 업스트림 UI. 게이트웨이 로그인 리다이렉트와 그룹 검사는 Beluga 책임 | 검증하지 않음. |
| SeaweedFS S3 API | `s3` | 게이트웨이 인증 없음(`mode: none`) | 업스트림 (API이며 브라우저 UI 아님) | 해당 없음. |
| Flink 대시보드 | `flink` | 게이트웨이 OIDC | 업스트림 UI. 게이트웨이 로그인 리다이렉트와 그룹 검사는 Beluga 책임 | 검증하지 않음. |
| OpenMetadata (선택) | `metadata` | 앱 OIDC (`sso.yaml` 엔드포인트 `openmetadata`, 콜백 `/callback`) | 업스트림 UI | 검증하지 않음. `openmetadata.enabled`가 true일 때만 배포된다(`gitops/charts/beluga-data/values.yaml`, 기본 false. 해당 주석과 `VERSIONS.md`에 따라 48GB+ 프로파일). |

호스트별 로그인 방식은 `gitops/values/sso.yaml`의 `mode: gateway-oidc | app-oidc | none`에서 온다. Beluga는 업스트림 UI 결함을 고치겠다고 약속하지 않는다. 업스트림 UI에 대해서는 Beluga의 게이트웨이나 SSO가 어디에 앞서 있는지만 기록한다(3절). 1절의 네 브라우저는 업스트림 UI에도 제안하는 수동 스모크 집합이며, 실제로 실행한 경우에만 결과를 "관찰"로 기록한다.

## 3. 게이트웨이 동작 일관성

`gitops/charts/`와 `gitops/values/sso.yaml`을 읽은 내용이다. 모두 설정을 읽은 것이며 여기서 "라이브 검증"된 것은 없다.

**HTTP에서 HTTPS로.** `gitops/charts/beluga-platform/templates/apisix-gateway.yaml`이 APISIX `redirect` 플러그인(`http_to_https: true`)을 쓰는 `ApisixGlobalRule` `https-redirect` 하나를 정의하고 `plugin_attr.redirect.https_port: 443`을 고정한다. `AGENTS.md`의 레지스트리 서술(HTTP 80은 301, HTTPS 443)과 일치한다. 301 상태 코드 자체는 플러그인 동작이며 여기서 라이브로 검증하지 않았다.

**호스트 이름.** 라우트는 `<name>.{{ .Values.baseDomain }}`을 쓴다(예: `gitops/charts/beluga-platform/templates/apisix-routes.yaml`, `manager.yaml`, `gitops/charts/beluga-data/templates/10-apisix-route.yaml`). TLS 호스트 목록은 `*.{{ .Values.baseDomain }}`와 베어 도메인이다. `sso.yaml`의 라벨 호스트는 `beluga.ssoHost` 헬퍼가 조립한다.

**로그인 리다이렉트, 두 패턴.**

1. 게이트웨이 OIDC (Flink, SeaweedFS filer, Lakekeeper UI): 라우트의 `openid-connect` 플러그인이 `https://sso.<baseDomain>/realms/<realm>/.well-known/openid-configuration`에서 IdP를 찾고, `redirect_uri` `https://<host>.<baseDomain>/.apisix/redirect`, `logout_path` `/logout`, 스코프 `openid profile email`을 쓴다(`10-apisix-route.yaml`, 값은 `sso.yaml`). 따라서 미인증 브라우저는 플러그인에 의해 `sso` 호스트로 보내진다. 정확한 응답 코드는 라이브로 검증하지 않았다. 클라이언트·세션 시크릿은 `apisix-gateway.yaml`에 선언된 환경 변수(`APISIX_OIDC_CLIENT_SECRET`, `APISIX_OIDC_SESSION_SECRET`)에서 온다.
2. 앱 OIDC (Manager, Airflow, Superset, Trino, ArgoCD, Grafana, 켜진 경우 OpenMetadata): 게이트웨이는 인증하지 않고 애플리케이션이 `sso`로 리다이렉트한다. Manager는 SPA가 직접 PKCE 흐름을 수행하며 콜백 경로는 `/auth/callback`이다(`sso.yaml`, `manager/packages/web/nginx.conf`가 이 경로에 `index.html`을 서빙). `manager.yaml`의 Manager 라우트에는 `openid-connect` 플러그인이 없다.

**그룹 접근.** Flink와 filer는 `allowedGroups`(`admins`, `engineers`)를 두며, 다른 사용자에게 게이트웨이가 403으로 응답한다. 이 응답은 `gitops/charts/beluga-data/templates/_sso-group-guard.tpl`의 `serverless-post-function`이 상태 403과 JSON 본문 `{ "message": "Forbidden: group not allowed" }`로 돌려준다(브라우저에는 HTML 페이지가 아니라 단순 JSON 메시지가 보인다. 각 브라우저의 표시 방식은 검증하지 않았다). Lakekeeper UI는 그룹 검사가 없다(`gitops/values/sso.yaml`의 주석에 소유자 결정으로 기록).

**세션 만료.**
- `allowedGroups`를 둔 게이트웨이 라우트는 `session.absolute_timeout: 3600`을 쓴다(`10-apisix-route.yaml`). 만료 시 동작(조용한 재로그인 대 오류 페이지)은 라이브로 검증하지 않았다.
- Manager는 토큰을 메모리에만 두고, iframe 자동 갱신을 쓰지 않으며, 리프레시 토큰이 있으면 만료 직전에 갱신하고, 401이나 토큰 만료 시 세션을 `expired`로 표시해 로그인 화면이 알릴 수 있게 한다(`manager/packages/web/src/auth/authClient.ts`, `AuthContext.tsx`). Keycloak이 퍼블릭 클라이언트에 리프레시 토큰을 발급하는지는 검증하지 않았다고 코드가 직접 적고 있다. 따라서 페이지를 새로고침하면 다시 로그인해야 하며 이는 설계다.

**오류 응답.** 템플릿에 설정된 것: 위의 403 JSON(Flink, filer), 그리고 Manager 라우트(`manager.yaml`)와 Grafana 라우트(`gitops/charts/beluga-platform/templates/observability.yaml`)의 `limit-req` `rejected_code: 429`. 다른 라우트의 `limit-req`는 전수 조사하지 않았다. 읽은 템플릿에서 맞춤 HTML 오류 페이지는 찾지 못했다. 429 본문과 502에서 사용자가 보는 것은 APISIX 기본값이며 검증하지 않았다.

**UI 간 일관성 공백(열림).** UI마다 로그인 패턴이 다르고 세션 수명도 통일돼 있지 않다. 이것이 허용 가능한지는 소유자 결정이며, 기록만 하고 바꾸지 않는다.

## 4. 릴리스 체크리스트

수동 UI 체크리스트는 [RELEASING-ko.md](../RELEASING-ko.md)("UI 호환성 점검")에 있다. 자동 브라우저 검사가 없어서 수동이다.

## 5. 열린 항목 (있는 그대로의 상태)

- **자동 접근성 스모크(axe-core).** `manager/packages/web/src/a11y.axe.test.tsx`가 `npm test`의 일부로 jsdom에서 `DataTable`과 `StatusBadge`(en-US, ko-KR)에 axe-core를 실행한다. jsdom에는 레이아웃 엔진이 없어 `color-contrast` 규칙은 끄며, 색 대비·포커스 가시성·실제 브라우저 동작은 수동 점검으로 남는다([RELEASING-ko.md](../RELEASING-ko.md)). **소유자 라이선스 결정(2026-12-19):** axe-core 4.14.1은 MPL-2.0이며 `@beluga-manager/web`의 `devDependency`로만, 수정 없이, 번들·재배포 없이 허용한다. `manager/policies/license-policy.json`은 그대로이고(MPL-2.0 없음, 예외 없음) `check-license-policy.mjs`는 프로덕션 의존성만 검사하므로 배포 의존성 트리의 MPL-2.0은 계속 차단된다. axe-core를 `dependencies`로 옮기거나 수정하거나 배포하려면 새 결정이 필요하다. `policies/license-policy.yaml`은 `VERSIONS.md` 플랫폼 컴포넌트용 별도 정책이며 영향을 받지 않는다.
- **실제 브라우저 점검 기록이 없다.** `manager/docs/IMPLEMENTATION-STATUS.md`는 토폴로지 그래프가 실제 브라우저에서 검증되지 않았고(키보드 핸들러, 스크린 리더 출력, 200% 확대, 터치; 99행 부근), `packages/web` 테스트가 Vitest `node` 환경에서 돌며 DOM·E2E 커버리지가 없어 상호작용 회귀는 커밋 메시지에 기록된 수동 또는 headless-Chrome 점검으로만 잡힌다고 적는다(112-114행 부근, 보관된 저장소의 이슈 `dasomel/beluga-manager#30`).
- 브라우저/뷰포트 기준선(1절)은 확정됐다(소유자, 2026-12-19). 이는 지원 선언이며 실제 브라우저 검증은 아직 아니다. 브라우저 점검 기록이 없고(위 항목 참고) `RELEASING-ko.md`의 수동 체크리스트가 유지된다.
- 2절에서 "검증하지 않음"으로 표시한 업스트림 UI 제한은 확인하지 않았다.
- 게이트웨이 라이브 동작(301, 로그인 리다이렉트, 403, 세션 만료, 오류 페이지)은 이 문서를 위해 브라우저에서 관찰하지 않았다.
