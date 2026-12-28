# Architecture

> 2026-10-15: bare `#N` issue numbers in this document are the old beluga-manager numbers; open issues moved to beluga #239-#260 (e.g. #1 is now #239, #12 #242; see the [mapping](https://github.com/dasomel/beluga/issues/239#issuecomment-6186301298)).

Beluga Manager is the integration and control-plane layer of the Beluga Data Platform.

The architecture separates the user experience, Beluga Domain API, integration adapters, and authoritative platform services.

```mermaid
flowchart TB
    U["Platform user"] --> F["Manager frontend"]
    F --> API["Beluga Domain API"]
    API --> D["Pipeline · Data Asset · Service · Operations"]
    D --> A["Capability-aware adapters"]
    A --> K["Kubernetes and platform APIs"]
    A --> DATA["Kafka · Flink · Iceberg · Trino"]
    A --> OPS["Airflow · Observability"]
```

The frontend and the Domain API are implemented and deployed by the `beluga-platform` chart.
Many adapters are still missing or opt-in; the [implementation status](IMPLEMENTATION-STATUS.md)
is authoritative for what is executable today.

## Design Principles

1. **API-first integration** — use authoritative APIs exposed by each component.
2. **Unified domain model** — correlate multiple OSS APIs into Beluga concepts.
3. **No unnecessary duplication** — do not turn Manager into another metadata platform.
4. **Locale-neutral API** — localization happens in the Frontend.
5. **Capability-aware integration** — detect supported API features and versions.
6. **Explicit correlation** — uncertain relationships must not be presented as authoritative facts.
7. **Air-gapped friendly** — dependencies and runtime assets must be controllable for self-hosted environments.

## Navigation / Information Architecture

Adopted direction for issue #12, drawing on Narwhal Portal's Architecture/Operations/Security/Logs/
SSO experience and this platform's data-platform character. **Shipped today** (`src/web/App.tsx`,
2026-09-19): Overview, Services, Pipelines, Data (catalog), Query, Policy, SSO. **Shipped**:
Architecture (issue #18 — separate data pipeline and Kubernetes infrastructure graphs; the infrastructure graph links resources only to their owning namespace, since the Resource schema has no workload/pod/service/PVC relationship fields, so those relations are not drawn) and the first
Operations slice (issue #19 — Kubernetes resource list, event timeline, and resource/service/pipeline
drill-down). Log links open only when an upstream URL is configured on the resource; Manager stores no
logs. Issue #12 is not fully closed
by this — it stays open until #18 and #19 exist — but the direction itself is adopted, not proposed:
data-platform concepts are first-class primary navigation, Kubernetes operational detail is scoped
under Operations rather than promoted to a top-level section, and specialist OSS UIs are reached by
embed/link/API integration rather than reimplemented.

## First Vertical Slice

The first end-to-end product validation is:

`Source → Kafka → Flink → Iceberg → Trino`

The goal is to represent this flow as one Beluga Pipeline instead of requiring users to move between multiple specialist UIs.

See the [Korean architecture document](architecture-ko.md) for the Korean version.

## Ownership Boundaries

| Area | Owner |
|---|---|
| Unified navigation and domain models | Beluga Manager |
| Workload and service desired state | Beluga GitOps / Kubernetes |
| Stream and lakehouse runtime state | Kafka, Flink, Iceberg and Trino APIs |
| Scheduling state | Airflow API |
| Metrics, logs and traces | Observability backends |

Manager correlates these sources but does not silently copy them into a competing system
of record. Derived or uncertain relationships must retain provenance and confidence.

## Authentication Boundary (D-MSSO-6/7/12)

The Domain API authenticates every `/api/v1/*` request except health, `openapi.json` and `docs` with a Keycloak-issued bearer JWT (RS256 pinned, realm JWKS, exact issuer, audience containing `beluga-manager`). Identity is only what the verified token says; cookies and gateway-forwarded headers are never trusted. Authorization for future write routes is in-process and deny-by-default (`requireGroup('admins')`). `GET /api/v1/sso` reads the declared SSO state from GitHub `main` (blob and commit SHA, bounded stale window) in the cluster and from the local file in development. Details and variables: [API reference](api-reference.md#authentication-and-sso-source-d-msso-6-d-msso-12).

## OSS API to Domain Model Mapping

This section describes the code as it is. Paths are relative to `manager/packages/domain-api/src/` unless they
start with `gitops/`, `policies/`, `scripts/` or `tests/`. "Deployed" means the `beluga-platform` chart defaults
(`gitops/charts/beluga-platform/templates/manager.yaml`, `values.yaml`). It is not a live observation.

Every adapter is opt-in (`wiring.ts`, `adapters/runtime.ts`, `adapters/upstream/config.ts`). Without its
configuration a domain serves hand-written fixtures (`stub-data/`) or, for query history, returns 503.
`GET /api/v1/health` reports the wiring in `components`.

### Flink

| Endpoint or client | Domain entity and fields | Correlation key |
|---|---|---|
| `GET /overview` (`adapters/flink/client.ts`, `adapter.ts`) | `Service` `svc-flink`: `version`, `status`, `keyMetrics` (TaskManagers, slots, running jobs) | fixed id `svc-flink` |
| `GET /jobs/overview` | `Pipeline` (one per job): `id` `pl-flink-<jid>`, `name`, `status`, `lastUpdatedAt`; `PipelineJob`: `id` `job-flink-<jid>`, `name`, `lastRun` | Flink `jid` |
| `GET /jobs/{jobid}` | `PipelineStage` with `entity` `iceberg-table`, id `table-<slug>`; one `job-writes-table` link (`adapters/flink/mapping.ts`) | `IcebergSink <name>` in a job graph vertex name |

Not connected: Kafka source topics (the client reads no topics or labels, so there is no `topic-feeds-job` link),
checkpoints, exceptions, `relatedResourceIds` (always empty). Deployed: on (`BELUGA_FLINK_REST_URL`).

### Trino

| Endpoint or client | Domain entity and fields | Correlation key |
|---|---|---|
| `GET /v1/query` (`adapters/upstream/trinoQueryHistory.ts`) | `QueryHistoryEntry`: `id`, `sql` (literals masked), `state` | `queryId`; linked to no asset or pipeline |
| `POST /v1/statement` with one constant query on `iceberg.gold_shop.dbt_run_audit` (`adapters/upstream/dbtRunReader.ts`) | `DataAsset` detail `quality` (`adapters/measuredQuality.ts`) | `<catalog>.<schema>.<table>` from the asset id; dbt test node id prefix |
| none (Kubernetes deployments, see below) | `Service` `svc-trino`: `status`, `endpoint` | fixed id |

`GET /api/v1/data-assets/{id}/query-context` does not call Trino. It builds SQL from the asset's `catalog`,
`namespace` and `name` (`routes/queryContext.ts`). Not connected: Trino catalog, schema or table metadata, the
Trino version, and any `table-served-by-catalog` link from a live source. Trino filters `/v1/query` to the calling
identity, so the deployed history holds only queries of the `manager-query-history` identity, which runs none: the list
is normally empty. Deployed: history and quality on.

### Lakekeeper (Iceberg REST)

| Endpoint or client | Domain entity and fields | Correlation key |
|---|---|---|
| `GET /v1/config?warehouse=`, `/namespaces`, `/namespaces/{ns}/tables` (`adapters/upstream/lakekeeperCatalog.ts`) | `DataAsset` of kind `catalog`, `schema`, `table`: `id`, `name`, `catalog`, `namespace`, `parentId`, `path`; `status` `unknown` | derived id `asset-<kind>-<catalog>.<ns>.<table>` (`lib/assetId.ts`) |
| `GET .../tables/{table}` | detail `columns`, `location`, `format`, `metadataSummary` (`lakekeeperMapping.ts`); skipped when `BELUGA_LAKEKEEPER_NAMES_ONLY=true` | same id |
| `GET .../tables/{table}?snapshots=refs` (`adapters/upstream/lakekeeperFreshness.ts`) | the sink table's `PipelineStage`: `status`, `detail` | first segment of the Flink sink name, mapped to a warehouse by `BELUGA_FLINK_SINK_WAREHOUSES` |

Not connected: Kafka topics as data assets (the live source replaces the fixtures, so it lists no topic),
`childCount` (always `null`), per-user node filtering. Deployed: on, names only, `iceberg=lake`,
`lakekeeper=lake`. The deployed detail therefore has no columns, location or format.

The table detail also has `governance` (`adapters/declaredGovernance.ts`): owner, classification, targets,
columns and `upstream`/`downstream` lineage. It is generated at build time from `policies/data-standards.yaml`,
joined by `<catalog>.<schema>.<table>`, and marked `basis: "declared"`. No OSS API is involved.

### Kafka

| Endpoint or client | Domain entity and fields | Correlation key |
|---|---|---|
| Kubernetes `GET` of the Strimzi `Kafka` CR `streaming/beluga-kafka` (`adapters/kubeWorkload.ts`) | `Service` `svc-kafka`: `status`, `keyMetrics` `ready`/`desired` (counted in CRs) | fixed name |

There is no Kafka client and no Kafka adapter. Topics, consumer groups, brokers, lag, the Kafka version and Kafka
Connect (Debezium) are not read. Kafka topics exist only in fixtures and in declared lineage.

### Airflow

| Endpoint or client | Domain entity and fields | Correlation key |
|---|---|---|
| Kubernetes `GET` of the deployment `orchestration/airflow-webserver` (`adapters/kubeWorkload.ts`) | `Service` `svc-airflow`: `status`, `keyMetrics` | fixed name |

There is no Airflow API client. DAGs, runs and tasks are not read. `PipelineJob.kind` `airflow` and the
`dag-triggers-job` relation appear only in fixtures. `version` is `null`.

### Kubernetes

| Endpoint or client | Domain entity and fields | Correlation key |
|---|---|---|
| `GET /readyz`, `GET` of named deployments, statefulsets and the `Kafka` CR (`adapters/kubeWorkload.ts`) | `Service` (all except `svc-flink`): `status`, `namespace`, `workloadRef`, `keyMetrics` | fixed service-to-workload map `WORKLOADS` |
| list deployments, statefulsets, jobs in `analytics`, `orchestration`, `lakehouse`, `streaming` (`adapters/kubeResources.ts`) | `Resource` (`Workload`, `Job`): `id`, `name`, `namespace`, `status` | `kubernetes:<ns>/<kind>/<name>` |
| list core `events` in the same namespaces; `GET` of two Argo CD Applications (`adapters/kubeEvents.ts`) | `Event`: `timestamp`, `severity`, `message`, `relatedResourceId`, `source` | involved object, same id form |

Not connected: pods, services, endpoints, PVCs, CPU and memory, log URLs. Live resources have
`relatedServiceId` and `relatedPipelineId` `null`. Live events have both `null`. Live services report
`version` `null` and `dependencies` `[]`. Deployed: on (`KUBE_API_*`).

Superset and observability use the same Kubernetes workload read. Alerts, decisions, policies and SSO do not come
from the six APIs above (see the [API reference](api-reference.md)).

### Aggregation and correlation rules

Services (`adapters/registry.ts`, `adapters/kubeWorkload.ts`, `compat/`):

- The registry filters by `type` before it calls adapters. `status` is filtered after the health read. An adapter
  that fails or exceeds 3000 ms gives `unknown`.
- Workloads: all desired replicas ready is `healthy`. Nothing available is `unavailable`. Otherwise `degraded`.
  A failed read is `unknown`. A missing required workload is never `healthy`. Observability missing only some of
  its workloads is `degraded`. Ready replicas are the minimum of ready, updated and available replicas of the
  observed generation.
- The registry adds a `Compatibility` key metric. It does not change `status`.

Pipelines (`adapters/flink/mapping.ts`, `adapters/sinkFreshness.ts`, `routes/pipelines.ts`):

- One Flink job is one Pipeline. Manager does not merge jobs into one end-to-end Pipeline.
- `Pipeline.status` comes from the Flink job state only ([state table](api-reference.md#upstream-adapters-flink-opt-in-read-only)).
  Stage freshness does not change it.
- Sink stage status: data commit within the threshold (default 15 minutes) `healthy`; older or never committed
  `stale`; table missing `unavailable`; compaction, unmapped catalog or unreadable catalog `unknown`.
- `Pipeline.correlation` is `method: "inferred"` with the lowest link confidence, or 0.3 with no link.
- Live and fixture pipelines are never mixed. While Flink is enabled, fixture events, resources and decisions get
  `relatedPipelineId: null` (`app.ts`).

Links (`correlation/rules.ts`):

| Relation | Declared label (0.95) | Name key otherwise (0.6, or 0.3 when ambiguous) | Live input today |
|---|---|---|---|
| `topic-feeds-job` | `beluga.io/source-topic` on the job | first non-generic token of both names | none |
| `job-writes-table` | `beluga.io/sink-table` on the job | job: same; table: from the last dot segment | Flink job graph, name key only |
| `table-served-by-catalog` | `beluga.io/trino-catalog` on the table | table: from the first dot segment | none |
| `dag-triggers-job` | `beluga.io/triggers-job` on the DAG | first non-generic token | none |

A label that matches no single target gives no link and no name fallback. A label comparison and a name key ignore
case. Ambiguity means either side has more than one candidate. Live Flink jobs are correlated one job at a time,
with `BELUGA_FLINK_JOB_NAME_PREFIX` (`beluga-`) removed first and empty labels.

## Minimal End-to-End Pipeline: Shop CDC

The shipped order pipeline, with the names used by the charts:

| Step | Concrete entity | Declared in | What Manager shows |
|---|---|---|---|
| Source table | PostgreSQL database `shop`, table `public.orders` | `gitops/charts/beluga-data/files/shop-schema.sql` | only a declared upstream node `postgres.public.orders` on the Iceberg table |
| Connector | Kafka Connect connector `shop-cdc` (slot `beluga_shop_slot`, publication `dbz_publication`), in deployment `streaming/debezium-connect`, registered by Job `debezium-register-shop` | `gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml` | the deployment as a `Resource`; not the connector or its task state |
| Topic | `cdc.shop.public.orders` (`KafkaTopic` `cdc-shop-orders`) | `templates/03-source-topics.yaml` | only a declared upstream node `kafka.cdc.shop.public.orders` |
| Flink job | `beluga-cdc_orders`, consumer group `flink-cdc-orders-group` | `files/flink-sql/cdc_orders.sql` | live `Pipeline` and `PipelineJob`; declared node `flink.cdc_orders` |
| Iceberg table | Flink name `lakekeeper.lake.orders`; Trino name `iceberg.lake.orders`; warehouse `lake` | same file | pipeline stage with `entity.id` `table-lakekeeper-lake-orders`; `DataAsset` `asset-table-iceberg.lake.orders` |

`templates/` and `files/` are under `gitops/charts/beluga-data/`. The connector also captures `public.customers`
(topic `cdc.shop.public.customers`, job `beluga-cdc_customers`, table `lake.customers`) and
`public.cdc_heartbeat`.

Manager does not join the pipeline entity `table-lakekeeper-lake-orders` to the data asset
`asset-table-iceberg.lake.orders`. The two ids use different catalog names. The source, connector and topic are not
linked to the live Pipeline.

### Read-only verification steps

Steps 2, 3 and 4 were run on the Vagrant cluster on 2026-12-28 and gave the results below; the Iceberg stage was
`healthy`. Step 5 was not run. Run them from the repository root.

1. Make an isolated kubeconfig, as the root `AGENTS.md` requires:

   ```bash
   kubectl --kubeconfig .kube/config config view --minify --flatten > /tmp/beluga-kubeconfig.yaml
   export KUBECONFIG=/tmp/beluga-kubeconfig.yaml
   ```

2. `bash tests/02-ingest-cdc.sh`: connector and task `RUNNING`, CDC topics present, replication slot active,
   topic end offsets advancing while the shop generator runs.
3. `bash tests/03-stream-iceberg.sh`: Lakekeeper running, at least one `RUNNING` Flink job, no duplicate jobs.
   It does not check the job by name.
4. Sign in to `https://manager.local.beluga.internal` and read, or call with that session's bearer token:

   | Request | Expected from the code |
   |---|---|
   | `GET /api/v1/health` | `components.flink` and `components.lakekeeper` are `live` |
   | `GET /api/v1/pipelines` | a pipeline named `beluga-cdc_orders` with a `job-writes-table` link to `table-lakekeeper-lake-orders` (`name-convention`, 0.6) and an Iceberg stage `healthy` or `stale` (`unknown` if the last commit is a compaction) |
   | `GET /api/v1/data-assets/asset-table-iceberg.lake.orders` | `governance.upstream` lists `postgres.public.orders`, `kafka.cdc.shop.public.orders` and `flink.cdc_orders` |
   | `GET /api/v1/resources?namespace=streaming&pageSize=100` | a `Workload` named `debezium-connect` |

5. In SQL Lab, run `SELECT max(updated_at) FROM iceberg.lake.orders` and compare it with the source.

No existing test asserts the `GET /api/v1/pipelines` result of step 4. `tests/33-pipeline-e2e.sh`
(`PIPELINE_E2E=1`) follows one order through `shop-cdc`, the topic and `iceberg.lake.orders`. It inserts, updates
and deletes a row, so it is not read-only, and it does not call Manager. `tests/30-manager-lakekeeper-assets.sh`
compares Manager with Lakekeeper, but tries to create a namespace and expects a refusal, so it is not listed either.
