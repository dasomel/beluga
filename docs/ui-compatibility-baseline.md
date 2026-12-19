# UI Compatibility Baseline

English | [한국어](ui-compatibility-baseline-ko.md)

Refs issue [#28](https://github.com/dasomel/beluga/issues/28) (UI browser/viewport compatibility and accessibility baseline). Not the same issue as `dasomel/beluga-manager#28` (archived repo), which manager ADR-0003 cites for keyboard navigation and screen-reader semantics.

> **Status: browser/viewport baseline CONFIRMED by the owner on 2026-12-19 (recommended option); the rest is documentation of observed repository state.** Documentation only. No manifest, script or test is changed. Statements about the repository cite file paths read in this worktree. Nothing here was observed on a running cluster ("not verified live").

## 1. Browser and viewport baseline (confirmed 2026-12-19)

| Item | Confirmed value |
|---|---|
| Browsers | The last two stable versions of Chrome, Edge, Firefox and Safari, on desktop |
| Viewport | Width of 1280 px or more (operations console; no mobile or tablet commitment) |
| Zoom | Usable at 200% browser zoom (WCAG 2.2 SC 1.4.4 Resize Text). SC 1.4.10 Reflow is a stricter, separate bar (320 CSS px wide, equal to 400% zoom at 1280 px); it is not part of the baseline and not checked |
| Themes | Both light and dark |
| Accessibility target | WCAG 2.2 AA |

What the repository already says (these are decided; the browser list and viewport above are not):

- WCAG 2.2 AA is the formal accessibility target and Radix primitives (shadcn/ui, vendored) are the base: `manager/docs/adr/0003-ui-design-system.md` (status line "shadcn/ui (Radix + Tailwind, vendored), WCAG 2.2 AA target"; the decision notes that automated a11y testing such as axe-core and a manual pass are then required rather than optional).
- The console is a static React + TypeScript + Vite single-page app reached through Keycloak SSO and the APISIX gateway: `manager/docs/adr/0001-frontend-technology.md`.
- Theme: `manager/packages/web/index.html` reads `localStorage` key `beluga_theme` and falls back to `light`.
- Security headers on the SPA (CSP, `Referrer-Policy`, `nosniff`): `manager/packages/web/nginx.conf`. The CSP `style-src`/`font-src` allow `fonts.googleapis.com`/`fonts.gstatic.com`; whether fonts actually load from there, and how the UI looks when they are blocked, is not verified.

## 2. Scope: which UIs and who owns compatibility

| UI | Host (`<name>.<baseDomain>`) | Login handled by | Compatibility owner | Known browser limits |
|---|---|---|---|---|
| Beluga Manager | `manager` | App OIDC (SPA, PKCE) | Beluga (in scope for this baseline) | The baseline in section 1 |
| Airflow | `airflow` | App OIDC | Upstream UI | Not verified. The Airflow prerequisites page lists no browser support statement (checked 2026-12-15, https://airflow.apache.org/docs/apache-airflow/stable/installation/prerequisites.html). |
| Superset | `superset` | App OIDC | Upstream UI | Not verified. No statement found. |
| Trino | `trino` | App OIDC (OAuth2) | Upstream UI | Not verified. The Trino web interface page states no supported browsers (checked 2026-12-15, https://trino.io/docs/current/admin/web-interface.html). |
| ArgoCD | `argocd` | App OIDC | Upstream UI | Not verified. |
| Keycloak | `sso` | Is the IdP | Upstream UI | Not verified. |
| Grafana | `grafana` | App OIDC | Upstream UI | Grafana documents support for the current version of Chrome/Chromium, Firefox, Safari and Edge, and requires JavaScript (checked 2026-12-15, https://grafana.com/docs/grafana/latest/setup-grafana/installation/). |
| Lakekeeper catalog UI | `catalog` (`/*` catch-all, priority 1; the API paths `/catalog/*`, `/management/*`, `/health`, `/v1/*` bypass OIDC) | Gateway OIDC | Upstream UI; Beluga owns the gateway login redirect | Not verified. |
| SeaweedFS filer UI | `filer` | Gateway OIDC | Upstream UI; Beluga owns the gateway login redirect and group check | Not verified. |
| SeaweedFS S3 API | `s3` | None at the gateway (`mode: none`) | Upstream (API, not a browser UI) | Not applicable. |
| Flink dashboard | `flink` | Gateway OIDC | Upstream UI; Beluga owns the gateway login redirect and group check | Not verified. |
| OpenMetadata (optional) | `metadata` | App OIDC (`sso.yaml` endpoint `openmetadata`, callback `/callback`) | Upstream UI | Not verified. Deployed only when `openmetadata.enabled` is true (`gitops/charts/beluga-data/values.yaml`, default false; 48GB+ profile per the comment there and `VERSIONS.md`). |

Login mode per host comes from `gitops/values/sso.yaml` (`mode: gateway-oidc | app-oidc | none`). Beluga does not promise to fix upstream UI defects; for the upstream UIs this document only records where Beluga's gateway or SSO sits in front of them (section 3). The four browsers in section 1 are the proposed manual smoke set for upstream UIs too, with results recorded as "observed" only when someone ran them.

## 3. Gateway behaviour consistency

Read from `gitops/charts/` and `gitops/values/sso.yaml`. All of it is configuration reading; none of it is "verified live" here.

**HTTP to HTTPS.** `gitops/charts/beluga-platform/templates/apisix-gateway.yaml` defines one `ApisixGlobalRule` named `https-redirect` with the APISIX `redirect` plugin (`http_to_https: true`) and pins `plugin_attr.redirect.https_port: 443`. This matches the registry statement in `AGENTS.md` (HTTP 80 answers 301, HTTPS 443). The 301 status code itself is plugin behaviour and is not verified live here.

**Host names.** Routes use `<name>.{{ .Values.baseDomain }}` (for example `gitops/charts/beluga-platform/templates/apisix-routes.yaml`, `manager.yaml`, `gitops/charts/beluga-data/templates/10-apisix-route.yaml`); the TLS host list is `*.{{ .Values.baseDomain }}` plus the bare domain. Label-only hosts in `sso.yaml` are assembled by the `beluga.ssoHost` helper.

**Login redirect, two patterns.**

1. Gateway OIDC (Flink, SeaweedFS filer, Lakekeeper UI): the `openid-connect` plugin on the route discovers the IdP at `https://sso.<baseDomain>/realms/<realm>/.well-known/openid-configuration`, uses `redirect_uri` `https://<host>.<baseDomain>/.apisix/redirect`, `logout_path` `/logout` and scope `openid profile email` (`10-apisix-route.yaml`; values in `sso.yaml`). An unauthenticated browser is therefore sent to the `sso` host by the plugin; the exact response codes are not verified live. Client and session secrets come from environment variables (`APISIX_OIDC_CLIENT_SECRET`, `APISIX_OIDC_SESSION_SECRET`) declared in `apisix-gateway.yaml`.
2. App OIDC (Manager, Airflow, Superset, Trino, ArgoCD, Grafana, and OpenMetadata when enabled): the gateway does not authenticate; the application redirects to `sso`. For Manager the SPA does the PKCE flow itself; the callback path is `/auth/callback` (`sso.yaml`, `manager/packages/web/nginx.conf` serves `index.html` for it). The Manager route in `manager.yaml` has no `openid-connect` plugin.

**Group access.** Flink and filer set `allowedGroups` (`admins`, `engineers`); the gateway answers 403 for other users. That response comes from the `serverless-post-function` in `gitops/charts/beluga-data/templates/_sso-group-guard.tpl`, which returns status 403 with the JSON body `{ "message": "Forbidden: group not allowed" }` (so a browser shows a bare JSON message, not an HTML page; how each browser renders it is not verified). Lakekeeper UI has no group check (owner decision recorded in the comment in `gitops/values/sso.yaml`).

**Session expiry.**
- Gateway routes that set `allowedGroups` use `session.absolute_timeout: 3600` (`10-apisix-route.yaml`). Behaviour at expiry (silent re-login versus error page) is not verified live.
- Manager keeps tokens in memory only, does not auto-renew through an iframe, renews with a refresh token before expiry when one exists, and marks the session `expired` on 401 or token expiry so the login screen can say so (`manager/packages/web/src/auth/authClient.ts`, `AuthContext.tsx`). The code itself notes that whether Keycloak issues a refresh token to the public client is not verified. A page reload therefore requires login again by design.

**Error responses.** Configured in the templates: the 403 JSON above (Flink, filer), and `limit-req` with `rejected_code: 429` on the Manager routes (`manager.yaml`) and on the Grafana route (`gitops/charts/beluga-platform/templates/observability.yaml`); other routes were not exhaustively audited for `limit-req`. No custom HTML error pages were found in the templates read; what users see for 429 bodies and for 502 comes from APISIX defaults and is not verified.

**Cross-UI consistency gaps (open).** Different UIs use different login patterns (above), and session lifetimes are not unified. Whether this is acceptable is an owner decision; it is recorded, not changed.

## 4. Release checklist

The manual UI checklist is in [RELEASING.md](../RELEASING.md) ("UI compatibility check"). It is manual because no automated browser check exists.

## 5. Open items (honest status)

- **Automated accessibility smoke (axe-core).** `manager/packages/web/src/a11y.axe.test.tsx` runs axe-core against `DataTable` and `StatusBadge` (en-US and ko-KR) under jsdom as part of `npm test`. jsdom has no layout engine, so the `color-contrast` rule is disabled there; contrast, focus visibility and real-browser behavior remain a manual pass ([RELEASING.md](../RELEASING.md)). **Owner license decision (2026-12-19):** axe-core 4.14.1 is MPL-2.0 and is admitted as a `devDependency` of `@beluga-manager/web` only, unmodified, never bundled or redistributed. `manager/policies/license-policy.json` is unchanged (still no MPL-2.0 and no exceptions): `check-license-policy.mjs` checks production dependencies only, so it keeps blocking MPL-2.0 anywhere in the shipped dependency tree. Moving axe-core to `dependencies`, modifying it, or shipping it requires a new decision. `policies/license-policy.yaml` is the separate policy for platform components in `VERSIONS.md` and is not affected.
- **No real-browser pass is recorded.** `manager/docs/IMPLEMENTATION-STATUS.md` states the topology graph was not verified in a real browser (keyboard handler, screen-reader output, 200% zoom, touch; around line 99) and that `packages/web` tests run in Vitest's `node` environment with no DOM or E2E coverage, so interaction regressions are caught only by manual or headless-Chrome checks recorded in commit messages (around lines 112-114; issue `dasomel/beluga-manager#30` in the archived repo).
- The browser/viewport baseline (section 1) is confirmed (owner, 2026-12-19). It is a support statement, not yet verified in a real browser: no browser pass is recorded (see the bullet above), and `RELEASING.md` keeps the manual checklist.
- Upstream UI limits marked "not verified" in section 2 have not been checked.
- Live gateway behaviour (301, login redirect, 403, session expiry, error pages) has not been observed in a browser for this document.
