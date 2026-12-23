# Data Lineage and Metadata Quality Controls (Proposal)

English | [한국어](lineage-and-metadata-quality-ko.md)

Refs issue #19 ("Establish data lineage and metadata quality controls").

> **Status: PROPOSAL, partly implemented** (see [Implemented](#implemented-2026-12-08-l1-declared-lineage-and-steward-d-pii-3), [L1b](#implemented-2026-12-08-l1b-declared-edges-verified-against-the-sources-d-pii-4) and [task 2](#implemented-2026-12-21-task-2-static-governance-report)).
> The proposal sections changed no manifest, DAG, script, policy or `VERSIONS.md` value. Repository statements carry a `file:line` read at commit `9f74c2b`. "Live" statements were read with
> read-only `kubectl` on 2026-10-07; other runtime facts are marked **not verified live**. External facts cite `[S#]`
> (see [Sources](#sources), accessed 2026-10-07); where upstream is silent the text says **no official recommendation**
> or **not on the page read**. Items labelled **Proposed** are not implemented.

## Implemented (2026-12-08): L1 declared lineage and `steward` (D-PII-3)

Follow-up task 1 is done **except `layer`** (it waits for medallion Q1). The rest of this document is the original
proposal, kept as the record; its "current state" and "five tables" statements describe commit `9f74c2b`.

- [`policies/data-standards.yaml`](../policies/data-standards.yaml) requires `steward` per table (a team identifier;
  `data-platform` today) and declares lineage: each table, and each entry of the new `transport_sources` list (Kafka topics
  `cdc.shop.public.customers`, `cdc.shop.public.orders`, `events.clickstream`; Flink jobs `cdc_customers`, `cdc_orders`,
  `events_sessionization`), carries either `root: <reason>` or `derived_from: [<ids>]`. Roots: the three PostgreSQL tables
  (systems of record) and the clickstream topic (produced by the generator). Flink jobs and Flink- or dbt-built tables cannot be roots. The dbt outputs `silver_shop.orders` and
  `gold_shop.daily_revenue` are registered (columns from `dbt/models/schema.yml`), so the chain
  `public.orders -> cdc.shop.public.orders -> cdc_orders -> lake.orders -> silver_shop.orders -> gold_shop.daily_revenue` is declared.
- `scripts/ci/check-data-standards.py` (`make validate`) fails on a missing `steward`, an undeclared id, a cycle, a node with
  neither `root` nor `derived_from` (or both), a transport whose `name` is not an exact quoted token or `name:`/`topicName:` value in its `evidence` file, a dbt-registered id that is not `iceberg.<+schema>.<model>`, and on the
  PII propagation rule of [`pii-classification-enforcement.md`](pii-classification-enforcement.md) (Implemented section).
  Self-test fixtures cover each case.
- Not done: `layer`, the governance report (task 2, since done: [below](#implemented-2026-12-21-task-2-static-governance-report)), any runtime or OpenMetadata lineage (L2, L3), and any link to the static column-lineage report of #88 ([`column-lineage.md`](column-lineage.md), a first L4 slice for Flink SQL), which the propagation check does not read.
  Evidence grade: static.

## Implemented (2026-12-08): L1b declared edges verified against the sources (D-PII-4)

The D-PII-3 limit "a wrong but existing edge passes" is narrowed to the edges the repository can derive statically.
`derived_edge_errors` in `scripts/ci/check-data-standards.py` (`make validate`) derives edges from three scanned
locations and requires `derived_from` to **equal** them for the covered nodes (a missing edge fails, an extra edge fails):

| Covered node | Scanned path | Derived from |
|---|---|---|
| Flink job `<name>` (every `flink_job` transport) | `gitops/charts/beluga-data/files/flink-sql/<name>.sql` | the relations its `INSERT ... SELECT` statements read: `FROM`/`JOIN` items, subqueries, the window form `TABLE(TUMBLE(TABLE t, ...))`; a Kafka connector table resolves through its `'topic'` to the `kafka_topic` transport, `<catalog>.<db>.<table>` of the file's Iceberg catalog to `iceberg.<db>.<table>` |
| Table whose schema source is a Flink SQL file | same files | the jobs whose file has `INSERT INTO` it |
| dbt model table | `*.sql` and `*.yml` under the model directory of the `dbt_models` schema source (`dbt/models/`), plus `dbt/dbt_project.yml` | literal `ref()` and `source()` (resolved through the properties files, production branch of `target.name == 'ci'` switches; refs in `-- depends_on:` comments count, as in dbt) and raw `schema.table` / `catalog.schema.table` relations |
| `kafka_topic` under a Debezium `topic.prefix` | heredoc JSON bodies in `gitops/charts/beluga-data/templates/*.yaml`, decoded with `json.loads` | `postgres.<schema>.<table>` of its `table.include.list` entry |

Any other node that a derived edge points into must list that edge (extra edges on it stay declared-only).

**Fails closed.** The parser does not accept "everything it does not understand" in general; it rejects the specific
constructs below (each with the file and construct named) and accepts only the listed forms. Constructs that are
neither listed here nor parsed are named under "Remaining limits".

- Flink files: any SQL hint `/*+ ... */` (it can override a table's `'topic'`); any `properties.bootstrap.servers` in the
  SQL (client options must come from the chart's `__KAFKA_CLIENT_OPTIONS__`); statements other than `SET`, `RESET`,
  `CREATE CATALOG`, `CREATE DATABASE`, `CREATE [TEMPORARY] TABLE`, `INSERT` (views, functions, `USE`, statement sets);
  `CREATE TABLE ... AS` (CTAS) and `... LIKE`; a table defined twice, including names that differ only in case or a
  `TEMPORARY` redefinition; a second catalog, or a catalog whose `type`/`catalog-type`/`warehouse` is not
  `iceberg`/`rest`/`lake`; a connector other than `kafka`/`upsert-kafka`, `'topic-pattern'`, or not exactly one `'topic'`;
  a relation that is neither a connector table nor a table of the file's catalog; a Flink SQL file without its
  `flink_job` transport, or the reverse. In `templates/14-flink-jobs.yaml`, every `properties.bootstrap.servers` must be
  `beluga-kafka-kafka-bootstrap[.streaming.svc.cluster.local]:<port>`.
- Flink and dbt queries: any comma at the bracket depth of a `FROM` clause before the clause ends. The clause ends only at
  `WHERE`, `HAVING`, `UNION`, `INTERSECT`, `EXCEPT`, `GROUP BY`, `ORDER BY` (words reserved in both Trino and Flink, and
  not after a `.`), a closing bracket, or the end of the statement; `LIMIT`, `QUALIFY`, `WINDOW`, `MINUS` and other words
  do not end it, so a comma after an alias or column with such a name still fails (and a Flink `WINDOW w1 AS (...), w2`
  clause fails too). The `TABLE` keyword anywhere except inside `FROM TABLE(<window function>(TABLE t, ...))` (`TABLE t`
  is a query that reads `t` without `FROM`). `LATERAL`, `UNNEST`, `VALUES`. `WITH` anywhere but once at the start of the
  query (so CTEs are query-wide and never scoped); a quoted or dotted CTE name; a CTE named like a table it would shadow
  (a Flink connector table, or for dbt any model, source table or registered table name).
- dbt Jinja, lexed left to right the way Jinja lexes it (one lexer for models and macro paths): a `{#` inside an
  expression belongs to the expression, and a tag ends only at a `}}`/`%}` outside quoted strings and brackets, so a
  `'%}'` inside a string cannot end a tag early. Fails: any statement other than
  `{% if target.name == 'ci' %} ... {% endif %}` (with `-`/`+` modifiers) holding no other statement (its content, CI seed
  wiring, is dropped; `else`/`elif`/`raw`/nested tags fail); a Jinja delimiter (`{{`, `}}`, `{%`, `%}`, `{#`, `#}`)
  anywhere inside a tag, including inside a quoted string, or left over in the SQL; an unterminated tag or string; any
  expression other than literal `ref('m')`, `source('s', 't')` and argument-less `dbt.type_*()` (so `var()`, `env_var()`,
  `run_query()`, `adapter.*`, macros and `ref()` keyword arguments fail); a `ref()` to a model that does not exist; a
  one-part raw relation.
- dbt project surfaces:
  - Macro paths: a file may contain only `{% macro <name> %} ... {% endmacro %}` blocks and Jinja comments, and `<name>`
    must be one of the nine macros that exist today (`generate_schema_name` and the eight `dbt_run_audit*`/
    `dbt_audit_literal` macros). Any other top-level block (`materialization`, `test`, `snapshot`, `call`, `set`, `docs`,
    ...), a top-level `{{ ... }}`, a nested or unterminated macro, `{% raw %}`, or a non-`.sql` file fails. This rejects
    overrides of `ref`, `source` and the `dbt.type_*` dispatch implementations (`default__`/`trino__`/`duckdb__type_*`).
    The file is lexed with the same quote- and bracket-aware lexer as the models, and a Jinja delimiter inside a quoted
    string (or anywhere else inside a tag), an unterminated tag or string, or unbalanced brackets fail, so a default
    argument such as `_a='%}{#'` cannot end a `{% macro %}` tag early and open a comment that hides a block placed
    before the next macro.
  - Macro bodies (D-PII-6): each allowed macro's signature and body, with Jinja comments dropped and whitespace
    collapsed, must hash (sha256) to its reviewed value in `DBT_REVIEWED_MACRO_BODIES`, so any edit to a body fails until
    the checker is updated with it. What the reviewed bodies do: `generate_schema_name` returns the custom schema
    verbatim (else `target.schema`); `dbt_run_audit_relation` builds the constant
    `<target.database>.gold_shop.dbt_run_audit` with `api.Relation.create`; the three hook macros create that schema and
    table and insert one row of run metadata per node from `results` (`env_var` values only through
    `dbt_audit_literal`, which emits a quoted literal); `dbt_run_audit_purge` deletes audit rows older than
    `dbt_run_audit_retention_days()` (#18; the only reviewed `delete`, as that macro's whole SQL, on the audit
    relation with that cutoff); none reads another table. Independently of the hash, a body fails on: a
    Jinja statement other than `set`/`if`/`elif`/`else`/`for`/`do` (so `{% call statement() %}` fails); a call outside
    the calls these bodies use today (so `ref`, `source`, `var`, `run_query`, `adapter.*`, `load_relation` and other
    macros fail); a call through a subscript or a parenthesised expression (`adapter['get_relation'](...)`,
    `(adapter.get_relation)(...)`), a string-keyed subscript or the `attr` filter; any reference to `adapter`, `api`,
    `context`, `builtins`, `modules`, `exceptions` or `graph` other than the audit `api.Relation.create`;
    `api.Relation.create` with other arguments; `env_var()` outside `dbt_audit_literal()`; a Jinja string
    holding a dotted identifier fragment or a SQL keyword (`'lake.' ~ 'customers'`); and, in the SQL text outside Jinja,
    a dotted relation, an `insert into`/`create table`/`create schema` whose target is not
    `{{ dbt_run_audit_relation() }}`, or any other reading or DDL/DML keyword. `generate_schema_name` must be defined
    (dbt's builtin prefixes `target.schema`, which the schema rules above do not model) and no macro may be defined twice.
  - Seeds (D-PII-6): every file under `seed-paths` (default `seeds`, non-default paths included) must be a `.csv`
    (a YAML properties file there fails), and a `seeds:` properties block in a model properties file fails, so a seed's
    config comes only from `seeds.<project>` in `dbt_project.yml`, where `alias`, `database` and other keys already fail.
    Each seed's `enabled` and `schema` are resolved as dbt matches the config tree, along the fqn
    `[project, *folders, seed name]` with the deepest match winning, so a key equal to the seed's name under a
    same-name folder applies too (`x` and `+x` on one level fail). The model `+schema` lookup follows the same fqn rule
    (`[project, *folders, model name]`). A seed
    with `enabled: false` or exactly `"{{ target.name == 'ci' }}"` is a CI fixture and builds nothing in production (the
    two seeds today). Every other seed builds `iceberg.<schema>.<seed>`: its schema must be a literal (or the production
    branch of a CI switch), the node must be registered (and so carries a classification), it must declare `root`, and a
    `ref()` to it is a derived edge. Any other `enabled` value fails.
  - Test paths: only singular `.sql` tests outside `tests/generic`, with no `store_failures`. Their Jinja is lexed with
    the same lexer: any statement fails, and the only expressions are literal `ref()`/`source()`/`dbt.type_*()` and
    `config()` with `enabled` (`target.name == 'ci'` or a boolean) and `severity` (`'error'`/`'warn'`), so
    `store_failures`, `schema`, `alias`, `materialized`, hooks, `run_query`, `var` and macros fail. The SQL must be one
    `SELECT`/`WITH` query (dbt runs it as a subquery, so it cannot write), and a DML/DDL word anywhere in it (`insert`,
    `update`, `delete`, `merge`, `create`, `drop`, `alter`, `truncate`, `grant`, `revoke`, `call`, `execute`, `copy`,
    `unload`, outside literals and quoted identifiers) fails too, so `with x as (...) insert into ...` does not pass on
    shape alone. `store_failures` anywhere in a model
    properties file (a generic test `config:`) or in `dbt_project.yml` fails.
  - Any file under the snapshot or analysis paths; `packages.yml`, `dependencies.yml`, `package-lock.yml` or
    `dbt_packages/`.
  - Property YAML (D-PII-6 review): dbt parses property files in every resource path, and dbt-core 1.9+ builds a
    `snapshots:` entry from any of them (a YAML snapshot writes a table). The seed, test, macro, snapshot and analysis
    paths already reject YAML files; every other `.yml`/`.yaml` under the dbt project directory (except
    `dbt_project.yml`, `profiles.yml` and the `target`/`logs` clean targets) may hold only the top-level keys used today,
    `version`, `models` and `sources`. So `snapshots`, `seeds`, `unit_tests`, `exposures`, `semantic_models`,
    `metrics`, `saved_queries`, `groups`, `analyses` and `macros` fail closed, and `model-paths` must be exactly the one
    parsed model directory.
  - Extensions (D-PII-6 review): dbt matches file extensions case-insensitively, while every discovery in this gate
    uses lowercase globs. Any file under the dbt project (outside the `target`/`logs` output directories) whose
    extension case-folds to one dbt parses (`.sql`, `.py`, `.yml`, `.yaml`, `.csv`, `.md`) but is not lowercase fails
    closed (`leak.SQL`, `snap.YML`; none exists today), so "`.yml`/`.yaml`" and "`.sql`" in the rules above cover
    every case. The model path may hold only `.sql`, `.yml`, `.yaml` and `.md` files (a `{% docs %}` block writes
    nothing; `.py` fails as a Python model); any other file there fails. Files dbt ignores by name (`.`, `#`, `~`
    prefixes) are still scanned, which is stricter than dbt. Flink SQL and Debezium templates do not need this rule:
    `14-flink-jobs.yaml` loads exactly `files/flink-sql/<job>.sql` for a fixed job list with `.Files.Get` (exact
    names), and a `connector.class` in any file under `gitops/` other than a parsed `templates/*.yaml` already fails
    (so a `templates/x.YAML` that Helm would render is covered).
  - `dbt_project.yml`: a top-level key other than the fifteen the project uses today (so `dispatch`, `vars`,
    `analysis-paths`, `snapshot-paths`, `docs-paths`, `query-comment`, `on-run-start`, ... fail). Under `models`, `seeds`
    and `data_tests`, only the project's own name, and below it every key must be either an allowed config key with or
    without `+` (models: `materialized`, `schema`, `enabled`; seeds: `enabled`, `schema`, `column_types`; data_tests:
    `severity`) or a folder that exists under the matching paths (so `alias`, `+alias`, `database`, `sql_header` and hooks
    fail). Both `schema` and `+schema` on one folder fail as ambiguous.
  - A model-level `config:` with `alias`, `schema`, `database`, `materialized`, `sql_header` or hooks in a properties
    file (`config()` in model SQL already fails). Model properties are allowlisted (D-PII-6 review): a model entry may
    hold only `name`, `description`, `columns`, `data_tests`/`tests`, `config`, `meta`, `docs`, `tags`, `access`,
    `group`, `contract`, `constraints` and `deprecation_date` (none changes which relation it writes; `constraints` and
    `contract` add DDL constraints to the same relation), so `versions`/`latest_version` fail (a versioned model builds
    `<model>_v<N>` with its own config, alias and schema; none is used today), and a model-level `config:` may hold only
    `enabled`, `tags`, `meta`, `docs`, `persist_docs`, `contract`, `access` and `group` (so `catalog_name`, `properties`,
    incremental settings and `grants` fail). Column entries (`columns[]`, including a column `config:`) are not checked:
    they describe or test a column and cannot change the relation a model writes. A Python model (`models/**/*.py`); `pre-hook`/`post-hook` anywhere in
    the project or model directory; `on-run-end` other than the four reviewed D-DBT-16 audit hooks.
- Debezium: the config is decoded with `json.loads` (escaped keys and key order cannot hide a setting) and duplicate keys
  fail. Any key outside the allowlist of the keys the shop connector uses today fails (`transforms`, predicates,
  `topic.naming.strategy`, `snapshot.select.statement.overrides`, column filters, custom snapshot classes); so do a
  connector class other than the PostgreSQL connector, a `database.hostname`/`database.port`/`database.dbname` other than
  `postgres-main-rw.database.svc.cluster.local`/`5432`/`shop`, a non-literal `table.include.list` entry, and a
  `heartbeat.action.query` that is not `INSERT INTO <table> (<columns>) VALUES (<literals, NOW(), CURRENT_TIMESTAMP>)`
  (optionally `ON CONFLICT ... DO UPDATE SET c = EXCLUDED.c`) or that writes a table whose topic is a lineage node.
  `templates/02b-shop-seed.yaml` must apply `/sql/schema.sql` (the roots' DDL) to that same host and database, and any
  `-p` port in it must be `5432`.
- Coverage: `connector.class` (any case, also written `connector\u002eclass`, `connector\x2eclass` or
  `connector\056class`) in any file under `gitops/` other than the parsed `templates/*.yaml`, or in a parsed file
  outside a decoded heredoc JSON body, fails. So does any of the following anywhere under `gitops/` outside a parsed
  heredoc body (case-insensitive): `kind: KafkaConnector`, `kind: KafkaConnect`, `kind: KafkaMirrorMaker` or
  `KafkaMirrorMaker2` written in one of these styles: block (`kind: KafkaConnector`, also as a list item
  `- kind: ...` or with the value on the next line), JSON (`"kind": "KafkaConnector"`), flow
  (`{kind: KafkaConnector, ...}`), a quoted key or value, or a `!!str` tag (other forms are listed under "Remaining
  limits"); the `strimzi.io/use-connector-resources` annotation,
  an `io.debezium.` class name, or an
  `org.apache.kafka.connect.mirror` class name (the Strimzi `KafkaConnector` names its class in `spec.class`, not
  `connector.class`). The platform runs Debezium as a plain Deployment registered by the heredoc hook, so none of these
  appear today. Every `kafka_topic` that declares
  `derived_from` must be produced by a parsed Debezium connector or written by a Flink job, so moving the connector into a
  `.tpl` or `files/*.json` cannot silently drop a topic's coverage.

Result on the real repository: all ten declared non-root edges are derived exactly (three Flink jobs, three Flink tables,
two dbt models, two CDC topics); the registry needed no correction.

**Remaining limits** (declared-only, not parsed, or out of scope):

- Roots are declared-only: the three PostgreSQL tables and `events.clickstream`, produced by `clickstream-producer.py`,
  which is not parsed. The Debezium heartbeat topic `cdc.shop.public.cdc_heartbeat` is not a lineage node (nothing reads it).
- The check is table-level. What a covered edge carries is not checked: a column-level injection inside a declared edge
  (for example a PII value copied into a differently named column) is caught only by the name-based propagation rule, and
  a rename is not (L4, #88).
- Writers outside the scanned sources are out of scope. Only the Flink SQL files, the dbt project and the Debezium
  heredoc are scanned, so an edge created by any other writer is caught neither as a missing edge nor by PII
  propagation: SQL in Airflow DAGs (for example a `TrinoOperator` `INSERT ... SELECT` from `lake.customers` into a gold
  table), Flink jar jobs (anything not in `files/flink-sql/*.sql`), and ad-hoc Trino writes (`INSERT`, CTAS, `MERGE` from
  the Trino CLI, Superset SQL Lab or any client). Only access control and review bound them.
- dbt macro bodies (D-PII-6): a changed body of an allowed macro now fails (hash pin) and the relation constructs
  above fail even under an updated pin. Still open: the pin proves only that a body is the reviewed one; what it does
  was established by reading it. The audit hooks write `gold_shop.dbt_run_audit` (run metadata, not a lineage node). A
  relation assembled from fragments without a dot or keyword (`'lake' ~ '.' ~ 'customers'`, or
  `['lake', 'people'] | join('.')`; `join` stays allowed because the audit insert uses it to format a relation name
  inside a quoted literal) or carried in a variable is not detected by the construct scan alone; only the pin rejects it, so a reviewer who updates a hash must read the
  body. Seeds: production seeds are resolved from `dbt_project.yml` only; the production target is assumed not to be
  named `ci` (the DAG passes `--target trino`, not checked here), and a CLI `--vars`, `--select`/`--exclude` or
  `--store-failures` flag in the orchestrator command is out of scope (writers outside the scanned sources). The SQL of a
  singular test is not parsed for relations (it only reads). Exposures are not parsed (they write nothing).
- Deliberate obfuscation is not detected where the text is assembled or decoded later: a Helm expression that builds
  `connector.class`, a class name or a Kafka Connect `kind` at render time (for example
  `printf "%s.%s" "connector" "class"` or `kind: {{ printf "Kafka%s" "Connector" }}`), a YAML escape in a double-quoted
  value (`"Kafka\x43onnector"`), a YAML complex key (`? kind`), a block scalar (`kind: >-` with the value on the
  next line) or an anchor/alias (`kind: *k`) passes the text scan. Jinja string tricks inside the
  bodies of the allowed dbt macros are caught by the body pin (D-PII-6), not by parsing them (see above). (A Jinja
  delimiter inside a string in any tag, and every model expression other than literal `ref()`/`source()`/`dbt.type_*()`,
  already fail.) SQL that is invalid for Trino or Flink is not rejected as such (it fails at runtime).
- Kafka: only the Debezium connector JSON in `templates/*.yaml` is parsed. Topics written by applications are covered
  only when a Flink job writes them, and a root topic's producer is trusted.
- Assumptions: every Flink Iceberg catalog with the allowed options and the dbt `database` are the Lakekeeper warehouse
  that Trino serves as `iceberg` (the same assumption as the dbt id rule); a Debezium topic is
  `<prefix>.<schema>.<table>` (default naming; every setting that changes it is outside the allowlist); the expected
  source host, database and Kafka bootstrap names are constants in the checker, cross-checked against the seed and Flink
  job templates.

Tests: 162 derived-edge self-test fixtures in the checker (four conforming; 158 negative: the rules above, each bypass
from the four D-PII-4/D-PII-5 reviews, missing and extra edges, a derived root, and 47 D-PII-6 cases for macro bodies,
seeds, singular tests, model properties, property files and extension case, 18 of them from its reviews) and
`tests/test_data_standards_lineage_edges.py` (in `make validate`), which edits copies of the real files: a silver model
joining `lake.customers` fails as a missing edge and, once declared, as PII propagation; the reviews' bypasses applied to
the real files fail closed (54 sub-cases); D-PII-6 edits to the real macro bodies, seed config and tests fail closed
(27 sub-cases: the first 18 all accepted by the origin/main checker; the 5 review cases accepted by the first D-PII-6
commit `f44cc77`, the two macro ones apart from its hash pin; a versioned model with its own `schema`/`alias`, accepted
by `89d2900` and every earlier commit; a YAML snapshot in a property file, accepted by `211c969` and every earlier
commit; a `.SQL` model and a `.YML` snapshot, accepted by `27c7bf6` and every earlier commit), and a registered production seed passes only as a root.
Evidence grade: static.

## Implemented (2026-12-21): task 2, static governance report

Follow-up task 2 is done as a **static** report. `scripts/ci/check-governance-report.py` generates
[`docs/generated/governance-report.json`](generated/governance-report.json). Every output value derives only from
[`policies/data-standards.yaml`](../policies/data-standards.yaml) and `contracts/*.json`; no value is hand-kept. Generation
also reads the transport `evidence` files, but only to validate them (through `lineage_errors`), not as report content.

- One entry per registry id (all eight tables and six transports, sorted by id): `kind`, `owner`, `steward`,
  `classification`, `retention`, `freshness_target` (the registry `freshness`), `freshness_status: not-measured` and
  `column_count`. Transports declare no owner, steward, retention, freshness or columns in the registry, so those are `null`.
- `lineage`: `root` (the declared reason, if any), direct `derived_from`, the transitive `upstream` set and its
  `upstream_roots`, and direct `downstream`. The chain `postgres.public.orders -> kafka.cdc.shop.public.orders ->
  flink.cdc_orders -> iceberg.lake.orders -> iceberg.silver_shop.orders -> iceberg.gold_shop.daily_revenue` resolves, with
  `postgres.public.orders` as the only root of `gold_shop.daily_revenue`.
- `contracts`: ODCS `id`, `name`, `version`, `status` and path of every contract whose `beluga.registry` names the entry
  (read with `contract_registry_id` of `check-data-contracts.py`).
- `inputs`: SHA-256 of the registry and every contract, so any edit to them (even a comment) makes the committed report stale.
- Fails closed: the registry parser and the lineage checks of `check-data-standards.py` (`load_policy`, `lineage_errors`:
  undeclared id, cycle, missing `root`/`derived_from`, transport evidence) are reused through `importlib`, and any error
  stops generation; a contract with no `beluga.registry`, an unknown id or a transport id fails. `--check` (in
  `make validate`, next to the column-lineage check) fails when the committed file is missing or differs from a fresh
  render (sorted keys, stable ordering). Regenerate with `python3 scripts/ci/check-governance-report.py --output docs/generated/governance-report.json`.
- Tests: `tests/test_governance_report.py` (in `make validate`) on temporary copies: every registry id is reported, the chain
  above resolves, a contract with an unknown or missing registry link fails, a registry edit makes `--check` fail until
  regenerated, an undeclared `derived_from` id and a cycle are surfaced, and the output is byte-identical across runs and
  checkout paths.

Evidence grade: **static** (declared metadata). It does **not** prove runtime lineage (what the jobs actually read and
write, L2/L3), freshness (the status is always `not-measured`; measurement is task 4), schema drift against Lakekeeper
(task 3) or consumers (no downstream reader outside the registry is known to it). It is not yet attached to the release
evidence, and "last schema check" from section 4.6 is not included.

Related: [`medallion-architecture.md`](medallion-architecture.md) (sections 5.1, 5.2, 6), [`data-standards.md`](data-standards.md),
[`data-lifecycle-policy.md`](data-lifecycle-policy.md) (section 2.6, catalog metadata), [`pii-classification-enforcement.md`](pii-classification-enforcement.md),
[`data-quality-framework.md`](data-quality-framework.md), [`data-contract-standard.md`](data-contract-standard.md).

## 1. Purpose and issue mapping

| Issue #19 acceptance criterion | Section |
|---|---|
| Required metadata contract is documented | 2.1, 4.1 |
| Representative end-to-end lineage is visible | 2.2, 2.4, 4.2 |
| Schema changes are detected and handled per documented policy | 2.1, 4.3 |
| Stale/orphaned metadata can be identified and reconciled | 4.5 |
| Ownership, classification and freshness are queryable | 2.3, 4.4, 4.6 |

## 2. Current state (verified)

### 2.1 Metadata that exists: a Git registry, static only

- [`policies/data-standards.yaml`](../policies/data-standards.yaml) requires, per table, `owner, classification, description, retention, freshness` and, per column, `description, classification`
  (`:25-28`); `retention`/`freshness` are ISO-8601 durations (`:30`). Five tables are registered (`:33-112`); all have `owner: data-platform` and `freshness: PT5M`.
- `scripts/ci/check-data-standards.py` (part of `make validate`, `Makefile:68`) fails on an unregistered `CREATE TABLE`, a stale registry entry, a missing field or a bad classification. Its own comment states the registry is "not runtime catalog state"
  (`check-data-standards.py:29-31`). This is the only schema-change detector in the repository: it compares **Git DDL to Git registry**, not a running catalog.
- Freshness is a declared target only: no job, DAG or query in the repository measures it (grep for `freshness` outside the registry and its checker: no match). `docs/data-standards.md` says physical enforcement is not implied.
- There is no `steward`, layer/namespace, upstream or schema-version field in the registry.

### 2.2 Lineage that exists: none recorded

- Actual data path from files read: PostgreSQL `shop` -> Debezium topics `cdc.shop.public.{customers,orders}` -> Flink SQL (`cdc_customers.sql`, `cdc_orders.sql`) -> Iceberg `lake.customers`/`lake.orders` via Lakekeeper;
  `events.clickstream` -> Flink SQL (`events_sessionization.sql`) -> `lake.events_enriched`; Trino reads Iceberg; Superset reads Trino (not re-verified here). Airflow runs only
  `gitops/charts/beluga-data/files/dags/iceberg_maintenance.py` (`optimize` on `events_enriched` and `orders`, `expire_snapshots` on `events_enriched`, `:30`, `:44`).
- No OpenLineage configuration exists anywhere in the repository (the only mentions are in `medallion-architecture.md` section 6 and a design-lineage note unrelated to data). `medallion-architecture.md` already assigns lineage tooling to this issue.
- Registry coverage excludes Kafka topics and connector-local Flink tables by design (`docs/data-standards.md`, "Scope"); lineage nodes for topics therefore need a separate declaration (4.2).

### 2.3 Catalog layer: OpenMetadata

- Optional (`openmetadata.enabled: false` default, `values.yaml:58-59`; on only for 48 GB+ profiles per `README.md:65,78-79`). **Live:** `openmetadata` and `opensearch` (1.13.3, pre-refresh observation; pin is now 2.1.1/3.10.1 and not re-observed) run in namespace `governance`; no pod whose name contains `ingest` exists in any namespace.
- No ingestion workflow, lineage workflow or classification sync is defined in the repository (`11-openmetadata.yaml` deploys server, search, OIDC login and network policies only). Whether the live catalog holds any entity was **not verified live** (no API token used).
- Lakekeeper is the Iceberg REST catalog and the authority for table existence and schema (`06-trino.yaml:10-16`, Flink `CREATE CATALOG lakekeeper`). OpenMetadata would be a second copy of that metadata; none is synchronised today.

### 2.4 What upstream documents (tooling options)

| Capability | Upstream statement | Consequence for Beluga |
|---|---|---|
| OpenMetadata lineage generation | Query-log lineage workflow, view lineage during ingestion, manual lineage in the UI, dbt, CSV query logs; supported services on that page: BigQuery, Snowflake, MSSQL, Redshift, Clickhouse, PostgreSQL, Databricks [S1] | Trino and Iceberg are **not on that list**; the Trino connector page separately lists `Lineage` and `Column-level Lineage` but not how they are obtained [S2]. Verify on a test run before relying on either |
| OpenMetadata OpenLineage connector | Consumes OpenLineage events from Kafka or Kinesis; integrated with OpenLineage up to 1.7.0; Airflow and Spark configurations documented; Flink not mentioned; no pipeline status, owner or tag support [S3] | A usable runtime path exists for Airflow events; none documented for Flink |
| OpenLineage for Flink | Flink 1.x integration "does not support Flink SQL"; Flink 2.x uses Flink's native lineage interfaces (FLIP-314), needs no job-code change and supports Flink SQL [S4] | Beluga moved to Flink 2.3.1 in #757 (the 2026-10 assessment kept 1.20 because 2.x connectors were not yet available); its jobs are SQL. Whether Flink 2.x native lineage can be used here (OpenLineage/Marquez wiring) has not been assessed and nothing is deployed |
| OpenLineage for Airflow | Native provider for Airflow 2.7+ [S5] | Beluga uses Airflow 3.4.0 (`VERSIONS.md:36`); support for 3.x is **not stated on the page read**; and the only DAG is maintenance, which produces no data lineage |
| Iceberg freshness source | Trino exposes `"<table>$snapshots"` with `committed_at`, `snapshot_id`, `parent_id`, `operation`, `summary` [S6] | Freshness can be computed from the catalog without new infrastructure |

## 3. Gaps vs the acceptance criteria

| ID | Gap | Criterion |
|---|---|---|
| G1 | Metadata contract exists only as registry fields; no steward/layer/upstream; not queryable at runtime | contract, queryable |
| G2 | No lineage is recorded anywhere; Flink SQL cannot emit OpenLineage with the documented 1.x integration | end-to-end lineage |
| G3 | Schema change is detected only statically (Git DDL vs Git registry); no running-catalog drift check | schema changes |
| G4 | Freshness declared (`PT5M`), never measured | freshness |
| G5 | No reconciliation among registry, Lakekeeper/Iceberg and OpenMetadata; no orphan/stale report | stale/orphaned |

## 4. Proposal (Proposed)

Principle: **Git is the authority for governance fields (owner, steward, classification, retention, freshness target, declared lineage); Lakekeeper/Iceberg is the authority for physical existence and schema; OpenMetadata is a derived view.** Reconciliation never relaxes a classification or grants access (see [`pii-classification-enforcement.md`](pii-classification-enforcement.md)).

### 4.1 Required metadata contract

| Field | Level | Status |
|---|---|---|
| `owner`, `classification`, `description`, `retention`, `freshness` | table | exists |
| `description`, `classification` | column | exists |
| `steward` | table | **Implemented** (required, D-PII-3) |
| `layer` (`bronze|silver|gold`, per medallion) | table | Proposed; `legacy` for the current `lake` namespace until medallion Q1 is decided |
| `derived_from` (list of registry table ids or declared transport sources) | table | **Implemented** (D-PII-3; or `root: <reason>`) |
| Schema | table | derived from DDL (exists); a version number is **not** proposed here, it belongs to the contract ([`data-contract-standard.md`](data-contract-standard.md)) |

The same fields feed the data contract; the contract must not redefine them.

### 4.2 Lineage

- **L1, declared lineage (first deliverable).** `derived_from` per table plus a small `transport_sources` list (Kafka topics and Flink job names as non-dataset nodes). A static check verifies every referenced id exists. This gives table-level lineage for every registered table without runtime tooling and works with Flink 1.20 SQL. **Implemented (D-PII-3)** for all eight registered tables (the original proposal counted five), with a cycle check.
- **L2, catalog visibility.** A reconcile job pushes L1 edges to OpenMetadata when it is enabled (via its lineage API or the UI-supported path; the API endpoint is **not documented on the page read** [S1] and must be confirmed against 2.1.1 before implementation).
- **L3, runtime events (optional).** Airflow OpenLineage provider to OpenMetadata's OpenLineage connector, only after Airflow 3.4.0 support is confirmed [S3, S5]. Flink runtime lineage waits for a Flink version with SQL support [S4].
- **L4, column-level lineage:** out of scope here (issue #88).
- Medallion alignment: layer ids and `_batch_id`/snapshot-id evidence from medallion section 6 attach to L1 edges once Bronze exists.

### 4.3 Schema change policy

- Static: the existing checker remains the gate for DDL in Git.
- Live drift (Proposed): compare `information_schema.columns` of `iceberg.lake.*` (through Trino; this needs a **new** read-only Trino principal limited to `information_schema` and the `$snapshots` metadata tables, because no existing role is suitable and `engineers` must not be reused: it requires its own compiler rule and owner decision D7, so access is never widened implicitly) with the registry. Additive column: warning and registry update required within a review. Dropped, renamed or type-changed column: failure, aligned with medallion 5.1 (Silver additive via reviewed change, Gold breaking changes need a new table or version) and with the compatibility classes of the data contract.
- Propagation expectation: Flink source tables and sink DDL declare fixed column lists (`cdc_customers.sql:26-44` source, `:46` onward sink), so an additive source-database column is **not** propagated until the Flink DDL, Iceberg table and registry are changed together. This should be stated as expected behaviour, not treated as an incident.

### 4.4 Freshness

- Measure `now() - max(committed_at)` from `"lake.<table>$snapshots"` [S6] per table and compare with the registry `freshness`.
- Caveat: `optimize` (Airflow, hourly) also creates snapshots (`gitops/charts/beluga-data/files/dags/iceberg_maintenance.py:30`); the check must filter on `operation` so compaction does not mask a stale table. The `operation` values must be confirmed in the Iceberg documentation before implementation (not read for this document).
- Alert grace beyond the declared target is an owner decision (D3).

### 4.5 Stale and orphaned metadata, reconciliation

Three-way comparison, report only (no automatic delete):

| Finding | Meaning | Action |
|---|---|---|
| In Lakekeeper/Trino, not in registry | unclassified table | report as blocking; default deny already applies at Trino (see PII document) |
| In registry, not in Lakekeeper | stale registry entry | CI fails today for DDL; live check reports |
| In OpenMetadata, not in Lakekeeper | orphan catalog entity | report; removal per `data-lifecycle-policy.md` section 2.6 (soft vs hard delete is its owner decision D12) |
| Owner/classification differs between Git and OpenMetadata | drift | overwrite OpenMetadata from Git |

### 4.6 Exposure for governance review

A read-only generated report (JSON, attached to the release evidence like other inventories) listing per table: owner, steward, classification, declared lineage, freshness status, last schema check. When OpenMetadata is enabled the same fields are visible there. A new queryable governance table is **not** proposed.

## 5. Verification and test ideas

| Test | Type | Pass condition |
|---|---|---|
| `derived_from` id exists / cycle-free | static, `make validate` | fails on dangling id (**implemented**, D-PII-3 fixtures) |
| `derived_from` equals the edges derived from Flink SQL, dbt and the Debezium connector JSON | static, `make validate` | fails on a missing or extra edge and closed on every unparsed construct (**implemented**, D-PII-4 fixtures and real-file mutations) |
| Registry table without `steward`/`layer` | static negative | fails (**implemented for `steward`**; `layer` not yet) |
| Add a column to a test Iceberg table | live | drift check reports additive warning; drop column reports failure |
| Stop the Flink job for a test table | live | freshness status becomes stale after the declared target plus grace |
| Delete a test table in Lakekeeper | live | reported as stale registry entry; OpenMetadata orphan reported (if enabled) |
| Representative lineage `postgres.public.customers -> iceberg.lake.customers` | static plus OpenMetadata (if enabled) | edge present in the report and in the catalog (**report part implemented**, task 2; catalog not) |

## Owner decisions remaining

| ID | Decision | Recommendation |
|---|---|---|
| D1 | Accept declared (Git) lineage as the first deliverable | Yes; runtime lineage later |
| D2 | Authority for lineage if Git and OpenMetadata differ | Git |
| D3 | Freshness alert grace beyond the declared `PT5M` | No official recommendation; owner picks |
| D4 | Pursue Airflow OpenLineage on Airflow 3.4.0 | Only after provider support is confirmed |
| D5 | Orphan OpenMetadata entities: report only or remove | Report only |
| D6 | Is OpenMetadata required in every profile for this issue | No; the report works without it |
| D7 | Create a new read-only Trino principal for the live drift and freshness checks (`information_schema`, `$snapshots` only) | Yes, as a dedicated role never derived from `engineers`; share it with the quality runner role only if the quality document's D2 is also approved |

## Follow-up implementation tasks (ordered)

1. **Done except `layer` (D-PII-3).** Add `steward`, `layer`, `derived_from`, `transport_sources` to the registry and checker. Test: negative fixtures fail.
2. **Done (2026-12-21, static).** Generate the governance report from the registry (owner, classification, lineage, freshness target). Test: report lists every registry id (eight tables, six transports).
3. Live schema-drift check through Trino `information_schema`. Test: add/drop column cases above.
4. Freshness check from `$snapshots` with `operation` filter. Test: stopped-job case.
5. Three-way reconciliation report. Test: deleted-table case.
6. OpenMetadata reconcile job (labels, owner, steward, lineage edges) when enabled. Test: edge visible in 2.1.1.
7. Evaluate Airflow OpenLineage provider support on Airflow 3.4.0. Test: a sample DAG event arrives in OpenMetadata.

## Sources

All accessed 2026-10-07.

| ID | Source |
|---|---|
| S1 | OpenMetadata, How lineage is produced: https://docs.open-metadata.org/latest/how-to-guides/data-lineage/workflow |
| S2 | OpenMetadata, Trino connector: https://docs.open-metadata.org/latest/connectors/database/trino |
| S3 | OpenMetadata, OpenLineage connector: https://docs.open-metadata.org/latest/connectors/pipeline/openlineage |
| S4 | OpenLineage, Flink integration: https://openlineage.io/docs/integrations/flink/ |
| S5 | OpenLineage, Airflow integration: https://openlineage.io/docs/integrations/airflow/ |
| S6 | Trino 483, Iceberg connector (`$snapshots`): https://trino.io/docs/483/connector/iceberg.html |
