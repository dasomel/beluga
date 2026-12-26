# Beluga dbt project — Phase A / Phase B

dbt Core models SQL transformations; Trino executes them and the Phase B Airflow
DAG orchestrates them. [ADR-0007](../docs/adr/0007-dbt-core-transformation-layer.md) records
the decisions. Phase A checks run only against synthetic local DuckDB fixtures.
They do not enable DuckDB production writes under ADR-0004.

## Local checks

Use Python 3.12. From the repository root, install both pre-generated hash locks
(the Trino adapter is required even for offline `parse`; no lock regeneration):

```bash
python3.12 -m venv .venv-dbt
.venv-dbt/bin/python -m pip install --require-hashes --no-deps -r requirements-dbt-ci.txt -r images/dbt/requirements.txt
DBT_BIN=.venv-dbt/bin/dbt make dbt-check
cd dbt
DBT_SEND_ANONYMOUS_USAGE_STATS=False ../.venv-dbt/bin/dbt docs generate --target ci
```

Dependency installation needs package access or a populated cache. After installation,
the check requires no network: no dbt packages/extensions or live services are used.
Anonymous usage statistics are disabled in project flags, the checker and runtime.
Open `target/index.html` with dbt docs tooling. Outputs and local databases are ignored.
`DBT_BIN` is a single executable path/name, default `dbt`.

## Layers and metrics

- `source('lake', 'orders')`: `iceberg.lake.orders` on Trino; on CI only, a typed
  synthetic seed in local `fixtures`. No `lake.customers` or PII customer attributes.
- `silver_shop.orders`: full table rebuild (D-DBT-7), typed columns, trimmed lower-case
  status, latest `updated_at` per `order_id`. Ties use descending customer ID, amount
  and normalized status, nulls last. Full scans trade efficiency for portability.
- `gold_shop.daily_revenue`: latest order states by **last update date**, since no
  purchase timestamp exists. `order_count` includes every status;
  `completed_order_count` and `completed_revenue` include only completed orders.
  Pending/cancelled contribute zero revenue. This is not historical booked sales:
  updates can move an order between dates. Revenue uses decimal amounts.
- Readers (D-DBT-17): `analysts` (and the `engineers`/`admins` that include them) may
  SELECT both tables; neither carries customer attributes. Only `transformers` write them.

Custom schemas are used verbatim, without a target prefix. Runtime seeds and the
expected-value CI test are disabled on Trino. The CI fixture includes repeated order
updates, mixed-case/space-padded statuses, and completed/pending/cancelled orders.

## Publication gate

Always use `dbt build`. Critical uniqueness, not-null, accepted-status and non-negative
amount/revenue tests use severity `error`. Advisory tests may explicitly use `warn`.
The checker runs `deps` (no packages), a positive build including exact Gold assertions,
an isolated negative build, then offline `parse --target trino` using a dummy JWT.
It requires the invalid-status test to fail and Gold to be **skipped**, not merely a
nonzero exit. Audit assertions compare every node against the result artifact in both
builds, including failed tests and skipped Gold; a repeat build must preserve earlier
rows. A copied database with a broken audit column proves that an INSERT error retains
the original test failure (`target/gate-audit-failure/run_results.json`). Evidence stays
in `target/run_results.json`,
`target/gate-negative/run_results.json`, and `target/parse-trino/manifest.json`, with
per-command logs alongside them. The positive database is preserved for docs generation.

To reproduce the failure manually (after seeding/building the valid case):

```bash
DBT_CI_PATH=target/manual-negative.duckdb ../.venv-dbt/bin/dbt build --target ci --target-path target/manual-negative --vars '{"gate_negative": true}'
```

The negative switch affects only CI source selection. No live token is needed for
local CI. The checked-in Trino profile reads host/port/scheme/user from `DBT_TRINO_*`
and its token from `DBT_ENV_SECRET_TRINO_JWT` (required, no credential default).
The default endpoint is `https://trino.analytics.svc.cluster.local:8443`, catalog
`iceberg`. Phase B token delivery and CA trust are configured by the DAG below.
Parsing proves neither SQL execution nor authenticated connectivity.

`dbt build` skips downstream execution on upstream test failure; it does not roll
back a model that failed its own tests or provide atomic candidate publication.
An existing Gold table remains when skipped. OD-TR-6 publication isolation is separate.

### Gold model contract (#91)

`daily_revenue` has `config: contract: enforced: true` and a `data_type` per column in
`models/schema.yml` (`date`, `bigint`, `bigint`, `decimal(18,2)`), mirrored by
[`contracts/gold_shop.daily_revenue.json`](../contracts/gold_shop.daily_revenue.json);
`scripts/ci/check-data-contracts.py` fails if the two differ or the contract is not enforced.
`dbt build` compares the model SQL's columns and types with the contract before it creates
the table, so a removed, renamed or retyped column errors Gold and skips its tests.
`completed_order_count` is cast to `bigint` because DuckDB returns HUGEINT for
`sum(integer)`; on Trino the cast is a no-op. The checker proves the rejection with two
builds on an isolated project copy (`target/gate-contract-removed-column`,
`target/gate-contract-retyped-column`): each must exit 1 with a contract error, Silver
built and no `gold_shop.daily_revenue` table. This is offline DuckDB evidence only; the
live Trino path uses the pinned `beluga-dbt` image, which carries the contract only after
an owner-approved image rebuild and digest bump. With the contract enforced, dbt-trino
builds Gold as a typed `CREATE TABLE` plus `INSERT` on the `__dbt_tmp` relation instead of
one CTAS (the default `on_table_exists=rename` still swaps the live table only after
success), a different Iceberg write pattern from D-DBT-7 that is unproven live. On Trino
the contract check compares base type names only, so a DECIMAL precision or scale change
is caught by `check-data-contracts.py` in CI, not by dbt-trino at runtime. A schema change to Gold therefore needs
the SQL, `schema.yml`, the contract (major version for a breaking change) and the registry
changed together.

## Exposures (#95)

`models/exposures.yml` declares only consumers that exist in this repository. There is one:
the Superset dashboard "Beluga Overview", whose "Orders by Status" chart reads the source
`lake.orders`. No dashboard or application reads `silver_shop.orders` or
`gold_shop.daily_revenue`; the maintenance DAG, OPA grants, the data contract and the tests
are not declared as exposures. `scripts/ci/check-data-standards.py` (`make validate`) fails
if a `depends_on` entry is not a literal `ref()`/`source()` of an existing model or source.
It does not check the dashboard definition itself against the exposure.

## Queryable run audit (D-DBT-16)

Every `dbt build` with node results appends one row per model/test/CI seed, including
failed and skipped results, to `gold_shop.dbt_run_audit`. Four `on-run-end` SQL hooks
create the schema/table if missing, issue one multi-row INSERT, then delete rows older than 90 days. The table is
outside the model graph, so model rebuilds leave previous invocations intact. Empty
results emit no SQL. Hook SQL errors are reported alongside original node failures;
`run_results.json` retains both. A successful build fails if its audit write fails.
Startup/parse errors or process termination before the hook cannot be recorded.

The Docker image exposes its build-time `VCS_REF` as `BELUGA_DBT_GIT_SHA` (default
`unknown` locally); both image workflow jobs pass `github.sha`. Airflow templates
`{{ run_id }}` into `BELUGA_ORCHESTRATOR_RUN_ID` (default `manual`). Local overrides:

```bash
BELUGA_DBT_GIT_SHA="$(git rev-parse HEAD)" BELUGA_ORCHESTRATOR_RUN_ID=manual_check \
  ../.venv-dbt/bin/dbt build --target ci
```

As `svc-dbt`, use the existing Gold SELECT grant on Trino:

```sql
select invocation_id, run_started_at, dbt_version, target_name, target_engine,
       project_git_revision, orchestrator_run_id, node_unique_id, resource_type,
       materialization, "relation", status, execution_time, rows_affected, failures, message
from iceberg.gold_shop.dbt_run_audit
where orchestrator_run_id = 'manual_check'
order by run_started_at, node_unique_id;
```

On DuckDB, omit the `iceberg.` catalog prefix. `run_started_at` is UTC in
`timestamp(6)` without a zone. Tests have null relation/materialization; skipped
models retain the intended relation. Unknown/negative affected row counts are null.
`message` is a maximum 512-character allowlisted status/test-failure summary, never
raw adapter messages or SQL that could carry secrets/data. Use protected dbt logs
for detailed errors. Invocation ID separates repeated builds sharing a run ID;
hook replays can duplicate rows, so this is append-only rather than exactly-once.

No new privileges, bucket or service are required. Source snapshot IDs are absent:
`lake."orders$snapshots"` and other source metadata reads are not authorized. Code/run
provenance does not prove a reproducible input snapshot. Any snapshot grant or
upstream snapshot contract needs a separate review (ADR-0007 D-DBT-16).
### Retention: 90 days (#18)

The last hook deletes rows whose `run_started_at` is earlier than this build's start (UTC) minus 90 days
(a row exactly 90 days old stays). The number is defined once, in `dbt_run_audit_retention_days()`, and
declared as `P90D` in `policies/data-standards.yaml`; `make validate` fails if they differ or the macro does
not return a positive integer literal. A failing delete is one more operation error, like the other audit
hooks: node results and this run's audit rows are unchanged, and the build exits non-zero. The maintenance
DAG runs `optimize` and `expire_snapshots(7d)` on the table. **The deletion is irreversible once the older
snapshots are expired (7 days).** Evidence is static and DuckDB only; the Trino delete has not been run.
The maintenance DAG and grant take effect through GitOps, and the pinned image contains all four audit
hooks: once it is synced, builds delete rows older than 90 days. The live audit assertion has not been run
with this image.

## Phase B run (live cluster only)

`dbt_shop_medallion` runs daily, unpaused on creation (D-DBT-18), with one active run and two task
retries 10 minutes apart (D-DBT-19). Its KubernetesPodOperator creates a pod in `analytics`, fetches a
client-credentials token over the in-cluster Keycloak endpoint, then replaces Python
with `dbt build --target trino --project-dir /opt/beluga/dbt`. The image is the
published sha-13e903e7c30c0454fae3c79b0147cf9be5818a8f tag pinned to index digest
sha256:2edfb18da46bc28fa7c0a205c0904ff941e4b1f51ba1275e434a00912ccf0b29.

Prerequisites: the identity lane deploys client `dbt`, its `trino` audience and
`preferred_username=svc-dbt` claims, LDAP user `svc-dbt` in `transformers`, and
`analytics/keycloak-dbt-client-secret` key `dbt`. The policy lane grants only the
reviewed output operations and SELECT on `iceberg.lake.orders`. The existing CA
sync must create `analytics/beluga-internal-ca` key `ca.crt`. The pod mounts it
read-only. Rebuild the dbt image with this project/profile, then update the DAG to
pass `DBT_TRINO_CERT=/etc/internal-ca/ca.crt` alongside `REQUESTS_CA_BUNDLE` and
`SSL_CERT_FILE`. dbt-trino passes `cert` directly as its TLS verification setting;
`REQUESTS_CA_BUNDLE` alone did not enable verification. The project enables
`require_certificate_validation`; `cert` defaults to boolean `true` (system trust)
and accepts a CA bundle path via `DBT_TRINO_CERT`. Never set it to `false`.
The DAG passes `DBT_TRINO_CERT=/etc/internal-ca/ca.crt` with the image built from that profile. Token acquisition uses internal HTTP as designed;
the Trino data connection uses internal HTTPS 8443. Tokens/secrets are never logged.
A fresh token is obtained per run; refresh during a run is not implemented, so
its configured lifetime must cover the build (task timeout: 30 minutes).

After the orchestrator deploys the combined change through GitOps, explicitly
restart `deployment/airflow-webserver` in `orchestration`: ConfigMap subPath files
do not update in existing pods. Check `airflow dags list-import-errors` before use.
The Kubernetes provider is installed without a version pin at Airflow startup;
validate actual provider parsing on the deployed Airflow 3.4.0 runtime.

To verify, isolate the kubeconfig and trigger a run (the unpause line is only needed where the
DAG was registered before D-DBT-18), or pass a scheduled run's ID:

```bash
kubectl --kubeconfig .kube/config config view --minify --flatten > /tmp/beluga-kubeconfig.yaml
export KUBECONFIG=/tmp/beluga-kubeconfig.yaml
kubectl -n orchestration exec deployment/airflow-webserver -c airflow -- airflow dags unpause dbt_shop_medallion
export DBT_RUN_ID="manual__dbt_check_$(date -u +%Y%m%dT%H%M%SZ)"
kubectl -n orchestration exec deployment/airflow-webserver -c airflow -- airflow dags trigger dbt_shop_medallion --run-id "$DBT_RUN_ID"
bash tests/27-dbt-medallion.sh
```

The live-only test requires `DBT_RUN_ID` (also when using `tests/run-all.sh`), waits
up to 15 minutes for that exact run to succeed, and queries the HTTPS gateway as
`svc-dbt`: both output tables must be readable, Gold must contain rows, and
`lake.customers` must return `PERMISSION_DENIED`. Audit rows for `DBT_RUN_ID` must
include the successful Gold model and passing tests, all with the git SHA derived
from the DAG's pinned image tag. It uses `BASE_DOMAIN` (default
`local.beluga.internal`) and an isolated copy of `KUBECONFIG` (default `.kube/config`).
A shorter verification wait does not change the task timeout; rerun the test if the
build is still running. Logs remain in Airflow; completed task pods are deleted.
This verifies a real build/data path and PII denial only when actually run; offline
checks do not establish live identity, policies, network reachability or S3 writes.
Repeat runs, failure gating on live Iceberg and OpenMetadata/lineage ingestion
remain integration follow-ups. Run metadata is queryable through the audit table
after the image rebuild and pin update; live evidence is still required. Evaluate
candidate isolation and incremental MERGE separately; issue #70 remains pending.

## 한국어 안내

Exposure(#95): `models/exposures.yml`에는 이 저장소에 실제로 있는 소비자만 선언한다. 현재는
Superset 대시보드 "Beluga Overview" 하나이며 "Orders by Status" 차트가 source `lake.orders`를
읽는다. `silver_shop.orders`나 `gold_shop.daily_revenue`를 읽는 대시보드·애플리케이션은 없고,
유지보수 DAG·OPA 권한·데이터 계약·테스트는 exposure로 선언하지 않는다. `depends_on` 항목이
존재하는 model/source의 리터럴 `ref()`/`source()`가 아니면 `make validate`의
`scripts/ci/check-data-standards.py`가 실패한다. 대시보드 정의 자체와의 일치는 검사하지 않는다.

Phase A는 합성 DuckDB fixture만 사용한다. 위 두 해시 requirements를 설치한 뒤
루트에서 `DBT_BIN=.venv-dbt/bin/dbt make dbt-check`를 실행한다. 정상 빌드·잘못된
status 실패·Gold `skipped`·성공/실패 실행 감사·재실행 시 이전 행 보존·오프라인 Trino 파싱을
확인하며 실제 서비스에는 연결하지 않는다.
Silver는 주문별 최신 상태, Gold는 최신 수정일 기준 완료 주문 매출이다. 두 테이블은 고객 속성이 없어
`analysts`(이를 포함하는 `engineers`·`admins`)가 조회할 수 있고, 쓰기는 `transformers`만 한다(D-DBT-17). 전체 table
재생성으로 시작하며 구매일 매출 이력은 제공하지 않는다. `dbt build`의 하위 실행 차단은
원자적 게시나 롤백이 아니다. Phase B 실행 절차는 위와 같다. 실제 클러스터 검증과 계보 연동은 별도 증거가 필요하다.

실행 이력은 `gold_shop.dbt_run_audit`에서 run ID·invocation ID로 조회한다. 이미지 SHA와
Airflow run ID를 보존하며 원천 snapshot ID는 권한 부족으로 기록하지 않는다(D-DBT-16).

보존 90일(#18): 마지막 `on-run-end` 훅이 `run_started_at`이 이번 빌드 시작(UTC)에서 90일을 뺀 값보다 이른 행을
삭제한다(정확히 90일 된 행은 남는다). 숫자는 `dbt_run_audit_retention_days()` 한 곳에서 정의하고
`policies/data-standards.yaml`에 `P90D`로 선언하며, 둘이 다르거나 매크로가 양의 정수 리터럴을 돌려주지 않으면
`make validate`가 실패한다. 삭제가 실패하면 다른 감사 훅처럼 operation 오류가 하나 더해질 뿐 노드 결과와 이번 실행의
감사 행은 그대로이고 빌드는 0이 아닌 코드로 끝난다. 유지보수 DAG가 이 테이블에 `optimize`와
`expire_snapshots(7d)`를 실행한다. **이전 스냅샷이 만료되면(7일) 삭제는 되돌릴 수 없다.** 증거는 정적 검사와
DuckDB뿐이며 Trino 삭제는 실행해 보지 않았다. DAG와 권한은 GitOps로 반영되고 고정된 이미지는 감사 훅 4개를 모두
담고 있으므로, 동기화 후의 빌드는 90일 넘은 행을 삭제한다. 이 이미지의 라이브 검증은 아직 하지 않았다.
