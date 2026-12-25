import { z } from "@hono/zod-openapi";
import { healthStatusSchema } from "./health.js";

export const dataAssetKindSchema = z.enum(["table", "topic", "schema", "catalog"]).openapi("DataAssetKind");

export const dataAssetSchema = z
  .object({
    id: z.string().min(1).openapi({ example: "asset-table-orders" }),
    name: z.string().min(1).openapi({ example: "analytics.orders" }),
    kind: dataAssetKindSchema,
    // 이 자산을 소유하는 OSS의 Service.id — 예: Iceberg 테이블이면 카탈로그를 서빙하는
    // iceberg 서비스, Kafka 토픽이면 kafka 서비스.
    serviceId: z.string().min(1).openapi({ example: "svc-iceberg" }),
    status: healthStatusSchema,
    // ADR-0004 D2/D8 계층 필드. 모두 optional이라 기존 flat 소비자(name/id)와 호환된다.
    // topic처럼 catalog/namespace 체인이 없는 자산은 생략한다.
    catalog: z.string().min(1).optional().openapi({ example: "beluga_lake", description: "Owning catalog name" }),
    namespace: z
      .array(z.string().min(1))
      .optional()
      .openapi({ example: ["analytics"], description: "Ordered namespace segments (Iceberg N-level namespace); empty for a catalog" }),
    parentId: z
      .string()
      .min(1)
      .nullable()
      .optional()
      .openapi({ example: "asset-catalog-beluga_lake", description: "Parent asset id; null for top-level (catalog/topic). Pass as `parentId` query to list children" }),
    path: z
      .array(z.string().min(1))
      .optional()
      .openapi({ example: ["beluga_lake", "analytics"], description: "Ancestor segment names from the catalog down, excluding the asset itself" }),
  })
  .openapi("DataAsset");

export type DataAssetKind = z.infer<typeof dataAssetKindSchema>;
export type DataAsset = z.infer<typeof dataAssetSchema>;

export const dataAssetColumnSchema = z
  .object({
    name: z.string().min(1).openapi({ example: "order_id", description: "Column identifier" }),
    type: z.string().min(1).openapi({ example: "BIGINT", description: "Data type name" }),
    nullable: z.boolean().openapi({ example: false, description: "Whether the column allows null values" }),
    comment: z.string().optional().openapi({ example: "Primary key", description: "Optional column description" }),
    isPartition: z
      .boolean()
      .optional()
      .openapi({ example: true, description: "Whether the column is part of the table partition spec (ADR-0004 D9)" }),
  })
  .openapi("DataAssetColumn");

export const dataAssetMetadataSummarySchema = z
  .object({
    snapshotCount: z
      .number()
      .int()
      .nonnegative()
      .optional()
      .openapi({ example: 84, description: "Total snapshot count in Iceberg metadata" }),
    lastUpdated: z
      .string()
      .optional()
      .openapi({ example: "2026-09-28T09:30:00Z", description: "Timestamp of last metadata update" }),
    partitionSpec: z
      .string()
      .optional()
      .openapi({ example: "order_date", description: "Table partition specification" }),
  })
  .openapi("DataAssetMetadataSummary");

// D-DQC-1 (ADR-0015): declared governance, projected at build time from policies/data-standards.yaml.
// `basis` marks it as a declaration; nothing in here is measured on the platform.
export const dataAssetLineageNodeSchema = z
  .object({
    id: z.string().min(1).openapi({ example: "iceberg.silver_shop.orders", description: "Registry id" }),
    kind: z.enum(["table", "kafka_topic", "flink_job"]),
    name: z.string().min(1).openapi({ example: "silver_shop.orders" }),
    classification: z.string().min(1).openapi({ example: "internal" }),
    distance: z.number().int().positive().openapi({ example: 1, description: "Longest number of declared steps from this asset" }),
  })
  .openapi("DataAssetLineageNode");

export const dataAssetGovernanceSchema = z
  .object({
    basis: z.literal("declared"),
    sourceFile: z.string().min(1).openapi({ example: "policies/data-standards.yaml" }),
    owner: z.string().min(1).openapi({ example: "data-platform" }),
    steward: z.string().min(1).openapi({ example: "data-platform" }),
    classification: z.string().min(1).openapi({ example: "internal" }),
    description: z.string().min(1),
    retention: z.string().min(1).openapi({ example: "P365D", description: "ISO-8601 duration; a target, not proof of enforcement" }),
    freshnessTarget: z.string().min(1).openapi({ example: "P1D", description: "ISO-8601 duration; a target, not a measurement" }),
    columns: z.array(z.object({ name: z.string().min(1), description: z.string(), classification: z.string().min(1) })),
    upstream: z.array(dataAssetLineageNodeSchema),
    downstream: z.array(dataAssetLineageNodeSchema),
  })
  .openapi("DataAssetGovernance");

// D-DQC-3 (ADR-0015): last dbt test results. `pass` needs every expected test in a recent run; anything less is
// `fail` or `unknown` with a reason.
export const dataAssetQualitySchema = z
  .object({
    basis: z.literal("measured"),
    source: z.string().min(1).openapi({ example: "gold_shop.dbt_run_audit" }),
    state: z.enum(["pass", "fail", "unknown"]),
    reason: z
      .enum(["no_tests", "no_run", "stale_run", "future_run", "tests_not_run", "unexpected_tests", "source_unavailable"])
      .optional()
      .openapi({ description: "Why the state is `unknown`; absent otherwise" }),
    runStartedAt: z.string().optional().openapi({ example: "2026-12-25T00:00:02.884Z", description: "Start of the latest recorded dbt run" }),
    revision: z.string().optional().openapi({ description: "Git revision of the dbt project in that run" }),
    tests: z.array(
      z.object({
        name: z.string().min(1).openapi({ example: "not_null_orders_order_id" }),
        state: z.enum(["pass", "fail", "not_run"]),
        failures: z.number().int().nonnegative().optional().openapi({ description: "Rows that failed the test, when dbt reported it" }),
      }),
    ),
  })
  .openapi("DataAssetQuality");

export type DataAssetQuality = z.infer<typeof dataAssetQualitySchema>;
export type DataAssetLineageNode = z.infer<typeof dataAssetLineageNodeSchema>;
export type DataAssetGovernance = z.infer<typeof dataAssetGovernanceSchema>;

export const dataAssetDetailSchema = dataAssetSchema
  .extend({
    columns: z
      .array(dataAssetColumnSchema)
      .optional()
      .openapi({ description: "Table columns (present for kind=table)" }),
    location: z
      .string()
      .min(1)
      .optional()
      .openapi({
        example: "s3://beluga-lake/warehouse/analytics/orders",
        description: "Storage location URI (present for kind=table)",
      }),
    format: z
      .string()
      .min(1)
      .optional()
      .openapi({ example: "Iceberg v2 (Parquet)", description: "Storage format (present for kind=table)" }),
    childCount: z
      .number()
      .int()
      .nonnegative()
      .nullable()
      .optional()
      .openapi({
        example: null,
        description:
          "Authorized child count (kind=catalog/schema). Always null until node-level OPA filtering exists " +
          "(ADR-0004 D7/D9): an unfiltered count would leak child cardinality.",
      }),
    metadataSummary: dataAssetMetadataSummarySchema
      .optional()
      .openapi({ description: "Metadata summary (present for kind=table)" }),
    governance: dataAssetGovernanceSchema
      .optional()
      .openapi({ description: "Declared governance from the data-standards registry; absent when the table is not declared there" }),
    quality: dataAssetQualitySchema
      .optional()
      .openapi({ description: "Last dbt test results; absent when the quality reader is not configured" }),
  })
  .openapi("DataAssetDetail");

export type DataAssetColumn = z.infer<typeof dataAssetColumnSchema>;
export type DataAssetMetadataSummary = z.infer<typeof dataAssetMetadataSummarySchema>;
export type DataAssetDetail = z.infer<typeof dataAssetDetailSchema>;

// 목록 항목은 dataAssetSchema 필드만 allowlist로 투영한다 — 상세 전용 필드가 추가돼도 목록에 새지 않는다.
export function toDataAsset(detail: DataAssetDetail): DataAsset {
  return dataAssetSchema.parse(detail);
}
