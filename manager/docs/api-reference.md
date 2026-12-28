# API Reference

> 2026-10-15: bare `#N` issue numbers in this document are the old beluga-manager numbers; open issues moved to beluga #239-#260 (e.g. #1 is now #239, #12 #242; see the [mapping](https://github.com/dasomel/beluga/issues/239#issuecomment-6186301298)).

The Beluga Manager Domain API provides a unified RESTful interface over the integrated open-source platform components (Kafka, Flink, Iceberg, Trino, Airflow, Superset, and Kubernetes). It exposes platform-level domain abstractions—Services, Pipelines, Data Assets, Resources, Events, Decisions, and Policies—rather than raw OSS management interfaces.

See the [Korean API reference](api-reference-ko.md) for the Korean version.

## Live Runtime API Contract

To avoid documentation drift, this reference does not duplicate request/response schemas by hand. The authoritative, OpenAPI 3.1.0-compliant specification is generated directly from source code Zod schemas (`@hono/zod-openapi`) and served at runtime by the Domain API process:

- **Local base URL**: `http://localhost:8787` (default port, configurable via the `PORT` environment variable; optional `LISTEN_HOST` sets the bind address, default all interfaces, `npm run dev:api` uses `127.0.0.1`; see [`packages/domain-api/src/server.ts`](../packages/domain-api/src/server.ts))
- **Interactive Swagger UI**: `http://localhost:8787/api/v1/docs` (served via `@hono/swagger-ui`)
- **Machine-readable OpenAPI 3.1 JSON**: `http://localhost:8787/api/v1/openapi.json`

To start the API server locally:

```bash
npm run dev:api
```

Developers integrating with or extending the Domain API should inspect `http://localhost:8787/api/v1/docs` for exact payload structures, parameter requirements, field validation constraints, and interactive request testing.

## Core Resource Groups

The Domain API organizes endpoints into twelve distinct resource groups under `/api/v1`. Route implementations reside in [`packages/domain-api/src/routes/`](../packages/domain-api/src/routes/):

| Resource Group | Base Path | Description | Endpoints |
|---|---|---|---|
| **Health** | `/api/v1/health` | Process health and version check for the Domain API itself (does not proxy upstream health) | `GET /api/v1/health` |
| **Authentication** | `/api/v1/me` | Verified identity and normalized groups for the authenticated caller | `GET /api/v1/me` |
| **Services** | `/api/v1/services` | Unified view of integrated OSS platform components, health statuses, and capability categories | `GET /api/v1/services`<br>`GET /api/v1/services/{id}` |
| **Pipelines** | `/api/v1/pipelines` | End-to-end data pipeline topologies and stage execution states correlated across streaming, compute, lakehouse, and query engines | `GET /api/v1/pipelines`<br>`GET /api/v1/pipelines/{id}` |
| **Data Assets** | `/api/v1/data-assets` | Cataloged platform data assets (catalogs, schemas, tables, topics) with query context and storage metadata | `GET /api/v1/data-assets`<br>`GET /api/v1/data-assets/{id}`<br>`GET /api/v1/data-assets/{id}/query-context` |
| **Query History** | `/api/v1/query-history` | Adapter-visible query snapshot; no persistent history. Default: 503 until the opt-in Trino adapter is configured (see the Trino/Lakekeeper section). A bearer token is required, but there is no per-caller authorization, so the history is the Manager service credential's view shared by every authenticated caller, which is why enabling the adapter requires an explicit acknowledgement. With the adapter, `sql` is masked by default (string/numeric literals and comments replaced); double-quoted identifiers and non-ASCII digits are NOT masked and may carry PII, and `BELUGA_TRINO_HISTORY_SQL=none` returns SQL verbatim. Injected test stubs return whatever SQL they are given. | `GET /api/v1/query-history?page=1&pageSize=20` |
| **Resources** | `/api/v1/resources` | Kubernetes workloads and jobs (the live source lists Deployments, StatefulSets and Jobs, not Pods; without it, fixtures) | `GET /api/v1/resources`<br>`GET /api/v1/resources/{id}` |
| **Events** | `/api/v1/events` | Platform timeline events, state transitions, and operational alerts, sorted newest first | `GET /api/v1/events` |
| **Decisions** | `/api/v1/decisions` | Read-only System-1 automated operational decision projections | `GET /api/v1/decisions`<br>`GET /api/v1/decisions/{id}` |
| **Policies** | `/api/v1/policies` | Compiled Beluga platform access control policies, role definitions, and binding projections | `GET /api/v1/policies`<br>`GET /api/v1/policies/{id}` |
| **SSO** | `/api/v1/sso` | Declared GitOps Single Sign-On (SSO) configuration (realm, issuer, and endpoint authentication modes: `gateway-oidc`, `app-oidc`, `none`) | `GET /api/v1/sso`<br>`POST /api/v1/sso/change-requests`<br>`GET /api/v1/sso/change-requests?status=open`<br>`GET /api/v1/sso/change-requests/contract`<br>`GET /api/v1/sso/change-requests/{id}`<br>`POST /api/v1/sso/change-requests/{id}/cancel` |
| **Alerts** | `/api/v1/alerts` | Alerts delivered by Alertmanager, the Watchdog heartbeat and the cluster-internal webhook intake (own token) | `GET /api/v1/alerts`<br>`GET /api/v1/alerts/heartbeat`<br>`POST /api/v1/alerts/alertmanager` |

### Route Details

- **Current user (`/api/v1/me`)**: Returns `{ sub, name?, groups }` from the verified bearer-token principal. `name` is `preferred_username` when present; `groups` contains normalized top-level access-token groups. Requires authentication.
- **Health (`/api/v1/health`)**: Defined in [`packages/domain-api/src/routes/health.ts`](../packages/domain-api/src/routes/health.ts). Returns `{ status: "healthy", version: string }`. Used for container readiness/liveness probes.
- **Services (`/api/v1/services`)**: Defined in [`packages/domain-api/src/routes/services.ts`](../packages/domain-api/src/routes/services.ts). Supports filtering by `type` (e.g. `kafka`, `flink`, `trino`) and `status` (`healthy`, `degraded`, `stale`, `unknown`, `unavailable`). The registry selects adapters by registered `type` before calling them; `status` is filtered after fetching health. An unmatched valid type returns an empty list without adapter calls. Selected adapter failures retain HTTP 200 with `unknown` entries and warnings for those entries on the returned page; excluded adapters cannot contribute warnings.
  - **Compatibility (#258)**: every Service carries, as the last entry of the existing `keyMetrics` array, `{ "name": "Compatibility", "value": <verdict>, "unit": null }` (`unit` is `null` because the schema requires a non-empty unit when present). No field was added to the Service schema or OpenAPI document. The registry compares the adapter-reported `version` with the matrix in [`packages/domain-api/src/compat/supportMatrix.ts`](../packages/domain-api/src/compat/supportMatrix.ts), whose `pinned` versions equal the repo-root `VERSIONS.md` (checked by `tests/support-matrix-drift.test.ts`). Verdicts: `supported` = the detected version is in the supported range and was tested; `untested` = in range but not tested; `unsupported` = outside the supported range; `unknown` = no matrix entry, no version reported, an unparseable version, or a failed/timed-out adapter. The supported range is currently the pinned version only (a wider range is an owner decision), so any other version is `unsupported`. The verdict **never changes `status`**: health and compatibility are independent. Capabilities whose matrix minimum the detected version does not meet are removed from `capabilities`; no entry declares such a minimum yet, so nothing is removed today. An adapter-supplied `Compatibility` metric is discarded. The Kubernetes workload adapters (`KUBE_API_*`) report `version: null`, so live Trino, Airflow, Lakekeeper, Kafka, Superset, Kubernetes and observability entries are `unknown`; only the Flink REST adapter reports a live version.
  - **D-COMPAT-3 (owner-visible decision, #258)**: `Compatibility` is a reserved `keyMetrics` name; its `value` is exactly one of `supported`, `untested`, `unsupported`, `unknown`, and adapters cannot supply it. This is a de facto contract inside a free-form field: the OpenAPI document describes `keyMetrics` only as name/value/unit strings and cannot express the reserved name or the four values, so clients must not infer the contract from the schema. Versions are parsed strictly: a fourth numeric part, trailing text, an unrecognised suffix (for example `-premium`) or fewer numeric parts than the pin (`1.20` against `1.20.0`) gives `unknown`; a pre-release (`-rc1`, `-b1`, `-0.1`) is `unsupported` unless that exact pre-release was tested. UX effect, with no UI change: the Services view now always shows the details block for every service (`Key metrics: Compatibility <verdict>`); the metric name and value are English in the Korean UI too; in stub mode every service with a version shows `supported` only because the fixtures are pinned to `VERSIONS.md`, which is not live evidence. Escape hatch: a typed `compatibility` field on Service is a public API change and needs owner approval.
  - **Evidence behind each row (#675)**: `supported` for a pinned version means "the version this repository deploys", not that the adapter was verified against it. Only Flink reports a live version, so this is what the repository records:
    - `svc-flink` 2.3.1: checked live on 2026-12-28 on the Vagrant cluster with an admin login through the gateway. The adapter reported version 2.3.1, one TaskManager, 3 slots and 3 running jobs, and `/api/v1/pipelines` listed the three jobs as healthy. Failure states were not exercised. The fixtures still follow the Flink 1.20.0 REST API, a version that now evaluates to `unsupported`.
    - `svc-trino` 484, `svc-airflow` 3.4.0, `svc-iceberg` (Lakekeeper) v0.15.1, `svc-kafka` 4.3.2, `svc-superset` 6.1.0, `svc-kubernetes` v1.36.7, `svc-observability` (Grafana) 13.3.2: pin only; their service entries report no live version (verdict `unknown`, or `supported` from stub fixtures).
    - The Trino query-history and Lakekeeper catalog adapters are not service adapters, detect no version and get no verdict. The query-history adapter and its fixtures follow Trino 483 `BasicQueryInfo`; the pin is 484, and no non-empty history from 484 is recorded.
- **Pipelines (`/api/v1/pipelines`)**: Defined in [`packages/domain-api/src/routes/pipelines.ts`](../packages/domain-api/src/routes/pipelines.ts). Supports filtering by aggregate `status`. Single pipeline lookups include connected upstream and downstream stages. Each pipeline also carries a read-only `correlationLinks` array (default `[]`) of typed cross-service links: `source`/`target` (`kind` + `id`), `relation` (`topic-feeds-job` = Kafka topic to Flink job, `job-writes-table` = Flink job to Iceberg table, `table-served-by-catalog` = Iceberg table to Trino catalog, `dag-triggers-job` = Airflow DAG to job), `confidence` (0-1), `method` (`declared-label` 0.95, `name-convention` 0.6, `ambiguous-name-convention` 0.3) and `evidence`. Links are produced deterministically by [`correlation/rules.ts`](../packages/domain-api/src/correlation/rules.ts); a declaration pointing at a non-existent target yields no link, and pairs with no matching key yield none (unknown) rather than a guess. Every link whose `method` is not `declared-label` is inferred, not a fact; ambiguity is counted from both sides, and generic prefixes (`prod`, `raw`, ...) never form a key. A stage may carry an optional `entity` (`kind`, `id`, `name`) naming the concrete upstream object it stands for; `id` equals the correlation entity id, so topology nodes resolve their own stage (D-MCAT-8).
- **Data Assets (`/api/v1/data-assets`)**: Defined in [`packages/domain-api/src/routes/dataAssets.ts`](../packages/domain-api/src/routes/dataAssets.ts). Supports filtering by `status`, `kind` (`catalog`, `schema`, `table`, `topic`) and `parentId` (direct children of that asset: catalog -> schemas -> tables; an unknown `parentId` returns an empty list; omitting it keeps the flat all-assets list, and `kind=catalog` lists top-level catalogs). Assets carry structured, optional hierarchy fields `catalog`, `namespace` (ordered segments), `parentId` and `path` (ancestor names); `name` and `id` stay flat/opaque for compatibility. Detail lookups include column definitions (`isPartition` marks partition columns) and sample query context; `childCount` on catalog/schema details is always `null` until node-level authorization filtering exists (ADR-0004 D7/D9). With the live catalog source, a table detail also carries an optional `governance` object (D-DQC-1, [ADR-0015](https://github.com/dasomel/beluga/blob/main/docs/adr/0015-manager-catalog-governance-and-quality.md)): owner, steward, classification, description, retention, freshness target, columns, and transitive `upstream`/`downstream` lineage with `distance`. `basis: "declared"` means it is copied from `policies/data-standards.yaml` when the image is built, not measured; it is absent for a table the registry does not declare. With `BELUGA_DBT_QUALITY_ENABLED` a table detail also carries `quality` (D-DQC-3, `basis: "measured"`): the state of the dbt tests in the latest recorded run. `pass` needs every expected test (projected from the dbt project at image build) to have passed in a run no older than 1.5 times the freshness target; otherwise `fail`, or `unknown` with `reason` `no_tests`, `no_run`, `stale_run`, `future_run`, `tests_not_run`, `unexpected_tests` (the run has a test this image does not know, so the dbt image is newer) or `source_unavailable`. A Trino outage gives `unknown`, never an error.
- **Resources (`/api/v1/resources`)**: Defined in [`packages/domain-api/src/routes/resources.ts`](../packages/domain-api/src/routes/resources.ts). Supports filtering by `namespace` and `kind` (`Namespace`, `Workload`, `Pod`, `Service`, `Endpoint`, `Job`, `PersistentVolumeClaim`). `PersistentVolumeClaim` resources may carry optional `capacity` and `storageClass`; both are omitted when unknown and are not inferred for other kinds. `logsUrl` stays an external link for any kind, including `Job`; the Manager stores no logs.
- **Events (`/api/v1/events`)**: Defined in [`packages/domain-api/src/routes/events.ts`](../packages/domain-api/src/routes/events.ts). Note: Events do not contain a health `status` field; they are filtered by `severity` (`info`, `warning`, `error`). Each event may carry an optional `source` (`kubernetes`, `service`, `job`) distinguishing a Kubernetes Event from a Service or Job failure; an absent `source` means the origin is unknown, and clients must not treat it as authoritative or guess it.
- **Decisions (`/api/v1/decisions`)**: Defined in [`packages/domain-api/src/routes/decisions.ts`](../packages/domain-api/src/routes/decisions.ts). Supports filtering by `decision` outcome.
- **Policies (`/api/v1/policies`)**: Defined in [`packages/domain-api/src/routes/policies.ts`](../packages/domain-api/src/routes/policies.ts). Supports filtering by `role`.
- **SSO (`/api/v1/sso`)**: Defined in [`packages/domain-api/src/routes/sso.ts`](../packages/domain-api/src/routes/sso.ts). Returns declared GitOps OIDC authentication configuration (`realm`, `issuer`, `issuerHost`, and `endpoints[]`). Declared configuration from `gitops/values/sso.yaml` (D-MSSO-1, D-MSSO-5), read-only in Stage 2 (D-MSSO-2). Returns 503 if the configuration file is malformed or invalid.

## Authentication and SSO Source (D-MSSO-6, D-MSSO-12)

Source of truth: [ADR-0009](adr/0009-sso-change-requests-via-git-pr.md). Code: [`src/auth/`](../packages/domain-api/src/auth/), [`adapters/sso/githubSsoAdapter.ts`](../packages/domain-api/src/adapters/sso/githubSsoAdapter.ts).

**Authentication.** Every `/api/v1/*` route requires `Authorization: Bearer <JWT>` (anonymous: 401 `UNAUTHENTICATED` with `WWW-Authenticate`). Only that header is trusted: cookies and forwarded identity headers are ignored. Tokens are verified with the realm JWKS (`jose` 6.2.18): algorithm pinned to `RS256` (`none`, `HS*` rejected), the payload `typ` must be `Bearer` (Keycloak access token; ID and refresh tokens are rejected), `iss` exact, `aud` must **contain** `OIDC_AUDIENCE` (`azp` alone is not accepted), `exp` and `sub` required, 30 s clock skew for `exp`/`nbf`. Unknown `kid` triggers one JWKS refetch per 30 s (key rotation, no stampede). If the JWKS cannot be fetched the answer is 503 `SERVICE_UNAVAILABLE`, never 401 or 200. Public routes: `/api/v1/health` (probe target, status and version only), `/api/v1/openapi.json`, `/api/v1/docs` (contract only, no platform data). The OpenAPI document declares the `bearerAuth` scheme.

**Web console.** Until the web app sends a `Bearer` token, an image running with `AUTH_MODE=oidc` is unusable by the SPA; deploy it together with the web login change. Local development needs `AUTH_MODE=disabled` explicitly (compose sets it).

**Authorization.** `requireGroup('admins')` ([`auth/middleware.ts`](../packages/domain-api/src/auth/middleware.ts)) is the deny-by-default gate for future write routes: no principal 401, group missing 403 `FORBIDDEN`. Groups come only from the verified token's `groups` claim; Keycloak full paths are normalized (`/admins` becomes `admins`); a missing or wrongly typed claim means no groups. Only top-level groups count: `/admins` and `admins` are `admins`, a sub-group path such as `/x/admins` is dropped. The Keycloak "Group Membership" mapper of the `beluga-manager` client must be set to `full.path = true`, with token claim name `groups`, added to the access token (D-MSSO-7a). The write routes are described under [SSO Change Requests](#sso-change-requests-d-msso-8-d-msso-9-d-msso-11-rollout-3).

| Variable | Default | Meaning |
|---|---|---|
| `AUTH_MODE` | `oidc` (in every environment) | `oidc` or `disabled`. `disabled` only works when written explicitly and fails startup with `NODE_ENV=production`. |
| `OIDC_ISSUER` | none (required for `oidc`) | Exact `iss`, `https`, no trailing slash, e.g. `https://sso.local.beluga.internal/realms/beluga`. JWKS: `<issuer>/protocol/openid-connect/certs`. |
| `OIDC_AUDIENCE` | `beluga-manager` | Value `aud` must contain. The Keycloak client needs an audience mapper for it. |
| `NODE_EXTRA_CA_CERTS` | unset | Node process setting (not read by the app): path of a PEM bundle with the internal CA so JWKS and GitHub TLS verification succeeds. TLS verification is never disabled in code. |
| `SSO_SOURCE` | `file` outside production, **none** in production | `github` or `file`. Production without it fails startup (no silent file fallback). |
| `SSO_CONFIG_FILE` | dev default | File path for `SSO_SOURCE=file` only (local development). |
| `BASE_DOMAIN` | `local.beluga.internal` outside production; in production derived from `OIDC_ISSUER` (`https://sso.<baseDomain>/...`), else startup fails | Platform domain used to qualify bare-label hosts of `sso.yaml` (`host: flink` becomes `flink.<BASE_DOMAIN>`, `issuerHost: sso` and a missing `issuer` become `sso.<BASE_DOMAIN>` / `https://sso.<BASE_DOMAIN>/realms/<realm>`). The legacy FQDN form (`host: flink.local.beluga.internal`, explicit `issuer`) is still accepted and kept as declared; both forms produce the same `/api/v1/sso` response (D-DOM-2/3). A file must use one form throughout; mixing them is a schema error. An explicit `BASE_DOMAIN` must be a valid multi-label DNS name, and an `OIDC_ISSUER` used for derivation must be exactly `https://sso.<baseDomain>/realms/<realm>`; otherwise startup fails. |

**GitHub read source (`SSO_SOURCE=github`).** `GET /api/v1/sso` reads `gitops/values/sso.yaml` of `dasomel/beluga` branch `main` through the unauthenticated GitHub REST API (60 requests/hour limit). Repository, path and branch are server constants, not configurable. The head commit is resolved first, then the file is read at that commit, so `commitSha` and `blobSha` always match. Results are cached for 60 s; after that one conditional request (`If-None-Match`, 304 reuses the value) revalidates, and the file is re-read only when `main` moved. After any failed refresh GitHub is not called again until the TTL (60 s) has passed, or until `x-ratelimit-reset` / `Retry-After` for a rate-limit answer (403 with `x-ratelimit-remaining: 0`, or 429; capped at 1 h). On a transport failure (network, timeout, rate limit, 5xx) the last good value is returned with `source.stale: true` and `source.staleReason` for at most 10 minutes since its last confirmation, then 503. A YAML or schema violation on `main` is never masked: it answers 503, and the invalid commit SHA is remembered, so the answer stays 503 (also while rate-limited, never the older good value) until `main` moves to another commit. The source is `{ kind: "github", repo, path, ref: "main", commitSha, blobSha, fetchedAt, loadedAt (= fetchedAt, compatibility), stale }`; the `file` source keeps `{ kind: "git-file", path, loadedAt }`.

## SSO Change Requests (D-MSSO-8, D-MSSO-9, D-MSSO-11; rollout 3)

Source of truth: [ADR-0009](adr/0009-sso-change-requests-via-git-pr.md). Code: [`routes/ssoChanges.ts`](../packages/domain-api/src/routes/ssoChanges.ts), [`sso-change/editEngine.ts`](../packages/domain-api/src/sso-change/editEngine.ts), [`store/ssoChangeStore.ts`](../packages/domain-api/src/store/ssoChangeStore.ts). Schema: `gitops/charts/beluga-platform/files/manager-db/migrations/0001_sso_change.sql` (monorepo root) (single source; applied by the chart's migration Job as `manager_owner`).

| Route | Purpose | Notable errors |
|---|---|---|
| `POST /api/v1/sso/change-requests?dryRun=true` | Preview: validates `{endpoint, allowedGroups, reason?}`, returns `{endpoint, patch, before, after, baseBlobSha, sourceCommitSha, diff}`; writes a `previewed` audit row before answering | 400, 401, 403, 422 `PATCH_REJECTED` / `NO_EFFECTIVE_CHANGE`, 503 |
| `POST /api/v1/sso/change-requests` + `Idempotency-Key` (32 lowercase hex) + `baseBlobSha` in the body | Submit: opens a pull request, never merges; answers 201 with the record (200 on a replay) | 409 `STALE_BASE` / `OPEN_REQUEST_EXISTS` / `IDEMPOTENCY_KEY_COLLISION` (the key's branch belongs to an earlier request: retry with a new key) / `REQUEST_NOT_ACTIVE` (cancelled while the PR was created; the PR was closed), 422 `IDEMPOTENCY_MISMATCH`, 502 `GIT_WRITE_FAILED` / `GIT_WRITE_UNKNOWN`, 503 |
| `GET /api/v1/sso/change-requests/{id}` | Current record | 404, 503 |
| `GET /api/v1/sso/change-requests/contract` | What the edit form may offer: `{editableEndpoints, field: "allowedGroups", requiredGroups: ["admins"], availableGroups, current: {endpoint: groups \| null}, sourceCommitSha, baseBlobSha, gitWriterConfigured}` read from `main`; not audited | 401, 403, 503 |
| `GET /api/v1/sso/change-requests?status=open` | `{items}`: requests in `submitted`, `pr_open`, `unknown_recovering` or `merged`, newest first, at most 20. `status` is required and only `open` is accepted | 400, 401, 403, 503 |
| `POST /api/v1/sso/change-requests/{id}/cancel` body `{reason?}` (at most 500 characters) | Close the open pull request and release the lock: the request becomes `failed` with `cancelledBy` in the audit detail. The branch is left in place | 404, 409 `REQUEST_NOT_ACTIVE`, 409 `REQUEST_IN_FLIGHT` (a `submitted` row younger than 120 s may still be creating its PR), 502 `GITHUB_UNAVAILABLE` (the PR could not be closed; the request stays active and a `close_failed` event is recorded), 503 incl. `GIT_WRITER_UNCONFIGURED` and `AUDIT_UNAVAILABLE` (the `{cancel: "requested"}` audit event is inserted BEFORE any GitHub call, D-MSSO-18g; if it fails GitHub is not called) |

Order of checks on every write: bearer (401), group `admins` (403, a best-effort `denied` audit row, never turned into 503), `SSO_WRITE_ENABLED` (503 `CONSUMER_NOT_DEPLOYED`), audit store reachable (503 `AUDIT_UNAVAILABLE`), then body validation (400/422). The gates run before body validation, so a non-admin learns nothing about the body.

**Edit contract.** The client sends a patch, never a document. Only `flink` and `filer` are editable (server constant), only `allowedGroups`. 422 `PATCH_REJECTED` when the list is empty, not strings, duplicated, not `[a-z0-9-]+`, contains a group missing from `policies/groups.yaml` (read at the same commit as `sso.yaml`), or lacks `admins`. An unchanged set (also reordered) is 422 `NO_EFFECTIVE_CHANGE`. The file is edited with the `yaml` Document API (comments and order preserved), and the result is accepted only if the base text round-trips unchanged and the only difference between the two parsed files is that endpoint's `allowedGroups`.

**Concurrency.** The submit transaction takes `pg_advisory_xact_lock`, then checks the idempotency key and the active request; a partial unique index on `file_path` (stages `submitted`, `pr_open`, `unknown_recovering`) is the backstop. `STALE_BASE` compares the blob SHA of `sso.yaml` on current `main` (resolved at submit, not cached) with `baseBlobSha`; no database row is written for a stale submit. A replay of a known key returns the stored record even after `main` moved. The idempotency payload hash covers `{endpoint, allowedGroups}` in the submitted order.

**Audit store.** Dedicated CNPG cluster `manager-db`; the Manager connects as `manager_writer` (INSERT/SELECT on `sso_change_event`, no UPDATE/DELETE/TRUNCATE; SELECT/INSERT/UPDATE on `sso_change_requests`). TLS is verify-full against `MANAGER_DB_SSL_CA_FILE`. `GET /api/v1/health` reports `components.auditStore` (`ok`, `unavailable`, `unknown`, `not-configured`) from the last probe without waiting; it never changes `status`, and `GET` routes keep working with the database down.

**Git writer (D-MSSO-15, D-MSSO-19).** Submit and cancel use the GitHub App client ([`sso-change/githubApp.ts`](../packages/domain-api/src/sso-change/githubApp.ts)) behind the `GitWriter` / `GitChangeOps` interfaces ([`sso-change/gitWriter.ts`](../packages/domain-api/src/sso-change/gitWriter.ts)). Without the GitHub App Secret there is no writer: submit and cancel answer 503 `GIT_WRITER_UNCONFIGURED` before any database or GitHub call, and no reconciler runs. The client signs an RS256 JWT with `node:crypto` (`iat` = now-60 s, `exp` = now+540 s), exchanges it for an installation token that is cached in memory until 5 minutes before expiry, and never logs or returns the key, the JWT or the token. `createChangePr` is idempotent by branch (an existing ref, an already identical file and an existing pull request are all accepted), refuses any branch outside `^sso/(flink|filer)-[0-9a-f]{12}$` and any path other than `gitops/values/sso.yaml`, and has no merge call. A 409/422 on the file write is a conflict; other 4xx (401/403/404) are a rejection; timeouts, 5xx, rate limits and transport errors are `unknown` (the reconciler recovers them). Rate-limit answers pause all GitHub calls until `x-ratelimit-reset` / `Retry-After` (capped at 1 h).

**Reconciler (D-MSSO-18).** An in-process loop (every `SSO_RECONCILE_INTERVAL_MS`, single-flight) started only when the audit store and the writer are both configured. Every transition is a compare-and-set on the stage it read (`UPDATE ... WHERE id = $1 AND stage = $expected`, event inserted in the same transaction); a lost compare-and-set is a silent no-op, so a second replica or a racing cancel cannot double-transition. `submitted` older than 120 s and `unknown_recovering`: a pull request found on the deterministic branch gives `pr_open`; only the branch gives a re-run of the idempotent writer; neither gives `failed` (`not found on GitHub`). `pr_open`: merged gives `merged` (with the merge commit), closed without merge gives `rejected`. `merged` gives `applied` only when, for both `beluga-platform` and `beluga-data`, `status.sync.status` is `Synced` and `status.sync.revision` is identical to or ahead of the merge commit (GitHub compare); anything else (`OutOfSync`, an unreadable Application, `behind`/`diverged`) leaves it `merged` (D-MSSO-17). Open `sso/*` pull requests without a request are logged once per PR number and never adopted. A tick runs only under a cross-replica database lease (D-MSSO-18b), a PR created for a request that was cancelled meanwhile is closed again (D-MSSO-18c), recovery adopts a PR found by branch only if it was created no earlier than the request minus 5 minutes (D-MSSO-19a), and on SIGTERM the tick in flight is awaited for up to 10 s (D-MSSO-18d). GitHub or ArgoCD errors are logged and retried on the next tick and never change a stage.

**ArgoCD reader (D-MSSO-16).** Applications are read through the Kubernetes API with the Manager's own ServiceAccount (Role: `get` on the two Applications only), not with an ArgoCD account. The projected token file is re-read on every call. Without the three `KUBE_API_*` files the reader is absent and `merged` requests stay `merged`.

`GET /api/v1/health` additionally reports `components.gitWriter` and `components.argocdReader` (`configured` / `unconfigured`); no live call is made and `status` is not affected.

`components` reports wiring, not upstream reachability. `flink` and `lakekeeper` are `stub` or `live`; `trinoQueryHistory` is `disabled` or `live`. `fixtures` is `stub` in default fixture mode, `partial` when only some overview sources are configured, and `live` only when Kubernetes services/events/resources, Flink pipelines, audit DB decisions and the built policy projection are all wired. This flag measures fixture use, not upstream reachability. The web console retains the "Fixture data" badge for both `stub` and `partial`.

With all three `KUBE_API_URL`, `KUBE_API_TOKEN_FILE`, `KUBE_API_CA_FILE` set, seven non-Flink service entries use read-only Kubernetes health (Flink keeps its independently enabled REST adapter). Trino aggregates coordinator/worker deployments in analytics (a missing worker is optional under the chart's workerEnabled flag and contributes zero desired replicas); Superset uses analytics; Airflow orchestration; Lakekeeper lakehouse; Kafka uses the Strimzi Kafka Ready condition in streaming (ready/desired counts are CRs, not broker replicas). `/readyz` supplies Kubernetes health. Observability has no workload implemented in these charts, only a Grafana Service selector, and reports unavailable with `not deployed`. Replica health does not prove query/data-path functionality; versions remain null until authoritative discovery exists. Denied/unreachable/timed-out reads report unknown, missing workloads unavailable.

Events come from core/v1 Events in those four namespaces plus current ArgoCD Application health/sync problem observations for beluga-platform/beluga-data. Results are newest-first within a bounded sample (up to five pages of 100 per namespace, 100 merged events). Kubernetes resource references use `kubernetes:<namespace>/<kind>/<name>` and do not claim membership in the fixture resources list. ArgoCD observation timestamps represent polling time. Failed sources are named in envelope warnings (`UPSTREAM_UNAVAILABLE`) while successful sources return 200, including empty results. Only failure of every source returns the standard 500 envelope; fixture events never replace failures. Kubernetes references are displayed without inventory links. Deployment ready counts are bounded by ready/updated/available replicas for the observed generation. The overall deadline aborts transport requests (2.5s for workload/events, 5s for ArgoCD by default). Without Kubernetes configuration, events and non-Flink services retain fixture mode. Tokens and CA files are re-read per request; no watch, secrets access or mutation is used.

| Variable | Default | Meaning |
|---|---|---|
| `SSO_WRITE_ENABLED` | `false` | `true` only after the platform consumer (rollout 2a) passed live. Anything but `true`/`false` stops startup. |
| `MANAGER_DB_HOST` | unset | Unset = audit store not configured (write routes answer 503 `AUDIT_UNAVAILABLE`). When set, the next four are required. |
| `MANAGER_DB_PORT` / `MANAGER_DB_NAME` / `MANAGER_DB_USER` | `5432` / required / required | Connection target and the writer role. |
| `MANAGER_DB_PASSWORD_FILE` | required | File with the writer password (read on every new connection, so a rotated Secret is picked up). |
| `MANAGER_DB_SSL_CA_FILE` | required | CNPG CA bundle; certificate and host name are verified, there is no switch to disable it. |
| `GITHUB_APP_ID` / `GITHUB_APP_INSTALLATION_ID` | unset | Digits only (from Secret `manager-github-app`, optional). Both plus a readable key file wire the writer; anything else leaves it unconfigured (one log line, no values). |
| `GITHUB_APP_PRIVATE_KEY_FILE` | unset | Mounted `private-key.pem` of the GitHub App. Read once at startup; never logged. |
| `KUBE_API_URL` / `KUBE_API_TOKEN_FILE` / `KUBE_API_CA_FILE` | unset | All three enable the ArgoCD reader (D-MSSO-16). The URL must be a bare `https` origin (otherwise startup fails); the token file is re-read on every call. |
| `SSO_RECONCILE_INTERVAL_MS` | `30000` | Reconciler period, minimum `5000`. |


## Upstream Adapters: Flink (opt-in, read-only)

By default the Domain API serves stub fixtures and makes no upstream calls. Setting `BELUGA_FLINK_REST_URL` enables the Flink adapter ([`packages/domain-api/src/adapters/flink/`](../packages/domain-api/src/adapters/flink/), issues #16/#35/#41); invalid values fail at startup.

| Variable | Default | Meaning |
|---|---|---|
| `BELUGA_FLINK_REST_URL` | unset (adapter disabled) | Flink JobManager REST origin, e.g. `http://flink-cluster-rest.streaming:8081`. Must be `http`/`https`, no path, no embedded credentials. |
| `BELUGA_FLINK_TIMEOUT_MS` | `2000` | Per-request deadline, integer 1-30000. It starts when the request is issued, so time spent waiting for a concurrency slot counts against it. |
| `BELUGA_FLINK_CACHE_TTL_MS` | `5000` | How long a complete pipeline snapshot (and the `/overview` result) is reused, integer 1000-60000 (default 5000). Values below 1000, including `0` (no reuse), are rejected at startup unless `BELUGA_FLINK_ALLOW_NO_CACHE=true` is also set. Warning: with no cache, any authenticated caller (any caller with `AUTH_MODE=disabled`) can drive the JobManager at the concurrency cap (measured about 3000 upstream calls/s with a fake upstream); leave the TTL above 0. Concurrent calls are still coalesced. |
| `BELUGA_FLINK_ALLOW_NO_CACHE` | unset | Set to exactly `true` to permit `BELUGA_FLINK_CACHE_TTL_MS` below 1000. Not recommended. |
| `BELUGA_FLINK_SNAPSHOT_BUDGET_MS` | `5000` | Total time budget to build one snapshot, integer 1-60000. When exceeded, pending requests are aborted and the jobs read so far are returned with a `PARTIAL` warning (or `UPSTREAM_UNAVAILABLE` if even `/jobs/overview` did not arrive). |
| `BELUGA_FLINK_MAX_CONCURRENCY` | `8` | Global cap on in-flight JobManager requests across all routes, integer 1-32. |
| `BELUGA_FLINK_MAX_QUEUE` | `64` | Maximum number of requests waiting for a concurrency slot, integer 0-1024. When full, further requests are rejected immediately (service health `unknown`; list/by-id report `UPSTREAM_UNAVAILABLE` / 503). |
| `BELUGA_FLINK_JOB_NAME_PREFIX` | `beluga-` | Removed from a Flink job name before name-convention correlation (`beluga-cdc_orders` is compared as `cdc_orders`). |

Behavior when enabled:

- Only `GET /overview`, `GET /jobs/overview` and `GET /jobs/{jobid}` are called ([Flink 1.20 REST API](https://nightlies.apache.org/flink/flink-docs-release-1.20/docs/ops/rest_api/)); no mutating request exists in the client.
- `svc-flink` in `GET /api/v1/services` is served by the adapter (version and key metrics from `/overview`; `endpoint` is not exposed). `GET /api/v1/pipelines` returns **live Flink pipelines only** (one Pipeline per Flink job, id `pl-flink-<jid>`); stub pipelines are not mixed in.
- Load on the JobManager: both `GET /api/v1/pipelines` and `GET /api/v1/pipelines/{id}` are served from one shared snapshot. Concurrent calls share a single build (single flight) and a complete result is reused for `BELUGA_FLINK_CACHE_TTL_MS`. One build is 1 `/jobs/overview` plus at most 100 `/jobs/{jobid}` (more jobs are cut with a `TRUNCATED` warning and are not addressable by id either), bounded by the snapshot budget, the global concurrency cap and the wait queue. So the upstream cost is at most one build per TTL no matter how many requests or distinct ids arrive (there is no per-id cache that could thrash). Transient failures (queue full, timeout, unreachable) are never cached; a snapshot whose only problems are genuine upstream error responses (HTTP error, unexpected body) is reused for at most 1 second (or the TTL if shorter). The Domain API requires a bearer token (except with `AUTH_MODE=disabled`); these limits bound, but do not remove, the load a caller can cause.
- Pipeline id is `pl-flink-<Flink job id>` (32-hex `jid`). It does not depend on other jobs, but Flink assigns a new `jid` when a job is resubmitted, so the id changes then. `GET /api/v1/pipelines/{id}` has no `warnings` field, so it never returns an incomplete object as a clean 200: it returns `503 SERVICE_UNAVAILABLE` when (a) the JobManager cannot be read at all (unreachable, timeout, queue full, error or malformed response), or (b) the job exists but its `/jobs/{jobid}` detail could not be read, so its sink stage and correlation link are missing (the list route returns the same job with a `PARTIAL` warning). It returns 404 only when the snapshot was read successfully and has no such job, and for ids not in this format (without calling upstream).
- Cross-route references: stub events, resources and decisions point at stub pipeline ids (e.g. `pl-lakehouse-ingest`) that do not exist among live pipelines, so while the adapter is enabled their `relatedPipelineId` is returned as `null`. All other fields of those routes remain stub data, and clients following those links get no related pipeline.
- Failures never reach the route as errors: an unreachable or timed-out JobManager gives `unknown` service health and an empty pipeline list with an `UPSTREAM_UNAVAILABLE` warning; HTTP 5xx gives `degraded`; malformed or unexpected JSON gives `unknown`. If only some `/jobs/{jobid}` lookups fail, the jobs are still returned with a `PARTIAL` warning (their sink tables are missing); at most 100 jobs are read (`TRUNCATED` warning); response bodies above 2 MiB are rejected while streaming.
- Flink job state to domain status (unrecognised states map to `unknown`/`unknown`; `RUNNING` with a failed task is `degraded`; `failureReason` carries only the state name, never exception text):

| Flink state | Pipeline/stage status | Job `lastRun.result` |
|---|---|---|
| `RUNNING` | `healthy` | `running` |
| `FINISHED` | `healthy` | `succeeded` |
| `RESTARTING`, `FAILING` | `degraded` | `unknown` |
| `FAILED` | `unavailable` | `failed` |
| `CANCELED`, `SUSPENDED` | `unavailable` | `unknown` |
| `INITIALIZING`, `CREATED`, `RECONCILING`, `CANCELLING`, any other | `unknown` | `unknown` |

- Correlation: Flink REST exposes neither Kafka topics nor labels, so no `topic-feeds-job` link is produced. The sink table named by an `IcebergSink` vertex of the job graph is added as an `iceberg-table` entity and linked through the existing name-convention rule (`method` `name-convention`, confidence 0.6; the Flink job-graph vertex is appended to `evidence`). The Flink adapter alone leaves the Iceberg stage `unknown`; with the Lakekeeper source and `BELUGA_FLINK_SINK_WAREHOUSES` set, its status comes from Lakekeeper snapshot metadata (`healthy`, `stale`, `unavailable` or `unknown`). Trino is not queried. Each live Pipeline has `correlation.method` `inferred`.

## Upstream Adapters: Trino Query History and Lakekeeper Catalog (opt-in, read-only)

Independent of the Flink adapter above: each adapter is enabled only by its own variables, and any combination (none, one, or all) works. Issues #17 and #36. Everything below is **off by default**: with no environment variables the Domain API serves fixtures and `GET /api/v1/query-history` returns 503. Code: [`packages/domain-api/src/adapters/upstream/`](../packages/domain-api/src/adapters/upstream/) (wiring in `config.ts`, called from `server.ts`).

**Misconfiguration policy (same as the Flink adapter): fail-fast.** If `BELUGA_TRINO_ENABLED=true` or `BELUGA_LAKEKEEPER_ENABLED=true` and any related value is missing or invalid (bad URL such as `BELUGA_TRINO_BASE_URL="not a url"`, missing token, missing acknowledgement, invalid number), startup fails with a `ConfigError` naming the variable (values are never echoed), exactly as `BELUGA_FLINK_REST_URL=nope` does; an adapter is never silently disabled or given a default in place of an invalid value. Booleans accept exactly `true` or `false` (unset or empty = false; `TRUE`, `1`, `yes` are rejected). Integers accept plain decimal digits within a range: `BELUGA_UPSTREAM_TIMEOUT_MS` 1-30000, `BELUGA_UPSTREAM_MAX_CONCURRENT` 1-32, every `*_CACHE_TTL_MS` 0-600000. `*_TOKEN_FILE` is verified at startup too: the file must exist, be a regular file, be readable and contain a valid non-empty token, otherwise startup fails naming the variable (never the file content); a world-readable file only logs a warning. After startup the file is still re-read on every call so rotation works. A `ConfigError` is printed as one `Configuration error: ...` line and the process exits with code 1 (no stack trace), for the Flink adapter as well. Unset variables use the defaults below.

| Variable | Meaning |
|---|---|
| `BELUGA_TRINO_ENABLED=true` | Enable the Trino query-history adapter. |
| `BELUGA_TRINO_BASE_URL` | Coordinator origin, e.g. `https://trino.local.beluga.internal`. |
| `BELUGA_TRINO_TOKEN_FILE` / `BELUGA_TRINO_TOKEN` | Bearer token (a mounted file is preferred and re-read on every call so rotation needs no restart). Required unless the client-credentials source below is set. |
| `BELUGA_TRINO_TOKEN_ENDPOINT` / `BELUGA_TRINO_CLIENT_ID` / `BELUGA_TRINO_CLIENT_SECRET` | Alternative, mutually exclusive token source with the same contract as the Lakekeeper reader below (all three required together; client_credentials/openid, bounded and refreshed in-process). The deployed chart uses the dedicated `manager-query-history` identity, so history is that identity's own view (in practice its own queries only). |
| `BELUGA_TRINO_USER` | Optional `X-Trino-User` header. Not required by Trino 483 ([client protocol](https://trino.io/docs/483/develop/client-protocol.html)); with a bearer token the identity comes from the token. |
| `BELUGA_TRINO_HISTORY_ACK=shared-service-credential` | Required acknowledgement that history is the service credential's view, shared by every caller (a bearer token is required, but there is no per-caller authz). Without it startup fails with a `ConfigError`. |
| `BELUGA_TRINO_HISTORY_SQL=literals\|none` | Default `literals`: string/numeric literals become `?` and comments are removed from `sql`. `none` returns SQL verbatim. Redaction is best-effort, not a security boundary. |
| `BELUGA_DBT_QUALITY_ENABLED=true` | Show the last dbt test results in table details (D-DQC-2). Requires the Lakekeeper source; otherwise startup fails. |
| `BELUGA_DBT_QUALITY_BASE_URL` | Coordinator origin. One constant statement reads `iceberg.gold_shop.dbt_run_audit`; results are reused for 60 s and a failure for 10 s. |
| `BELUGA_DBT_QUALITY_TOKEN_ENDPOINT` / `_CLIENT_ID` / `_CLIENT_SECRET` (or `_TOKEN_FILE` / `_TOKEN`) | Token source, same contract as `BELUGA_TRINO_*`. Use an identity that can select only that table (chart: `manager-quality-reader`). |
| `BELUGA_LAKEKEEPER_ENABLED=true` | Enable the Lakekeeper catalog source. |
| `BELUGA_LAKEKEEPER_BASE_URL` | Origin only; `BELUGA_LAKEKEEPER_BASE_PATH` (default `/catalog`) is appended. |
| `BELUGA_LAKEKEEPER_WAREHOUSES` | Comma-separated `warehouse` or `catalogName=warehouse`; each entry becomes a catalog node (the name should equal the Trino catalog name used in `query-context`). |
| `BELUGA_LAKEKEEPER_TOKEN_FILE` / `BELUGA_LAKEKEEPER_TOKEN` | Pre-issued bearer token; required unless client credentials are configured. |
| `BELUGA_LAKEKEEPER_TOKEN_ENDPOINT` / `BELUGA_LAKEKEEPER_CLIENT_ID` / `BELUGA_LAKEKEEPER_CLIENT_SECRET` | Alternative, mutually exclusive token source. All three required together; client_credentials/openid, 1500ms timeout, redirects refused, 64KiB response cap, single-flight refresh below expiry. Secret comes from a dedicated secretKeyRef, never shared credentials. |
| `BELUGA_LAKEKEEPER_NAMES_ONLY` | Default false for existing opt-in integrations; deployed chart sets true: names/counts and structural fields only, no metadata loads, columns, locations or properties for Data Assets. |
| `BELUGA_FLINK_SINK_WAREHOUSES` | Optional, needs the Lakekeeper source: comma-separated `flinkCatalog=warehouse` (chart: `lakekeeper=lake`). Enables sink-table freshness on live Flink pipelines (D-MCAT-8): one `LoadTable ?snapshots=refs` per sink table, reading only the current snapshot time and operation. Stage status: healthy (data commit within the threshold), stale, unavailable (table missing) or unknown (compaction, unmapped, catalog unreadable; list warning `SINK_FRESHNESS_UNAVAILABLE`). Results are cached 30s. |
| `BELUGA_SINK_FRESHNESS_STALE_AFTER_MS` | Sink with no data commit for longer is `stale` (default 900000; 60000-86400000). |
| `BELUGA_LAKEKEEPER_CACHE_TTL_MS` | How long a successful catalog listing/detail is reused (default 5000; `0` = no reuse, single-flight only). |
| `BELUGA_TRINO_HISTORY_CACHE_TTL_MS` | How long a successful Trino history snapshot is reused (default 5000; `0` = single-flight only). Pagination does not change the upstream request, so there is one cache key. |
| `BELUGA_UPSTREAM_NEGATIVE_CACHE_TTL_MS` | How long a genuine upstream failure (unreachable, 401/403, 5xx, malformed) is remembered instead of retried (default 2000; `0` disables). Our own timeouts and overload sheds are never remembered. |
| `BELUGA_UPSTREAM_MAX_CONCURRENT` | Max simultaneous in-flight requests per upstream (default 8; 64 callers may wait, further requests are shed as 503). |
| `BELUGA_UPSTREAM_TIMEOUT_MS` | Per-call timeout (default 2500). |
| `BELUGA_UPSTREAM_ALLOW_INSECURE_BEARER=true` | Allow a bearer token over plain `http` to a non-loopback host (e.g. in-cluster ClusterIP). Refused by default (startup fails with a `ConfigError`). |

**Upstream contracts.** Trino: `GET /v1/query` returns `List<BasicQueryInfo>` (`queryId`, `state`, `query`, ...) and is `@ResourceSecurity(AUTHENTICATED_USER)`, filtered by the authenticated identity ([`QueryResource.java`](https://github.com/trinodb/trino/blob/483/core/trino-main/src/main/java/io/trino/server/QueryResource.java), [`BasicQueryInfo.java`](https://github.com/trinodb/trino/blob/483/core/trino-main/src/main/java/io/trino/server/BasicQueryInfo.java), tag 483). **This endpoint is not in the documented client protocol or in the 483 web-interface page; it is the web UI's backing endpoint and may change between Trino versions.** History is only what the coordinator still retains, in upstream order; at most 1000 entries are mapped, and when the upstream returned more, every page carries a `HISTORY_TRUNCATED` warning (`meta.total` counts the exposed rows, not the upstream total). Iceberg REST: [`rest-catalog-open-api.yaml`](https://github.com/apache/iceberg/blob/main/open-api/rest-catalog-open-api.yaml) (`/v1/config`, `/v1/{prefix}/namespaces[?parent=&pageToken=&pageSize=]`, `/namespaces/{ns}`, `/namespaces/{ns}/tables`, `/namespaces/{ns}/tables/{table}`; multi-level namespaces joined by `%1F`); Lakekeeper serves it under `/catalog` ([concepts](https://docs.lakekeeper.io/docs/latest/concepts/)).

**Behavior.**
- GET-only, except the one constant SQL statement of the dbt quality reader (`POST /v1/statement`; its `nextUri` is followed by path only, under the configured origin); timeouts; response size cap enforced in **bytes while streaming** (default 5 MiB; the stream is cancelled on overflow, also for chunked bodies; every response whose body is not consumed - non-2xx, declared-oversize, abort - is cancelled so its socket is released, verified against a real HTTP server); redirects refused (a redirect could forward the bearer token); only mapped fields are read, so `config`/`storage-credentials` in `LoadTableResult` (vended storage credentials) never reach the response.
- Failure classes (`unreachable`, `timeout`, `401`, `403`, `404`, `5xx`, malformed JSON/shape) never throw into a route. History and data-asset list/detail/query-context return **503** `SERVICE_UNAVAILABLE` with no partial data; 401/403 messages say the upstream did not accept Manager's service credential. Upstream 404 for an asset maps to 404. Logs carry only the failure class and HTTP status.
- Data assets with the live source: omitting `parentId` returns roots unless `kind=table/schema` requests a bounded recursive listing for exact totals (1000 namespace queue entries, depth 32, ~10000 assets, six-second operation budget; truncation fails as 503); `parentId` of a catalog lists its top-level namespaces as `schema` nodes; of a schema lists nested namespaces (`schema`) and `table` nodes; any other/unknown `parentId` (including legacy fixture ids) returns an empty list. Upstream pages are drained (at most 10 upstream pages per listing, then a `LISTING_TRUNCATED` warning) before `page`/`pageSize` slicing. Asset `id`s follow ADR-0004 D4; `name` keeps the flat `namespace.table` form. `status` is `unknown` (the REST catalog reports no per-object health). When names-only is false, table detail maps the current schema (Iceberg type names, `required` -> `nullable`, `doc` -> `comment`, partition source columns -> `isPartition`), `location`, `Iceberg v<format-version>` (+ `write.format.default` when set), snapshot count, last update and partition spec.
- **Path-safety.** Asset-id segments that decode to an empty string, `.` or `..`, or contain control characters (including NUL and the `0x1F` namespace separator) or `/`/`\` are rejected when the id is parsed (such ids are 404 / empty list and never reach the upstream); upstream-provided namespace/table names of that kind are not exposed; the upstream-provided `prefix` must match a conservative name charset; and the HTTP client refuses to send any request whose path the URL parser would normalize (`..` and `%2E%2E` are both dot segments), so a request can never leave `/catalog/v1/<prefix>/...`.
- **Request amplification.** Identical concurrent requests are single-flighted for **both** upstreams (Lakekeeper catalog listings/details and `/v1/config`, and the Trino history snapshot) and successful results are reused for a short TTL; genuine upstream failures are remembered briefly (negative cache), while our own timeouts and overload sheds are never cached. Caches are LRU and bounded: at most 100 entries and 20000 total weight (assets, columns or history rows) per adapter, and one listing is capped at 10 upstream pages (1000 items per listing, then a `LISTING_TRUNCATED` warning). Invalid, unknown-catalog or legacy ids are answered before the cache and never occupy a slot. Cache weight accounting only ever changes for live entries (entries evicted while their load was pending cannot alter totals), and cached values are deep-frozen because callers share them. A per-upstream concurrency cap with a bounded wait queue sheds excess load as 503; each inbound data-asset request has a total deadline (about 8 s, including queue waits and all pages). Production uses OIDC authentication and gateway rate limits. Distinct `parentId` values from many callers can still cost upstream calls up to the concurrency cap, and one listing can issue up to 2 x 10 page requests within its deadline. Keep OIDC mode enabled for real-user deployments.
- **Query history masking limits.** Redaction replaces string/numeric literals and removes comments only. Double-quoted identifiers (table/column/user-like names) are kept verbatim and may contain PII, and non-ASCII (Unicode) digits are not masked.
- **Authorization gap (ADR-0004 D7).** Lakekeeper authorizes the calling principal, which is Manager's service credential, not the end user; Manager does not filter nodes per user. Every live hierarchy list therefore carries a `NODE_AUTHZ_NOT_ENFORCED` warning and `childCount` stays `null`. The single-asset detail response has no warnings field, so it carries no such marker (open owner question).

**Credentials (production).** Manager does not read the Kubernetes Secrets API. Pre-issued tokens or a dedicated client credential arrive through deployment configuration; the latter is exchanged for short-lived tokens in code. Use a dedicated Keycloak client with least-privilege, read-only grants for each upstream (Trino: ability to list queries only as the policy allows; Lakekeeper: read-only on the listed warehouses in OpenFGA). Manager must **not** use an admin token. Tokens are never logged or echoed. Propagating the end-user identity (token exchange / delegated tokens) is not implemented and is an open owner question.

**Lakekeeper owner resolution (#372, 2026-11-12).** [ADR-0010](https://github.com/dasomel/beluga/blob/main/docs/adr/0010-manager-lakekeeper-read-identity.md) resolves token/visibility questions below for the deployed names-only reader: dedicated `manager-catalog-reader`, audience lakekeeper, subject svc-manager-catalog-reader, warehouse lake describe only. All authenticated users share names/counts without a group gate or end-user delegation. Existing list warning is retained for compatibility. UI only calls domain-api. `components.lakekeeper=live` means wired; overview 503 means unavailable, with no fixture fallback. `fixtures=live` requires all overview sources including Lakekeeper. Rich metadata and Trino-history questions remain outside that decision. Secret rotation requires bootstrap + Keycloak sync + Manager restart.

**Open owner questions.** (1) Token model: which Keycloak client/service account does Manager use per upstream, and is end-user identity propagation (token exchange) required before real-user rollout? (2) Is it acceptable to expose the service credential's view with the `NODE_AUTHZ_NOT_ENFORCED` warning (ADR-0004 Open Question 3), and should the single-asset detail carry the same marker? (3) Should query history be restricted per caller or redacted by policy before it is enabled outside a trusted operator group? (4) Trino `/v1/query` is an undocumented web-UI endpoint: accept that coupling, or move to the `system.runtime.queries` table through a Trino client? (5) Should a dedicated `FORBIDDEN`/`UPSTREAM_FORBIDDEN` error code exist instead of folding upstream 401/403 into 503? (6) Mapping of Lakekeeper warehouse name to Trino catalog name is configuration, not discovered.

**Evidence status.** Spec-derived contract tests only (`packages/domain-api/tests/upstream-*.test.ts`); not live-recorded payloads. Authenticated flows are **not verified live**.


## SQL Editor Hand-off (D-MSQL-1, opt-in)

Manager never executes SQL. `GET /api/v1/data-assets/{id}/query-context` returns `sqlEditorUrl`: a link into the
browser SQL editor (Superset SQL Lab) carrying the same read-only `sampleSql` the UI shows, plus `catalog`,
`schema`, `new=true` and, when configured, `dbid`. It never sets `autorun`; the user reviews and runs the
statement in the editor, under the editor's own authorization. `sqlEditorUrl` is `null` when unconfigured.
`trinoUiUrl` stays: the Trino web UI shows cluster/query status only and cannot run SQL.
The same response carries `sqlHistoryUrl` (D-MQH-4): the editor's per-user query history, `history/` resolved under
the `BELUGA_SQL_EDITOR_URL` path (a missing trailing slash is added first, the base query string is dropped), e.g.
`https://superset.local.beluga.internal/sqllab/history/`; `null` when unconfigured. The Query Workspace history panel
links to it because `GET /api/v1/query-history` reads Trino as Manager's own service identity, and Trino returns only
the caller's own queries (ADR-0012 D-MQH-1), so that snapshot is normally empty. The link is per query context, so the
panel shows it only once a table's context has loaded.
The "Open in SQL Lab" action is shown to every Manager user; only users whose Superset roles include
SQL Lab and access to the database (engineers, analysts, admins; D-SSQL-1/2) can run the statement there.

| Variable | Meaning |
|---|---|
| `BELUGA_SQL_EDITOR_URL` | Absolute http(s) base of the editor, e.g. `https://superset.local.beluga.internal/sqllab/`. No credentials or fragment; invalid values fail startup with a `ConfigError`. Unset = `sqlEditorUrl: null`. |
| `BELUGA_SQL_EDITOR_DB_ID` | Optional positive integer passed as `dbid` to preselect the database. Superset 6.1 SQL Lab's `sql` deep link does not fall back to a default database, so without it the editor opens with no database selected. Requires `BELUGA_SQL_EDITOR_URL`. |

## Alerts

Source of truth: [ADR-0011 D-ALERT-34](https://github.com/dasomel/beluga/blob/main/docs/adr/0011-alerting-vmalert-alertmanager.md) (chart side) and
[`routes/alerts.ts`](../packages/domain-api/src/routes/alerts.ts). The Manager is Alertmanager's internal portal
receiver; Alertmanager stays the authority on alert state, silences and inhibition.

- **D-MALERT-1 — intake authentication.** `POST /api/v1/alerts/alertmanager` is not authenticated with the console
  JWT but with its own bearer token, read on every request from `ALERT_INTAKE_TOKEN_FILE` (the `token` key of the
  bootstrap Secret `alertmanager-portal-receiver`, which Alertmanager reads as `credentials_file`). Comparison is
  constant-time over SHA-256 digests; a missing, unreadable or shorter-than-32-character token file answers 503
  `ALERT_INTAKE_UNCONFIGURED` and never disables authentication. A request carrying `X-Forwarded-For`, `Forwarded` or
  `X-Real-IP` (set by APISIX) gets the generic 404: the intake is reachable only in-cluster, limited by the
  `manager-alert-intake-ingress` NetworkPolicy to Alertmanager pods. Authentication runs before the body is read.
- **D-MALERT-2 — payload.** Alertmanager webhook `version: "4"`, body at most 1 MiB (413 `PAYLOAD_TOO_LARGE`),
  1-200 alerts, each with a 16-hex `fingerprint`, an `alertname` label and RFC 3339 timestamps. Invalid identity,
  status or timestamp fields are 400 `VALIDATION_ERROR`. Maps are stored with at most 64 entries (key at most 128
  characters, value at most 4096); extra entries and long values are deterministically truncated per alert, with
  `annotations.beluga_truncated: "true"` marking any loss, so one oversized alert does not discard its batch. Response
  `{ data: { stored, heartbeats } }`.
- **D-MALERT-3 — storage.** Tables `alert_occurrence` and `alert_heartbeat` in manager-db (migration
  `0002_alerts.sql`, same `manager_writer` role and pool as the audit store, column-level grants). Idempotent upsert
  keyed on `(fingerprint, startsAt)`; a resolved row is never reopened. When Alertmanager moves `startsAt` earlier
  (group merge) or a resolution was missed, older firing rows of the same fingerprint are closed in the same
  transaction. `Watchdog` updates the heartbeat instead of the alert list (a resolved Watchdog does not count).
  Prune, at most hourly on intake: resolved rows older than `ALERT_RETENTION_DAYS` (default 30, 1-365) and firing
  rows not re-delivered for that long. 503 `ALERT_STORE_UNAVAILABLE` when manager-db is not configured or down.
- **D-MALERT-4 — reads and console.** `GET /api/v1/alerts?state=active|resolved|all&severity=critical|warning|info|unknown&page=&pageSize=`
  (default `all`; firing first, then newest `startsAt`) and `GET /api/v1/alerts/heartbeat` (`state` `ok` / `stale` after 1800 s / `never`)
  use the normal console authentication; any signed-in user may read them, like events, and no role is widened.
  A firing alert not re-delivered for 12 h carries `stale: true` (root `repeat_interval` is 4 h). `runbookUrl` is
  returned only for http(s) URLs. The console **Alerts** view shows them, refreshed every minute.
- `GET /api/v1/health` reports `components.alertIntake`: `configured` when the token path and the store are both
  wired (the file itself is read per request).

| Variable | Meaning |
|---|---|
| `ALERT_INTAKE_TOKEN_FILE` | Absolute path of the intake token file. Unset = intake 503 `ALERT_INTAKE_UNCONFIGURED`; a relative path fails startup. Set by the chart only while `observability.alertmanager.portal.enabled`. |
| `ALERT_RETENTION_DAYS` | Retention for resolved and silent rows, 1-365, default 30. |

## Common Conventions

### Pagination

All collection listing endpoints support standard query parameters:

- `page`: 1-based page number (integer, min 1, default `1`).
- `pageSize`: Number of items per page (integer, min 1, max 100, default `20`).

Every collection response wraps results in an envelope containing pagination metadata:

```json
{
  "data": [ ... ],
  "meta": {
    "total": 42,
    "page": 1,
    "pageSize": 20
  }
}
```

> **Important**: `meta.total` represents the total count of matching items across all pages after query filters are applied. Callers calculating total counts or displaying KPI aggregates (e.g. total tables in catalog) must read `meta.total`, not `data.length`, because `data` only contains items on the current page.

### Response Envelope and Partial-Failure Warnings

In accordance with [ADR-0002](adr/0002-backend-api-technology.md) partial-failure semantics, the failure or degradation of an individual upstream service does not fail the entire API request. Instead, available data is returned and degradation is communicated via the `warnings` array:

```json
{
  "data": [ ... ],
  "meta": {
    "total": 5,
    "page": 1,
    "pageSize": 20
  },
  "warnings": [
    {
      "code": "DEGRADED",
      "message": "Service 'Kafka' status is degraded",
      "serviceId": "svc-kafka"
    }
  ]
}
```

The `warnings` array is omitted from the response envelope when all components are healthy.

### Uniform Error Structure

All endpoints share a consistent error envelope for validation errors (400), missing resources (404), and server errors (500):

```json
{
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "Query parameter 'page' must be greater than or equal to 1"
  }
}
```

Recognized error codes are:
- `VALIDATION_ERROR` (HTTP 400): Request parameters or body failed schema validation.
- `NOT_FOUND` (HTTP 404): Requested resource identifier does not exist or route is not matched.
- `INTERNAL_ERROR` (HTTP 500): Internal server error; detailed exception traces are logged on the server and omitted from the response body to prevent leakage.
- `UNAUTHENTICATED` (HTTP 401): Missing, malformed, expired or otherwise invalid bearer token (all failures share one body; no oracle).
- `FORBIDDEN` (HTTP 403): Authenticated but not in the required group (write gate, D-MSSO-7).
- SSO change requests (see [SSO Change Requests](#sso-change-requests-d-msso-8-d-msso-9-d-msso-11-rollout-3)): `CONSUMER_NOT_DEPLOYED`, `AUDIT_UNAVAILABLE`, `GIT_WRITER_UNCONFIGURED`, `SERVICE_UNAVAILABLE` (503); `PATCH_REJECTED`, `NO_EFFECTIVE_CHANGE`, `IDEMPOTENCY_MISMATCH` (422); `STALE_BASE`, `OPEN_REQUEST_EXISTS`, `IDEMPOTENCY_KEY_COLLISION`, `REQUEST_IN_FLIGHT` (409); `GIT_WRITE_FAILED`, `GIT_WRITE_UNKNOWN`, `GITHUB_UNAVAILABLE` (502); `REQUEST_NOT_ACTIVE` (409).
- Alerts (see [Alerts](#alerts)): `ALERT_INTAKE_UNCONFIGURED`, `ALERT_STORE_UNAVAILABLE` (503); `PAYLOAD_TOO_LARGE` (413).
- `SERVICE_UNAVAILABLE` (HTTP 503): A required upstream service (e.g. Trino for `query-context`) is unavailable, timed out, or has no endpoint. Distinct from `NOT_FOUND`; clients may retry.

### Locale-Neutral Payloads

All Domain API resources, entity names, status tokens, and error payloads are strictly locale-neutral. Localization into Korean (`ko-KR`) or English (`en-US`), along with localized number and date formatting, is handled exclusively by the web frontend. See the Internationalization section in the [Development Guide](development.md#internationalization).


### Overview sources (#365)

`/resources` lists Deployments, StatefulSets and Jobs in analytics, lakehouse, orchestration and streaming through the existing Kubernetes client. Deployments/StatefulSets map to `Workload`, Jobs to `Job`; IDs match Kubernetes event references. Each collection reads at most five pages of 100 entries. Partial failures and truncation emit envelope warnings; a total inventory failure returns 500 without substituting fixtures. Related-event failures retain the inventory with warnings. CPU/memory usage and log URLs remain null: the usage-reporting count is zero because no metrics source is connected. Without `KUBE_API_*`, resources retain stub fallback.

`/decisions` reads the newest 1000 append-only `sso_change_event` rows from the existing Manager audit store when `MANAGER_DB_*` is configured. Its optional `audit` field preserves stage, request ID and endpoint. These are audit records, not System-1 diagnoses: the existing result shape uses ABSTAIN/NO_TELEMETRY, confidence 0, no evidence or input signals, and provider `manager-audit-db`. Both list and detail return 401 without authentication and 403 unless the verified principal belongs to `admins` when this audit source is wired. Stub decisions retain their existing route behavior. The UI labels audit records explicitly and shows a neutral admins-only notice on 403. Database failures/timeouts return 500 without fixture substitution; absent DB configuration retains stubs. A capped history emits TRUNCATED. This is a recent sample, not a complete historical count.

`/policies` in the environment-wired server reads the checked-in build projection generated from the actual root `policies/` declarations with the existing compiler. Run `npm run generate:overview-policy` from manager before building after a declaration/compiler change. The drift test recomputes it and verifies compiler output against GitOps Rego and the SQL generated body. No new runtime compiler dependency is introduced; the generated module ships through the existing Docker TypeScript build. Version and artifact hashes identify content; epoch `evaluatedAt` means no deployment observation timestamp exists. This proves repository source alignment, not that ArgoCD has deployed the same revision. The direct `createApp()` test factory retains fixture defaults.

Resources and decisions share a five-second list/detail snapshot per API instance; concurrent loads coalesce and failed loads are retried. Resource detail returns 500 only if the inventory itself is incomplete; related-event warnings alone do not prevent 404. Decision detail also returns 500 for an absent ID when the audit sample hits the 1000-row cap, since absence cannot be proven.

Resource inventory requests `application/json;as=Table;v=v1;g=meta.k8s.io` with `includeObject=None`. Readiness uses Kubernetes 1.36 printer column names: Deployment `Ready`/`Up-to-date`/`Available`, StatefulSet `Ready`, Job `Status`. Missing health columns produce `unknown`. StatefulSet update/generation information is unavailable in this projection. Zero replicas and suspended Jobs are `healthy` with optional `statusDetail` (`scaled to zero` / `suspended`). Table transport excludes spec/pod templates/environment variables, although RBAC list permission technically still permits reading them. Column contract: [Kubernetes 1.36 printers](https://github.com/kubernetes/kubernetes/blob/v1.36.0/pkg/printers/internalversion/printers.go).

## API Versioning and Domain Coverage

### Versioning as practised

- Every route path starts with `/api/v1` ([`routes/`](../packages/domain-api/src/routes/)). There is no other
  version and no version negotiation.
- The OpenAPI `info.version` is `0.1.0` ([`app.ts`](../packages/domain-api/src/app.ts)). A rule for raising it is
  **not decided**.
- Changes have been additive: new paths, new optional fields (`PipelineStage.entity`, `Event.source`, the Data
  Asset hierarchy fields) and new arrays with a default (`jobs`, `correlationLinks`, `capabilityCategories`).
  New enum values were also added (`ResourceKind`, `ErrorCode`). Whether a new enum value counts as breaking is
  **not decided**.
- The web console imports its types from `@beluga-manager/domain-api/schema`. The two images are pinned
  separately in the chart, so the console keeps fallbacks for fields an older API does not send.

### What the gates reject

The repository contract gate, `scripts/ci/check-api-contract-drift.py --all` (run by `make validate`), checks
**only** the contracts under `contracts/apis/`. Today those are the source-integration mocks `mock-rest` and
`mock-legacy`. **It does not check the Domain API.** For those contracts it rejects, without a contract version
increase: a removed operation, response, media type or field; a changed type or `operationId`; a lost `required`
guarantee; and a newly added response status. A lower version always fails. It does not check request
compatibility.

The Domain API has no baseline contract and no diff against the previous revision. What fails today:

- [`openapi-document.test.ts`](../packages/domain-api/tests/openapi-document.test.ts): a changed path set or method
  set, changed documented response codes, and a few specific enum and field assertions.
- `npm run typecheck` and the tests, when a change breaks a caller or a tested behaviour.

A removed or renamed response field that no test and no caller reads passes these checks.

### Breaking changes and removal

[ADR-0004 D6](adr/0004-hierarchical-data-asset-api.md) is the only recorded rule, and it covers the Data Asset
API: change `/api/v1` in place and ship the API and the console together; use `/api/v2` if a real external
consumer appears before the change ships. A platform-wide breaking-change policy, deprecation marking, a support
window and removal steps are **not decided**.

### Domain coverage (issue #251)

| Requested domain | In the schema today |
|---|---|
| Platform | **No `Platform` entity.** Covered in part by the `Service` list, `GET /api/v1/health` `components`, and the console's declared composition view (`packages/web/src/views/platformComposition.ts`) |
| Service | `Service` |
| Resource | `Resource` |
| DataCatalog | `DataAsset` (`kind` `catalog`, `schema`, `table`, `topic`) |
| Pipeline | `Pipeline` |
| Job | `PipelineJob`, inside `Pipeline` only; no `/jobs` route |
| Event | `Event` |
| Health | `HealthStatus`: `healthy`, `degraded`, `stale`, `unknown`, `unavailable` |
| User/Role | `CurrentUser` (`/api/v1/me`); role and group summaries inside `PolicyProjection`. No user management entity |

Schemas are in [`packages/domain-api/src/schema/`](../packages/domain-api/src/schema/). Service-specific metadata
goes in `Service.keyMetrics` and `capabilities`. Errors and partial failures are described in
[Common Conventions](#common-conventions). The OSS-to-domain mapping is in the
[architecture document](architecture.md#oss-api-to-domain-model-mapping).
