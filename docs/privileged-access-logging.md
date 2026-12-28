# Privileged Access and Database Activity Logging (Proposal)

English | [한국어](privileged-access-logging-ko.md)

Refs issue [#44](https://github.com/dasomel/beluga/issues/44) ("Define privileged access and database activity logging controls").

> **Status: PROPOSAL. Documentation only.** No manifest, script, `VERSIONS.md` entry or policy is changed by this
> document. Every statement about the repository carries a `file:line` read at commit `9f74c2b`. Every statement about
> the live cluster comes from a read-only `kubectl` command run on 2026-10-07 ([section 2.2](#22-live-state-measured-2026-10-07)) or is marked
> **not verified live**. External facts cite [Sources](#sources) (accessed 2026-10-07); where no official recommendation was found it says so.
> Numbers marked **Proposed** or **Owner decision** have no repository or upstream basis.
>
> **Update 2026-12-21 (#44 slice):** sections 2 and 3 are corrected: Keycloak user and admin events are active on realm `beluga`
> (set by the #49 C2 reconcile). The two active controls (that one and OPA decision logs) are now pinned by the static gate
> `scripts/ci/check-audit-logging-controls.py` (`make validate`, security gate G28) and the read-only live test
> `tests/51-audit-logging-live.sh` (`make test`), measured in [section 2.4](#24-live-state-update-measured-2026-12-21). No logging configuration
> was changed; the proposal sections (4-7) remain proposals and every owner decision (section 6) stays open.

This document continues [`docs/privileged-access-inventory.md`](privileged-access-inventory.md), which already satisfies acceptance criterion 1 (inventory) and lists which systems log where.
This document addresses criteria 2-5 as a design. Related: [`docs/audit-retention.md`](audit-retention.md) (storage, immutability, issue #35),
[`docs/time-synchronization.md`](time-synchronization.md) (timestamps, issue #45), [`docs/security-control-evidence-map.md`](security-control-evidence-map.md) (row C10 "Logging and audit trail" is `partial` since 2026-12-21; it was a `gap` when this proposal was written).

## 1. Purpose and issue mapping

| Issue #44 criterion | Where addressed |
|---|---|
| Privileged access paths inventoried | Existing inventory; not repeated |
| Security-relevant privileged actions generate structured records | Sections 3, 4.1, 4.2 |
| Database access logging policy documented and enforced | Sections 4.3 |
| Retention/review rules defined | **Partial** | 90 days for the four central log sources (ADR-0016); no review rule |
| Periodic privileged-access evidence report can be generated | Section 4.6 |

## 2. Current state (verified)

### 2.1 What the repository defines

| System | Fact | Source |
|---|---|---|
| Kubernetes API (k3s) | Server started with flags that contain no audit option | [`02-k8s-init.sh:27`](../scripts/cluster/02-k8s-init.sh#L27) |
| PostgreSQL | `postgresql.parameters` sets only `wal_level`, `max_wal_senders`, `max_replication_slots`; no `pgaudit.*`, `log_connections`, `log_disconnections` or `log_statement` | [`02-cnpg.yaml:48-51`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L48-L51) |
| PostgreSQL authentication | `pg_hba` entry is `host ... ldap` for the three application login roles; the cluster superuser path is not declared there | [`02-cnpg.yaml:46-47`](../gitops/charts/beluga-data/templates/02-cnpg.yaml#L46-L47) |
| APISIX gateway | Access log to `/dev/stdout`, format `$remote_addr - $remote_user [$time_local] $http_host "$request_method $beluga_log_path $server_protocol" $status $body_bytes_sent $request_time $request_id` (since #9; `$beluga_log_path` is the client's path without the query string, see 2.1.1): the request id exists only in gateway logs, no authenticated identity beyond `$remote_user`. Admin-change auditing is not established | [`apisix-gateway.yaml:70-81`](../gitops/charts/beluga-platform/templates/apisix-gateway.yaml#L70-L81) |
| OPA (Trino authorization) | Decision logs are enabled to the console | [`opa.yaml:10-11`](../gitops/charts/beluga-platform/templates/opa.yaml#L10-L11) |
| Keycloak (realm `beluga`) | **Corrected 2026-12-21.** The keycloak-clients Sync hook (#49 C2) turns on user events (`eventsEnabled`, `eventsExpiration` 2592000 s = 30 days) and admin events (`adminEventsEnabled`) whenever they are off; admin-event details (`adminEventsDetailsEnabled`, representations that can carry credentials) are never set and stay at the Keycloak default off. Events are stored in the Keycloak database; no event listener ships them elsewhere. The 30-day expiry applies to user events only: admin events are deleted only when the realm attribute `adminEventsExpiration` is set, and this repository does not set it (Keycloak 26.8.2 source [S8]; **not verified live**). The `master` realm is not reconciled (events off; out of scope, D5/D6) | [`keycloak-clients.yaml:1154-1200`](../gitops/charts/beluga-platform/templates/keycloak-clients.yaml#L1154-L1200) |
| Lakekeeper (#9) | v0.15.1 (pinned in [`VERSIONS.md`](../VERSIONS.md)) emits audit events by default (`LAKEKEEPER__AUDIT__TRACING__ENABLED` defaults to `true` [S7]); the chart sets neither that variable nor `RUST_LOG`. Records are JSON lines with `"event_source": "audit"` on container stdout and contain user identities. Trino calls Lakekeeper with its own service identity, so these records do not name the person who ran a query. Seen live on the Vagrant cluster while preparing #9 | [`04-lakekeeper.yaml`](../gitops/charts/beluga-data/templates/04-lakekeeper.yaml) |
| Trino | No event listener (`event-listener.properties`, `event-listener.config-files`) in the rendered charts | rendered `beluga-data` chart (gate INFO line) |
| Kafka | Authorizer is OPA (`OpaAuthorizer`) or Strimzi `simple` ACL depending on values | [`03-strimzi-kafka.yaml:49`](../gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml#L49), [`:51-55`](../gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml#L51-L55) |
| Other systems | Searched `gitops/` and `scripts/` (excluding the CI/release/agent/research tooling) for `audit` (case-insensitive): no match. Searched `gitops/` for `accesslog`, `slapo`, `loglevel`, `eventsEnabled`, `adminEventsEnabled`, `jboss-logging`: no match at `9f74c2b`. Since #49 C2, `eventsEnabled` and `adminEventsEnabled` match the Keycloak row above; the other terms still have no match | search on `9f74c2b`, rechecked 2026-12-21 |
| Existing records elsewhere | The operations agent writes structured records with UTC timestamps and requires a correlation id (agent tooling, not platform audit) | [`operations_agent.py:96`](../scripts/agent/operations_agent.py#L96), [`:123`](../scripts/agent/operations_agent.py#L123) |
| Verifier | Evidence-map row C10 "Logging and audit trail" is `partial` (2026-12-21): `scripts/ci/check-audit-logging-controls.py` fails `make validate` if OPA decision logs or the Keycloak event reconcile regress, and prints k3s audit (D2), PostgreSQL/pgaudit logging (D3) and the Trino event listener (D4) as INFO gaps; live counterpart `tests/51-audit-logging-live.sh` | [`security-control-evidence-map.md`](security-control-evidence-map.md) |
| Log destination | VictoriaLogs for OPA, APISIX (stdout), Lakekeeper audit and Keycloak logs, 90 days, since 2026-12-27 ([ADR-0016](adr/0016-central-audit-log-store.md); checked live with `tests/55` on 2026-12-28; not tamper-resistant). The live check in 2.2 predates it | [`log-store.yaml`](../gitops/charts/beluga-platform/templates/log-store.yaml) |

#### 2.1.1 Gateway access log content (#9)

- Logged path: `$request_uri` as the client sent it (percent-encoding kept, before any rewrite), cut at the first `?` or `#`. An encoded `%3F` is part of the path and stays. The query string is not logged, so operators can no longer see request parameters (S3 list prefixes, OAuth `error=`, paging) or the raw request line of a malformed request.
- Escaping is nginx `default`: `"`, `\` and non-printable bytes are written as `\xXX`.
- `$request_id` is generated by nginx. It is not forwarded to upstreams and the `request-id` plugin is enabled on no route, so it does not correlate with upstream logs.
- **Not covered:** the nginx error log (stderr, level `warn`) appends the full `request:` line, query included, plus `upstream:` and `referrer:`, to any warning or error raised while serving a request (for example a failed OIDC callback). The Manager web access log records neither the query string nor the Referer (since #817, in the web image pinned by #820); its nginx error log can still include the request line. Upstream applications keep their own logs. See [2.1.2](#212-gateway-error-log-the-remaining-query-string-leak-9).
- Rollout: the `apisix` Deployment has no config checksum annotation, so the old format stays in effect until a restart.
  1. Confirm the synced ConfigMap has the new format: `kubectl -n platform-system get cm apisix-config -o yaml | grep beluga_log_path`.
  2. `kubectl -n platform-system rollout restart deploy/apisix`
  3. `kubectl -n platform-system rollout status deploy/apisix`
  4. Run `tests/12-gateway-route-consistency.sh` and `tests/20-gateway-sso.sh`.

  A new pod starts without routes until the controller pushes the configuration again, so a short window of 404s is possible. Its duration has not been measured.
- Checks: `scripts/ci/check-apisix-access-log.py` (`make validate`) and, live only, `tests/20-gateway-sso.sh`.

#### 2.1.2 Gateway error log: the remaining query-string leak (#9)

The `apisix` container's stderr (`error_log /dev/stderr warn`) can still contain OIDC callback parameters. Message texts below were read in the lua-resty-openidc 1.9.3 and APISIX 3.21.0 sources; no live error-log line was captured (**not verified live**).

What it can contain, for a request that raises a warning or an error:

- **nginx suffix:** `request: "GET /...?<query>"`, plus `upstream:` and `referrer:`. This applies to every host behind the gateway, including the callbacks of applications that run their own OIDC login and Keycloak URLs such as a logout with `id_token_hint` (a token, not a code).
- **openidc's own messages:** `unhandled request to the redirect_uri: <path and query>` when `code` or `state` is missing (APISIX repeats it in `OIDC authentication failed: ...`); on a state mismatch both the presented and the stored `state`; on an `iss` or `client_id` mismatch the presented value. Token-endpoint and ID-token failures can include the provider's error response and claim values.

Who can read it: root on the node (the container log files), holders of the k3s admin kubeconfig or any other identity with `pods/log` in `platform-system`, and Keycloak `admins`, who are mapped to ArgoCD `role:admin` ([`01-argocd-bootstrap.sh`](../scripts/gitops/01-argocd-bootstrap.sh)), whose built-in policy includes pod logs (not verified live). The `pods/log` Roles in this repository (Airflow) cover only `orchestration` and `analytics`.

Why it is not masked: nginx appends the suffix itself, `error_log` takes only a destination and a level (no format), and the APISIX `data-mask` plugin runs in the log phase, which does not touch error lines. Raising the level would drop diagnostics and still keep error lines.

**Rule: do not add a log collector, log shipper or log store that reads this stream unless it masks query strings and the message values above first.** Adding APISIX `error-log-logger` would ship the same lines and is covered by this rule.

The central log store (ADR-0016) follows this rule by dropping the whole stderr stream of the `apisix` container before storing anything; `tests/55-central-log-store.sh` checks that none is stored.

What the mitigation does and does not do:

- The three gateway login routes (Flink, SeaweedFS filer, Lakekeeper UI) send PKCE (`use_pkce: true`, S256). A code issued to such a login cannot be redeemed with the code and client secret alone: Keycloak also requires the verifier, which stays in the encrypted session cookie.
- The realm authorization code lifetime (`accessCodeLifespan`) is 60 s, set in the realm import and re-applied to an existing realm by the `keycloak-clients` Sync hook. It applies to every client of realm `beluga`. Codes are also single use.
- It does **not** keep anything out of the log. `state`, `id_token_hint`, other query parameters and message values are still written, and PKCE protects none of them.
- Among applications with their own login, the Manager console and Grafana (`use_pkce = true` in [`grafana.ini`](../gitops/charts/beluga-platform/files/observability/grafana.ini)) already use PKCE. The PKCE change here does not cover codes of ArgoCD, Trino, Superset, Airflow or OpenMetadata (profile `full`); only the lifetime applies to them.
- Keycloak requires PKCE S256 from the confidential `apisix-gateway` client (`pkce.code.challenge.method`, set in the realm import and re-applied to an existing realm by the `keycloak-clients` Sync hook), so an authorization request without a challenge is refused with `invalid_request`. Checks: `scripts/ci/check-gateway-sso.py` and, live only, `tests/20-gateway-sso.sh`.

Both procedures below change a live cluster. Use the isolated `KUBECONFIG` of the [break-glass preconditions](runbooks/gitops-break-glass.md#preconditions) in every shell. Those preconditions build it from the Vagrant file `.kube/config`; no Kakao cluster exists now (destroyed 2026-10-21), but for a redeployed one build it from a freshly fetched `.kube/kakao-config` with the SSH tunnel open ([Kakao README](../csp/kakao-cloud/README.md)). Check the cluster by `INTERNAL-IP` in `kubectl get nodes -o wide`: `192.168.77.x` is Vagrant, and Kakao uses its own subnet (`172.16.0.x` by default). Node names are the same on both and prove nothing. This matters because Vagrant and Kakao also use the same resource names, so the wrong cluster accepts these commands without an error.

**Upgrade order** (a cluster that does not yet have #819, for example one whose sync was paused for a while). `beluga-data` must sync **before** `beluga-platform`: the first owns the three gateway login routes (`use_pkce`), the second the realm import and the `keycloak-clients` hook that requires PKCE. Nothing in the repository enforces this order, because both sync automatically from `HEAD` with no sync wave or dependency between them. If `beluga-platform` applies first, logins on the three routes fail until `beluga-data` has synced. To hold the order:

1. Before the cluster picks up the new revision, pause `beluga-root`, then `beluga-platform`, and verify the pause: [break-glass](runbooks/gitops-break-glass.md#procedure) steps 1 and 2, including the re-check for a sync in flight, with `beluga-platform` as `<app>`. `beluga-data` stays automated.
2. Wait for `beluga-data` to sync, then run this. It checks the route resources, not a login.

   ```bash
   n=$(kubectl get apisixroute -A -o yaml | grep -c 'use_pkce: true')
   if [ "$n" = 3 ]; then echo "OK: 3 routes, restore"; else echo "STOP: $n of 3, do not restore"; fi
   ```

3. **Only after `OK`**, restore with break-glass steps 5 to 7 (restore, Synced/Healthy, leftover `kubectl-patch` field manager).

While `beluga-root` is paused, `beluga-data` keeps its existing Application spec and takes only the chart from `HEAD`. No commit from #819 to #824 changed that spec. A cluster older than an earlier spec change (for example an added values file) was not assessed.

**Rollback.** Remove the Keycloak requirement before `use_pkce` leaves the routes, otherwise every gateway login fails. Merge the two reverts to `main` separately, because one change containing both syncs the two Applications in no fixed order.

1. Revert #822 (`git revert d7b74352`) and merge it. It conflicts in both CHANGELOGs and both language versions of this document: keep the current text, so these instructions survive. Wait until `beluga-platform` shows `Succeeded` for that revision (`kubectl -n argocd get application beluga-platform -o jsonpath='{.status.operationState.phase} {.status.operationState.syncResult.revision}'`). While the declaration remains, the hook sets the attribute again on its next run.
2. The attribute stays on the existing client, because the hook writes only the attributes it declares. Clear it in the admin console (PKCE method on client `apisix-gateway`), or through the admin API with the admin credential the hooks use. Keep this running in a second shell:

   ```bash
   kubectl -n iam port-forward svc/keycloak 18080:8080
   ```

   Then run the whole block. It stops at the first failure and succeeds only if it ends with `cleared: None`. The client response also holds the client secret, so only single fields are printed.

   ```bash
   (
     set -eu -o pipefail
     KC=http://127.0.0.1:18080
     TOKEN=$(kubectl -n iam get secret keycloak-admin-credential -o jsonpath='{.data.password}' | base64 -d |
       curl -sSf "$KC/realms/master/protocol/openid-connect/token" -d client_id=admin-cli -d grant_type=password \
         -d username=admin --data-urlencode password@- |
       python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])')
     [ -n "$TOKEN" ] || { echo "STOP: empty token"; exit 1; }
     kc() { printf 'Authorization: Bearer %s' "$TOKEN" | curl -sSf -H @- "$@"; }
     ID=$(kc "$KC/admin/realms/beluga/clients?clientId=apisix-gateway" |
       python3 -c 'import json,sys; c=json.load(sys.stdin); print(c[0]["id"] if c else "")')
     [ -n "$ID" ] || { echo "STOP: client apisix-gateway not found"; exit 1; }
     kc -X PUT -H 'Content-Type: application/json' -d '{"attributes":{"pkce.code.challenge.method":""}}' \
       "$KC/admin/realms/beluga/clients/$ID"
     LEFT=$(kc "$KC/admin/realms/beluga/clients/$ID" |
       python3 -c 'import json,sys; print(json.load(sys.stdin)["attributes"].get("pkce.code.challenge.method"))')
     [ "$LEFT" = None ] || { echo "STOP: attribute is still $LEFT"; exit 1; }
     echo "cleared: $LEFT"
   )
   ```

3. Only if the routes must stop sending PKCE as well: revert #819 as a whole (`git revert 5051a282`, same conflict handling) and merge it. Removing only `use_pkce: true` fails `make validate` (`scripts/ci/check-gateway-sso.py` rule 12). The full revert also removes the declared 60 s `accessCodeLifespan` and its checks; by the hook code, an existing realm keeps 60 s because nothing rewrites it.

In the Keycloak 26.8.2 source, PKCE is enforced only while the value is non-null and non-empty ([`AuthorizationEndpointChecker.java:343-350`](https://github.com/keycloak/keycloak/blob/26.8.2/services/src/main/java/org/keycloak/protocol/oidc/endpoints/AuthorizationEndpointChecker.java#L343-L350)), and setting an empty value deletes the stored attribute ([JPA `ClientAdapter.java:306-318`](https://github.com/keycloak/keycloak/blob/26.8.2/model/jpa/src/main/java/org/keycloak/models/jpa/ClientAdapter.java#L306-L318)).

**Live evidence:** pausing and restoring `beluga-root` and `beluga-platform` was exercised on 2026-12-20 ([break-glass dry run](runbooks/gitops-break-glass.md#dry-run-evidence-2026-12-20)). This upgrade order, the route count and the admin API rollback were **not run on a live cluster**.

### 2.2 Live state (measured 2026-10-07)

| Measurement | Command | Result |
|---|---|---|
| k3s server arguments | `kubectl get node master-1 -o jsonpath='{.metadata.annotations.k3s\.io/node-args}'` | no `audit-log-path`, `audit-policy-file`, or `kube-apiserver-arg`. API audit is therefore off unless set through a `config.yaml` this annotation does not show (**not verified**) |
| PostgreSQL parameters (Cluster spec) | `kubectl get cluster.postgresql.cnpg.io -n database postgres-main -o jsonpath='{.spec.postgresql.parameters}'` | `log_destination: csvlog`, `logging_collector: on`, `log_rotation_age: 0`, `log_rotation_size: 0`, `shared_preload_libraries: ""`, no `pgaudit.*`, no `log_connections`: **pgaudit is not loaded**. Effective values were not queried with SQL |
| Log pipeline | `kubectl get pods -A \| grep -E "prom\|graf\|loki\|alert\|fluent\|vector\|otel\|falco"` | no match: no collector or store is running; container logs exist only on the nodes |
| Admin/audit events of Keycloak, ArgoCD, LDAP, SeaweedFS, Lakekeeper | needs application credentials/API | **not verified live** on 2026-10-07; Keycloak measured on 2026-12-21, see 2.4 |

Cluster age is 3 days, so no retained history exists to review.

### 2.3 Upstream facts used

- Kubernetes: auditing is not enabled by default; a policy file (`--audit-policy-file`) is required; levels `None`, `Metadata`, `Request`, `RequestResponse`; log and webhook backends; flags `--audit-log-path`, `--audit-log-maxage`, `--audit-log-maxbackup`, `--audit-log-maxsize`; Secrets and ConfigMaps best logged at `Metadata` only [S1].
- k3s: does not enable auditing by default and does not create the log directory or policy; shows `kube-apiserver-arg` entries for the audit flags and a minimal `Metadata` policy. The sample numbers in that page (30 days, 10 backups, 100 MB) are an example, not a recommendation [S2].
- pgAudit: loaded via `shared_preload_libraries`; classes READ, WRITE, FUNCTION, ROLE, DDL, MISC, MISC_SET, ALL; parameter logging is **off by default** and may expose sensitive values when enabled; `pgaudit.log_catalog` reduces catalog noise; object-level auditing through `pgaudit.role`; entries go to the standard PostgreSQL log; pgAudit v17.X targets PostgreSQL 17 [S3].
- CloudNativePG v1.30.0: the operator manages `shared_preload_libraries` and extension creation automatically when `pgaudit.*` parameters are present; pgaudit records appear in the JSON log with `logger: pgaudit` and an `audit` object [S4]. The page read says nothing about `log_connections`.
- PostgreSQL 17: `log_connections` default `off`, `log_disconnections` default `off`, `log_statement` default `none`, `log_line_prefix` default `'%m [%p] '`, `log_timezone` built-in default `GMT` [S5].
- Keycloak: the Server Administration Guide has user-event auditing and admin-event auditing, event listeners (`jboss-logging` named), event expiration and database event storage; the detailed settings were not read [S6].
- Minimum retention period and review frequency for privileged-access records: **no official recommendation** in the sources read; this is an owner decision.

### 2.4 Live state update (measured 2026-12-21)

Run of `tests/51-audit-logging-live.sh` (read-only) on the Vagrant cluster:

| Measurement | Method | Result |
|---|---|---|
| Keycloak realm `beluga` events | `psql` on the CNPG primary named by the live `KC_DB_URL` (`database/postgres-main`, database `keycloak`) inside `BEGIN READ ONLY`: `realm.events_enabled`, `admin_events_enabled`, `admin_events_details_enabled`, `events_expiration` | `t`, `t`, `f`, `2592000` |
| Keycloak realm `master` events | same query | `events_enabled` `f`, `admin_events_enabled` `f` (out of scope, D5/D6) |
| OPA decision logging | `kubectl port-forward service/opa` (kubelet path, not subject to NetworkPolicy; OPA runs without API authn/authz) and one POST to `/v1/data/trino/allow`, the `opa.policy.uri` of Trino, with a synthetic input (user `beluga-audit-probe`, no groups, `ExecuteQuery`); the `decision_id` of the response must appear in a `"msg":"Decision Log"` line | probe decision logged (result `false`), found within seconds; runs repeated back to back and with `AUDIT_OPA_LOG_SINCE=1s` all passed |
| OPA organic decisions (information only) | `kubectl logs -l app=opa --since=6h`, decision lines without the probe user counted (inputs not printed) | 432 lines, newest `2026-12-21T11:30:06Z`; an OPA pod restart resets this count, so it is not asserted |

The test reads as the CNPG `postgres` superuser through `kubectl exec psql` (the tests/33 and tests/50 path); that access is itself unaudited until D3/D5 are decided. The OPA probe writes nothing anywhere; it adds one decision log line for the synthetic user to OPA stdout.
k3s API audit, PostgreSQL connection/statement logging and pgaudit, and the Trino event listener were not re-measured live; the gate reports them absent from the repository.

### 2.5 Tracing one query across control points (#9)

**With the test** (live, read-only, under a minute):

```bash
KUBECONFIG=/tmp/beluga-kubeconfig.yaml BELUGA_GATEWAY_IP=<gateway ip> bash tests/54-access-trace-live.sh
```

It logs in as `beluga-analyst`, runs one allowed (`iceberg.lake.orders`) and one denied (`iceberg.lake.customers`) `SELECT`, and prints for each the Trino query id, every OPA decision with that id and the gateway request ids, joined to one Keycloak `LOGIN` event. A missing link, a restarted pod or a rotated log fails the run. `BELUGA_GATEWAY_IP` is only needed when `*.local.beluga.internal` does not already resolve to the gateway.

**By hand.** Note the start time in UTC (`T`) and take the query `id` from the client response. The raw lines below carry identities, column names and request paths: do not paste them into tickets.

| Step | Where | How | Joined by |
|---|---|---|---|
| 1 | Client | `id` of the `POST /v1/statement` response | query id |
| 2 | OPA | `kubectl -n iam logs deploy/opa --since-time=$T \| grep <query id>`; read `decision_id`, `input.action`, `result`, `input.context.identity`. Some decisions carry no `queryId` and cannot be attributed to a query | `input.context.queryId` |
| 3 | APISIX | `kubectl -n platform-system logs deploy/apisix -c apisix --since-time=$T \| grep <query id>`; the last field is the gateway request id, the status precedes it. The initial `POST /v1/statement` has no query id in its path, so it is not found this way | query id in the path |
| 4 | Keycloak | On the `postgres-main` primary, database `keycloak`, inside `BEGIN READ ONLY`: `SELECT event_time, type, client_id, session_id, error FROM event_entity WHERE session_id = '<sid>';` | `sid` claim of the access token |
| 5 | Lakekeeper | `kubectl -n lakehouse logs deploy/lakekeeper --since-time=$T \| grep '"event_source":"audit"'` | time only; **not** attributable to the user |

`sid` equals the event `session_id` for this login: in the Keycloak 26.8.2 source the password grant attaches the user session to the event ([S9]) and the access token takes the same session id ([S10]); the test also checks it. Without the token, the nearest link is the user name and time of the `LOGIN` event, which is not proof that the event belongs to the query.

The test lists Lakekeeper events only between the first and last OPA or gateway evidence of its two queries (plus or minus 2 s). In both queries the Trino service identity shows `get_metadata` on `view:<table name>` with `decision: denied` and `failure_reason: resource_not_found`, followed by an `allowed` check on the table. **Confirmed live** (Vagrant cluster, 2026-12-24, commit `46613a27`): Trino looks the name up as a view first and no such view exists. It is not a permission problem, so do not read the pair as a refused user query.

Limits: Trino has no event listener, so no server-side record ties the query text to the query id. The gateway request id is not forwarded to Trino. Logs on the nodes disappear on rotation or pod replacement; the central store keeps a copy for 90 days ([audit-retention](audit-retention.md) 2.4), which `tests/54` does not read yet.

## 3. Gaps against the acceptance criteria

| Acceptance criterion | Status | Why |
|---|---|---|
| Privileged access paths inventoried | **Complete** | [`privileged-access-inventory.md`](privileged-access-inventory.md) |
| Security-relevant privileged actions generate structured records | **Not met** (partial for OPA decisions, Keycloak realm `beluga` events and the APISIX access log) | API audit off, pgaudit not loaded, no Trino event listener, no LDAP/ArgoCD/APISIX-admin audit established, `master` realm events off; Keycloak user and admin events are on for realm `beluga` (corrected 2026-12-21; stored in the Keycloak DB, user events for 30 days, admin events with no expiry set); Lakekeeper audit events, OPA decision logs and the gateway access log go to container stdout. OPA decision logs and the Keycloak events are pinned against silent regression (gate G28, live test 51) |
| DB access logging policy documented and enforced for protected data paths | **Not met** | Not documented before this proposal; nothing enforced; "protected data paths" are not yet defined (see 4.3) |
| Retention/review rules defined | **Not met** | No rule; no store |
| Periodic evidence report can be generated | **Not met** | No source of records to report from; the inventory itself is static |

## 4. Proposal (all items Proposed)

### 4.1 Common record content

Each privileged-action record carries: actor (identity and authentication method), timestamp (UTC RFC 3339 with `Z`, see the time document), source (address/host), target (system and object), action, outcome (success/denied/error),
and a correlation id that is propagated across gateway, application and database where the system allows it. Request or row payloads are not logged by default (issue requirement); Secrets and ConfigMaps at metadata level only [S1].

Two further fields come from the access-record (접속기록) fields of the Korean Personal Information Protection Act and its enforcement decree, which name the processor, processing time, access location, the data subject (정보주체) and the work performed (수행업무):
`subject_id`, the data subject or a dataset-level subject (optional; for Trino it can only be coarse, a table or dataset, since the engine sees queries and not persons), and `task`, the purpose of the work.
A subject identifier is an identifier, not a copy of data classified `pii` in [`policies/data-standards.yaml`](../policies/data-standards.yaml).
Whether these fields satisfy a given legal obligation is not assessed here.

**Reference implementation (added 2026-12-22, #44):** [`tools/access-log-chain`](../tools/access-log-chain/README.md) is a Rust library and CLI that fixes this record format as strict JSONL
(`actor_id`, `auth_method`, `accessed_at`, `client_addr`, `target_system`, `target_object`, `subject_id`, `task`, `action`, `outcome`, `correlation_id`; unknown fields rejected; UTC `Z` timestamps only)
and a SHA-256 hash chain over it (`prev_hash`, `record_hash`) with segment verification and a per-segment manifest partially aligned with [`audit-retention.md`](audit-retention.md) 4.3 (no sequence number, manifest chaining or signing), with a committed golden vector.
It is ported from the Apache-2.0 [egovframe-boot-starter-access-log](https://github.com/dasomel/egovframe-boot-starter-access-log) with an unambiguous length-prefixed encoding instead of its `|` join.
It is **not wired to any capture**: no Trino event listener, pgaudit, Kubernetes audit or Keycloak listener writes these records, the central log store (ADR-0016) keeps raw log lines, not this format; a separate audit store (audit-retention D3) and manifest signing-key custody (audit-retention D4) remain owner decisions.
Without a manifest stored apart from the writer or signed, a wholesale rewrite of a segment is not detectable, and the chain requires a single serialised writer.

### 4.2 Per-system capture mechanisms

| System | Privileged operations (from the inventory) | Mechanism candidate | Notes |
|---|---|---|---|
| Kubernetes | cluster-admin kubeconfig use, RBAC changes, Secret reads | k3s audit policy and log/webhook backend [S1, S2] | Starter policy `Metadata`; Secrets/ConfigMaps at `Metadata`; secure profile needs a rotation setting (**D2**) |
| PostgreSQL | superuser/owner connections, role/DDL changes, access to protected tables | pgaudit with classes `ROLE`, `DDL` and object auditing (`pgaudit.role`) for protected tables; `log_connections`/`log_disconnections` on [S3, S4, S5] | Keep parameter logging off [S3]; set `log_timezone` explicitly [S5] |
| Keycloak | admin console/REST actions, login events | admin events and login events with a logging listener [S6] | Active on realm `beluga` (2.1), stored in the Keycloak DB; successful events now also go to stdout and the central log store (ADR-0016); open: the `master` realm (D5/D6) |
| APISIX | admin API key use, route changes | access log with a request id field and identity; admin-API access log | Format change in `apisix-gateway.yaml:81` |
| ArgoCD | sync/delete, admin login | not researched in this pass | owner follow-up |
| Kafka | ACL/authorization decisions | authorizer logging | not researched in this pass |
| OPA / Trino authz | allow/deny decisions | existing decision logs (console) [`opa.yaml:10-11`] | Collect them; confirm content |
| Lakekeeper | catalog authorization decisions | audit events to stdout, on by default (2.1) | Collected (ADR-0016); they name the calling service, not the Trino user |
| SeaweedFS, OpenFGA, OpenLDAP, Superset, Airflow | admin identities in the inventory | not researched in this pass | owner follow-up |

### 4.3 Database activity policy (protected data paths)

**Proposed definition**: a protected data path is any table whose registry classification is `pii` ([`policies/data-standards.yaml:28`](../policies/data-standards.yaml#L28), [`:39`](../policies/data-standards.yaml#L39)) plus every role-management and DDL action on any database.
Policy: administrative and role/DDL activity is always recorded; read/write access to protected tables is recorded by object auditing; statement text is recorded, bind parameters are not [S3]; superuser and `beluga_admin` sessions are always recorded. Scope for READ/WRITE auditing on non-protected tables is an owner decision (**D3**) because of volume.

### 4.4 Separation of routine logs and audit evidence

Audit records are tagged at source (pgaudit `logger`, Kubernetes audit file/webhook, Keycloak event type) and routed to a destination that ordinary operators cannot modify; the storage and immutability design is in [`audit-retention.md`](audit-retention.md). Routine application logs stay in container stdout.

### 4.5 Retention and review

Minimum retention and review frequency are owner values (**D1**; no official figure). Review means a named reviewer signs off on a periodic report (4.6); the sign-off is itself retained as evidence.

### 4.6 Periodic privileged-access evidence report

Read-only generator input: the inventory (system, principal, source), the per-system audit status (enabled/disabled, from live reads such as 2.2), and counts of privileged events per actor and system per period from the audit store.
Output: a deterministic report with period, UTC timestamps, per-system status, event counts, and a list of inventory rows with no audit source ("unaudited path"). This list is also the negative test of 5.2.

## 5. Verification and test ideas

1. Static: a gate that parses the inventory table and a new machine-readable audit-source map and fails when an inventory row has no audit-source entry or an entry names a setting that the render lacks.
2. Negative (secure profile): remove the pgaudit parameters or the k3s audit flags from a render and assert the gate fails.
3. Live (disposable cluster): perform a privileged action in each system and assert a structured record with all fields of 4.1 appears in the audit store.
4. Live: assert pgaudit is loaded (`SHOW shared_preload_libraries`) and that a `SELECT` on a protected table yields a `READ` record without bind values.
5. Report: golden-file test of the report generator over a fixture event set.

## 6. Owner decisions remaining

| ID | Decision | Recommendation |
|---|---|---|
| D1 | Minimum retention and review frequency | Decide with audit-retention D1; no official figure |
| D2 | Kubernetes audit policy level and rotation parameters | Start `Metadata`, Secrets/ConfigMaps `Metadata` [S1]; rotation values owner-chosen |
| D3 | READ/WRITE auditing scope beyond `pii` tables | `pii` tables and all DDL/ROLE; widen after measuring volume |
| D4 | Log pipeline/store (shared with certificate, time, audit-retention issues) | **Decided 2026-12-27:** VictoriaLogs with Fluent Bit (ADR-0016) for the sources that log to stdout; other sources still produce no records |
| D5 | Whether superuser access should be break-glass only | Yes for production; record each use |
| D6 | Systems not researched here (ArgoCD, Kafka, SeaweedFS, OpenFGA, LDAP, Superset, Airflow) | Add per-system rows after reading each official page |

## 7. Follow-up implementation tasks (ordered)

1. Enable `log_connections`/`log_disconnections` and pgaudit `ROLE`,`DDL` on a disposable cluster; acceptance: records visible with the CNPG JSON `pgaudit` logger and no bind values.
2. Add the k3s audit policy and log file on a disposable cluster; acceptance: a `kubectl get secret` yields a `Metadata` event and no payload.
3. Create the machine-readable audit-source map and the static gate (5.1) with negative fixtures (5.2).
4. Keycloak admin/login events configuration; acceptance: an admin action yields a record. Configuration done for realm `beluga` by #49 C2 and pinned by #44 (G28, test 51); the record-per-action acceptance is not yet tested.
5. APISIX log format with request id and admin-API logging; acceptance: request id appears end to end.
6. Report generator (4.6) with golden-file test.
7. Research and add the unresearched systems (D6).

## Sources

All accessed 2026-10-07; S7-S10 on 2026-12-24.

| ID | Source |
|---|---|
| S1 | Kubernetes, Auditing: https://kubernetes.io/docs/tasks/debug/debug-cluster/audit/ |
| S2 | K3s, Hardening guide (audit logging): https://docs.k3s.io/security/hardening-guide |
| S3 | pgAudit README: https://github.com/pgaudit/pgaudit |
| S4 | CloudNativePG v1.30.0, Logging: https://github.com/cloudnative-pg/cloudnative-pg/blob/v1.30.0/docs/src/logging.md |
| S5 | PostgreSQL 17, Error Reporting and Logging: https://www.postgresql.org/docs/17/runtime-config-logging.html |
| S6 | Keycloak, Server Administration Guide (auditing and events): https://www.keycloak.org/docs/latest/server_admin/#auditing-and-events |
| S7 | Lakekeeper v0.15.1, configuration and logging: https://github.com/lakekeeper/lakekeeper/blob/v0.15.1/docs/docs/logging.md |
| S8 | Keycloak 26.8.2, `JpaEventStoreProvider` (event expiry): https://github.com/keycloak/keycloak/blob/26.8.2/model/jpa/src/main/java/org/keycloak/events/jpa/JpaEventStoreProvider.java |
| S9 | Keycloak 26.8.2, `AuthenticationProcessor.attachSession`: https://github.com/keycloak/keycloak/blob/26.8.2/services/src/main/java/org/keycloak/authentication/AuthenticationProcessor.java |
| S10 | Keycloak 26.8.2, `TokenManager` (`setSessionId`): https://github.com/keycloak/keycloak/blob/26.8.2/services/src/main/java/org/keycloak/protocol/oidc/TokenManager.java |
