# UI Compatibility Baseline (Proposal)

English | [한국어](ui-compatibility-baseline-ko.md)

Refs issue [#28](https://github.com/dasomel/beluga/issues/28) (UI browser/viewport compatibility and accessibility baseline; manager ADR-0003 also lists accessibility under "#28").

> **Status: PROPOSAL. Documentation only.** The browser/viewport baseline in section 1 is **PROPOSED**; the owner confirms or changes it. No manifest, script or test is changed. Statements about the repository cite file paths read in this worktree. Nothing here was observed on a running cluster ("not verified live").

## 1. Browser and viewport baseline (PROPOSED, owner confirms)

| Item | Proposed value |
|---|---|
| Browsers | The last two stable versions of Chrome, Edge, Firefox and Safari, on desktop |
| Viewport | Width of 1280 px or more (operations console; no mobile or tablet commitment) |
| Zoom | Usable at 200% browser zoom (WCAG 2.2 reflow, SC 1.4.10) |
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
| Airflow | `airflow` | App OIDC | Upstream | Not verified. The Airflow prerequisites page lists no browser support statement (checked 2026-12-15, https://airflow.apache.org/docs/apache-airflow/stable/installation/prerequisites.html). |
| Superset | `superset` | App OIDC | Upstream | Not verified. No statement found. |
| Trino | `trino` | App OIDC (OAuth2) | Upstream | Not verified. The Trino web interface page states no supported browsers (checked 2026-12-15, https://trino.io/docs/current/admin/web-interface.html). |
| ArgoCD | `argocd` | App OIDC | Upstream | Not verified. |
| Keycloak | `sso` | Is the IdP | Upstream | Not verified. |
| Grafana | `grafana` | App OIDC | Upstream | Grafana documents support for the current version of Chrome/Chromium, Firefox, Safari and Edge, and requires JavaScript (checked 2026-12-15, https://grafana.com/docs/grafana/latest/setup-grafana/installation/). |
| Lakekeeper catalog UI | `catalog` (path `/`) | Gateway OIDC | Upstream UI, Beluga gateway | Not verified. |
| SeaweedFS (filer UI, `filer`; S3 API, `s3`) | `filer`, `s3` | Filer: gateway OIDC; `s3`: none at the gateway | Upstream | Not verified. |
| Flink dashboard | `flink` | Gateway OIDC | Upstream | Not verified. |

Login mode per host comes from `gitops/values/sso.yaml` (`mode: gateway-oidc | app-oidc | none`). Beluga does not promise to fix upstream UI defects; for the upstream UIs this document only records where Beluga's gateway or SSO sits in front of them (section 3). The four browsers in section 1 are the proposed manual smoke set for upstream UIs too, with results recorded as "observed" only when someone ran them.

## 3. Gateway behaviour consistency

Read from `gitops/charts/` and `gitops/values/sso.yaml`. All of it is configuration reading; none of it is "verified live" here.

**HTTP to HTTPS.** `gitops/charts/beluga-platform/templates/apisix-gateway.yaml` defines one `ApisixGlobalRule` named `https-redirect` with the APISIX `redirect` plugin (`http_to_https: true`) and pins `plugin_attr.redirect.https_port: 443`. This matches the registry statement in `AGENTS.md` (HTTP 80 answers 301, HTTPS 443). The 301 status code itself is plugin behaviour and is not verified live here.

**Host names.** Routes use `<name>.{{ .Values.baseDomain }}` (for example `gitops/charts/beluga-platform/templates/apisix-routes.yaml`, `manager.yaml`, `gitops/charts/beluga-data/templates/10-apisix-route.yaml`); the TLS host list is `*.{{ .Values.baseDomain }}` plus the bare domain. Label-only hosts in `sso.yaml` are assembled by the `beluga.ssoHost` helper.

**Login redirect, two patterns.**

1. Gateway OIDC (Flink, SeaweedFS filer, Lakekeeper UI): the `openid-connect` plugin on the route discovers the IdP at `https://sso.<baseDomain>/realms/<realm>/.well-known/openid-configuration`, uses `redirect_uri` `https://<host>.<baseDomain>/.apisix/redirect`, `logout_path` `/logout` and scope `openid profile email` (`10-apisix-route.yaml`; values in `sso.yaml`). An unauthenticated browser is therefore sent to the `sso` host by the plugin; the exact response codes are not verified live. Client and session secrets come from environment variables (`APISIX_OIDC_CLIENT_SECRET`, `APISIX_OIDC_SESSION_SECRET`) declared in `apisix-gateway.yaml`.
2. App OIDC (Manager, Airflow, Superset, Trino, ArgoCD, Grafana): the gateway does not authenticate; the application redirects to `sso`. For Manager the SPA does the PKCE flow itself; the callback path is `/auth/callback` (`sso.yaml`, `manager/packages/web/nginx.conf` serves `index.html` for it). The Manager route in `manager.yaml` has no `openid-connect` plugin.

**Group access.** Flink and filer set `allowedGroups` (`admins`, `engineers`); the gateway answers 403 for other users per the comment in `sso.yaml`. Lakekeeper UI has no group check (owner decision recorded in the same comment). Whether the 403 page is usable or readable in each browser is not verified.

**Session expiry.**
- Gateway routes that set `allowedGroups` use `session.absolute_timeout: 3600` (`10-apisix-route.yaml`). Behaviour at expiry (silent re-login versus error page) is not verified live.
- Manager keeps tokens in memory only, does not auto-renew through an iframe, renews with a refresh token before expiry when one exists, and marks the session `expired` on 401 or token expiry so the login screen can say so (`manager/packages/web/src/auth/authClient.ts`, `AuthContext.tsx`). The code itself notes that whether Keycloak issues a refresh token to the public client is not verified. A page reload therefore requires login again by design.

**Error pages.** The only gateway-configured error status found is `rejected_code: 429` on the Manager routes' `limit-req` (`manager.yaml`). No custom gateway error pages were found in the templates read; the pages users see for 403/429/502 come from APISIX or the upstream defaults and are not verified.

**Cross-UI consistency gaps (open).** Different UIs use different login patterns (above), and session lifetimes are not unified. Whether this is acceptable is an owner decision; it is recorded, not changed.

## 4. Release checklist

The manual UI checklist is in [RELEASING.md](../RELEASING.md) ("UI compatibility check"). It is manual because no automated browser check exists.

## 5. Open items (honest status)

- **No automated accessibility check yet.** An axe-core smoke test would need a license review first: axe-core is MPL-2.0, which `policies/license-policy.yaml` does not approve. No dependency was added by this change.
- **No real-browser pass is recorded.** `manager/docs/IMPLEMENTATION-STATUS.md` states the topology graph was not verified in a real browser (keyboard handler, screen-reader output, 200% zoom, touch; around line 99) and that `packages/web` tests run in Vitest's `node` environment with no DOM or E2E coverage, so interaction regressions are caught only by manual or headless-Chrome checks recorded in commit messages (around lines 112-113; issue #30).
- The browser/viewport baseline (section 1) is awaiting owner confirmation.
- Upstream UI limits marked "not verified" in section 2 have not been checked.
- Live gateway behaviour (301, login redirect, 403, session expiry, error pages) has not been observed in a browser for this document.
