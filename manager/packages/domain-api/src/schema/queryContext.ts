import { z } from "@hono/zod-openapi";

// Query Workspace(#17)의 진입점 계약. Manager는 query engine이 아니다 — 이 응답은
// "Trino에서 무엇을 어디서 열지"만 알려주고, 실행과 권한 판단은 전적으로 Trino에 위임한다.
export const queryContextSchema = z
  .object({
    assetId: z.string().min(1).openapi({ example: "asset-table-orders" }),
    catalog: z.string().min(1).openapi({ example: "beluga_lake", description: "Trino catalog" }),
    schema: z.string().min(1).openapi({ example: "analytics", description: "Trino schema" }),
    table: z.string().min(1).openapi({ example: "orders", description: "Trino table" }),
    trinoServiceId: z.string().min(1).openapi({ example: "svc-trino" }),
    trinoUiUrl: z.string().url().openapi({
      example: "https://trino.local.beluga.internal",
      description: "Trino web UI (cluster and query status only; it cannot run SQL).",
    }),
    // D-MSQL-1: link into the browser SQL editor (Superset SQL Lab) prefilled with `sampleSql`; null when no
    // editor is configured (BELUGA_SQL_EDITOR_URL unset). The editor runs the query under its own authorization.
    sqlEditorUrl: z.string().url().nullable().openapi({
      example: "https://superset.local.beluga.internal/sqllab/?dbid=1&catalog=iceberg&schema=lake&sql=SELECT+...&new=true",
      description: "SQL editor deep link carrying sampleSql (never auto-runs), or null when not configured.",
    }),
    // D-MQH-4: the signed-in user's own query history in the same editor (SQL Lab `/sqllab/history/`); null when
    // no editor is configured. Manager's Trino history panel only sees Manager's own identity (ADR-0012).
    sqlHistoryUrl: z.string().url().nullable().openapi({
      example: "https://superset.local.beluga.internal/sqllab/history/",
      description: "The SQL editor's per-user query history page, or null when no editor is configured.",
    }),
    sampleSql: z.string().min(1).openapi({
      example: 'SELECT * FROM "beluga_lake"."analytics"."orders" LIMIT 20',
      description: "Read-only starter statement (single SELECT with LIMIT). Execution is delegated to Trino.",
    }),
    readOnly: z.literal(true).openapi({ description: "Always true: Manager never executes or mutates." }),
    rowLimit: z.number().int().positive().openapi({ example: 20 }),
  })
  .openapi("QueryContext");

export type QueryContext = z.infer<typeof queryContextSchema>;
