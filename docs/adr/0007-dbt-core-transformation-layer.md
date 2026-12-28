# ADR-0007: dbt Core as the governed SQL transformation layer

English | [한국어](0007-dbt-core-transformation-layer-ko.md)

- Status: Accepted
- Date: 2026-11-10
- Supersedes: —
- Superseded by: —

Decision IDs: D-DBT-1 (namespaces), D-DBT-2 (service identity), D-DBT-3
(authorization), D-DBT-4 (phases), D-DBT-5 (supply chain), D-DBT-6 (build gate),
D-DBT-7 (initial materialization and metrics), D-DBT-8 (Linux hash locks),
D-DBT-9 (service principal and LDAP group), D-DBT-10 (Airflow pod), D-DBT-11 (Trino
OAuth2 validation unchanged), D-DBT-12 (mapper subset match), D-DBT-13 (system
metadata for schema roles), D-DBT-14 (dbt TLS verification), D-DBT-15 (KPO events read), D-DBT-16 (queryable run audit), D-DBT-17 (analyst read access
to the outputs, 2026-11-28), D-DBT-18 (DAG unpaused on creation, 2026-11-28), D-DBT-19 (two task retries, 2026-11-28).
Owner decisions D-DBT-1–6: dasomel, 2026-11-10, issue #95.
Related branches: `feat/95-dbt-core-phase-a`, `feat/95-dbt-phase-b`.

## Context

[Transformation framework](../transformation-and-semantic-layer.md) section 4,
OD-TR-1 and Task 4 propose governed batch Silver/Gold models. Airflow orchestrates,
Trino executes SQL against Iceberg, and dbt Core owns SQL dependencies, tests and docs.
DuckDB exercises synthetic CI fixtures only: this does not authorize production writes
or broaden [ADR-0004](0004-duckdb-complementary-analytics-engine.md)'s read-only
Phase 1 data-plane boundary. Local fixture tables are disposable test outputs.

## Decision

### D-DBT-1: New output namespaces; legacy source unchanged

dbt writes only to `silver_shop` and `gold_shop` in the `iceberg` catalog. The existing
`lake.orders` is the Bronze input for this adoption; `lake` remains untouched.
Names follow `<layer>_<domain>` from [the #70 proposal](../medallion-architecture.md).
Issue #70 remains pending; this does not migrate its legacy tables or implement its
immutable raw Bronze design. CI substitutes synthetic seeds in a local `fixtures`
schema. `generate_schema_name` uses custom schemas verbatim, without target prefixes.
Cost: explicit namespace ownership. Escape hatch: a separately reviewed namespace
migration, never implicit writes into `lake`.

### D-DBT-2: Keycloak service identity (Phase B)

Use a Keycloak client-credentials OAuth2/JWT service identity to authenticate to Trino.
Phase A checks in an environment-driven JWT profile without credentials. It does not
create a client, obtain tokens, or change Trino authentication. Cost: token delivery,
renewal and TLS trust require integration work. Escape hatch: revise this decision
before adopting another authentication mechanism; no shared human/admin credential.

### D-DBT-3: Dedicated least-privilege group (Phase B)

Use a dedicated group, for example `transformers`, with CREATE/INSERT/DROP restricted
to `silver_shop`/`gold_shop` and source SELECT restricted to `lake.orders`.
Do not grant access to PII `lake.customers` or model it. This requires a
policy-compiler schema-level grant extension; no current policy is widened here.
Cost: extend the compiler and prove the exact adapter operation/read permissions in
Phase B, including access to its own output models. Escape hatch: adjust the reviewed
contract if actual table materialization needs additional operations, without blanket
schema/catalog or PII grants.

### D-DBT-4: Two delivery phases

- **Phase A (this change):** dbt project, pinned runtime image recipe and publication
  workflow, DuckDB CI build and negative gate, and offline Trino profile parsing.
  No chart, Airflow DAG, OPA, Keycloak, policy declaration or live cluster change.
- **Phase B (follow-up):** service identity/token delivery and TLS trust, schema-level
  OPA/compiler authorization, Airflow `KubernetesPodOperator` running dbt in namespace
  `analytics`, live colima verification, OpenMetadata/lineage and run metadata.

Cost: Phase A cannot prove Trino/Iceberg behavior or live authorization. Escape hatch:
hold deployment until Phase B evidence exists. No deployed image row is added to
`VERSIONS.md` now: the deployment pin row and its license-change review arrive with
Phase B chart adoption, using the published, attested index digest. Runtime pins live
in `images/dbt/requirements.txt` and the Dockerfile until then; CI pins live in
`requirements-dbt-ci.txt`. Both pre-generated hash locks are preserved.

### D-DBT-5: Core 1.12.x; exclude the dbt v2 distribution

Pin Apache-2.0 dbt Core **1.12.8** (1.12.x) and `dbt-trino` **1.12.0**. DuckDB CI
uses `dbt-duckdb` **1.11.1** with the same Core pin. The image's Python 3.14.10-slim base is pinned to
the amd64/arm64 index digest (#757: raised from 1.12.6 / 1.11.0 / Python 3.12; the image lock is compiled for Python 3.14 and CI keeps 3.12); pip requires hashes. The image runs as UID
10001, disables anonymous usage statistics, and carries OCI source/license labels.
Image publication copies the Flink native runner, digest merge, provenance and SBOM
verification pattern; PR builds do not push, and only main publishes.

dbt v2 is excluded (license research 2026-11-10, sources below):

- **`dbt` 2.x (formerly the Fusion engine, the default v2 install)** is proprietary to
  dbt Labs under the dbt Product Licensing Agreement, not an OSI license, and contains
  components whose source is not public. Its terms forbid blocking user access to dbt
  servers and removing login paths/notices, which conflicts with Beluga's egress
  baseline. Its sdist is a download-at-install shim fetching prebuilt binaries from
  `public.cdn.getdbt.com`, so `pip --require-hashes` cannot verify the installed binary.
- **`dbt-oss` 2.x (formerly dbt Core v2)** is Apache-2.0, but v2's ADBC adapter list
  (Snowflake, Databricks, Redshift, BigQuery, DuckDB; Spark/ClickHouse beta) has no
  Trino, Beluga's execution engine. It also downloads prebuilt binaries from GitHub
  releases at install time and fetches drivers on demand.
- **dbt Core 1.x** stays Apache-2.0 and supported. 1.13 is the last minor with new
  features; security/installation patches continue for an expected 3-5 years with no
  fixed end-of-life date. Future features land in v2 only.

This excludes those distributions, not dependencies whose version number starts with 2.
Cost: no v2-only features; maintain Core/adapter locks. Escape hatch: move to `dbt-oss`
once it supports Trino at GA and its binary and drivers can be hash-pinned and vendored
offline; until then upgrade to Core 1.13 when it ships. The proprietary `dbt` 2.x is out
of scope for Beluga regardless.

Sources: docs.getdbt.com/docs/dbt-licensing, docs.getdbt.com/blog/comparing-dbt-and-dbt-oss,
getdbt.com/licenses-faq, docs.getdbt.com/docs/local/connect-data-platform/about-dbt-connections
(v2), and the PyPI metadata of `dbt` 2.0.11, `dbt-oss` 2.0.11, `dbt-core` 1.12.6 and
`dbt-trino` 1.11.0 (`dbt-core<2.0`; read at the original decision, the #757 pins 1.12.8 / 1.12.0 keep the same range).

### D-DBT-6: `dbt build` gates downstream models

Use `dbt build`, which runs tests after each model and skips downstream Gold models
when an upstream error-severity test fails. Critical tests use `severity: error`;
future advisory tests may use `warn`. `dbt run` followed by `dbt test` is insufficient:
it can execute Gold before checking Silver. CI requires a successful valid-fixture
build, then injects an invalid status, requires exit 1, and reads `run_results.json`
to prove the Silver test failed and `daily_revenue` was skipped. It also checks exact
expected Gold values, offline Trino source/schema resolution and disabled live seeds.

Cost/limit: models are materialized before their own tests. This gate blocks downstream
execution; it is not a transaction or atomic candidate publication/rollback mechanism.
A failing Gold test does not undo its table, and an existing Gold table is not deleted
when skipped. OD-TR-6 candidate isolation/atomic promotion remains unresolved.
Escape hatch: design and prove that publication mechanism separately before claiming
reader isolation. Do not bypass the gate with `dbt run` in the future DAG.

### D-DBT-7: Full tables and explicit latest-state metrics

Initially materialize both models as tables for portable DuckDB/Trino execution and
deterministic full rebuilds, avoiding an unproven cross-adapter incremental merge.
Silver casts the source types, trims/lowercases status, and keeps the latest row per
`order_id` by `updated_at`. Equal timestamps use descending customer ID, amount and
normalized status with nulls last as deterministic tie breakers; identical rows are
equivalent. Cost: full scans and no business ordering for conflicting timestamp ties.
Escape hatch: adopt an authoritative source sequence and incremental MERGE after
Phase B proves retries, backfills, Iceberg writes and required privileges.

Gold groups latest states by the date of `updated_at`, because the source has no
purchase timestamp. `order_count` counts all states; `completed_order_count` counts
only `completed`; `completed_revenue` sums only their amounts (zero otherwise).
These are latest-update-date metrics, not historical booked sales. An order can move
between dates/statuses on rebuild. Cost: no event-time revenue history. Escape hatch:
introduce a governed purchase/event-time source contract before redefining the metric.

### D-DBT-8: Linux-targeted hash locks; dependency gate unchanged

Both locks (`images/dbt/requirements.txt`, `requirements-dbt-ci.txt`) are compiled with
`uv pip compile --exclude-newer <cutoff> --generate-hashes --python-version <3.14 for the image, 3.12 for CI> --python-platform
x86_64-manylinux_2_28`, so they contain no environment markers and pass the existing
`scripts/ci/check-dependency-integrity.py` grammar unchanged. The aarch64 resolution was
checked to be identical, and every pinned version carries the hashes of all its
published files, so arm64 image builds verify too. The CI lock also carries `dbt-trino`
so the offline Trino profile parse runs in CI. Cost: re-check aarch64 parity when
regenerating. Escape hatch: if a future dependency diverges per platform, keep one lock
per platform rather than widening the gate.

### D-DBT-20: no `orjson` in the dbt and Superset locks (#780)

Decided by the owner on 2026-12-27. `orjson` 3.13.0, the latest release, has four open advisories without a fixed
version (GHSA-x24x-6cph-g679 critical, GHSA-gxwc-9pfr-x84p, GHSA-8w9h-qcf8-jg86, GHSA-xx49-6mph-j9xm). Only `trino`
required it. Up to 0.340.0 its client falls back to the standard `json` module when the import fails; 0.341.0 always uses
the standard module and no longer requires `orjson`, so both dbt locks are complete closures: the image build and the dbt CI job run a plain fail-closed
`pip check`, and the image build also fails when `orjson` can be imported. The dbt locks are still compiled with
`--no-emit-package orjson` and installed with `--no-deps`: a dependency that requires `orjson` again is left out of
the lock and fails `pip check`. Cost: JSON parsing is slower in Superset's client. Superset's runtime lock
(`files/pylock/superset.txt`) still holds a `trino` release that requires `orjson`: it is compiled with the same flag,
its install already used `--no-deps`, and that requirement stays unmet.

Escape hatch, once a fixed `orjson` is released. In every re-lock, let the fixed version past the cutoff if it is newer
(`--exclude-newer-package orjson=<date>`, D-UPS-8) and check that the vulnerable 3.13.0 did not come back.

- dbt: nothing requires `orjson` since `trino` 0.341.0. If a dependency requires it again, re-lock both files without
  the flag and remove the `orjson` import check in the Dockerfile, which fails the build when `orjson` is present.
- Superset: drop the flag in `scripts/ci/regenerate-runtime-pylocks.sh`, re-lock, and remove the `orjson` assertion in
  `tests/test_superset_metadata_db.py`. Keep `--no-deps`: D-UPS-8 requires it for that install, independently of `orjson`.

### D-DBT-9: Principal `svc-dbt` and LDAP group `transformers` (Phase B)

Trino's OPA input takes groups from the existing LDAP group provider, looked up by
principal, not from token claims. A Keycloak service-account token's default
`preferred_username` (`service-account-dbt`) has no LDAP entry, so it would carry no
groups and every request would be denied. The confidential client `dbt` (service
account only) therefore emits `preferred_username=svc-dbt` through a hardcoded-claim
mapper (access token and UserInfo) plus an audience mapper adding `trino`; ldapium seeds
a passwordless `svc-dbt` user in LDAP group `transformers`. LDAP stays the single
source of groups. Cost: one seeded LDAP entry per service identity. Escape hatch: if
Trino gains a supported OAuth2 groups claim path, move the group to the token.

### D-DBT-10: Airflow-triggered pod in `analytics`

DAG `dbt_shop_medallion` runs a KubernetesPodOperator in `analytics` with the
digest-pinned `beluga-dbt` image. The pod mints a client-credentials token from the
in-cluster Keycloak URL (issuer stays `https://sso.<baseDomain>/realms/beluga` because
the Keycloak hostname is fixed; verified live), then runs `dbt build --target trino`
over HTTPS 8443, trusting `analytics/beluga-internal-ca`. Cost: the 300 s token must
outlive the build; escape hatch: re-mint per invocation or raise the client's
access-token lifespan when models grow.

### D-DBT-11: Trino OAuth2 validation unchanged

A first draft disabled Trino's UserInfo validation for all callers. Rejected: it would
change browser SSO and every token consumer to save one scope parameter. Live check: a
client-credentials token without `scope=openid` gets HTTP 403 from UserInfo, with
`scope=openid` HTTP 200. The dbt pod requests `scope=openid`; Trino's configuration
stays byte-identical. Cost: none beyond the scope parameter.

### D-DBT-12: Mapper reconcile compares config as a subset

Keycloak 26 adds server-side defaults (e.g. `introspection.token.claim`) to stored
protocol-mapper config, so whole-dict equality made the reconcile Job crash-loop on
colima. Drift and verification both use one `mapper_matches` helper: top-level fields
equal, every declared config key present with the same value, extra server keys allowed.
A missing or different declared key still fails. Cost: server-added keys are not pinned.

### D-DBT-13: System metadata for schema-scoped roles

dbt-trino reads `system.metadata.materialized_views` when listing relations. The fixed
`system` catalog metadata rules (catalog access, `jdbc`/`metadata` schemas only, never
`runtime`) were generated only for catalog-grant roles; schema-grant roles now get the
same rule set. Existing roles' output is unchanged. Cost: fixed metadata visibility per
new role; escape hatch: explicit per-role metadata grants.

### D-DBT-14: Verify Trino TLS in dbt

dbt-trino disables certificate verification unless `cert` is set (it only warns), so the
DAG's `REQUESTS_CA_BUNDLE` had no effect. The project sets
`require_certificate_validation: true`; the trino profile takes `cert` from
`DBT_TRINO_CERT` (default `True`, system trust) and the DAG passes the internal CA path.
Requires an image rebuild and pin bump. Cost: the CA bundle must be mounted; never `false`.

### D-DBT-15: KubernetesPodOperator reads `analytics` events

The cncf.kubernetes provider lists/watches pod events while waiting for the pod; a 403
made Airflow fail the task even though dbt finished `PASS=15` (live, colima). The
existing `analytics` pod-operator Role gains read-only `events` (get/list/watch) only.
Cost: event visibility in `analytics`; escape hatch: drop it if the provider can skip
event reads.

### D-DBT-16: Run audit in the existing Gold schema (append per build, 90-day retention)

Every `dbt build` with node results uses `on-run-end` SQL hooks (three to write the audit, one for retention, below) to create the
Gold schema/table if missing and append **one multi-row INSERT** to
`gold_shop.dbt_run_audit`. Both DuckDB CI and Trino use explicit portable types
(`timestamp(6)` stores UTC without a zone; dbt cross-database string/float/bigint
macros select adapter types). The table is outside model materializations: rebuilds
never replace it. Each invocation appends one row per model, test and CI seed result,
including failures and skipped nodes; tests have null relation/materialization,
while skipped models carry their intended relation. The invocation ID groups rows;
this is append-only, not an exactly-once or tamper-proof ledger. Hook replays can
append duplicates; query by invocation ID and node ID when diagnosing them.

Rows include invocation/start time, Core version, target name/adapter, project git
revision, orchestrator run ID, node ID/type/materialization/relation, status, elapsed
time, available affected rows (unknown/negative becomes null), test failure count,
and a 512-character capped, allowlisted status/failure summary. Arbitrary adapter
messages/SQL are not persisted because they can contain secrets or source data;
protected dbt logs retain detail. The image bakes `VCS_REF` (both PR and publication
jobs pass `github.sha`) into `BELUGA_DBT_GIT_SHA`; local default is `unknown`.
Airflow passes templated `{{ run_id }}` as `BELUGA_ORCHESTRATOR_RUN_ID` (default
`manual`). The Kubernetes provider is installed unpinned at startup; its documented
[`env_vars` template field and nested `V1EnvVar.value` rendering](https://airflow.apache.org/docs/apache-airflow-providers-cncf-kubernetes/stable/_modules/airflow/providers/cncf/kubernetes/operators/pod.html)
support this value, but the deployed provider version still needs runtime verification.
The secret environment entry is unchanged.

Reason: queryable model/test provenance without a new bucket, service or privilege.
The existing `transformers` Gold create/insert/select grants suffice. Hooks run after
ordinary node failures; empty results emit no SQL. Separate SQL hooks use Core's
error handling so an audit storage error is reported alongside original node
failures, which remain in `run_results.json`; audit failure on a successful build
fails the build rather than silently losing evidence. Parse/startup failures and
process termination before `on-run-end` cannot write this trail.

**Retention (#18, owner decision 2026-12-23).** Rows older than 90 days are deleted: a fourth `on-run-end`
hook, after the insert, runs `delete ... where run_started_at < <build start, UTC> - 90 days` as `svc-dbt`,
which already holds `DeleteFromTable` on `gold_shop`; no data privilege is added. The period is defined once
(`dbt_run_audit_retention_days()`), declared as `P90D` under `run_metadata_tables` in
`policies/data-standards.yaml` (the table has no DDL source and is not a lineage node), and the two are
checked to agree. A failing delete is one more operation error with the semantics above; it cannot change
node results or remove this run's rows. The table is now in the maintenance DAG and the `maintainers`
`procedureGrants` (`optimize`, `expire_snapshots`; ADR-0008 D-MAINT-2), so deleted rows leave storage once
older snapshots expire (7 days), after which **the deletion is irreversible**. Cost: growing data between
purges, four statements per build, and a delete only when a build runs. An overlap with `optimize` can make
the purge lose the Iceberg commit (`ICEBERG_COMMIT_ERROR`), so the build exits non-zero and Airflow reruns it
(two retries, 10 minutes apart, D-DBT-19); no recent row is lost. Evidence: static and DuckDB; the Trino
delete is unverified.

Source snapshot ID is deliberately absent: `transformers` can SELECT `lake.orders`, but cannot
SELECT `lake."orders$snapshots"` or other metadata tables. Start time and git SHA
identify code/run provenance, not a reproducible input snapshot.

Escape hatch: retain protected run artifacts/logs for storage failures; to keep rows longer, change the
declared period and the macro together, before the rows age out; and separately authorize a table-scoped
snapshot metadata read (or provide an upstream snapshot contract) before claiming
input-snapshot traceability. The deployment pin is the image built from the change that added
the retention hook; live audit validation is still outstanding.

### D-DBT-17: Analysts read the outputs (2026-11-28)

`analysts` (and the `engineers`/`admins` that include them) may SELECT
`silver_shop.orders` and `gold_shop.daily_revenue` (`policies/resources.yaml`); before,
only `transformers` could read them, so no human or BI client could use Silver/Gold.
Neither table carries customer attributes (Silver keeps the opaque `customer_id`, which
analysts already read in `lake.orders`; Gold is an aggregate). `gold_shop.dbt_run_audit`
stays unreadable to analysts. Superset's shared `trino-svc` connection is an analyst, so
every Superset user who can use that connection reads them too. Silver is not test-gated
for readers: a failed `dbt build` test can leave it updated (D-DBT-6). Cost: two more
readable tables; escape hatch: drop the two resource entries.

### D-DBT-18: DAG unpaused on creation (2026-11-28)

`dbt_shop_medallion` is created unpaused, so the daily (`@daily`, 00:00 UTC) build starts
without a manual unpause; paused on creation, a fresh cluster had no Silver/Gold until an
operator acted (measured 2026-11-28: the schemas did not exist). The prerequisites
(client `dbt`, `svc-dbt`, Secret, CA ConfigMap, policies) are all deployed by GitOps and
bootstrap; without the Secret the run fails rather than doing anything partial. It does
not start together with `iceberg_table_maintenance` (`30 * * * *`, ADR-0008 D-MAINT-7).
`is_paused_upon_creation` applies only when Airflow first registers the DAG; an existing
registration keeps its state. Cost: one daily Trino build. Escape hatch: pause the DAG.

### D-DBT-19: Two task retries (2026-11-28)

On a fresh cluster the first scheduled run can start before Flink has created
`lake.orders`; with no retries that left Silver/Gold empty until the next day. The task
now retries twice, 10 minutes apart. Two, not three: fast-failing attempts start at about
00:00, 00:11 and 00:22, so they finish before `iceberg_table_maintenance` touches the dbt
outputs at :30 (ADR-0008 D-MAINT-7); a third attempt would start around 00:33. Every attempt is a full, idempotent `table`
rebuild (D-DBT-7) with a fresh client-credentials token; `gold_shop.dbt_run_audit` keeps
one invocation per attempt, so a run ID can show failed attempts before the successful
one (tests/27 requires a successful Gold model and passing tests for the run, which still
holds). Cost: a persistent failure is reported at least about 20 minutes later; attempts
that run into the 30-minute `execution_timeout` can take up to about 2 hours and can still
overlap maintenance at :30, which both sides recover from by retrying. Escape hatch: set
`retries` back to 0.

## Alternatives considered

- Direct Airflow SQL scripts: less reusable model/testing/documentation structure.
- Incremental MERGE immediately: retry and adapter/Iceberg semantics lack live evidence.
- DuckDB production transformation: outside ADR-0004 Phase 1 and this offline scope.
- dbt v2 (`dbt` proprietary, `dbt-oss` without Trino): rejected by D-DBT-5.

## Consequences and follow-ups

OD-TR-1 is decided: adopt dbt Core with Trino execution and Airflow orchestration.
Phase A demonstrates local fixture behavior only. Phase B must prove identity, least
privilege (including denied PII/other-schema writes), repeat runs and failure gating
on colima before deployment, then integrate metadata and lineage. Docker image build,
multi-architecture publication/attestations and live operation require online runners.
