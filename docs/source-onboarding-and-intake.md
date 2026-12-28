# Governed Source Onboarding, External Integrations, and Intake Reconciliation (Proposal)

English | [한국어](source-onboarding-and-intake-ko.md)

Refs issues #71, #75, #77, #78, #82.

> **Status: PROPOSAL. Documentation only.** No manifest, DAG, script, policy, registry, or `VERSIONS.md` value is changed by this document, and no connector or pipeline is deployed. Repository statements carry a `file:line` verified against `origin/main` at commit `d424c38`. Live cluster facts cite read-only commands executed on 2026-10-08 using the designated isolated kubeconfig (`/private/tmp/claude-501/-Users-m-Documents-IdeaProjects-20-dasomel-mdp/428036c9-2f2b-4b75-b009-3cf5a1d348da/scratchpad/kubeconfig`); any unprobed element is explicitly marked **not verified live**. External standards cite official documentation read on 2026-10-08 (see [Sources](#sources)). Items labelled **Proposed** are design proposals and are not implemented.

Related documents:
- [`medallion-architecture.md`](medallion-architecture.md) (Bronze landing, schema evolution, and open questions Q1–Q7)
- [`data-standards.md`](data-standards.md) and [`policies/data-standards.yaml`](../policies/data-standards.yaml) (metadata baseline, identifier naming, classification values `internal` and `pii`)
- [`data-contract-standard.md`](data-contract-standard.md) (Open Data Contract Standard baseline)
- [`data-quality-framework.md`](data-quality-framework.md) (quality dimensions, gate mechanics)
- [`lineage-and-metadata-quality.md`](lineage-and-metadata-quality.md) (lineage propagation and metadata completeness)
- [`pii-classification-enforcement.md`](pii-classification-enforcement.md) (data sensitivity and masking rules)
- [`data-lifecycle-policy.md`](data-lifecycle-policy.md) (retention hooks and snapshot expiry)

---

## 1. Purpose and Issue Mapping

This proposal unifies five tightly coupled data acquisition and governance issues into a single platform intake architecture:
1. **Issue #71**: Heterogeneous source onboarding framework (source registration, landing into Bronze, replayability).
2. **Issue #75**: Database schema discovery, profiling, and reverse-engineering framework (PostgreSQL, MySQL, Oracle, MSSQL).
3. **Issue #77**: External API connector framework for OpenAPI and non-relational sources (auth, pagination, rate limits, retries).
4. **Issue #78**: OpenAPI-driven external integration contracts and schema governance (drift detection, contract versioning).
5. **Issue #82**: Governed data intake control plane and source-to-platform reconciliation (run lifecycle, row count and checksum matching per Iceberg snapshot).

| Issue | Acceptance Criterion | Addressed in Section |
|---|---|---|
| #71 | At least one source from each major class onboarded via documented template | 4.1 |
| #71 | Bronze datasets contain consistent ingestion metadata (`_ingest_ts`, `_source_ref`, etc.) | 4.1 |
| #71 | Schema changes and malformed records follow documented quarantine behavior | 4.1 |
| #71 | Replay and backfill are deterministic without unintended duplication | 4.1, 4.5 |
| #71 | Lineage and ownership visible from source to Bronze | 4.1, 4.5 |
| #71 | Production onboarding fails preflight when governance/security metadata is missing | 4.1, 5.1 |
| #75 | Representative RDBMS (PostgreSQL, MySQL, Oracle, MSSQL) discoverable via documented adapter | 4.2 |
| #75 | Canonical schema model produced consistently across database engines | 4.2 |
| #75 | Keys, relationships, indexes, and constraints captured | 4.2 |
| #75 | Profiling reports include row/column statistics without unrestricted full table scans | 4.2 |
| #75 | PII candidates classified through governed policy and sample data protected | 4.2 |
| #75 | Discovery runs diffed to detect schema and profile changes | 4.2 |
| #75 | Least-privilege discovery credentials and OSS license compliance | 4.2 |
| #77 | Representative OpenAPI-described source registered and ingested | 4.3, 4.4 |
| #77 | OAuth2 and API-key credentials injected securely and rotated without code change | 4.3 |
| #77 | Pagination, rate limiting, retries, and incremental extraction demonstrated | 4.3 |
| #77 | Raw payload and provenance preserved; HTTP failures observable with quarantine | 4.3 |
| #77 | Connector tests run against mock API without live external dependency | 4.3, 5.3 |
| #78 | OpenAPI 3.x specification registered, validated, versioned, and used for connector contract | 4.4 |
| #78 | Breaking vs non-breaking API changes detected by automated checks | 4.4 |
| #78 | Observed payload drift reported against declared contract | 4.4 |
| #78 | Non-OpenAPI APIs use equivalent governed schema path | 4.4 |
| #82 | Representative DB, API, edge, and file flows have visible lifecycle and status | 4.5 |
| #82 | Source-vs-platform reconciliation detects deliberate mismatch | 4.5, 5.4 |
| #82 | Partial and duplicate transfer detected and handled deterministically | 4.5 |
| #82 | Replay and recovery evidence retained | 4.5 |
| #82 | Freshness and SLA violations surfaced to catalog/quality metadata | 4.5 |

---

## 2. Current State (Verified)

### 2.1 Repository Artifacts (Code and Manifests)

The current platform implements specific ingestion components, but lacks a generalized onboarding and intake control plane:

- **Debezium CDC Ingestion**:
  - Debezium Kafka Connect is deployed as a standalone Deployment `debezium-connect` in `gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml` running image `ghcr.io/dasomel/beluga-debezium-connect` (Debezium PostgreSQL connector 3.7.1.Final) (digest-pinned; [`VERSIONS.md`](../VERSIONS.md)) with Service `debezium-connect` on port 8083. It writes to Kafka on the SCRAM-SHA-512-over-TLS listener (9095) as KafkaUser `debezium-connect` (D-KTLS-4; [Kafka TLS migration](kafka-tls-migration.md)).
  - Connector registration Job `debezium-register-shop` (same file) registers connector `shop-cdc` via idempotent HTTP PUT to `http://debezium-connect.streaming.svc.cluster.local:8083/connectors/shop-cdc/config`.
  - Connector configuration (the Job's request body) specifies `io.debezium.connector.postgresql.PostgresConnector`, PostgreSQL hostname `postgres-main-rw.database.svc.cluster.local`, database `shop`, topic prefix `cdc.shop`, replication slot `beluga_shop_slot`, and table inclusion `public.orders,public.customers,public.cdc_heartbeat`.
  - Operational table `public.cdc_heartbeat` receives a singleton UPSERT every 10 seconds and is included in `filtered` / `dbz_publication`. GitOps KafkaTopics create both heartbeat topics; Flink explicitly subscribes only to business topics. See the [WAL recovery and detection runbook](runbooks/cdc-slot-wal-retention.md).
  - Database password (D-CDC-SECRET-1, #609): the request body carries the config-provider reference `${dir:/pg-cdc:password}`, not the value, and the hook reads no Secret. Debezium Connect resolves it from the `password` key of Secret `postgres-admin-credential`, mounted read-only at `/pg-cdc` (volume `pg-cdc` of the Deployment). Before #609 the hook read the Secret and substituted the password into the body with `sed`.
- **Streaming Ingestion to Iceberg (Flink SQL)**:
  - Flink SQL pipelines ingest CDC Kafka topics directly into Iceberg tables (`gitops/charts/beluga-data/files/flink-sql/cdc_customers.sql:1-62`, `cdc_orders.sql:1-67`, `events_sessionization.sql:1-73`).
  - In `cdc_customers.sql`, Flink connects to Lakekeeper REST catalog at `http://lakekeeper.lakehouse.svc.cluster.local:8181/catalog` (`:10-21`) and writes to `lakekeeper.lake.customers` (`:42-52`) with `format-version = '2'` and `write.upsert.enabled = 'true'` (`:50-51`).
  - Ingestion consumes topic `cdc.shop.public.customers` with format `debezium-json` (`:34-40`). Checkpointing interval is forced to 30 seconds (`:2`).
  - As established in [`medallion-architecture.md`](medallion-architecture.md) section 4 (`:98-138`), these tables are typed, deduplicated, and upserted directly into the `lake` namespace without an immutable Bronze raw copy.
- **Airflow Orchestration**:
  - Airflow 3.4.0 (`VERSIONS.md:36`) runs with `LocalExecutor` (single pod multi-process; switching to `KubernetesExecutor` requires the `D-AIRFLOW-EXECUTOR` escape hatch: orchestration ns RBAC, pod template, and `kubernetes_executor.namespace`) (`gitops/charts/beluga-data/templates/07-airflow.yaml:186-196`).
  - Airflow ServiceAccount `airflow` in namespace `orchestration` has `Role` and `RoleBinding` `airflow-pod-operator` in namespaces `orchestration` (`07-airflow.yaml:8-34`) and `analytics` (`:39-60`), granting `create`, `get`, `list`, `watch`, `delete`, and `patch` on pods (`:14-16, 45-47`).
  - The only existing DAG is `iceberg_table_maintenance` (`gitops/charts/beluga-data/files/dags/iceberg_maintenance.py:1-53`), which executes compaction and snapshot expiration on Trino via `KubernetesPodOperator` (`:24-50`). No data intake or reconciliation DAG exists today.
- **Data Standards and Governance**:
  - [`policies/data-standards.yaml`](../policies/data-standards.yaml) defines mandatory table metadata (`owner`, `classification`, `description`, `retention`, `freshness`) and column metadata (`description`, `classification`) (`:25-28`). Allowed classifications are restricted to `internal` and `pii` (`:28`).
  - Schema discovery is static: `policies/data-standards.yaml` lists DDL source files (`:8-16`), verified by `scripts/ci/check-data-standards.py` during `make validate`.
  - Formal API contracts (OpenAPI specifications) and source intake reconciliation manifests are absent (`docs/critical-interfaces-inventory.md:78` confirms formal contract artifacts are not established).
- **Metadata and Governance Engines**:
  - Lakekeeper v0.15.1 (`VERSIONS.md:40`) manages the Iceberg REST catalog on warehouse `lake` backed by SeaweedFS S3 (`gitops/charts/beluga-data/templates/12-lakekeeper-bootstrap.yaml:1-120`).
  - OpenMetadata 2.1.1 (`VERSIONS.md:43`) and OpenSearch 3.10.1 (`VERSIONS.md:44`) are defined in `gitops/charts/beluga-data/templates/11-openmetadata.yaml:1-348`.

### 2.2 Live Cluster State (Verified 2026-10-08)

The following read-only cluster facts were verified using the designated kubeconfig:
- **Workloads Active**:
  - Namespace `streaming`: Pod `debezium-connect-848597646b-6kcnv` is `Running` (1/1); Job `debezium-register-shop-6jkws` is `Completed` (0/1); Flink pods `flink-cluster-787f4dd587-gjl4r`, `flink-cluster-taskmanager-2-1`, and `flink-cluster-taskmanager-2-2` are `Running` (1/1); Kafka broker pods `beluga-kafka-mixed-0`, `1`, `2` are `Running`.
  - Namespace `database`: Pod `postgres-main-1` is `Running` (1/1); Job `shop-seed-smvcc` is `Completed`.
  - Namespace `orchestration`: Pod `airflow-webserver-798bf8db59-2nzgt` is `Running` (1/1).
  - Namespace `lakehouse`: Pod `lakekeeper-66bbf6776c-dtpcx` is `Running` (1/1).
  - Namespace `governance`: Pods `openmetadata-5547c79cb5-6vm9j` and `opensearch-65c94b9f97-hszx2` are `Running` (1/1).
  - Namespace `storage`: Pod `seaweedfs-0` is `Running` (1/1).
- **Network Boundaries**: Ingress to Lakekeeper port 8181 is restricted by `04b-lakehouse-network-policy.yaml` to Trino, Flink, and APISIX; Airflow cannot communicate with Lakekeeper REST directly.

---

## 3. Gaps vs Acceptance Criteria

| ID | Description | Root Cause / Today's State |
|---|---|---|
| G-INT-1 | No unified source onboarding template or lifecycle for heterogeneous sources (#71) | Ingestion is hardcoded in Flink SQL scripts and Debezium registration Jobs. No declarative YAML model exists for onboarding new sources. |
| G-INT-2 | Ingestion lands directly in Silver-like tables, bypassing Bronze (#71) | `cdc_customers.sql` and `cdc_orders.sql` upsert typed records directly to `lake.customers` and `lake.orders`. Original raw CDC envelopes and ingest metadata are not preserved in Iceberg. |
| G-INT-3 | Lack of automated database schema discovery and profiling (#75) | Schemas are manually defined in SQL DDL and mirrored into `policies/data-standards.yaml`. No automated introspection captures constraints, approximate statistics, or PII heuristics from live databases. |
| G-INT-4 | No least-privilege profiling roles (#75) | Current Debezium registration and seeding jobs connect as `beluga_admin` (`03-strimzi-kafka.yaml:261`). Dedicated read-only profiling roles with resource limits do not exist. |
| G-INT-5 | No external API connector framework (#77) | The platform only consumes PostgreSQL CDC and internal Kafka clickstream events. There is no runtime for HTTP/REST pagination, rate limiting (HTTP 429), or backoff. |
| G-INT-6 | No OpenAPI contract governance or drift detection (#78) | OpenAPI 3.x specifications are not cataloged, versioned, or compared against incoming payloads. Schema drift silently breaks downstream transformations. |
| G-INT-7 | No intake control plane or reconciliation (#82) | No mechanism tracks planned vs received records or reconciles source counts against Iceberg snapshot metadata (`total-records`). Mismatches and duplicate loads go undetected. |

---

## 4. Proposal (Proposed)

### 4.1 Single Source Onboarding Framework (Issue #71)

#### 4.1.1 Supported Source Classes
Beluga defines five standardized source classes:
1. **Relational / CDC**: RDBMS sources (PostgreSQL, MySQL, Oracle, MSSQL) captured continuously via Debezium Connect into Kafka topics, or extracted via scheduled batch JDBC queries.
2. **External API**: HTTP/REST endpoints described by OpenAPI 3.x, SaaS exports, and webhooks.
3. **Files / Batch Object Storage**: Delimited text (CSV, TSV), JSON Lines, and Parquet files delivered to SeaweedFS S3 or external object storage.
4. **Streaming Message Buses**: External Kafka topics, MQTT, and event streams.
5. **Unstructured & Media**: Documents (PDF, Word), log archives, audio/video files stored directly in SeaweedFS S3, governed by Iceberg manifest tables.

#### 4.1.2 Declarative Source Registration Schema
Sources must be registered declaratively in Git under `sources/<domain>/<source_name>.yaml` before deployment. Production onboarding fails preflight validation if mandatory fields are missing:

```yaml
# Proposed: sources/shop/shop_postgres_customers.yaml
apiVersion: beluga.data/v1alpha1
kind: SourceRegistration
metadata:
  name: shop-postgres-customers
  domain: shop
spec:
  owner: data-platform
  classification: pii             # Must be 'internal' or 'pii' (policies/data-standards.yaml)
  sourceClass: relational-cdc     # relational-cdc | external-api | file-batch | stream | unstructured
  freshnessSLA: PT15M             # ISO-8601 duration
  retention: P365D                # ISO-8601 duration
  ingestionMode: continuous-cdc   # continuous-cdc | scheduled-batch | event-stream | webhook
  connection:
    secretRef:
      name: shop-cdc-source-credential
      namespace: streaming
  targetBronze:
    namespace: bronze_shop
    tableName: cdc_customers
    partitionBy: "day(_ingest_ts)"
  schemaContractRef: contracts/shop/customers-contract.yaml
```

#### 4.1.3 Standard Bronze Ingestion Contract
In compliance with [`medallion-architecture.md`](medallion-architecture.md) section 3 (`:90-93`) and section 7 (`:225-238`), all Bronze Iceberg tables must preserve raw source fidelity while attaching standard ingestion metadata columns:

| Column Name | Iceberg Type | Description |
|---|---|---|
| `_raw` | `STRING` | Unmodified source record payload (JSON string or encoded payload). Stored as `STRING` for portability in Iceberg format-version 2 (`medallion-architecture.md:92`). |
| `_ingest_ts` | `TIMESTAMP(6)` | UTC timestamp when the record was written to Bronze. |
| `_source_system` | `STRING` | Registered source identifier (e.g., `shop-postgres`). |
| `_source_ref` | `STRING` | Coordinates in source system (Kafka `topic/partition/offset`, file S3 URI + SHA-256, or API request ID + cursor). |
| `_batch_id` | `STRING` | Ingestion run UUID generated by the intake control plane. |
| `_schema_version` | `STRING` | Active contract/schema version string at ingestion time. |

#### 4.1.4 Malformed Records and Quarantine Handling
- If a record cannot be parsed or violates physical wire formatting during Bronze ingestion, it is routed to a designated quarantine table `<bronze_table>_quarantine` in the same Bronze namespace.
- The quarantine table retains `_raw`, `_ingest_ts`, `_source_ref`, `_batch_id`, plus `_error_code` and `_error_message`.
- Quarantined records inherit the highest classification of the source dataset (default `pii` if source is `pii`) and are strictly inaccessible to analysts (`medallion-architecture.md:84-85, 179-181`).

#### 4.1.5 Deterministic Replay and Backfill
- Replay is executed from Bronze snapshots rather than re-querying the source system (`medallion-architecture.md:218-219`).
- Backfill pipelines write to downstream Silver tables using deterministic `MERGE INTO` on the business key (`customer_id`, `order_id`) to ensure idempotency without duplicate records.

---

### 4.2 Database Schema Discovery, Profiling, and Reverse Engineering (Issue #75)

#### 4.2.1 Extensible Database Discovery Engine
Beluga adopts an automated, containerized schema discovery runner executed as an Airflow `KubernetesPodOperator` task in namespace `orchestration`:
- **Core Technology**: Python 3.12 with SQLAlchemy 2.0 (MIT License) and dialect drivers.
- **Supported Adapters**:
  - PostgreSQL: `psycopg2-binary` (LGPL with exception / BSD compatible) or `asyncpg` (Apache-2.0).
  - MySQL / MariaDB: `PyMySQL` (MIT License).
  - Microsoft SQL Server: `pymssql` (LGPL) or FreeTDS ODBC.
  - Oracle: `python-oracledb` (Apache-2.0 / Universal Permissive License).
- **License / SBOM Compliance**: Beluga's baseline policy (`policies/license-policy.yaml`) strictly approves `Apache-2.0`, `PostgreSQL License`, `OpenLDAP Public License 2.8`, `curl License`, and `PSF License 2.0`, plus `AGPL-3.0` for Grafana only (owner exception 2026-11-09, `license_change_reviews`; unmodified upstream image only — any other AGPL component needs its own reviewed entry). Dialect adapters and profiling dependencies carrying other licenses (e.g., SQLAlchemy and PyMySQL under MIT, or psycopg2 and pymssql under LGPL) are NOT pre-approved. Profiling container packaging requires an explicit license policy change review (`policies/license-policy.yaml:license_change_reviews`) or standard driver approval prior to build (see OD-INT-6). Copyleft-only drivers (GPL) are strictly prohibited.

#### 4.2.2 Introspection Scope and Canonical Schema Model
The discovery engine inspects the source catalog and generates a canonical schema definition:
- Tables, views, and materialized views.
- Columns: name, ordinal position, native data type, mapped Iceberg canonical data type, nullability, default values, character length, numeric precision and scale.
- Constraints: Primary Keys, Foreign Keys (including referenced table and column), Unique constraints, Check constraints.
- Indexes: index name, column list, unique flag.

**Canonical Type Mapping Table (Proposed)**:

| Source Engine Type (PostgreSQL / MySQL / Oracle / MSSQL) | Beluga Canonical / Iceberg Type |
|---|---|
| `INT`, `INTEGER`, `SERIAL`, `NUMBER(9,0)` | `INTEGER` |
| `BIGINT`, `BIGSERIAL`, `NUMBER(18,0)` | `BIGINT` |
| `NUMERIC(p,s)`, `DECIMAL(p,s)`, `NUMBER(p,s)` | `DECIMAL(precision, scale)` |
| `VARCHAR`, `TEXT`, `CHAR`, `NVARCHAR`, `CLOB` | `STRING` |
| `BOOLEAN`, `TINYINT(1)`, `BIT` | `BOOLEAN` |
| `FLOAT`, `REAL`, `FLOAT4`, `BINARY_FLOAT` | `FLOAT` |
| `DOUBLE PRECISION`, `FLOAT8`, `BINARY_DOUBLE` | `DOUBLE` |
| `DATE` | `DATE` |
| `TIMESTAMP`, `DATETIME2`, `TIMESTAMP WITHOUT TIME ZONE` | `TIMESTAMP(6)` |
| `TIMESTAMPTZ`, `TIMESTAMP WITH TIME ZONE` | `TIMESTAMPTZ` |
| `JSON`, `JSONB` | `STRING` (Iceberg v2 representation) |
| `BYTEA`, `BLOB`, `VARBINARY` | `BINARY` |

#### 4.2.3 Safe, Bounded Profiling and Resource Limits
To prevent discovery workloads from degrading production operational databases:
- **Strict Query Bounds**: Full table scans are forbidden on unpartitioned tables exceeding 100,000 rows.
- **Sampling**: Column statistics use `TABLESAMPLE SYSTEM (5)` (PostgreSQL) or bounded sampling queries (`SELECT ... FROM (SELECT ... FROM table LIMIT 10000) sample`).
- **Collected Statistics**:
  - Table level: approximate row count (from `pg_class.reltuples` / `information_schema`), physical size.
  - Column level: null rate (percentage), approximate distinct values (HyperLogLog / `COUNT(DISTINCT)` on sample), minimum and maximum value (for numeric/temporal non-PII fields), average string length.
- **Resource Constraints**: Discovery containers run with strict Kubernetes limits (`resources.limits.cpu: "1000m"`, `resources.limits.memory: "1Gi"`) and a query timeout of 30 seconds (`statement_timeout = '30000'`).

#### 4.2.4 PII Candidate Detection and Sample Masking
- The discovery engine analyzes column names, comments, and sample data patterns against regex heuristics (e.g., email, phone, resident registration number, credit card).
- Columns matching sensitivity heuristics are flagged as candidate `classification: pii`.
- **Sample Protection**: Any extracted sample records are masked in-flight (e.g., `user@domain.com` → `u***@domain.com`) before being persisted in discovery reports. Raw PII is never included in discovery artifacts.

#### 4.2.5 Least-Privilege Introspection Roles
Discovery must not run as database superusers. A least-privilege role is provisioned per source database:
- PostgreSQL example:
  ```sql
  CREATE ROLE beluga_profiler WITH LOGIN PASSWORD '...';
  GRANT CONNECT ON DATABASE shop TO beluga_profiler;
  GRANT USAGE ON SCHEMA public TO beluga_profiler;
  GRANT SELECT ON ALL TABLES IN SCHEMA public TO beluga_profiler;
  ALTER ROLE beluga_profiler SET statement_timeout = '30s';
  ```

#### 4.2.6 Drift Detection Between Discovery Runs
Each discovery run produces a canonical JSON artifact `discovery/<source_id>/<timestamp>.json`. A CI or Airflow diff task compares consecutive discovery snapshots:
- Additive changes (new nullable columns): flagged for automated contract update.
- Breaking changes (dropped columns, narrowed data types, renamed keys): trips a severity alert and blocks automated pipeline promotion.

---

### 4.3 External API Connector Framework (Issue #77)

#### 4.3.1 Connector Architecture and Runtime
External API connectors run as scheduled Airflow tasks executing containerized Python runners (`KubernetesPodOperator`), isolating network access and dependencies:
- **Authentication Handlers**:
  - OAuth2 Client Credentials & Authorization Code with Refresh Tokens.
  - OIDC / Service Account JWTs.
  - API Keys (injected via HTTP Header or Query Parameter).
  - Mutual TLS (mTLS) with client certificates mounted from Kubernetes Secrets.
- **Credential Storage**: Credentials reside in Kubernetes Secrets (e.g., `secretKeyRef`) or HashiCorp Vault. No API key or secret token is ever committed to source code or DAG files.

#### 4.3.2 Extraction and Resilience Patterns
- **Pagination**: Supports Cursor-based (`next_cursor`), Offset/Limit (`offset`, `limit`), Page-number (`page`, `size`), and Link header (`RFC 5988`) pagination models.
- **Rate Limiting & Throttling**: Implements client-side token-bucket rate limiting matching the provider's published quota.
- **HTTP 429 Handling**: Automatically honors `Retry-After` response headers with exponential backoff and jitter (maximum 5 retries).
- **Incremental Extraction**: State is maintained via persistent watermark markers (`last_extracted_updated_at` or high-watermark ID) committed to SeaweedFS S3 state storage.
- **Circuit Breaker**: Halts execution after 3 consecutive HTTP 5xx responses or authentication failures, writing an operational incident record.

#### 4.3.3 Webhook Ingestion Path
For event-driven APIs:
- External webhooks terminate at APISIX Ingress Gateway (`apisix.platform-system.svc.cluster.local`).
- APISIX validates HMAC signatures (e.g., via `hmac-auth` plugin) and forwards raw payloads into a dedicated Kafka topic `webhooks.<source_domain>.<event_type>`.
- Flink SQL or Airflow consumes from Kafka and lands the raw payload into the corresponding Bronze table.

#### 4.3.4 Implemented Slice: Offline Reference Extractor Library (Issue #77)

What exists (stdlib only, runs offline, `make validate` runs `tests/test_api_extract.py`; static/unit evidence only, no live API and no cluster is contacted):
- **Library** `scripts/api_extract.py`, placed as a flat module under `scripts/` like `scripts/intake_reconcile.py` (the repo has no `dags/` or `ingest/` Python tree; a later Airflow runner image can import it). Tests: `tests/test_api_extract.py` against an in-process `http.server` and raw sockets on `127.0.0.1` with ephemeral ports; sleep, RNG, wall clock and monotonic clock are injected so retry tests do not sleep (the slow-drip test waits about one second of real time).
- **Pagination** `paginate()`: cursor from a body field (`CursorPagination(mode="body")`), cursor from a `Link: <...>; rel="next"` header (`mode="link"`, next URL must be same-origin), and `OffsetPagination` (`offset`/`limit`, optional stop on a short page). Arguments are validated eagerly, before any request or the first `next()`: `max_pages`, style, ids/window and credential-like parameter names raise `ValueError` at call time. Stops on a plain empty page or a missing/empty next cursor. Named anomalies instead of silent endings: a body whose `records_field` is missing or not a list is `quarantine(records_field_invalid)`; an empty page that still offers a next cursor/link is `quarantine(empty_page_with_cursor)`. A repeated cursor raises `PaginationLoop`; needing more than `max_pages` raises `PaginationLimit` (never a silent truncation). A page whose decision is not `accept` is yielded and iteration stops. `Page.position` is an opaque token (cursor, offset, or `link:<index>:<sha256>` for Link paging), never a URL, and `Page`/`Response` reprs omit headers, bodies and records.
- **Rate limit, retry and time limits** `HttpClient`: idempotent methods only (`GET HEAD OPTIONS PUT DELETE TRACE`), only on 429, 5xx and connection errors, never on other 4xx, at most `RetryPolicy.max_retries` retries (default 5, matching 4.3.2). Delay is full-jitter exponential backoff (`rng.random() * min(max_delay, base_delay * 2**attempt)`); a `Retry-After` header (seconds or HTTP-date, date parsed against the injected wall clock) is honored as a lower bound, and a value above `max_retry_after` stops the run (`RetryExhausted`) instead of sleeping. Exhausted retries raise `RetryExhausted` or `ConnectionFailed`. Three separate limits: `timeout` (default 10s) applies to each socket operation only and does NOT bound a server that drips bytes; `request_deadline` (default `3 * timeout`, wall clock) bounds one attempt including connect, headers and the whole body via a watchdog that shuts the socket; `total_deadline` (default `10 * request_deadline`, injected monotonic clock) bounds one `request()` call including all attempts, backoff sleeps and redirect hops, and a sleep that would cross it raises `DeadlineExceeded` without sleeping. Worst case is therefore about `total_deadline` plus one socket timeout (300s with defaults), not `max_retries * max_retry_after`. TLS or certificate failures (`ssl.SSLError`, including a server that answers a TLS handshake with plain HTTP or hangs up) raise `TlsFailure` immediately and are never retried. DNS resolution can block outside these limits (not verified).
- **Replay key** `replay_key(source_id, endpoint, params, cursor, window)`: `sha256:` of the canonical JSON (sorted keys, no whitespace) of `{v: 2, source_id, endpoint path, params, cursor, window}`. Param values are type-tagged (`1`, `"1"`, `None`, `"None"`, `True`, `"True"` are all different), so the same wire request built from differently typed Python values gets a different key: callers must keep types consistent between runs; unsupported value types raise `ValueError`. Scheme, host and credentials are not part of it; a credential-like parameter name is refused with `ValueError`. Link paging uses `link:<page index>:<sha256 of the raw link path+query>`, so pages whose links differ only in a sensitive-named parameter (for example `page_token`) still get distinct keys. It identifies a request position, not response content.
- **Quarantine decision** `decide(response, contract)` is a pure function returning `accept`, `quarantine(reason)` or `fail(reason)`. Order: `fail(auth_failure)` for 401/403 and `fail(upstream_error)` for 429/5xx are decided first, even when the body is truncated; then `truncated_body`, `unexpected_status` (e.g. 400/404/204/3xx), `content_type_mismatch`, `malformed_json` (not UTF-8, not JSON, duplicate key, `NaN`/`Infinity`, any number that overflows to a non-finite float such as `1e999`, integers over 100 digits, nesting deeper than 64), `schema_violation` (detail lists paths and type names, never values). `decide_record()` applies the item schema to one record. The contract is loaded with `load_contract()`, which reuses the schema profile of `scripts/ci/check-api-contract-drift.py` (imported by path, no side effects, as `check-source-onboarding.py` does), so `contracts/apis/mock-rest/openapi.json` and registered contracts such as `mock-legacy` work. The response-side validator checks type, `required`, declared properties and array `items`; extra properties are allowed (additive change is NON_BREAKING in 4.4.2).
- **Credentials: what is and is not protected.** The library never reads files or environment variables. Callers pass `auth_provider() -> {header: value}`, called on every attempt (rotation friendly); a provider failure is reported by exception type only, with no `__context__`/`__cause__`. Tests assert the token does not appear in exceptions, `repr`, log output or the replay key. `redact_url()` strips userinfo and fragments, replaces values of credential-like query names (heuristic list, including `pass`, `session`, `sid`, `otp`, `ak`, `sig`, `signature`, token variants) and replaces bare query items without `=`. NOT protected: `request(params=...)` will send any query parameter, including credentials, and the library does not stop that (only `replay_key()` and `paginate(params=...)` refuse credential-like names); secrets embedded in URL paths (for example `/bot<id>:<secret>/...`) and credentials under names the heuristic does not know are not redacted; an auth header is sent on same-origin redirects. Prefer header auth through `auth_provider`.
- **Transport safety.** Positive timeouts and deadlines are mandatory; response size is capped (`max_bytes`, default 8 MiB; declared `Content-Length` and the streamed read, including chunked bodies without a length); TLS uses `ssl.create_default_context()` and there is no option to disable verification; plain `http` is refused unless `allow_plaintext_loopback=True` and the host is exactly `localhost` or a parsed loopback IP literal (`127.0.0.1.evil.com` and IPv4-mapped IPv6 are refused; used by tests only); the client talks to one origin, follows redirects only for GET/HEAD within that origin (at most `max_redirects`, default 3, must be >= 0) and raises `RedirectRefused` for any other origin. `Content-Encoding` is not decoded (no decompression, so no decompression bomb).

What does NOT exist: Airflow DAG or `KubernetesPodOperator` integration and a runner image (OD-INT-3 is still only a proposal); credential injection from Kubernetes Secrets or Vault and rotation (only the injected-provider seam exists); OAuth2/OIDC/mTLS flows and API keys as query parameters (header-only auth is the supported path); page-number pagination, client-side token-bucket rate limiting, the circuit breaker and incremental watermarks of 4.3.2; the webhook path of 4.3.3; any write of raw payloads, provenance or quarantined batches to Bronze/SeaweedFS and emission of intake run records (`scripts/intake_reconcile.py`); non-JSON or file sources; any live API (G-INT-5 stays open for the runtime). Behaviour against real TLS endpoints, real certificate chains and real providers is not verified.

#### 4.3.5 Implemented Slice: data.go.kr Rust Extractor (Issue #77)

What exists (static, unit and loopback evidence only; no test contacts data.go.kr or a cluster): the Rust crate [`tools/datagokr`](../tools/datagokr/README.md), a library and the CLI `datagokr fetch|parse`, in a Cargo workspace at `tools/` with a committed `Cargo.lock`. The toolchain is pinned to 1.100.1 in `tools/rust-toolchain.toml`. `make tools-check` (the CI job `tools`, outside `make validate` because `cargo fetch` needs crates.io) runs `cargo fmt --check`, `cargo clippy -D warnings` and `cargo test --locked --offline`. The tests include a dependency license allow-list over every package in the lockfile. The crate ports the response handling of dasomel/egovframe-boot-starter-opendata (Apache-2.0) and closes, for data.go.kr only, three gaps that 4.3.4 lists for the Python extractor:
- **Page-number pagination** (`pageNo`/`numOfRows`). Pages are planned from `totalCount` with a max-pages guard that fails instead of truncating. A run is quarantined when `totalCount` changes between pages, a page echoes the wrong `pageNo`, a page has the wrong item count, or the final count differs.
- **An API key as a query parameter** (`serviceKey`). The key is read only from an environment variable or a file (a Secret mount), never from argv. The portal's encoded and decoded key forms are normalised and the key is percent-encoded exactly once, so a double-encoded key is refused. Logged URLs carry `serviceKey=REDACTED`. Every log line, the summary and quarantined bodies are scrubbed of the key where each character may appear as itself (case-sensitive), as `%HH` in either hex case, double-encoded as `%25HH`, `/` as JSON `\/` and `+` as a space, mixed freely; JSON `\uXXXX` escapes, HTML entities and partial keys are not recognised. Tests build those spellings by hand and assert that the key is absent from errors, `Debug` output, logged URLs and quarantined bodies. Only the key's own decoded copy is zeroized on drop; request URLs, HTTP buffers and the environment variable are not.
- **A client-side token bucket** (GCRA, tested with an injected clock).

It also parses JSON and XML envelopes, including the XML `OpenAPI_ServiceResponse` service-error envelope that the Java starter cannot read. It refuses a DOCTYPE, so there is no XXE. It normalises items in the forms an array, a single object, `""` and missing. Result codes are classified Ok / Retryable (`04 05 22`, HTTP 429 and 5xx) / Fail / Quarantine (`03` NODATA, a missing code, a non-envelope body), with each code documented in `src/result_code.rs`. Result code `000` (some newer APIs) is an unknown code and fails, as in Java. The plan uses the server-reported `numOfRows` of page 1, and a later page with another `numOfRows` is quarantined. Each attempt is bounded by a timeout and the whole run by a deadline; environment proxy variables are ignored. A page may hold at most 10,000 items by default (`--max-items-per-page`) and a bounded number of XML elements or JSON values and containers, counted before the tree is built; measured peak memory stays below about 90 MiB, so a runner pod needs a 256 MiB limit. Output is NDJSON, written through an `O_EXCL` temp file with an unpredictable name that is fsynced and renamed only after a complete run.

Dependency cooling (D4): every package in `tools/Cargo.lock` was checked on 2026-12-21 against the crates.io API (`/api/v1/crates/<name>/<version>`, `version.created_at`) with the cutoff "created before 2026-12-07T00:00:00Z" (at least 14 days old). `quick-xml` was lowered to 0.42.0 and eight transitive crates were locked to older versions to meet it. The youngest locked package is `serde_json` 1.0.156 (14.2 days). The check is manual and must be repeated when the lock changes.

What does NOT exist (owner decisions): an egress NetworkPolicy for `apis.data.go.kr`, a credential Secret and its rotation, a runner image, Airflow DAG wiring (OD-INT-3), landing in Bronze, and intake run records. The run-record contract needs platform-side counts and snapshot ids that an extractor cannot know, so a later runner emits them. Behaviour against the real portal is not verified.

---

### 4.4 OpenAPI-Driven Contract & Schema Governance (Issue #78)

#### 4.4.1 OpenAPI Specification Registration
External APIs must register their official specification (OpenAPI 3.0.x or 3.1.x) under `contracts/apis/<source_id>/openapi.yaml`:
- Source of truth: [OpenAPI Specification v3.1.0](https://spec.openapis.org/oas/v3.1.0.html) (accessed 2026-10-08; Apache-2.0 License).
- Essential OpenAPI objects utilized by Beluga:
  - `paths`: Defines endpoint URIs, path parameters, and query parameters (`oas:4.8.8`).
  - `operationId`: Unique identifier mapped to the ingestion pipeline operation (`oas:4.8.10`).
  - `responses`: HTTP status code schemas, specifically `200 OK` response payload schema (`oas:4.8.16`).
  - `components.schemas`: Reusable data schemas mapping to entity models (`oas:4.8.7, 4.8.24`).
  - `securitySchemes`: Declares OAuth2 flows, API keys, or HTTP bearer tokens (`oas:4.8.27`).

#### 4.4.2 Automated Contract Drift and Compatibility Checking
Beluga implements a schema contract validator (`scripts/ci/check-api-contract-drift.py`) comparing observed Bronze payload samples against the registered OpenAPI schema:
- **Non-Breaking Changes**:
  - Adding a new optional (non-required) field to the response schema.
  - Adding a new endpoint or operation.
- **Breaking Changes**:
  - Removing an existing response property.
  - Changing a property data type (e.g., `integer` → `string` or scalar → array).
  - Renaming an existing property.
- When breaking contract drift is detected at runtime:
  - The offending payload batch is routed to `<table_name>_quarantine`.
  - The intake control plane marks the ingestion run as `CONTRACT_DRIFT_QUARANTINED` and prevents promotion to Silver.

#### 4.4.3 Non-OpenAPI Fallback
For legacy APIs lacking OpenAPI specifications (SOAP, unstructured REST, proprietary RPC):
- Teams must declare a governed JSON Schema conforming to draft 2020-12 or an Open Data Contract Standard (ODCS v3.2.0) file as defined in [`data-contract-standard.md`](data-contract-standard.md).
- The contract validator applies the same drift rules against the declared JSON Schema.

#### 4.4.4 Implemented Slice: Registered JSON-Schema Contracts, Version Rule, Manifest Link (Issue #78)

Implemented offline in `scripts/ci/check-api-contract-drift.py`, `scripts/ci/check-source-onboarding.py` and `contracts/apis/` (run by `make validate`; static evidence only, nothing runs against a live API):

- **No-OpenAPI registration procedure.** Create `contracts/apis/<source_id>/contract.json` with `"beluga-contract": "json-schema/v1"`, `info.title` and `info.version` (strict `MAJOR.MINOR.PATCH`), optional `x-beluga-source`, an `operations` map keyed by operation ID (each with `responses` -> status -> `description` and an optional `schema`; the media type is implicitly `application/json`), and shared schemas under `$defs` referenced as `#/$defs/<Name>`. Schemas use the same bounded keyword profile as the OpenAPI path (explicit `type`, `properties`, `required`, `items`, annotations; other keywords are rejected). The validator normalizes the document to the same operation inventory, so the breaking/additive classification is identical. Declared and observed documents must use the same format. The synthetic example is `contracts/apis/mock-legacy/` (`contract.json`, `observed-additive.json`, `observed-breaking.json`). This is the draft-2020-12 subset only; ODCS files are not read by this validator (see `scripts/ci/check-data-contracts.py` for ODCS).
- **Version-bump rule.** Given the previous contract (`--base-ref <git ref>` or `--base-file <path>`, or env `API_CONTRACT_BASE_REF` / `API_CONTRACT_BASE_FILE`), the current contract's `info.version` must increase when the diff contains a BREAKING change, and may never decrease. Additive changes and annotation-only edits do not require a bump (a bump is allowed). Only strict increase is enforced, not which semver component. A contract absent at the base ref counts as new and passes, except for the rename/removal cases below. With no base the check prints `VERSION: SKIPPED` and exits 0 locally, mirroring `scripts/ci/check-license-change.py`; with `--require-base` (or `API_CONTRACT_REQUIRE_BASE=1`) a missing base, an unresolvable ref, an unparsable version or a format mismatch exits 2 (fail closed). `make validate` runs `check-api-contract-drift.py --all` with no arguments: the base ref is read from the environment only (never interpolated into the recipe, so a ref containing a quote cannot escape the shell quoting), and `.github/workflows/ci.yml` sets `API_CONTRACT_BASE_REF` to `origin/<base>` on pull requests only, so push runs skip the rule (same precedent as `LICENSE_BASE_REF`).
- **Coverage (`--all`).** The script discovers every `contracts/apis/<dir>/`: exactly one declared contract (`openapi.json` or `contract.json`) is required (a directory with neither, for example only `observed-*.json` fixtures, or with both, exits 2), `info.title` must be unique across directories, and the declared contract is compared with `observed-additive.json` (or itself when absent) plus the version rule. Other `observed-*.json` files must stay well-formed in the declared format (the negative fixtures are asserted in `tests/test_api_contract_drift.py`). A new contract directory is therefore covered without editing the Makefile; `tests/test_api_contract_drift.py` asserts the Makefile step is exactly this `--all` call. The layout is flat: `contracts/apis/<dir>/` holds exactly the declared contract and `observed-*.json` fixtures. Any file nested below a contract directory (for example `contracts/apis/x/v2/openapi.json`), or any `.json`/`.yaml`/`.yml` file (extension matched case-insensitively) that is not exactly `openapi.json`, `contract.json` or `observed-*.json` inside a contract directory (for example `openapi-v2.json`, `openapi.yaml`, `observed-x.JSON`, or any such file directly in `contracts/apis/`) exits 2 instead of being skipped. Other files such as `README.md` notes are allowed. Every discovery problem (including an unparsable declared contract or one without `info.title`) is reported as `ERROR: <path>: ...`, all of them in one run; the remaining valid directories are still checked, and the run still exits 2.
- **Renamed, moved or deleted contracts.** Contracts carry no stable id field (the `apiContract` manifest link points at a path, and `x-beluga-source` is descriptive), so identity is the pair (path, `info.title`) and neither is trusted alone; adding an id field would be a new schema convention. For a contract path absent at the base ref, the version rule runs against every candidate predecessor: each base contract with the same `info.title` (a rename or move that kept its title, reported as `treated as a rename/move`), each base contract whose path no longer exists in the working tree, and each base contract whose `info.title` no longer appears anywhere in the working tree (in the last two cases the base lost part of its identity, so any new path may be its successor, whatever its title). This closes the title swap (move A under a new title with a breaking change, add C with A's old title) and the decoy (move A under a new title, put an unrelated C with another title at A's old path): A's breaking change then fails at its new path unless the version increases. Residual limit of the (path, title) identity: if one file keeps BOTH A's old path and A's old title, A is treated as continued at that path (where it is still held to the version rule against A), and a retitled copy at a new path is an ordinary new contract; only review catches that case. Base contracts for this candidate search are read at the fork point, `git merge-base <base ref> HEAD` (with no merge base, for example in a shallow clone, the run exits 2 and asks for full history), so contracts added on the base after a stale branch forked do not look removed locally. In PR CI `HEAD` is the merge ref, whose merge-base with `origin/<base>` is the base tip, so CI semantics are unchanged. The per-path comparison of a contract that exists at the base ref still uses the base ref itself. A retitled rename that honours the version rule now passes without acknowledgement. When a comparison fails because the new contract is unrelated to a base contract that stays, or the break is accepted, acknowledge exactly that comparison with `--allow-new-contract <base path>=<new path>` (repeatable) or env `API_CONTRACT_ALLOW_NEW` (comma separated pairs). An acknowledgement covers only that pair, so it cannot excuse a different file; a bare path (the earlier form), a nested or non-contract path, or a self-pair exits 2, and an acknowledgement that matched no comparison prints a `WARNING`. In CI there is no PR-scoped way to pass an acknowledgement: `.github/workflows/ci.yml` does not set `API_CONTRACT_ALLOW_NEW`, so a PR author who needs one must add `API_CONTRACT_ALLOW_NEW: <base>=<new>` to the validate step's `env` in that same PR (a reviewed workflow edit, to be removed once merged) or otherwise change the contracts so the version rule passes. A comparison against a base whose title vanished can also hit a legitimate change, for example an in-place retitle shipped together with an unrelated new contract; that case needs the same pair acknowledgement. Deleting a contract that a `sources/**` manifest still references also fails in `check-source-onboarding.py` (`apiContract.contract not found`, covered by a unit test). A reviewer must still confirm each acknowledgement is legitimate.
- **Removal (`--all` with a base ref, Issue #91).** Every contract of the fork point (`git merge-base <base ref> HEAD`, as above) must still have its file, or a successor: a declared contract at a new path that either satisfies the version rule against it (same format; a breaking change needs a higher `info.version`) or is the `<new>` side of a matched `--allow-new-contract <that contract>=<new>` pair, whatever its title. One new contract succeeds at most one removed contract, also when pairs name it for several, and a contract that already existed at the base is never a successor. An accepted successor whose `info.title` differs from the removed one is announced with a `NOTICE` line (not a failure). Otherwise the run fails with `FAIL: <path>: API contract removed: expected ...; actual: ...` (exit 1; exit 2 if the contract also became invalid or the base copy of the removed contract cannot be read). This covers a deleted or moved directory and a removed `openapi.json`/`contract.json` with other files left behind; an empty, unparsable or operation-less replacement already exits 2. As in the data-contract gate, deletion is not supported: `policies/contract-approvals.json` approves only classification and retention changes and is not used here, and no approval type was added. So a pair for a removed contract does not only skip a comparison: it accepts `<new>` as the replacement. Limits: the check needs a base ref, so it runs in CI on pull requests only (push runs and a local `make validate` without `API_CONTRACT_BASE_REF` skip it); without a pair the successor test is the version rule alone, so an unrelated new contract with a high enough version passes and only review catches it.
- **Manifest field `apiContract`.** An optional object in `sources/**` manifests with exactly `contract` (a `contracts/apis/<source>/openapi.json` or `contract.json` path, the only files the drift gate discovers), `operationId` and `version`. `check-source-onboarding.py` fails when the file is missing, the operation ID does not exist in the contract, the version is not `MAJOR.MINOR.PATCH`, or it differs from the contract's `info.version`. It is optional because this onboarding slice only covers the relational shop CDC source, which has no API contract; the field is required when `sourceClass` is `external-api` (checked in code and unit tests, not reachable from the CDC adapter today). `sources/shop/shop-cdc.json` therefore does not carry it. No migration is needed for existing manifests; when an external-API adapter is added, its manifests must include the field.

Still open: the approval workflow for accepting a breaking change, generated connector contract tests, linking operation IDs into the release evidence bundle (contract versions are listed in its `contracts.json`), a consumer of the observed-payload drift summary below (no runner stores or alerts on it), and automatic base selection beyond the PR base ref.

**Observed-payload drift.** `DriftReport` in `scripts/api_extract.py` (the library of 4.3.4) lists the fields that the records of one run carry and the contract does not declare. Feed it every `Page` from `paginate()` and read `summary()`: `DriftSummary(operation_id, records_inspected, pages_not_inspected, undeclared, truncated)`, where `undeclared` is a sorted tuple of `(path, number of records)` such as `("$record.tags[].w", 2)`. Tested offline against the mock API in `tests/test_api_extract.py`; not tested against a live API.
- It reports only. `decide()` is unchanged, so an added field does not reject a record; wrong types and missing required fields are quarantined as before. Pages quarantined for `schema_violation` are inspected too (a renamed field appears there); pages quarantined or failed for another reason are only counted in `pages_not_inspected`.
- Values are never kept. Field names are provider input and can themselves be sensitive: non-printable characters and `\ . [ ]` are escaped, a name is cut at 64 characters (marked `...`), and at most 50 paths are kept (the first in sort order, with exact counts). `truncated: true` means the list is incomplete or a name was cut.
- Scope: records only, not the page envelope. An undeclared object or array is listed once, not its contents. An object declared without any property is free-form and its keys are not listed.
- `additionalProperties` (including `false`) is outside the supported schema profile, so such a contract is still rejected at load, as before.

---

### 4.5 Governed Data Intake Control Plane and Source-to-Platform Reconciliation (Issue #82)

#### 4.5.1 Ingestion Flow Lifecycle
The intake control plane tracks every data transfer execution across all source classes:
```
[PLANNED] ---> [EXTRACTING / INGESTING] ---> [LANDED_BRONZE]
                                                    |
                                          [RECONCILING]
                                           /         \
                             (Match OK)   /           \  (Mismatch / Drift)
                                         v             v
                                   [COMMITTED]    [QUARANTINED / FAILED]
                                         |             |
                                  (Trigger Silver)  (Alert Operator & Audit)
```

**Run Metadata Recorded**:
- `run_id`: UUIDv4 for the ingestion batch.
- `source_id`: Registered source identifier.
- `target_dataset`: Fully qualified Iceberg table (e.g., `bronze_shop.cdc_customers`).
- `execution_window`: `[window_start_ts, window_end_ts]`.
- `source_metrics`: Expected record count, expected byte volume, source checksum/hash.
- `platform_metrics`: Actual records written, Iceberg snapshot ID, data file count.
- `reconciliation_status`: `COMMITTED`, `QUARANTINED`, `MISMATCH_FLAGGED`.

#### 4.5.2 Source-to-Platform Reconciliation Mechanics
Reconciliation verifies that data transferred from the source matches the data committed in the lakehouse:

1. **Batch & API Ingestion Reconciliation**:
   - **Source Count**: Total rows extracted or returned by API pagination during the execution window.
   - **Platform Count**: Must be scoped to the exact commit or batch metadata produced by the run, rather than querying the latest table snapshot via `ORDER BY committed_at DESC LIMIT 1` (which introduces race conditions with concurrent writers). The ingestion task captures the specific Iceberg `snapshot_id` returned by the catalog commit response, or queries the batch partition directly:
     ```sql
     -- Query Iceberg table rows for the specific batch run
     SELECT COUNT(*) AS committed_records
     FROM iceberg.bronze_shop."cdc_customers"
     WHERE _batch_id = :run_id;

     -- Or query the specific snapshot ID returned by the catalog commit
     SELECT snapshot_id,
            summary['added-records'] AS added_records,
            summary['total-records'] AS total_records
     FROM iceberg.bronze_shop."cdc_customers$snapshots"
     WHERE snapshot_id = :committed_snapshot_id;
     ```
   - **Variance Check**:
     $$\text{Variance} = |\text{Source Record Count} - \text{Committed Batch Records}|$$
   - For batch and API extractions, acceptable tolerance is strictly **0%**. Any non-zero variance halts the pipeline and isolates the run.
2. **Streaming & CDC Ingestion Reconciliation**:
   - For continuous CDC (Debezium → Kafka → Flink → Iceberg), instantaneous counts diverge due to buffering and checkpoint intervals (30s checkpoint interval in `cdc_customers.sql:2`).
   - Furthermore, the source operational table's primary key count and append-only Bronze CDC event counts represent fundamentally different semantics: Bronze CDC records every insert, update, and delete event over time. A simple distinct primary key count on Bronze would fail to reflect deletions in the source database and would produce false discrepancies across snapshot/backfill boundaries.
   - Reconciliation boundary semantics:
     - **Boundary Alignment**: Evaluation must align against a consistent source transaction log sequence / LSN (Log Sequence Number) or high-watermark checkpoint.
     - **Evaluation Scope**:
       - *Event Delivery Verification*: Compares the number of change events emitted by Debezium up to source LSN `:target_lsn` against Kafka partition consumer offsets and Flink commit records.
       - *State Reconciliation*: Compares source database state at a consistent transaction snapshot (accounting for soft and hard deletes) against Silver deduplicated/compacted Iceberg tables materialized up to the corresponding LSN watermark, rather than raw Bronze event counts.
     - **Permissible Variance Threshold**: Strictly 0 missing events once change buffers drain (see Owner Decision OD-INT-4).
3. **Checksum and Volume Verification**:
   - For file ingestion (CSV/Parquet): S3 ETag is not an arbitrary SHA-256 hash. Per Amazon S3 Object API specifications (`https://docs.aws.amazon.com/AmazonS3/latest/API/API_Object.html`), ETag is an opaque string representing an MD5 digest only for single-part uploads, and a composite checksum with part counts for multipart uploads.
   - Therefore, pipeline verification must either:
     - Record explicit SHA-256 metadata headers on upload (e.g., `x-amz-checksum-sha256` or `x-amz-meta-sha256`) and compare against the source SHA-256 hash; or
     - Stream and re-hash the destination object bytes directly upon landing before marking reconciliation `COMMITTED` in `_source_ref`.

#### 4.5.3 Partial and Duplicate Transfer Handling
- **Partial Transfers**: If an API extraction terminates unexpectedly mid-page, the intake run is aborted. Because Bronze writes occur atomically per Airflow task batch or per Flink checkpoint commit, partial records from failed runs are never published to Silver.
- **Duplicate Deliveries**: At-least-once delivery from Kafka or API retries is deduplicated during the Bronze-to-Silver transformation using the source primary key and event timestamp (`medallion-architecture.md:65, 220-221`).

#### 4.5.4 Implemented Slice: Run-Record Contract and Offline Reconciliation Comparator (Issue #82)

What exists (offline, stdlib only, run by `make validate`; static evidence only, no cluster is contacted):
- **Run-record contract** `contracts/intake/run-record.schema.json`: `run_id` (lowercase UUIDv4), `source_id`, `target_dataset`, `flow_type` (`batch|api|cdc|file`), `status` (the eight lifecycle states of 4.5.1), `reconciliation_status`, `window_start`/`window_end`, `expected_count`, `received_count`, optional `source_checksum`/`platform_checksum` (SHA-256, both or neither), optional `snapshot_id` with `snapshot_added_records` and `snapshot_total_records` (the Iceberg `added-records`/`total-records` of 4.5.2; all three or none), `recorded_at`. All digits and patterns are ASCII-only. Timestamps are injected data. Additions not defined in 4.5.1: `flow_type`, `expected_total_records` (optional injected expectation of `total-records`) and `recorded_at`. Section 4.5.1 defines no per-table counts, so none are modelled; an `edge` flow type is not modelled and its definition is not verified.
- **Legal status pairs.** `reconciliation_status` must be absent for `PLANNED`, `EXTRACTING`, `INGESTING`, `LANDED_BRONZE` and `FAILED`; absent or `MISMATCH_FLAGGED` for `RECONCILING`; exactly `COMMITTED` for `COMMITTED`; `QUARANTINED` or `MISMATCH_FLAGGED` for `QUARANTINED`. Any other pair is malformed (exit 2).
- **Comparator** `scripts/intake_reconcile.py <records.json>...` prints one deterministic JSON verdict per record with reason text and never reads the clock. Verdicts, first match wins when several apply (all reasons are listed): `partial` (`PLANNED`/`EXTRACTING`/`INGESTING`/`FAILED`), `pending` (`LANDED_BRONZE`/`RECONCILING`, not yet reconciled), `mismatch_flagged`, `quarantined`, `duplicate` (received above expected, or a repeated `run_id`, including a replay with different counts), `checksum_mismatch`, `snapshot_mismatch` (snapshot `added-records` differs from `received_count`, or `total-records` differs from `expected_total_records`), `missing` (received below expected), `unverified`, `matched`. Only a `COMMITTED` record with `reconciliation_status COMMITTED`, agreeing counts and verification evidence is `matched`. Exit codes: 0 all matched, 1 any other verdict, 2 malformed input (bad UUID, `source_id` that is not the `name` of a manifest under `sources/`, inverted window, unknown field, illegal status pair, partial checksum or snapshot group, non-ASCII digits). Malformed records are not judged.
- **Evidence rule.** Section 4.5.2 item 3 requires checksum or volume verification before `COMMITTED`. A `COMMITTED` record therefore needs both checksums or the snapshot triple, otherwise it is `unverified`. Whether a checksum or the snapshot is the right evidence per flow type is not decided by this slice.
- **Tolerance** is 0 by default (OD-INT-4 Option A; 4.5.2 requires strictly 0 for batch/API and for CDC after buffer drain) and the committed fixtures use 0. `--tolerance-percent` takes a plain decimal up to 5 (larger values or fractions, exponents and underscores exit 2). It forgives only under-delivery of `cdc` flows; over-delivery stays `duplicate`, and batch, API and file flows stay at 0. When it changes a result the run is listed in the output field `tolerance_applied` (per result and top level) and a warning is written to stderr. OD-INT-4 is still a proposal that needs owner confirmation; this slice does not settle it, and the 5 percent cap is a safety limit of this tool, not a value from the proposal.
- **Fixtures and tests** `tests/fixtures/intake-run-records/` and `tests/test_intake_reconcile.py` cover a good run, a deliberate mismatch (5.4 style), a duplicate transfer, a partial transfer, pending, quarantined and mismatch-flagged runs, a `COMMITTED` run without evidence, checksum and snapshot mismatches, a repeated `run_id`, a replay with different counts, over-delivery with tolerance, an unknown source id, a bad UUID, an inverted window, illegal status pairs and non-ASCII digits, and assert the failure reason text. `make validate` runs the good fixture and every negative fixture and requires exit 1 or 2 respectively. The test also compares the JSON Schema file with the validator (required fields, enums, types, minimums, patterns and formats).

What does NOT exist (after 4.5.5): live reconciliation of any table other than `public.orders` -> `iceberg.lake.orders`; emission of run records by Airflow DAGs or Flink jobs (needs a design decision on where the record is written and by whom); status persistence or lifecycle visibility in a UI; freshness/SLA violations surfaced to the catalog or quality metadata; blocking of the Silver DAG on a non-matched verdict; CDC LSN-aligned reconciliation (4.5.2 item 2); window gap or overlap detection between runs. The `docs/data-quality-framework.md` gap G5 changes only in that a run-record contract now exists; nothing emits run identifiers yet.

#### 4.5.5 Implemented Slice: Read-only Live Reconciliation of shop-cdc Orders (Issue #82)

What exists (live, read-only, no opt-in; evidence grade: live cluster):
- **Probe** `scripts/ops/intake_reconcile_live.py`, run by `tests/50-intake-reconcile-live.sh` (in `tests/run-all.sh`). Source: `order_id` of `public.orders` via `kubectl exec psql` on the CNPG primary as `postgres`, inside `BEGIN READ ONLY` with `statement_timeout` 20s (the `tests/33` exec path). Lake: `order_id` of `iceberg.lake.orders` through Trino as `beluga-analyst` via the gateway (`live_checks.internal_query`, the read that `tests/07` case 2 proves), pinned with `FOR VERSION AS OF` to the snapshot the catalog reader returned just before. If that catalog read fails, the query runs unpinned against the snapshot current when Trino plans it, and the summary prints `pinned: false` with the reason; the verdict stays valid because one query reads one snapshot, but the snapshot diagnostic is then unavailable. Each side reads at most 100000 keys (`--max-keys`; 100x the generator's `maxOrders` 1000); more, or an empty side, fails closed (exit 2).
- **Bracketing.** Every attempt reads source, then Iceberg, then source, and keeps a history of observed source key sets. `matched` needs the Iceberg keys to equal a source key set that was still current within 60s (two 30s Flink checkpoint intervals of `cdc_orders.sql`) before the Iceberg read; the lag is reported. Comparing only with the source of the same bracket is not enough: on 2026-12-21, with the shop generator on, 47 stable brackets in 300s found Iceberg exactly one generator delete+insert pair behind the source (the generator changes order keys about every 30s, the sink commits every 30s), and only one bracket matched. A difference counts as a mismatch only if the same keys are missing (or extra or duplicated) in every stable bracket (source unchanged across the bracket) over at least 60s of Iceberg reads. Otherwise, after the 300s deadline (ten checkpoint intervals), the run is `RECONCILING` and the verdict is `pending`, never a mismatch. The remaining time is checked before every sub-call and each transport clamps its timeout to it, so a slow attempt cannot run past the deadline by more than the 15s exec margin of `internal_query`; an attempt cut short is discarded.
- **Verdict.** One run record (`flow_type cdc`, `source_id shop-cdc`, `target_dataset lake.orders`, counts and SHA-256 checksums over the sorted keys) is validated and judged with `validate_record`/`reconcile` imported from `scripts/intake_reconcile.py`; the comparator's precedence applies (a missing key with a checksum difference reports `checksum_mismatch`, and the reasons also name the count variance). Exit codes are the comparator's: 0 matched, 1 any other verdict, 2 cannot judge.
- **Snapshot diagnostic.** `beluga-analyst` is denied `orders$snapshots` (OPA default-deny; `PERMISSION_DENIED`, read live 2026-12-21), so the current snapshot summary is read from the Lakekeeper REST catalog with the `manager-catalog-reader` client (the `tests/30` path; listed in `docs/privileged-access-inventory.md`). It is printed, never judged: the record carries no snapshot fields.
- **Observed: `total-records` is not the row count on this table.** `lake.orders` is format-version 2 with `write.upsert.enabled`, so updates and deletes are equality and position deletes and `total-records` counts data-file rows before them. Live on 2026-12-21: `total-records` 1287 and 1328 (`total-equality-deletes` 208 and 238, `total-position-deletes` 182 and 208) while `count(*)` at the same snapshot was 1001; after a rewrite between runs (`total-data-files` 120 to 12), 1012 to 1031 against 1001 rows (22 equality deletes). `added-records` is the per-commit delta (3). Neither can serve as the platform count of a CDC upsert table; the key count at a pinned snapshot does.
- **Unit tests** `tests/test_intake_reconcile_live.py` (in `make validate`) cover match, a missing key, an extra key, a duplicated lake row, a swapped key, a moving source (`pending`), a difference younger than the settle window (`pending`), a match against a recent source state with lag, a stale source state that must not match, empty sides and the key cap (fail closed), a non-integer key, an order-independent checksum, a failing snapshot read (unpinned fallback, `pinned: false`), the pinned path, the deadline checked before every sub-call (fake clock), `CHECKPOINT_SECONDS` equal to the interval in `cdc_orders.sql`, and a record the contract rejects.
- **Live run** (2026-12-21 08:35:22Z, Vagrant, branch based on main dc427954): `tests/50` exit 0, `matched`, 1001 source keys = 1001 Iceberg keys, lag 5.2s, snapshot `total-records` 1031.

Not covered: CDC LSN-aligned reconciliation (4.5.2 item 2: the history window approximates the watermark from the checkpoint interval instead of an LSN), column values (only keys are compared, so a lost update is not detected), `public.customers` (analysts are denied `lake.customers`), and emission or persistence of the run record.

---

## 5. Verification and Test Ideas

### 5.1 Test 1: Source Onboarding Preflight Gate (Static CI)
- **Goal**: Verify that invalid source registrations are rejected before merge.
- **Method**: Run CI validator against a test source YAML lacking `owner` and `classification`.
- **Expected Outcome**: Validation fails with non-zero exit code reporting missing mandatory metadata fields per `policies/data-standards.yaml`.

### 5.2 Test 2: Database Schema Introspection on Live PostgreSQL
- **Goal**: Verify that least-privilege reflection extracts keys, constraints, and types matching `shop-schema.sql`.
- **Method**: Execute profiling script targeting `postgres-main-rw.database.svc.cluster.local:5432/shop` using read-only role.
- **Expected Outcome**: Produced JSON schema reflects `customers` table with PK `customer_id`, columns `name`, `email`, `city`, `created_at`, flagging `email` and `name` as PII candidates.

### 5.3 Test 3: Hermetic Mock OpenAPI Connector & Drift Test
- **Goal**: Verify API connector pagination, retry logic, and contract drift detection without external network dependencies.
- **Method**: Stand up a local Python mock HTTP server delivering paginated responses matching an OpenAPI 3.1.0 specification. In phase 2, inject a breaking schema change (remove a required property).
- **Expected Outcome**: Phase 1 completes ingestion with 100% record match. Phase 2 detects breaking drift, routes payload to quarantine, and marks status `CONTRACT_DRIFT_QUARANTINED`.

### 5.4 Test 4: Deliberate Ingestion Mismatch Reconciliation Test
- **Goal**: Verify that source-vs-platform reconciliation catches record count mismatches.
- **Method**: Ingest 100 records into a mock Bronze table, but inject a manifest declaring 105 expected records.
- **Expected Outcome**: Intake control plane flags a variance of 5 records, sets status `MISMATCH_FLAGGED`, logs reconciliation audit evidence, and blocks downstream Silver DAG execution.

---

## 6. Owner Decisions Remaining

| Decision ID | Topic | Options Considered | Recommendation | Rationale |
|---|---|---|---|---|
| **OD-INT-1** | Source registration store | (A) GitOps YAML directory (`sources/**/*.yaml`)<br>(B) Database table / OpenMetadata REST API only | **Option A: GitOps YAML baseline** | Ensures PR review, change history, and CI validation before runtime synchronization to OpenMetadata. |
| **OD-INT-2** | Profiling execution engine | (A) Airflow `KubernetesPodOperator` with Python/SQLAlchemy<br>(B) OpenMetadata built-in Ingestion Framework | **Option A: Airflow Pod Operator** | Keeps orchestration centralized in Airflow and works in resource-constrained profiles where OpenMetadata ingestion is disabled. |
| **OD-INT-3** | External API ingestion runtime | (A) Airflow scheduled batch pods for polling APIs<br>(B) Dedicated long-running microservice daemon | **Option A: Airflow scheduled pods** | Minimizes idle memory footprint; ephemeral pods run on demand and exit upon completion. |
| **OD-INT-4** | CDC reconciliation tolerance | (A) Strict 0% difference after buffer drain window<br>(B) Heuristic threshold (e.g., ±0.1%) | **Option A: Strict 0% after buffer drain** | Prevents silent data loss in transactional tables (`customers`, `orders`). |
| **OD-INT-5** | Bronze raw payload storage format | (A) String (UTF-8 JSON string)<br>(B) Binary (gzip/zstd compressed byte array) | **Option A: String** | Compatible with Iceberg format-version 2 without proprietary variant types, matching `medallion-architecture.md:92`. |
| **OD-INT-6** | Database profiling driver licensing | (A) Adopt `asyncpg` (Apache-2.0) and `python-oracledb` (Apache-2.0/UPL) within current license baseline; submit policy change review for MIT (`PyMySQL`)<br>(B) Expand `policies/license-policy.yaml` to include MIT and LGPL for profiling container images<br>(C) Defer non-Postgres profiling | **Option A: Apache-2.0 drivers baseline + formal license change review** | Maintains compliance with current `policies/license-policy.yaml` approved licenses while establishing an auditable approval trail for dialect drivers. |

---

## 7. Ordered Follow-up Implementation Tasks

1. **Task 1: Source Registration Schema & CI Preflight Validator**
   - Implement JSON Schema / Pydantic validator `scripts/ci/check-source-definitions.py` validating `sources/**/*.yaml` for required fields (`owner`, `classification`, `freshnessSLA`, `retention`).
   - *Acceptance Test Idea*: Validator passes on valid source fixture and fails on fixture missing `classification`.
2. **Task 2: Least-Privilege PostgreSQL Discovery & Profiling Script**
   - Create containerized discovery script connecting to `shop` database, outputting canonical schema JSON and identifying PII candidate columns.
   - *Acceptance Test Idea*: Run script against `postgres-main`; verify generated schema matches table definitions in `shop-schema.sql:1-48`.
3. **Task 3: OpenAPI Contract Drift Validator**
   - Implement CLI tool comparing sample JSON payloads against OpenAPI 3.1.0 schemas, reporting breaking vs non-breaking changes.
   - *Acceptance Test Idea*: Unit test validates that removing a field produces an exit code 1 with breaking change description.
4. **Task 4: Reference Airflow API Intake & Reconciliation DAG**
   - Build a reference Airflow DAG that fetches records from a mock API, appends them to a Bronze Iceberg table, queries Iceberg `$snapshots` metadata, and verifies row-count equality.
   - *Acceptance Test Idea*: DAG completes successfully on matching counts, and halts with alert on artificially injected count mismatch.

---

## 8. Sources

### 8.1 External Specifications and Standards
- [S1] OpenAPI Initiative, *OpenAPI Specification v3.1.0*, https://spec.openapis.org/oas/v3.1.0.html (accessed 2026-10-08). Apache License 2.0. Sections read: 4.8.7 Components, 4.8.8 Paths, 4.8.10 Operation, 4.8.16 Responses, 4.8.24 Schema Object, 4.8.27 Security Scheme.
- [S2] Databricks, *What is the medallion lakehouse architecture?*, https://docs.databricks.com/aws/en/lakehouse/medallion (accessed 2026-10-07).
- [S3] Apache Iceberg, *Iceberg Table Spec v2*, https://iceberg.apache.org/spec/ (accessed 2026-10-07).
- [S4] Open Data Contract Standard, https://github.com/bitol-io/open-data-contract-standard (accessed 2026-10-07). Apache License 2.0.

### 8.2 Repository Sources (Verified at Commit `d424c38`)
- Debezium Deployment & Registration: `gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml:120-275`.
- Flink SQL Streaming Ingestion: `gitops/charts/beluga-data/files/flink-sql/cdc_customers.sql:1-62`, `cdc_orders.sql:1-67`.
- Airflow Operator & RBAC: `gitops/charts/beluga-data/templates/07-airflow.yaml:1-60`.
- Maintenance DAG: `gitops/charts/beluga-data/files/dags/iceberg_maintenance.py:1-53`.
- Lakekeeper Bootstrap: `gitops/charts/beluga-data/templates/12-lakekeeper-bootstrap.yaml:1-120`.
- OpenMetadata & OpenSearch: `gitops/charts/beluga-data/templates/11-openmetadata.yaml:1-348`.
- Governance Baseline: `policies/data-standards.yaml:1-117`.
- Component Versions: `VERSIONS.md:1-60`.
- Network Policy Lakekeeper: `gitops/charts/beluga-data/templates/04b-lakehouse-network-policy.yaml:1-50`.

### 8.3 Live Cluster Verification (Verified 2026-10-08)
- Pods running in namespaces `streaming`, `database`, `orchestration`, `lakehouse`, `governance`, `storage`, and `analytics` verified via `kubectl get pods -A` using kubeconfig `/private/tmp/claude-501/-Users-m-Documents-IdeaProjects-20-dasomel-mdp/428036c9-2f2b-4b75-b009-3cf5a1d348da/scratchpad/kubeconfig`.
- *Items Not Verified Live*: Specific Debezium internal replication slot lag, Oracle/MSSQL live database connections (external systems not provisioned in local VM), live external OpenAPI endpoint network reachability.
