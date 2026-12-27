# Beluga Release Verification Matrix

English | [한국어](release-verification-matrix-ko.md)

This document maps each release requirement category to the checks that verify it. For each
check it gives the scope, the environment it needs, the pass criterion and the evidence to keep.
It is a first slice of Issue #23. It lists verification methods and is not a release
approval: nothing here says that a release passed. The only live results in it are the
[query latency baseline](#query-latency-bounds) that the latency limits come from, and a summary of the
2026-12-27 clean-install rehearsal in the criteria table below. The full results are on issue #23.

## Source and maintenance

[`tests/release-verification-matrix.yaml`](../tests/release-verification-matrix.yaml) is the
single machine-readable source. The table at the end of this document is generated from it.
`make validate` runs
[`scripts/ci/check-release-verification-matrix.py`](../scripts/ci/check-release-verification-matrix.py),
which fails closed when:

- a numbered `tests/NN-*.sh` is missing or listed twice, or an entry names a path that does not
  exist or a `make:<target>` that is not in the `Makefile`;
- a field is missing, unknown or outside its enum, or a `live-opt-in` entry has no `opt_in` flag;
- `invoked_by` does not match real execution. `run-all.sh` and `make test` must be listed exactly
  when `tests/run-all.sh` invokes the script. `make validate` must be listed exactly when a command
  line of the validate recipe (or of a target it runs) executes it. `CI` must be listed exactly
  when the `run:` script of a `.github/workflows` step executes it, directly or through
  `make <target>`. Only executing lines count. These do not: `echo`/`printf` lines, Make lines
  with a leading `-`, lines ending in `|| true`, comments, `paths:` filters and step names. A path
  counts as executed when it is the command itself, the script given to `bash`/`sh`/`python3`, or
  an argument of `python3 -m unittest`;
- `release_critical` breaks the definition below. In particular, a `live-opt-in` entry can never
  be release-critical;
- a category is unknown, has neither an entry nor a `gaps` record, or has both, or a QA report
  category from `scripts/generate_release_qa_report.py` is missing;
- the generated table in this document or its Korean pair differs from the `--render` output.

When you add a numbered test, add an entry to the YAML file and regenerate both tables:

```bash
python3 scripts/ci/check-release-verification-matrix.py --render            # English table
python3 scripts/ci/check-release-verification-matrix.py --render --lang ko  # Korean table
```

## Categories

The categories are the five QA report categories (`functional`, `security`, `data-quality`,
`performance`, `operations`) plus `recovery` and `upgrade`. Issue #23 names recovery and upgrade
as separate test scopes. Keeping them separate shows that the restore drill is opt-in and that no
upgrade test exists. In a QA report, both count under `operations` (their `qa_category`).

## Scopes and environments

| Field | Values | Meaning |
|-------|--------|---------|
| `scope` | `static`, `render`, `unit`, `integration`, `e2e`, `security`, `resilience`, `recovery` | Kind of verification. `render` asserts on `helm template` output. `security`, `resilience` and `recovery` are live negative, failure-domain or restore checks |
| `environment` | `static` | No cluster needed; runs in CI |
| | `live` | Needs a deployed cluster (repo-local kubeconfig, `BELUGA_GATEWAY_IP` for gateway tests) |
| | `live-opt-in` | Needs a cluster and the flag named in `opt_in`; without the flag the script prints SKIP and exits 0 |
| `release_critical` | `true` / `false` | `true` exactly when a failure stops the default release path (see below) |

The default release path is everything a `run:` script of `release.yml` (the tag workflow)
executes, plus the two documented manual live steps. release.yml runs `make lint`,
`make validate`, `make release-evidence` and `make release-evidence-verify`. The manual steps are
`make release-preflight` and `make test` (`bash tests/run-all.sh`). `make acceptance-report` runs
the same run-all scripts one by one, so it does not change which entries are release-critical. The
gate computes this path and checks every entry against it. `live-opt-in` entries SKIP on that path, so they are never
release-critical. `make dbt-check` and `make airflow-lock-offline` are always-on ci.yml jobs that
block PR merge, but release.yml does not re-run them, so they are not release-critical.

## Pass/fail rules

- A release-critical entry must pass: exit 0 on the exact candidate commit (and, for live
  entries, on the cluster synced to it).
- SKIP (exit 0 with a SKIP line) is acceptable only for:
  - an unset `opt_in` flag of a `live-opt-in` entry;
  - a profile or state condition written in that entry's pass criterion, such as the backup copy
    disabled, the TLS listener off in the dev profile, OpenMetadata not deployed, or remote
    logging off.

  Any other SKIP is a failure to investigate.
- An opt-in entry is never release-critical. If a release needs its evidence (for example
  the restore drill's RTO/RPO), run it with its flag and record the result.
- Static evidence does not prove live behaviour, and a live test does not prove the manual
  gateway/auth check ([AGENTS.md](../AGENTS.md) evidence grades).

## How release readiness is decided today

1. **CI on the candidate commit**: `make lint` and `make validate` (ci.yml, and again in the
   release.yml `gate` job together with the SAST result). Any failure blocks the tag release.
2. **`make release-preflight RELEASE_REV=<sha>`**: run it on the deployed SHA before promotion,
   then on the release SHA after ArgoCD has synced. It runs `make validate` on a clean tree at
   that SHA, checks live drift with no skip, then certificates and CA trust (#47). Keep `dist/preflight/*.json` and its
   `.meta.json`.
3. **`make acceptance-report RELEASE_REV=<sha> [PREFLIGHT_META=<preflight .meta.json>]`** on the
   synced cluster ([`scripts/release/acceptance_run.py`](../scripts/release/acceptance_run.py)). It
   has the same preconditions as the preflight (40-hex SHA, `KUBECONFIG` set, clean tree at
   `HEAD == RELEASE_REV`) and exits 2 when they fail. It then runs every matrix entry that
   `tests/run-all.sh` invokes, one at a time and in run-all order, with a per-test timeout, and
   does not stop at the first failure. Pass is exit 0; a non-zero exit or a timeout is a fail.
   Opt-in entries run only when their `opt_in` flag is set exactly as the matrix writes it;
   otherwise they are recorded as `not-run` and are not QA checks (they are never
   release-critical). With `PREFLIGHT_META`, the step-2 meta file counts as the
   `make:release-preflight` check. It passes only for `PASS` at this SHA on the same context and
   server, and its `finished_utc` and drift report path are recorded in the evidence. Without
   `PREFLIGHT_META`, that release-critical entry still appears in the report, as a `fail` check
   whose evidence says it was not run, so a run without `PREFLIGHT_META` always exits 1. The step writes per-test logs (with sha256),
   `results.json`, `qa-input.json` and `qa-report.md` to `dist/acceptance/<sha12>-<UTC>/`. When a
   log contains SKIP lines, the evidence says so, and the skip must be checked against the entry's
   pass criterion. The script's exit code is about execution: 0 when every release-critical entry
   ran and passed, 1 when one failed or was not run, 2 when the run is unverifiable. Through `make`
   any failure is make's exit 2. The script's own code is printed in the
   `ACCEPTANCE ... (exit N)` line and in make's `Error N`. Readiness is the report's own verdict.
   `bash tests/run-all.sh` still works for an ad hoc run, but it stops at the first failure and
   records no evidence.
4. **QA report**: `qa-report.md` comes from step 3. The runner fills in the JSON input of
   [`scripts/generate_release_qa_report.py`](../scripts/generate_release_qa_report.py) and calls
   that generator. Categories come from the matrix `qa_category`, so recovery and upgrade go under
   `operations`. The generator marks the report `NOT READY` on any failed check or a missing
   category. The runner never writes waivers or approvals. The `performance` category is covered
   only by the query latency bounds of `tests/56-query-latency.sh`. The release owner can add an
   approved `waived` check to `qa-input.json` and re-render the report with the generator.
   `scripts/release/acceptance_run.py --from-results <results.json>` rebuilds `qa-input.json` and
   `qa-report.md` from a recorded run, with no cluster. It reads `results.json` schema v2 and the
   older v1, and rejects any other schema. It exits 2 if the record is malformed, if a log hash
   differs, if the stored preflight meta values do not give the recorded verdict, if the recorded
   preflight meta file still exists but its sha256, fields or re-derived verdict differ (or a
   recorded drift report hash differs), or if
   the entries are not exactly `make:release-preflight` plus the current matrix run-all entries
   with the matrix's `release_critical`. When the meta file is gone, it checks only the stored
   fields and marks the preflight evidence `preflight verified from stored fields only (meta file
   not available)`; a recorded drift report that is gone is marked `[drift report not available,
   not re-checked]`. A recorded path that exists but is not a regular file exits 2.

Steps 2 to 4 are manual. The tag workflow (release.yml) does not run steps 2 to 4 and does not
check that they were done.

## Query latency bounds

`tests/56-query-latency.sh` logs in as `beluga-analyst` and sends four read-only queries to
`https://trino.<baseDomain>`, one at a time: `SELECT 1`, a point filter and an aggregate on
`iceberg.lake.orders`, and the last 30 days of `iceberg.gold_shop.daily_revenue`. After 2 warm-up
rounds it samples them round-robin, up to 20 samples per query within a 60 s budget. It reports
count, median, p95 (nearest rank; with fewer than 20 samples this is the maximum) and max. Times are
measured at the client and include the gateway, a new TLS connection per protocol page and Trino's
result paging.

`min_samples` is 5: with fewer samples of a query only its median is judged, and the run cannot pass.
It was lowered from 10 because at the median limits one round takes 8.5 s, so the 60 s budget gives
about 5 rounds after warm-up. With fewer than 20 samples the reported p95 is the maximum.

The limits are in [`configs/query-latency-thresholds.json`](../configs/query-latency-thresholds.json).
They are a **regression bound for this Vagrant lab profile, not an SLO, and not evidence for other
hardware, data sizes or concurrency**.

Baseline, measured on 2026-12-27 on the Vagrant cluster (deployed revision `758b354f` at run 1,
all Applications Synced; the only deployed change synced during the later runs revoked one PostgreSQL
grant, #858). Run 1 used a 50 s time budget, the others 60 s. Row counts: `lake.orders` 1002,
`gold_shop.daily_revenue` 2. Values are `median / p95 / max` in ms.

| Run | Start (UTC) | `trivial` | `orders_point` | `orders_aggregate` | `gold_daily_revenue` |
|-----|-------------|-----------|----------------|--------------------|----------------------|
| 1 | 05:13:59 | 48.6 / 72.5 / 72.5 | 1111.0 / 1838.9 / 1838.9 | 1170.6 / 2044.8 / 2044.8 | 110.5 / 610.8 / 610.8 |
| 2 | 05:15:02 | 42.2 / 73.9 / 82.1 | 1019.2 / 1525.7 / 1540.3 | 1105.2 / 1544.7 / 2437.0 | 97.0 / 145.4 / 452.3 |
| 3 | 05:16:43 | 34.2 / 45.7 / 50.7 | 1020.1 / 1205.4 / 1279.6 | 1052.6 / 1258.6 / 1390.3 | 77.3 / 103.9 / 111.4 |
| 4 | 05:18:19 | 38.3 / 81.6 / 105.0 | 1195.8 / 1734.7 / 1788.7 | 1299.9 / 2568.2 / 2568.2 | 100.1 / 414.5 / 414.5 |
| 5 | 05:20:07 | 36.3 / 41.0 / 105.0 | 781.9 / 1150.9 / 1583.4 | 787.4 / 1271.3 / 1392.0 | 74.4 / 148.4 / 192.5 |
| 6 | 05:21:34 | 26.2 / 34.5 / 40.4 | 569.5 / 693.6 / 982.2 | 607.6 / 1055.2 / 1237.6 | 56.9 / 101.1 / 144.2 |
| 7 | 05:29:40 | 39.8 / 64.1 / 150.3 | 1018.8 / 2246.8 / 3208.1 | 1204.4 / 1676.5 / 1892.6 | 101.4 / 1158.5 / 1158.5 |
| 8 | 05:31:05 | 36.2 / 58.3 / 69.2 | 803.6 / 1490.9 / 1986.8 | 764.0 / 1657.8 / 1710.3 | 69.0 / 195.5 / 328.4 |
| 9 | 05:32:10 | 26.8 / 34.0 / 34.3 | 564.5 / 693.4 / 821.8 | 574.5 / 798.7 / 897.4 | 47.5 / 127.6 / 201.6 |

Run 1 has 15-16 samples per query (50 s budget); runs 2-9 have 19-20. No baseline run had fewer than
15 samples. The coordinator pod had
started a few minutes before run 1, so a cold start is not measured.

| Query | Highest run median / p95 | Limit median / p95 |
|-------|--------------------------|--------------------|
| `trivial` | 49 / 82 | 500 / 2000 |
| `orders_point` | 1196 / 2247 | 3600 / 6800 |
| `orders_aggregate` | 1300 / 2568 | 3900 / 7800 |
| `gold_daily_revenue` | 111 / 1159 | 500 / 3500 |

Each limit is 3 times the highest per-run value, rounded up to 100 ms, with a floor of 500 ms for a
median and 2000 ms for a p95. The factor is wide because the medians of the `orders` queries already
differ by about 2 times between runs a few minutes apart on this shared single host. The floors keep
a short pause from failing a query that normally takes tens of milliseconds. The bound therefore
catches only a gross regression (about 3 to 6 times a typical median for the `orders` queries, and
about 5 to 20 times for the two fast ones), not a small one. Measure again and review the file when the
data size, the Trino version or the lab sizing changes.

## Generated matrix

<!-- BEGIN GENERATED MATRIX -->
### Category: `functional`

Platform components run and the ingest -> stream -> lake -> query/orchestration paths work. (QA report category: `functional`)

| ID | Scope | Environment | Release-critical | Invoked by | Requirement | Pass criterion | Evidence |
|---|---|---|---|---|---|---|---|
| `make:test` | e2e | live | yes | manual | Every numbered live/static shell test runs in order through tests/run-all.sh. Note: Per-script requirements are the tests/NN entries below. | exit 0; set -e stops at the first failing script; opt-in scripts SKIP with exit 0 when their flag is unset. | Full stdout transcript with cluster context, BELUGA_GATEWAY_IP and commit SHA. |
| `tests/01-cluster-health.sh` | integration | live | yes | run-all.sh, make test | EXPECTED_NODES nodes are Ready, every pod is Running/Completed, and Cilium alone owns the Service datapath (no kube-proxy). | exit 0; EXPECTED_NODES defaults to 4 (Vagrant reference), set 1 for single-node. | stdout transcript. |
| `tests/02-ingest-cdc.sh` | e2e | live | yes | run-all.sh, make test | Kafka and Debezium Connect run, shop-cdc connector/task RUNNING with only a password reference, CDC topics exist, the replication slot is active and CDC offsets advance. | exit 0; status wait CDC_STATUS_WAIT_SECONDS (default 90), progress window CDC_PROGRESS_WINDOW_SECONDS (default 45). | stdout transcript. |
| `tests/03-stream-iceberg.sh` | integration | live | yes | run-all.sh, make test | Lakekeeper and SeaweedFS pods run and the Flink session cluster has no duplicate active streaming jobs. | exit 0; the duplicate-job check is skipped when no FlinkDeployment is declared. | stdout transcript. |
| `tests/04-trino-query.sh` | integration | live | yes | run-all.sh, make test | Trino coordinator pod is Running. Note: Despite the file name it checks pod state only, not a query. A default-run Trino query is tests/07 case 2 (SELECT from iceberg.lake.orders); tests/27 and 33 query data only when opted in. | exit 0. | stdout transcript. |
| `tests/05-airflow-dag.sh` | integration | live | yes | run-all.sh, make test | Airflow webserver and Superset pods are Running. Note: Pod state only. tests/38 triggers a probe DAG run; the opt-in tests/27/28 only observe a run that was triggered separately and supplied by ID. | exit 0. | stdout transcript. |
| `tests/13-flink-sql-idempotent.sh` | render | static | yes | run-all.sh, make test, make validate, CI | The Flink SQL submit hook skips already-running pipelines and every SQL file has exactly one INSERT INTO with a unique pipeline.name. | exit 0. | CI run URL of the validate job. |
| `tests/17-flink-signer-token-exchange-render.sh` | render | static | yes | run-all.sh, make test, make validate, CI | Flink Keycloak token-exchange properties render on both the new-realm and bootstrapped-realm paths. | exit 0. | CI run URL of the validate job. |
| `tests/30-manager-lakekeeper-assets.sh` | integration | live-opt-in (`MANAGER_LAKEKEEPER_LIVE=1`) | no | run-all.sh, make test | Manager reads Lakekeeper assets through its reader identity, grants and network policy (ADR-0010). | exit 0; SKIP (exit 0) only when MANAGER_LAKEKEEPER_LIVE is not 1. | stdout transcript. |
| `tests/33-pipeline-e2e.sh` | e2e | live-opt-in (`PIPELINE_E2E=1`) | no | run-all.sh, make test | One demo shop order INSERT/UPDATE/DELETE is seen on the CDC topic and its state is read back from iceberg.lake.orders through Trino. Note: Mutating (writes one demo order); the only numbered test that follows a source write through CDC into the lake. | exit 0; SKIP (exit 0) only when PIPELINE_E2E is not 1. | stdout transcript. |

### Category: `security`

Authentication, authorization, TLS, network isolation and policy-compiler integrity. (QA report category: `security`)

| ID | Scope | Environment | Release-critical | Invoked by | Requirement | Pass criterion | Evidence |
|---|---|---|---|---|---|---|---|
| `make:test-agent` | unit | static | no | CI, manual | Operations Agent policy and security contract (tests/13-operations-agent-security.py). Note: Path-filtered workflow; not a release.yml gate, so not on the default release path. | exit 0. | CI run URL of operations-agent-security.yml, when its path filter triggered. |
| `tests/13-operations-agent-security.py` | unit | static | no | CI, manual | Operations Agent runs only allowlisted read-only tools; mutation, egress, privileged and unknown tools fail closed and the shared default kubeconfig is refused. Note: Run through make test-agent; numbered but not a shell test, so not in run-all.sh. | exit 0. | CI run URL of operations-agent-security.yml. |
| `tests/15-k8s-security-baseline-inventory.py` | render | static | yes | make validate, CI | Rendered Kubernetes security baseline inventory matches the reviewed ratchet. | exit 0. | CI run URL of the validate job. |
| `tests/06-authz-defaults.sh` | security | live | yes | run-all.sh, make test | Default deny holds in PostgreSQL - a new table created by the owner role grants no automatic SELECT to analyst. | exit 0. | stdout transcript. |
| `tests/07-trino-authz-live.sh` | security | live | yes | run-all.sh, make test | Trino OPA default-deny and token audience, six live cases: the analyst lists iceberg.lake and reads iceberg.lake.orders, is denied iceberg.lake.customers, a token-less self-asserted user gets 401, and tokens without the trino audience (a service token, a Superset user token) get 401. | exit 0. | stdout transcript. |
| `tests/08-apisix-admin-restrict.sh` | security | live | yes | run-all.sh, make test | APISIX Admin API is reachable only from allowed sources while the ingress controller keeps syncing routes. | exit 0. | stdout transcript. |
| `tests/09-seaweedfs-authz-live.sh` | security | live | yes | run-all.sh, make test | SeaweedFS S3 rejects anonymous/forged requests, unrelated namespaces cannot reach S3/filer, bucket grants are scoped and Flink HA/checkpoint prefixes use fsync. | exit 0. | stdout transcript. |
| `tests/10-tls-identity-boundary.sh` | security | live | yes | run-all.sh, make test | Gateway HTTP only redirects to HTTPS, the Keycloak issuer verifies against the internal CA (and fails without it), and app SSO starts reach the Keycloak login form with port-free redirect URIs. | exit 0. | stdout transcript. |
| `tests/11-identity-plaintext-preflight.sh` | render | static | yes | run-all.sh, make test, make validate, CI | Rendered manifests expose no plaintext identity endpoint or TLS-verification bypass outside the documented allowlist. | exit 0. | CI run URL of the validate job. |
| `tests/14-policy-compiler-seam.sh` | static | static | yes | run-all.sh, make test, make validate, CI | Recompiling policies/ with the in-repo policy compiler yields zero diff against trino.rego, keycloak groups/roles and the db-roles.sql generated body. | exit 0; outside CI a missing manager/ or npm downgrades the recompile to a warning unless REQUIRE_POLICY_SEAM_LIVE=1 (CI=true forces fail-closed). | CI run URL of the validate job. |
| `tests/15-lakekeeper-authz-render.sh` | render | static | yes | run-all.sh, make test, make validate, CI | Lakekeeper authorization renders correctly with OpenFGA on and off. Note: The script has no header comment; classification taken from its render-only body. | exit 0. | CI run URL of the validate job. |
| `tests/16-lakehouse-netpol.sh` | security | live | yes | run-all.sh, make test | lakehouse default-deny NetworkPolicy is enforced while gateway -> Lakekeeper and the bootstrap/migrate Job egress keep working. | exit 0. | stdout transcript. |
| `tests/20-gateway-sso.sh` | security | live | yes | run-all.sh, make test | Gateway OIDC protects Flink, filer and catalog UI (login completes, cookie-less requests redirect), health bypass works, allowedGroups returns 403 to analysts and ArgoCD OIDC login completes; the gateway access log records a request path but not its query string. Note: BELUGA_GATEWAY_IP (default 127.0.0.1) must reach the gateway. | exit 0. | stdout transcript. |
| `tests/21-openmetadata-auth-render.sh` | render | static | yes | run-all.sh, make test, make validate, CI | OpenMetadata renders as a confidential OIDC client with the internal-CA truststore (optional governance profile). | exit 0. | CI run URL of the validate job. |
| `tests/22-sso-login-e2e.sh` | e2e | live | yes | run-all.sh, make test | Full authorization-code logins succeed for Superset, Airflow, Trino, OpenMetadata, ArgoCD, Lakekeeper UI and Manager (PKCE), with 401 without a token. Note: BELUGA_GATEWAY_IP (default 127.0.0.1) must reach the gateway. | exit 0; the Grafana and OpenMetadata parts are skipped when those components are not deployed. | stdout transcript. |
| `tests/23-manager-audit-db.sh` | security | live | yes | run-all.sh, make test | manager-db is healthy, manager_writer can only INSERT audit events, and the API reports the audit store ready. | exit 0. | stdout transcript. |
| `tests/24-manager-sso-change.sh` | security | live | yes | run-all.sh, make test | Manager SSO change preview/submit enforces 401/403/422 rules and records the preview audit row without writing to GitHub. Note: The audit-DB outage branch runs only with the --with-db-outage argument, which run-all.sh does not pass. | exit 0. | stdout transcript. |
| `tests/25-manager-sso-github.sh` | security | live | yes | run-all.sh, make test | manager-domain-api ServiceAccount can only get the two Applications and the writer-configured flag matches the Secret. Note: run-all.sh never passes --create-pr, so the PR path is not on the default release path. | exit 0; the PR create/replay/cancel part SKIPs unless Secret manager-github-app exists and --create-pr is passed. | stdout transcript. |
| `tests/39-orchestration-netpol.sh` | security | live | yes | run-all.sh, make test | orchestration default-deny is enforced and Airflow still reaches every required dependency. | exit 0; the Airflow -> SeaweedFS S3 probe is skipped when airflow remote logging is off. | stdout transcript. |
| `tests/40-analytics-netpol.sh` | security | live | yes | run-all.sh, make test | analytics default-deny is enforced and Trino, Superset and DAG task pods still reach what they need. | exit 0. | stdout transcript. |
| `tests/41-database-netpol.sh` | security | live | yes | run-all.sh, make test | database default-deny is enforced and postgres-main and its clients still work. | exit 0. | stdout transcript. |
| `tests/42-streaming-netpol.sh` | security | live | yes | run-all.sh, make test | streaming default-deny is enforced and Kafka, Debezium, the generator and Flink still move data. | exit 0. | stdout transcript. |
| `tests/43-cert-manager-netpol.sh` | security | live | yes | run-all.sh, make test | cert-manager default-deny is enforced and admission and issuance still work. | exit 0. | stdout transcript. |
| `tests/44-argocd-netpol.sh` | security | live | yes | run-all.sh, make test | argocd default-deny is enforced and GitOps sync, gateway access and SSO still work. | exit 0; SKIP_ARGOCD_SSO_LOGIN=1 skips only the login step. | stdout transcript. |
| `tests/45-iam-netpol.sh` | security | live | yes | run-all.sh, make test | iam default-deny is enforced and every SSO, LDAP, authorization and database path still works. | exit 0. | stdout transcript. |
| `tests/46-platform-system-netpol.sh` | security | live | yes | run-all.sh, make test | platform-system default-deny is enforced and every gateway entry point, the SSO hairpin, the manager and its DB still work. | exit 0. | stdout transcript. |
| `tests/47-storage-netpol.sh` | security | live | yes | run-all.sh, make test | storage default-deny is enforced with one probe per allow rule. | exit 0; individual probes are skipped (and listed) when their policy is not rendered or a restore drill namespace exists. | stdout transcript including the SKIPS list. |
| `tests/48-kafka-tls-negative.sh` | security | live | yes | run-all.sh, make test | Kafka rejects plaintext, anonymous, wrong-password, unknown-user and untrusted-CA clients and the retired plaintext port. | exit 0; SKIP (exit 0) when the TLS listener is off (insecure dev profile). | stdout transcript. |
| `tests/49-new-table-default-deny.sh` | security | live-opt-in (`NEW_TABLE_DENY=1`) | no | run-all.sh, make test | Issue #8 fail-closed new table: svc-dbt creates a uniquely named scratch table in iceberg.silver_shop and reads its row back (positive control); beluga-analyst, beluga-engineer and beluga-admin each read the declared iceberg.silver_shop.orders but get PERMISSION_DENIED naming the scratch table for SELECT and count(*), because policies/catalog.yaml does not declare it; the EXIT trap drops it as svc-dbt and checks information_schema no longer lists it. Note: Opt-in like the other lake-writing tests (33, 34): it writes to the dbt-owned silver_shop schema and needs that schema from a dbt_shop_medallion run. A failed drop prints MANUAL CLEANUP REQUIRED with the table name. Analyst listing of the table name is printed, not asserted: trino.rego grants FilterTables catalog-wide (D5). | exit 0; SKIP (exit 0) only when NEW_TABLE_DENY is not 1; table-not-found, HTTP 401/403, a denial not naming the table, or a failed drop all fail. | stdout transcript naming the scratch table and the drop confirmation. |
| `tests/51-audit-logging-live.sh` | security | live | yes | run-all.sh, make test | Issue #44 read-only: the two active privileged-activity logging controls hold live. Keycloak realm beluga stores user and admin events (psql on the CNPG primary named by the live Keycloak KC_DB_URL, inside BEGIN READ ONLY: events_enabled t, admin_events_enabled t, admin_events_details_enabled f, events_expiration 2592000) and OPA decision logging works: one synthetic read-only evaluation of /v1/data/trino/allow (user beluga-audit-probe, ExecuteQuery) through kubectl port-forward to service iam/opa must appear as a decision log line with the decision_id of its response within AUDIT_OPA_PROBE_WAIT (default 30s). Note: Static counterpart scripts/ci/check-audit-logging-controls.py runs in make validate. Not covered (documented gaps, docs/privileged-access-logging.md): master realm events (D5/D6), k3s API audit (D2), PostgreSQL connection/statement logging and pgaudit (D3), Trino event listener and any log store (D4). The probe adds one decision log line for the synthetic user to OPA stdout and writes nothing else; the organic count is not asserted because an OPA restart resets it. | exit 0; exit 1 when the realm row differs, the probe response has no decision_id, its decision line does not appear in time, or KC_DB_URL/currentPrimary/port-forward/logs cannot be read. The Keycloak part SKIPs (WARN, no failure) only when the realm table lacks the event columns. | stdout transcript with the realm row, the master realm row (info only), the probe decision_id and (info only) the organic OPA decision-line count over AUDIT_OPA_LOG_SINCE (default 6h) with its newest timestamp; decision inputs are never printed. |
| `tests/52-ca-trust-freshness.sh` | security | live | yes | run-all.sh, make test | Issue #47 read-only: every ConfigMap beluga-internal-ca and argocd-cm oidc.config rootCA hold the CA that is in Secret cert-manager/beluga-internal-ca-secret (tls.crt and ca.crt only, never tls.key), and in every long-running CA consumer pod the container that reads the CA (init truststore builder or main container) started after that CA's notBefore. Note: Static counterpart: tests/test_ca_trust_freshness.py (stub kubectl) in make validate. It does not see a pod restarted after the renewal but before the ConfigMap refresh once the ConfigMap is current again, and no CA renewal has been exercised. | exit 0; exit 1 on a stale, missing or unreadable Secret, ConfigMap or consumer pod, naming the object and the expected and actual fingerprint. openmetadata SKIPs only when its Deployment does not exist. | stdout transcript with one PASS, SKIP or FAIL line per object. |
| `tests/53-manager-quality-reader.sh` | security | live | yes | run-all.sh, make test | ADR-0015 D-DQC-2 read-only: from the Manager pod, svc-manager-quality-reader selects iceberg.gold_shop.dbt_run_audit through Trino and gets PERMISSION_DENIED for every other declared Iceberg table, information_schema, SHOW TABLES and a DELETE on the audit table. Note: Static counterparts: tests/test_manager_quality_reader_render.py and tests/opa/trino_deployed_test.rego (OPA) in make validate. The gateway view of the results is checked by tests/30 (opt-in). | exit 0; exit 1 when the audit table is unreadable or empty, or any other statement is not PERMISSION_DENIED. SKIP (exit 0) only when managerQualityReader.enabled is false. | stdout transcript with one PASS or FAIL line per statement. |
| `tests/54-access-trace-live.sh` | e2e | live | yes | run-all.sh, make test | Issue #9 read-only: one allowed (iceberg.lake.orders) and one denied (iceberg.lake.customers) SELECT as beluga-analyst are each traced by Trino query id across OPA decision logs and the APISIX access log, joined to the one Keycloak LOGIN event whose session_id equals the token sid; Lakekeeper audit events are time-window context only, not linked to the user. Note: Parsing and judging are covered offline by tests/test_access_trace.py in make validate. BELUGA_GATEWAY_IP pins *.BASE_DOMAIN to the gateway. Log retention on the nodes is rotation only, so a trace must be taken while the logs still exist. | exit 0; exit 1 for any missing or unreadable link, a deny in the allowed query, no deny in the denied query, another identity on a query id, evidence outside the window, or a restarted pod or rotated log of opa, apisix or lakekeeper inside the window. | stdout report with ids, user, group, action, resource, result and time; no log lines, tokens, addresses or rows. |
| `tests/55-central-log-store.sh` | integration | live | yes | run-all.sh, make test | Issues #9/#35/#44 (ADR-0016): after one login and one read-only query through the gateway, the central log store holds a newer record of each audit source (OPA decision logs, APISIX access log, Lakekeeper audit events, a successful Keycloak LOGIN), no APISIX error-log record, the collector is Ready on every node and retention is 90d in the Deployment args and in the running process. Note: Judging and render are covered offline by tests/test_central_log_store.py in make validate. It does not prove that records cannot be altered: the store has no separate failure domain and no Object Lock. | exit 0; exit 1 for a source with no record newer than the trigger, a failed login or query, a stored APISIX stderr record, a collector or store not Ready, or another retention value. | stdout counts and newest timestamps per source; no log lines. |

### Category: `data-quality`

Transformations and data contracts produce correct data and block bad data. (QA report category: `data-quality`)

| ID | Scope | Environment | Release-critical | Invoked by | Requirement | Pass criterion | Evidence |
|---|---|---|---|---|---|---|---|
| `make:dbt-check` | integration | static | no | CI, manual | Synthetic dbt medallion builds on DuckDB fixtures, Gold models are blocked by failing tests, and the Trino project parses offline. Note: Always-on ci.yml job that blocks PR merge; release.yml (the tag gate) does not re-run it. | exit 0. | CI run URL of the ci.yml dbt job for the exact commit. |
| `tests/27-dbt-medallion.sh` | integration | live-opt-in (`DBT_RUN_ID`) | no | run-all.sh, make test | A supplied dbt_shop_medallion run succeeded, medallion tables have rows, audit rows match the pinned image SHA, and svc-dbt cannot read PII. Note: Needs a manually triggered run; the script observes it and writes nothing. | exit 0; SKIP (exit 0) only when DBT_RUN_ID is unset. | stdout transcript naming the run ID. |
| `tests/50-intake-reconcile-live.sh` | integration | live | yes | run-all.sh, make test | Issue #82 live reconciliation, read-only: the order_id keys of iceberg.lake.orders (Trino as beluga-analyst through the gateway) equal the keys of shop-cdc public.orders (psql on the CNPG primary inside BEGIN READ ONLY) as of at most two Flink checkpoint intervals (60s) earlier; one cdc run record with counts and SHA-256 key checksums is judged by scripts/intake_reconcile.py. Note: Snapshot total-records is a diagnostic only, read from Lakekeeper with the manager-catalog-reader client (beluga-analyst is denied orders$snapshots); on this v2 upsert table it counts rows before equality and position deletes, so it is never compared with the key count. | exit 0 (matched); exit 1 for any other verdict, including pending when the source never settles within 300s; exit 2 when a side is empty, exceeds 100000 keys, no read succeeds or the record fails the run-record contract. | stdout JSON with the verdict, run record, lag and snapshot diagnostic (total-records, delete counters). |

### Category: `performance`

Throughput, latency and load behaviour against stated thresholds. (QA report category: `performance`)

| ID | Scope | Environment | Release-critical | Invoked by | Requirement | Pass criterion | Evidence |
|---|---|---|---|---|---|---|---|
| `tests/56-query-latency.sh` | integration | live | yes | run-all.sh, make test | Issue #23 read-only: the latency of four Trino SELECTs as beluga-analyst through the gateway (trivial, point filter and aggregate on iceberg.lake.orders, gold_shop.daily_revenue) stays within the per-query median and p95 limits of configs/query-latency-thresholds.json, a regression bound for the Vagrant lab profile. Note: Sequential queries, about one minute; not a load or throughput test, not an SLO, and no evidence for other hardware or data sizes. Judging is covered offline by tests/test_query_latency.py in make validate. | exit 0; exit 1 when a query fails or a median or p95 exceeds its limit; exit 2 when it cannot measure (no login, unusable thresholds file, empty table, or fewer than min_samples samples within the time budget and no limit exceeded). Warm-up runs are excluded; there is no skip. | stdout JSON with row counts and, per query, sample count, median, p95, max, limits and status. |

### Category: `operations`

Deployability, configuration/profile contracts, GitOps drift, observability and runtime headroom. (QA report category: `operations`)

| ID | Scope | Environment | Release-critical | Invoked by | Requirement | Pass criterion | Evidence |
|---|---|---|---|---|---|---|---|
| `make:validate` | static | static | yes | CI, manual | All static, render and offline-unit gates of the repository pass (render, version/license, supply-chain pins, contracts, policy seam, NetworkPolicy and security baselines). Note: Proves "renders and passes static checks" only, not runtime behaviour (AGENTS.md evidence grades). | exit 0; any failing step fails the target. | CI run URL of the ci.yml validate job (or release.yml gate job) for the exact commit. |
| `make:lint` | static | static | yes | CI, manual | shellcheck over scripts/tests/demo/csp shell files and helm lint of both charts pass. | exit 0. | CI run URL of the ci.yml lint job (or release.yml gate job) for the exact commit. |
| `make:airflow-lock-offline` | static | static | no | CI, manual | The Airflow Python lock installs with no network in the pinned Airflow image (start-up under the orchestration default-deny). Note: Always-on ci.yml step that blocks PR merge; release.yml (the tag gate) does not re-run it. Needs docker and one image pull; not part of make validate. | exit 0. | CI run URL of the ci.yml step for the exact commit. |
| `make:release-preflight` | integration | live | yes | manual | On a clean tree at RELEASE_REV, make validate passes, the live cluster has no unauthorized GitOps drift against RELEASE_REV, every cert-manager Certificate is Ready and at least the CertificateExpiringSoon window (7d) from notAfter, the always-rendered certificates exist and the tests/52 CA trust check passes. Note: Run on the deployed SHA before promotion and on the release SHA after ArgoCD has synced. Needs KUBECONFIG. | exit 0 (PREFLIGHT PASS); script exit 1 = static gates failed, unauthorized drift or a certificate/CA trust finding, exit 2 = unverifiable; no skip. | dist/preflight/drift-<sha12>-<UTC>.json and its .meta.json sidecar, plus the stdout transcript. |
| `make:drift-live` | integration | live | no | manual | Read-only live GitOps drift check (sync, resource, image, untracked objects) against Git. Note: The release path runs it through make release-preflight, which never allows --skip-if-unreachable. | exit 0 clean; exit 1 unauthorized drift; exit 2 unreachable or unverifiable. | stdout report (or the --out JSON when DRIFT_ARGS passes one). |
| `make:release-evidence` | static | static | yes | CI | Release SBOM, license inventory, asset inventory, sizing report, Trivy results of the verified sast.yml run and checksummed evidence bundle build from the release commit with GitHub Actions build identity. | exit 0; fails outside GitHub Actions, on any missing input, or on a Trivy report with a finding that blocks in sast.yml or an identity naming another commit. | dist/evidence bundle (manifest.json, SHA256SUMS and listed files) published with the GitHub release. |
| `make:release-evidence-verify` | static | static | yes | CI, manual | The evidence bundle verifies offline against a checkout of the release commit (checksums, manifest, SBOM, inventories, Trivy results and their sast.yml run identity). | exit 0; a missing, extra, altered or unparsable file fails. | release.yml job log for the tag; the bundle itself. |
| `tests/12-gateway-route-consistency.sh` | integration | live | yes | run-all.sh, make test | APISIX Admin API route count matches the declared ApisixRoute CRs (no silent desync between the controller and APISIX). | exit 0. | stdout transcript. |
| `tests/18-profile-validation.sh` | unit | static | yes | run-all.sh, make test, make validate, CI | BELUGA_PROFILE values resolve to the documented memory/feature settings and invalid profiles are rejected. | exit 0. | CI run URL of the validate job. |
| `tests/19-kakao-overlay-static.sh` | render | static | yes | run-all.sh, make test, make validate, CI | Kakao Cloud overlay files and renders are consistent (domain, values, terraform base_domain). Note: Proves render/file consistency only, not a real apply, NLB or NodePort reachability. | exit 0. | CI run URL of the validate job. |
| `tests/26-profile-gitops-static.sh` | render | static | yes | run-all.sh, make test, make validate, CI | The full profile overlay changes only the root path and beluga-data valueFiles, and renders equal the previous --set form. | exit 0. | CI run URL of the validate job. |
| `tests/28-iceberg-maintenance.sh` | integration | live-opt-in (`MAINT_RUN_ID`) | no | run-all.sh, make test | A supplied iceberg_table_maintenance run succeeded and svc-maintenance cannot SELECT lake data. | exit 0; SKIP (exit 0) only when MAINT_RUN_ID is unset. | stdout transcript naming the run ID. |
| `tests/29-cdc-slot-wal-retention.sh` | resilience | live | yes | run-all.sh, make test | CDC slot retained WAL, Connect log size and node filesystem free space stay within bounds. | exit 0; CDC_WAL_MAX_BYTES default 1073741824, CONNECT_LOG_MAX_BYTES default 209715200, NODE_FS_MIN_FREE_PERCENT default 20. | stdout transcript. |
| `tests/31-alerting-pipeline.sh` | integration | live | yes | run-all.sh, make test | Alerting components are Ready and queryable; where the portal receiver is enabled, routing, webhook delivery and Manager intake work. | exit 0; the backup-sync and portal-receiver parts are skipped when those features are disabled. | stdout transcript. |
| `tests/32-node-clock-sanity.sh` | integration | live | yes | run-all.sh, make test | Node clocks are within the allowed skew of a trusted operator host. Note: Run on a trusted operator host, not inside a node VM. | exit 0; NODE_CLOCK_MAX_SKEW_SECONDS default 120. | stdout transcript. |
| `tests/36-cluster-dns-upstream.sh` | resilience | live | yes | run-all.sh, make test | Go-resolver lookups through CoreDNS succeed for the probe hosts, and the pod resolv.conf drop-in is in place where expected. | exit 0. | stdout transcript. |
| `tests/37-cluster-dns-ha.sh` | resilience | live | yes | run-all.sh, make test | CoreDNS has ready replicas on distinct schedulable nodes and control-plane nodes carry the soft scheduling preference. | exit 0; skipped (exit 0) on a non-Vagrant provider unless COREDNS_HA_ENABLE=1. | stdout transcript. |
| `tests/38-airflow-remote-logging.sh` | integration | live | yes | run-all.sh, make test | An Airflow probe DAG run writes its task log to SeaweedFS S3 and the logging credential is denied on beluga-lake. Note: Writes one DAG run and its log object. | exit 0; SKIP (exit 0) when airflow remote logging is off. | stdout transcript. |

### Category: `recovery`

Backups exist off-node and restore within the stated recovery-point bound. (QA report category: `operations`)

| ID | Scope | Environment | Release-critical | Invoked by | Requirement | Pass criterion | Evidence |
|---|---|---|---|---|---|---|---|
| `tests/34-postgres-restore-verify.sh` | recovery | live-opt-in (`RESTORE_DRILL=1`) | no | run-all.sh, make test | A scratch CNPG cluster restores from object-store backups, schemas (and shop data) match the primary, and restore time (RTO) and recovery-point lag (RPO) are recorded. Note: Mutating (creates and deletes a throwaway restore target); needs a worker node, so it cannot run on single-node Colima. | exit 0; SKIP (exit 0) only when RESTORE_DRILL is not 1; RPO_MAX_SECONDS default 900, RESTORE_TIMEOUT_SECONDS default 1200, MAX_NODE_MEM_PERCENT default 80. | stdout transcript with the recorded restore time and recovery-point lag. |
| `tests/35-postgres-backup-copy-verify.sh` | recovery | live | yes | run-all.sh, make test | The off-node backup copy is ready on a separate failure domain and holds byte-identical copies of settled backup objects. Note: A restore straight from the copy is not exercised. | exit 0; COPY_LAG_MAX_SECONDS default 300; SKIP (exit 0) when seaweedfs.backupCopy is disabled; an extra backup path (manager-db before its first backup) with no settled object or base backup yet is skipped, while the main path must hold backups. | stdout transcript. |

### Category: `upgrade`

A release can be upgraded onto, and rolled back from, a running installation. (QA report category: `operations`)

Gaps (no verification): No automated upgrade or rollback test exists. make release-preflight proves the cluster has no unauthorized drift before promotion (deployed SHA) and after sync (release SHA), but it does not exercise an upgrade path or a rollback.

### Gaps (no verification)

| Category | Reason |
|---|---|
| `upgrade` | No automated upgrade or rollback test exists. make release-preflight proves the cluster has no unauthorized drift before promotion (deployed SHA) and after sync (release SHA), but it does not exercise an upgrade path or a rollback. |
<!-- END GENERATED MATRIX -->

## Issue #23 acceptance criteria status

| Criterion | Status | Basis |
|-----------|--------|-------|
| Every release-critical requirement has a verification method | Partial | Every numbered test and the release gates are mapped to a category, and the gate enforces completeness. The categories are coarse, not a requirement-by-requirement list. `upgrade` has no verification method (recorded as a gap). `performance` has only a single-client query latency bound. |
| Test scope and pass/fail thresholds are documented | Partial | Every entry has a scope, environment and pass criterion. Thresholds are listed only where a script defines one (for example RPO, clock skew, WAL bytes). Performance has only the query latency limits of the Vagrant lab profile; there are no load or throughput thresholds. |
| Critical failures block release readiness | Partial | `make lint`/`make validate`/SAST block the tag release in release.yml. `make release-preflight` and `run-all.sh` fail closed. The QA report is `NOT READY` on a failure. The live steps are manual, and nothing makes the tag release wait for their evidence. |
| Test results and evidence can be reproduced from a clean environment | Partial | One clean-install rehearsal on 2026-12-27 (Vagrant lab, 32 GB profile): the first run found two defects that only a clean install shows, and the run after their fix (#873) passed all 57 entries on the same cluster, with parts of four tests skipped ([record](https://github.com/dasomel/beluga/issues/23#issuecomment-8123915569)). No clean install has passed at the first run yet, and other profiles are not covered. |
| A release acceptance report can be generated automatically | Partial | `make acceptance-report` runs the run-all entries, records per-test logs with sha256, writes the QA generator input and renders the report with the existing generator (offline unit tests). Its live runs are recorded on issue #23, the latest on 2026-12-27 ([record](https://github.com/dasomel/beluga/issues/23#issuecomment-8123915569)). The reports are kept only on the lab host; none is published as release evidence. |

Also not done in this slice: load and throughput tests, upgrade/rollback tests, keeping test reports as
release artifacts, and recording release results.
The acceptance runner (`make acceptance-report`) was added after the first slice. Its full live
results are recorded on issue #23.
