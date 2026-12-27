# PII / Data Classification Enforcement (Proposal)

English | [한국어](pii-classification-enforcement-ko.md)

Refs issue #8 ("Make PII/data classification enforceable across catalog and query layers").

> **Status: PROPOSAL, partly implemented** (see [Implemented](#implemented-2026-12-01)). The sections below are the
> original proposal; they changed no manifest, script, policy, `VERSIONS.md` or registry value. Repository statements carry a `file:line` read at commit `9f74c2b`. "Live" statements were read
> with read-only `kubectl` on 2026-10-07; anything else about a running system is marked **not verified live**.
> External facts cite `[S#]` (see [Sources](#sources), accessed 2026-10-07); where an upstream page is silent the text
> says **no official recommendation**. Items labelled **Proposed** are not implemented.

## Implemented (2026-12-01)

Follow-up tasks 1, 2, 5 and 7 are done (5 and 7 by D-PII-3, 2026-12-08), and the masking machinery is now tested at the policy-engine level.
Access is **not** widened: analysts remain denied on `lake.customers` (owner decision D3 kept at its
recommendation). The rest of this document is the original proposal, kept as the record.

| Item | Decision | What exists now |
|---|---|---|
| F1 / task 1 | D-PII-1 | `sensitiveColumns` of `lake.customers` and `public.customers` is `[city, email, name]`, equal to the registry's `pii` columns. Recompiling produces no diff in `trino.rego` or `db-roles.sql` (no masked grant exists yet), confirmed by `tests/14`. |
| F1, F2 / task 2 | D-PII-1 | `scripts/ci/check-data-standards.py` cross-checks `policies/resources.yaml` against the registry on every `make validate`: classification must be equal, `sensitiveColumns` must equal the registry's `pii` columns, and a `pii` resource without a registry entry fails. A registry `pii` table without a resource is allowed (it stays default-denied). Self-test fixtures cover each failure. |
| F3 / task 2 | D-PII-1 | The same checker fails when a file under `files/flink-sql/` creates a durable `lakekeeper.*` table but is not a registry schema source. |
| G3 (static) / G4 | D-PII-2 | `tests/test_trino_opa_policy.py` (in `make validate`) runs `opa test` in the chart's own OPA image (1.19.0). On the **deployed** `trino.rego`: analysts are denied on `lake.customers`, engineers and admins are allowed, analysts read `lake.orders`, `lake.events_enriched`, `silver_shop.orders` and `gold_shop.daily_revenue`, a table not declared in `resources.yaml` is denied to every group, and no column mask is emitted. On the compiler's **golden** output (an analyst grant with `columnMask: {email: hash}` and a row filter, pinned byte-for-byte by the compiler test): analysts receive the mask expression and row filter, an engineer with `allowUnmasked` receives neither (even with `analysts` in the token), and a non-sensitive column is not masked. |

| G6 (registry part) / task 5 | D-PII-3 | `steward` is a required table field in `policies/data-standards.yaml` (`metadata.table_required`); a table without it fails `make validate`. D2 was **taken at its recommendation** (operating rule: take the recommended option; not an explicit owner approval). The value is a team identifier like `owner`; every table has `steward: data-platform`, the only team that exists. Nothing is synchronised to OpenMetadata (task 6 remains), so G6 is only partly closed. |
| G7 / task 7 | D-PII-3 | Declared lineage ([`lineage-and-metadata-quality.md`](lineage-and-metadata-quality.md) L1) plus a propagation check in the same checker; exact rule below. The dbt outputs `silver_shop.orders` and `gold_shop.daily_revenue` are registered so the derived datasets are covered. |
| G7 / task 7 (edges) | D-PII-4 | Declared table-level edges must equal the edges derived from the Flink SQL files, the dbt models and the Debezium connector JSON (exact equality; unparsed constructs fail closed); see below for what stays open. |
| G3 (live) / task 3 | D-PII-7 | `tests/49-new-table-default-deny.sh` (opt-in, `NEW_TABLE_DENY=1`; logic in `scripts/ops/new_table_deny_probe.py`). svc-dbt, whose `transformers` schema grant allows CreateTable/Insert/Select/Drop on `silver_shop`, creates a uniquely named table `iceberg.silver_shop.zz_probe_new_table_<epoch>_<hex>`, inserts one row and reads it back (positive control, so a later denial is not a missing table). `beluga-analyst`, `beluga-engineer` and `beluga-admin` each first read the declared `silver_shop.orders` (proves token, groups claim and query path), then `SELECT` and `count(*)` on the new table must return `PERMISSION_DENIED` whose `Access Denied:` message names that table; a table-not-found, HTTP 401/403, a denial about something else or any row fails. The EXIT trap drops the table as svc-dbt and checks `information_schema` no longer lists it, else prints `MANUAL CLEANUP REQUIRED` with the name. Not asserted: hiding the name from analysts, because `FilterTables` is catalog-wide (D5); the script prints the observation. Opt-in because it writes to the dbt-owned schema and needs it from a dbt run (like tests 33/34), so it is not on the default release path. |

**Mask execution in a real engine (D-PII-8).** `tests/test_trino_mask_e2e.py` (in `make validate`; needs Docker, skips without it outside CI) compiles `tests/fixtures/trino-mask` with the real policy compiler and runs the queries in the chart's Trino and OPA images, with the chart's OPA URIs and a memory catalog named `iceberg`:

- analyst: `hash` returns the upper-case SHA-256 hex of the UTF-8 value (computed independently), `null` returns NULL (string and integer columns), NULL input stays NULL, and predicates see only masked values; engineer: raw values; an undeclared table is denied to both.
- The `hash` expression `to_hex(sha256(cast(col as varbinary)))` runs on Trino 484, so it is unchanged (a concern that Trino cannot cast varchar to varbinary did not reproduce).
- `partial` returned values of 1-2 characters whole (for example a two-syllable name); it now returns `***` for them, counting characters without whitespace, control and format characters, so a padded short value (leading or trailing spaces, no-break or zero-width characters) is masked whole too (D-PII-9; Trino's `trim()` keeps the no-break and zero-width ones). Longer values still reveal their first 2 characters.
- Fail-closed limits: a `hash` or `partial` mask on a column of any type other than unbounded varchar (integer, `varchar(n)`, `char(n)`, `varbinary`, ...) makes **every** query on that table fail for the masked role, including queries that do not select the column (Trino requires the mask to return the column's type). The test asserts `hash` on `varchar(n)` and on integer. `null` worked on every type tried.
- **Gate (D-PII-9).** `scripts/ci/check-data-standards.py` (in `make validate`) rejects such a declaration: `hash` / `partial` are accepted only on a column declared `STRING` in the Flink DDL that builds the Iceberg table. `VARCHAR(n)`, `CHAR(n)`, dbt model columns (their `data_type` is not trusted), PostgreSQL resources and anything unknown are errors, and a mask on an unregistered resource or unknown column is an error for every kind, `null` included. The check is static: it reads the DDL, not the live catalog. The compiler itself still does not know column types.

Evidence grade: container end-to-end with a memory catalog and Trino's file group provider. Not shown: the Iceberg connector, OIDC group claims, or a live cluster. No deployed grant declares a mask (D3).

**Propagation rule (D-PII-3).** Lineage nodes are registry tables and `transport_sources` (Kafka topics, Flink jobs).
Each node is classified, so the rule is checked per edge and therefore holds transitively:

1. A table with any `pii` column must itself be classified `pii`, so a `pii` column cannot hide in an `internal` table.
2. A node with a direct `pii` input must be `pii`, unless it is a **table** with a non-empty `declassified_by` note
   describing the transformation that removed the PII. Transports can never declassify: they carry records unchanged.
3. "Upstream `pii` columns" are the `pii` columns of the nearest input tables (whatever those tables' own classification),
   looking through transports. On **every** derived table, whatever its own classification, a same-named column must be
   `pii`; a declassified table (rule 2 exception) may not contain a same-named column at all.
4. `declassified_by` on a table that is still `pii`, or that has no `pii` input, is stale and fails (like a stale baseline).

Lineage shape: Flink jobs, and tables whose schema source is a Flink SQL file or the dbt properties file, cannot be
`root`. A transport's `name` must appear in its `evidence` file as a whole quoted token or as the whole value of a
`name:`/`topicName:` key (fragments such as `cdc` or `customers` fail). A dbt-registered id must equal
`iceberg.<schema>.<model>`, where the schema is the folder's `+schema` in `dbt/dbt_project.yml`; a model that sets
`config()` in its SQL fails as not determinable. This relies on the project's `generate_schema_name` macro using the
custom schema verbatim (D-DBT-1).

Independent review of the first D-PII-3 revision found that rules 1 and 3 were missing: an `internal` `lake.orders` with a
`pii` `customer_id` let `silver_shop.orders.customer_id` (analyst-readable) stay `internal`. That case is now a
self-test fixture and fails on both rules.

Fail-closed limits: names are the only column-lineage signal, so a renamed pass-through (for example `email AS contact`)
is **not** detected by `check-data-standards.py`, which does not read the static column-lineage report of #88 ([`column-lineage.md`](column-lineage.md)). A separate gate, `scripts/ci/check-column-lineage-sensitivity.py` (in `make validate`), does read that report: it fails when a `pii` source column flows into a downstream column declared `internal` or undeclared, when a source column has no classification, or on any unresolved (unknown) edge that lacks a reviewed allowlist entry in `policies/column-lineage-sources.yaml` (fail closed: the report blanks the sources of unknown outputs, so a pii column could hide there; stale allowlist entries and allowlisted edges into sensitive tables also fail). It also fails on a stale or empty report. It covers only the SQL the extractor supports (supported syntax; no Trino view exists in the current report) and matches registry names exactly; dbt models and unsupported SQL are not in the report, so a reviewer must still check the note against the transformation there.
D-PII-4 narrows the edge limit: for every Flink job, Flink- or dbt-built table and Debezium CDC topic, declared edges
must equal the edges derived from `files/flink-sql/*.sql` (`INSERT ... SELECT`), the dbt models (`ref()`, `source()`, raw
relations) and the Debezium connector JSON in `templates/*.yaml` (`table.include.list`). A defined list of constructs
fails closed (hints, comma joins, `TABLE` queries, nested or quoted CTEs, CTAS, Jinja other than literal
`ref()`/`source()`/`dbt.type_*()`, a Jinja delimiter inside a quoted string or elsewhere inside a tag, macro-path blocks
other than the seven allowed macros, a body of an allowed macro other than its reviewed (hash-pinned) body or holding a
relation construct, a seed that builds in production without being a registered root, a singular test with Jinja other
than `ref()`/`source()`/a reviewed `config()` or with `store_failures`, unreviewed `dbt_project.yml`
keys, packages, hooks, Python models, snapshots, Debezium keys outside an allowlist or another source database, connector
configs or Strimzi connector/mirror resources (block, JSON, flow, quoted or `!!str` `kind`) outside the parsed files, ...);
the exact list is in
[`lineage-and-metadata-quality.md`](lineage-and-metadata-quality.md), L1b. So a table-level edge the scanned sources show
can no longer be left out: a silver model joining `lake.customers` fails as a missing edge, then as rule 2 once declared.
Still open: roots are declared-only (PostgreSQL tables and the application-produced `events.clickstream`); the check is
table-level, so a column-level injection inside a declared edge is caught only by name (rule 3) and the renamed-column
limit above stays open; writers outside the scanned sources are out of scope (SQL in Airflow DAGs, Flink jar jobs,
ad-hoc Trino writes from any client), so an edge they create is caught neither as a missing edge nor by rule 2; the
allowed dbt macro bodies (including the audit hooks and `generate_schema_name`) are pinned to their reviewed text and
scanned for relation constructs (D-PII-6), not interpreted, so what a reviewed body does rests on the review that set
its hash (a relation assembled from fragments without a dot or keyword is rejected only by the pin); production seeds
are resolved from `dbt_project.yml` only, assuming the production target is not named `ci`; and obfuscation is not
detected where text is assembled later (render-time Helm expressions, YAML escapes, complex keys, block scalars and
anchors/aliases).
Real registry: `lake.customers` is `pii` (from `public.customers` through `cdc.shop.public.customers` and Flink job
`cdc_customers`), and `silver_shop.orders`/`gold_shop.daily_revenue` derive from `lake.orders` (`internal`), so no
`declassified_by` is needed or present. The D-DBT-17 note in `resources.yaml` agrees: silver keeps only the opaque
`customer_id`, which is `internal` in every customers table.

Evidence grade: static and policy-engine (OPA) evaluation; masks are also executed in containers (D-PII-8). Not shown: masking through a live Trino
query, which needs a masked grant (D3) and is out of scope until an owner approves one. Live test 07
still asserts the analyst denial on `lake.customers`. The new-table claim has a live test (D-PII-7,
`tests/49`, opt-in because it writes a scratch table); when it was added, only its structure was checked
(`tests/test_new_table_default_deny.py`, matrix gate), which proves nothing about a running cluster.
**Live result (2026-12-20 22:39Z, Vagrant lab, this change uncommitted on top of main 1205f03c):** `NEW_TABLE_DENY=1 tests/49` rc=0. svc-dbt created,
filled and read back `iceberg.silver_shop.zz_probe_new_table_1797806394_18ea0cb9`; `beluga-analyst`, `beluga-engineer` and
`beluga-admin` each read the declared `silver_shop.orders` and were denied `SELECT` and `count(*)` on the new table with
`PERMISSION_DENIED` naming it; the table was dropped and `information_schema` no longer listed it. As expected from D5, the
name was visible to the analyst in `information_schema` (not asserted). Known narrow gap: a TERM/INT that lands after the
CREATE request is sent but before Trino commits it can let the trap's drop run first and the table appear afterwards; check
for `zz_probe_new_table_*` in `silver_shop` after an interrupted run.

Related: [`medallion-architecture.md`](medallion-architecture.md) section 5.3 (classification propagation),
[`data-lifecycle-policy.md`](data-lifecycle-policy.md) (retention hook; section 2.6 catalog metadata), [`data-standards.md`](data-standards.md), [`lineage-and-metadata-quality.md`](lineage-and-metadata-quality.md),
[`data-contract-standard.md`](data-contract-standard.md).

## 1. Purpose and issue mapping

Issue #8 asks for a declarative classification model that drives enforcement consistently across query, catalog and
storage layers. This document records, from code read, **which layers enforce `pii` today and which do not**, and
proposes the smallest additions that close the acceptance-criteria gaps without widening any access.

| Issue #8 acceptance criterion | Section |
|---|---|
| PII classification is represented declaratively | 2.1, 3 (G1, G2) |
| Analyst access to sensitive data cannot be reintroduced by a new table without an explicit policy | 2.2, 3 (G3), 4.2 |
| Masked access is demonstrated for at least one sensitive column | 2.3, 3 (G4), 4.3 |
| Classification and ownership visible in the catalog when OpenMetadata is enabled | 2.6, 3 (G6), 4.5 |
| Regression tests cover source and derived datasets | 2.7, 5 |

The issue's evidence line (`REVOKE SELECT ON TABLE customers FROM beluga_analyst`) is **out of date**: the generated body of
[`db-roles.sql`](../gitops/charts/beluga-data/files/db-roles.sql) (lines 8-42) now contains only explicit `GRANT`s (no `REVOKE`);
`beluga_analyst` no longer appears in the file (the legacy cleanup block that named it was removed in #558).

## 2. Current state (verified)

### 2.1 Where classification is declared

| Source | What it says | Evidence |
|---|---|---|
| `policies/data-standards.yaml` | Allowed values `[internal, pii]`; every table and column must carry `classification`. `customers` (PG and Iceberg): table `pii`; columns `name`, `email`, `city` = `pii`, `customer_id`, `created_at` = `internal` | `policies/data-standards.yaml:26-28`, `:34-48`, `:66-80` |
| `policies/resources.yaml` | Per-resource `classification`; `lake.customers` and `public.customers` are `pii` with `sensitiveColumns: [email]` and a single grant to `engineers` with `allowUnmasked: true` | `policies/resources.yaml:16-22`, `:33-40` |
| Policy compiler schema (`manager/`, formerly the sibling repo `beluga-manager`; commit `f9c4e38` is from its pre-import history) | Accepts `public \| internal \| pii`; a `pii` resource must declare `sensitiveColumns` (`PII_NO_SENSITIVE_COLUMNS`) and any `select` grant without masking needs `allowUnmasked: true` (`PII_UNMASKED`) | `packages/policy-compiler/src/schema.ts:18`, `validate.ts:233`, `validate.ts:285-296` |

Findings:

- **F1 (drift risk).** The two declarations disagree on which columns are PII: the registry marks `name`, `email`, `city`; the
  enforcement policy lists only `email`. The compiler requires masking only for `sensitiveColumns`, so a future masked grant
  written against today's `resources.yaml` would leave `name` and `city` unmasked.
- **F2.** Allowed values differ: the registry validator accepts `internal`/`pii` only (`policies/data-standards.yaml:28`), the compiler
  also accepts `public`. Nothing cross-checks the two files: `scripts/ci/check-data-standards.py` has no reference to
  `resources.yaml` (grep on the file, no match).
- **F3.** The registry covers five tables from an explicit list of DDL files (`policies/data-standards.yaml:8-16`). A new DDL file that is
  not added to `schema_sources` is not seen by the checker (`docs/data-standards.md` states the scope is the five representative tables).

### 2.2 Query layer: Trino + OPA (table-level, default deny)

- `default allow := false` ([`trino.rego:6`](../gitops/charts/beluga-platform/files/opa/trino.rego#L6)). `SelectFromColumns` on
  `iceberg.lake.customers` is allowed only for groups `admins`/`engineers` (`trino.rego:31-39`). `lake.orders` and
  `lake.events_enriched` also allow `analysts` (`:51-59`, `:101-109`). A table with no rule gets no data-access allow for anybody (rule text read; a
  live test for a brand-new Iceberg table was **not found** in `tests/` when this was written; D-PII-7 added `tests/49`).
- Catalog browsing is catalog-wide, not per table: `FilterTables`, `FilterColumns`, `ShowColumns`, `ShowCreateTable` are allowed for `analysts` on
  every table of catalog `iceberg` (`trino.rego:174-196`, `:206-220`). Analysts can therefore see table and column **names** (not values), including
  `email` of `lake.customers`. Whether that is acceptable is an owner decision (D5).
- Live regression: `tests/07-trino-authz-live.sh:112-119` asserts that an analyst `SELECT` on `iceberg.lake.customers` is denied.

### 2.3 Query layer: masking is wired but empty

- Trino is configured with `opa.policy.column-masking-uri` and `opa.policy.row-filters-uri`
  ([`06-trino.yaml:165-166`](../gitops/charts/beluga-data/templates/06-trino.yaml#L165)). Trino documents that without these URIs no masking or
  filtering applies; behaviour for an undefined OPA rule is **not documented on that page** [S1].
- `trino.rego` contains **no** `columnMask` or `rowFilters` rule (file read; live: the deployed `opa-policies` ConfigMap `trino.rego` contains neither string, checked 2026-10-07). The spec
  already records this ([`2026-08-09-beluga-data-platform-design.md:395`](superpowers/specs/2026-08-09-beluga-data-platform-design.md)).
- The compiler can emit masks (`hash`, `partial`, `null`) from `columnMask:` in a grant (`manager/packages/policy-compiler/src/compiler/rego.ts:6-10`, `:171-186`),
  but no grant in `policies/resources.yaml` declares one. **Conclusion: no column is masked anywhere today; PII protection is "deny the table".**

### 2.4 Storage/catalog layer: Lakekeeper + OpenFGA

- Lakekeeper runs with `LAKEKEEPER__AUTHZ_BACKEND=openfga` (live, `lakehouse/lakekeeper`; chart `04-lakekeeper.yaml:49-52`).
- The only seeded assignments are warehouse-level `describe/select/create/modify` for two **service accounts** (`service-account-trino`, `service-account-flink`)
  ([`12-lakekeeper-bootstrap.yaml:158-170`](../gitops/charts/beluga-data/templates/12-lakekeeper-bootstrap.yaml#L158)). No human principal and no classification input exists.
- Lakekeeper documents authorization on server, project, warehouse, namespace, table, view and role objects with top-down inheritance, and does not mention column- or row-level control [S2].
  So Lakekeeper can isolate **tables or namespaces**, never columns.
- Consequence: Trino's own identity can read every Iceberg table; the human-facing control is Trino OPA alone. Any future engine that reads Iceberg or object storage directly (for example the DuckDB path, issues #61-#65) would bypass Trino OPA, and therefore any column mask.

### 2.5 Source database and stream

- PostgreSQL: table-level `GRANT` only; `public.customers` is granted to `engineers` only (`db-roles.sql:35-41`); no column privileges or masking. `tests/06-authz-defaults.sh:26-35` asserts a new table is not selectable by `analysts` (default deny, PostgreSQL only).
- Kafka: the Debezium topic `cdc.shop.public.customers` carries the PII columns unmasked (`flink-sql/cdc_customers.sql:26-32`, source table definition). **Live 2026-10-07:** the Kafka listener is `plain` 9092 and `spec.kafka.authorization` is empty; the chart options `strimzi.opaAuthorizer` and `strimzi.aclAuthorizer` default to `false`
  (`values.yaml:37`, `:48`; `03-strimzi-kafka.yaml:44-54`). `kafka.rego` is `default allow = true` with analyst-only deny rules (`kafka.rego:15`, `:26-29`). Classification therefore does not reach the stream layer.

### 2.6 Catalog/governance layer: OpenMetadata

- Optional and gated: `openmetadata.enabled: false` by default ([`values.yaml:58-59`](../gitops/charts/beluga-data/values.yaml#L58)); the template deploys server, OpenSearch and an OIDC login
  with `DefaultAuthorizer` and admin principal `admin` (`11-openmetadata.yaml:1`, `:179-205`). **Live:** the `governance` namespace runs `openmetadata` and `opensearch` (1.13.3, pre-refresh observation; pin is now 2.1.1/3.10.1 and not re-observed).
- No repository artifact pushes classification, owner or tags to OpenMetadata (grep: only chart template, docs and version pins mention it; no script or job). `docs/data-standards.md` lists OpenMetadata integration as out of scope. What the live catalog contains was **not verified live** (no API token used).
- Upstream: OpenMetadata documents auto-classification (`PII.Sensitive`, `PII.NonSensitive`) via a column-name scanner and, optionally, entity recognition over **sample data** [S3]. Its Trino connector page lists `Owners` and `Tags` as unsupported features [S4], so owners/tags are not read from Trino and must come from another path.

### 2.7 Existing tests

Static: `tests/14-policy-compiler-seam.sh` (Rego and `db-roles.sql` regenerate with zero diff; tamper self-test), `make validate` (data-standards check).
Live: `tests/06`, `tests/07` (above). **Not covered:** a new Iceberg table, a masked grant, a derived table, OpenMetadata labels.

## 3. Gaps vs the acceptance criteria

| ID | Gap | Criterion |
|---|---|---|
| G1 | Two classification sources (registry and `resources.yaml`) with different PII column sets and value sets, no cross-check (F1, F2) | declarative |
| G2 | Table-level `classification` does not drive grants; grants are hand-written per resource | declarative |
| G3 | No static or live test that a new Iceberg table (or a new DDL file outside `schema_sources`) is denied to analysts until classified and granted (F3) | new table |
| G4 | No masked grant, no `columnMask` rule, no test (2.3) | masked access |
| G5 | Kafka stream and direct-storage readers are outside OPA column control (2.4, 2.5) | consistency |
| G6 | Classification/owner/steward not synchronised to OpenMetadata; no steward field in the registry (only `owner: data-platform`) | catalog visibility |
| G7 | No propagation rule enforced for derived tables (the medallion rule in section 5.3 is prose only) | derived datasets |

## 4. Proposal (Proposed)

Design constraints: **never widen access**; deny by default; a classification can only add restrictions; masking never grants a table the role could not read; PII reaches a role only through an explicit, reviewed grant.

### 4.1 Taxonomy and metadata

Keep `internal | pii` as the supported values (they are what the registry enforces). `public` and a non-PII `confidential` value are **owner decisions** (D1): adding one needs a change in the registry validator and the compiler schema together, never in one. Add `steward` beside `owner` as a required table field (D2); the issue asks for owner/steward and the registry has only `owner`.

### 4.2 One source of truth, cross-checked in CI

- Keep `policies/resources.yaml` as the **enforcement** source and `policies/data-standards.yaml` as the **metadata** source (no third file).
- Proposed static check (extension of the existing checker, no new tool): for every registry table whose `classification` is `pii`, `resources.yaml` must contain the resource with `classification: pii` and `sensitiveColumns` equal to the set of registry columns marked `pii`; every `resources.yaml` resource must have a registry entry; mismatch fails `make validate`. This turns F1 into a failing test.
- Proposed completeness check: every `CREATE TABLE` DDL under `flink-sql/` and the shop schema must be reachable from `schema_sources` (closes F3), so an unregistered table fails CI instead of being invisible.
- Default deny for new datasets: keep `default allow := false`; add no wildcard grant. A new table is unreadable until it has a registry entry (CI) and a resource entry (compiler output). Reviewers must reject a PR that adds a resource grant without a registry classification.

### 4.3 Masked access for analysts (one demonstrator, opt-in)

- Not a default. Today analysts have **no** access to `lake.customers`; masked access is an additional grant, only if the owner approves (D3). If approved, add to `lake.customers` a grant for `analysts` with `privileges: [select]` and `columnMask` for **every** registry-`pii` column (`name`, `email`, `city`), using the compiler's existing mask kinds. Because the compiler only requires masking of `sensitiveColumns`, `sensitiveColumns` must first be extended to `[name, email, city]` (G1).
- Mask kind per column is an owner decision (D4). Judgement, not an upstream recommendation (**no official recommendation** found): `hash` keeps joinability but is a deterministic hash of low-entropy values and can be reversed by dictionary guessing; `null` is the safest default; `partial` (`substr(col,1,2)||'***'`, or `***` when 2 or fewer characters remain without whitespace, control and format characters) still reveals a prefix.
- `engineers` keep `allowUnmasked: true` and the compiler already exempts them from the analyst mask (`rego.ts:104-138`).
- The Trino-only limit (2.4) means a masked grant is **Trino-only**: a table with a masked analyst grant must not be exposed to a human through any engine that cannot apply the mask.

### 4.4 Catalog and storage rules

- No human principal is added to Lakekeeper OpenFGA for `pii` tables. If namespace/table assignments are introduced (medallion Q2), they are compiled from the same `resources.yaml` and grant a table only to roles that already hold the Trino grant.
- Direct-storage readers (DuckDB and similar): may read only tables whose classification is `internal`; `pii` tables are reachable through Trino only (D6).
- Browsing: decide whether `FilterColumns`/`ShowColumns` should be restricted to granted tables for `pii` tables (D5). Restricting needs per-table catalog rules in the compiler and is a larger change than 4.2-4.3.
- Kafka: out of scope here; tracked by the Kafka authorization work. State plainly in the matrix that classification is **not enforced** at the stream layer until an authorizer is enabled.

### 4.5 OpenMetadata visibility

- Source of the labels is the registry (Git), applied to OpenMetadata by a small reconcile job (Proposed, runs only when `openmetadata.enabled`): table tags/classification, column tags and owner/steward. Direction is Git to OpenMetadata only; OpenMetadata edits never relax a classification (no write-back).
- Tag mapping `pii` to OpenMetadata `PII.Sensitive` is an owner decision (D7); `internal` has no built-in OpenMetadata equivalent named on the pages read.
- If auto-classification is used, **disable sample-data ingestion for `pii` tables**: entity recognition processes sample values [S3], which would copy PII into the catalog. Whether sample data is shown to catalog viewers, and how `DefaultAuthorizer` roles restrict it, was **not verified live**.
- Propagation to derived datasets uses the lineage design in [`lineage-and-metadata-quality.md`](lineage-and-metadata-quality.md): a derived table is at least as sensitive as its most sensitive input column unless a documented transformation justifies lowering it (medallion 5.3), enforced as a registry check on declared `derived_from` (see that document).

### 4.6 Retention hook

Each `pii` table's `retention` in the registry is the hook already defined by [`data-lifecycle-policy.md`](data-lifecycle-policy.md); a purge/erasure request (#30) for a `pii` table must include its derived tables, found through the same `derived_from` declarations. No period is set here.

## 5. Verification and test ideas

| Test | Type | Pass condition |
|---|---|---|
| Registry vs `resources.yaml` PII-column equality | static, `make validate` | fails on today's mismatch until `sensitiveColumns` is fixed; passes after |
| Self-test: remove a PII column from `sensitiveColumns` | static negative | checker fails |
| New DDL file not in `schema_sources` | static negative | checker fails |
| New Iceberg table without registry/resource entry | live, extends test 07 | analyst and engineer `SELECT` denied |
| Analyst masked select (only if D3 approved) | live | `email`, `name`, `city` are masked; engineers see raw values; analyst cannot select an unmasked variant (`SELECT` of derived expressions still masked) |
| Derived table from `lake.customers` | static | registry `derived_from` input is `pii` and the derived table is not marked lower |
| Compiled Rego contains `columnMask` for every `pii` column granted to a non-`allowUnmasked` role | static | zero diff against compiler output (existing test 14) |

## Owner decisions remaining

| ID | Decision | Recommendation |
|---|---|---|
| D1 | Add `public` or a non-PII `confidential` value | Not now; keep `internal\|pii` |
| D2 | Add required `steward` field | **Decided 2026-12-08 by recommendation (D-PII-3, not an explicit owner approval):** yes, required; team identifier, currently `data-platform` |
| D3 | Give analysts masked access to `lake.customers` | **Decided 2026-12-01 (owner: recommended option):** keep analysts denied; no masked analyst grant |
| D4 | Mask kind per column | **Decided 2026-12-01 (owner: recommended option):** `null` by default; `hash` only by a separately approved exception (a required join key, or the quality-runner extension approved together with quality D2, section 4.8). An unsalted hash of email is reversible by dictionary guessing |
| D5 | Restrict column/table browsing for `pii` tables | Defer; low risk (names only) |
| D6 | Direct-storage readers limited to `internal` tables | Yes |
| D7 | OpenMetadata tag mapping for `pii` and whether to run auto-classification | Map `pii` to `PII.Sensitive`; run auto-classification only without sample data on `pii` tables |

## Follow-up implementation tasks (ordered)

1. Extend `sensitiveColumns` of both `customers` resources to `[name, email, city]` (and compile). Test: the cross-check in task 2 passes; test 14 zero diff.
2. Add the registry-vs-`resources.yaml` cross-check and the `schema_sources` completeness check to `scripts/ci/check-data-standards.py` with fixtures. Test: negative fixtures fail.
3. **Done (D-PII-7), live PASS 2026-12-20.** Add the new-Iceberg-table denial case to the live suite. Test: `SELECT` denied for analyst, engineer and admin (`tests/49`, `NEW_TABLE_DENY=1`).
4. (If D3 approved) Add the masked analyst grant and the live masked-select test. Test: masked values for analyst, raw for engineer.
5. **Done (D-PII-3).** Add `steward` to the registry and validator. Test: missing steward fails.
6. OpenMetadata reconcile job for tags/owner/steward (only when enabled). Test: labels appear on `customers`; removing a tag in OpenMetadata is restored on the next run.
7. **Done (D-PII-3).** Derived-table check using `derived_from` (see lineage document). Test: derived table of a `pii` input marked `internal` fails.

## Sources

All accessed 2026-10-07.

| ID | Source |
|---|---|
| S1 | Trino 483, OPA access control (column masking and row filters): https://trino.io/docs/483/security/opa-access-control.html |
| S2 | Lakekeeper v0.13.1, Authorization with OpenFGA: https://github.com/lakekeeper/lakekeeper/blob/v0.13.1/docs/docs/authorization-openfga.md |
| S3 | OpenMetadata, Auto Classification: https://docs.open-metadata.org/latest/how-to-guides/data-governance/classification/auto-classification |
| S4 | OpenMetadata, Trino connector: https://docs.open-metadata.org/latest/connectors/database/trino |
