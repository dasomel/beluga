// D-MSQL-1: query context hands the read-only starter SQL to the browser SQL editor (Superset SQL Lab).
import { expect, test } from "vitest";
import { createApp } from "../src/app.js";
import { buildSqlEditorUrl, buildSqlHistoryUrl, ConfigError, loadSqlEditorConfig } from "../src/config.js";
import { createAppFromEnv } from "../src/wiring.js";
import { queryContextSchema } from "../src/schema/queryContext.js";

const BASE = "https://superset.local.beluga.internal/sqllab/";

test("without BELUGA_SQL_EDITOR_URL the context carries sqlEditorUrl null (behavior otherwise unchanged)", async () => {
  const res = await createApp().request("/api/v1/data-assets/asset-table-orders/query-context");
  expect(res.status).toBe(200);
  const body = queryContextSchema.parse(await res.json());
  expect(body.sqlEditorUrl).toBeNull();
  expect(body.sqlHistoryUrl).toBeNull();
  expect(body.sampleSql).toBe('SELECT * FROM "beluga_lake"."analytics"."orders" LIMIT 20');
});

test("with a SQL editor the link carries exactly sampleSql, catalog, schema, dbid and new=true, never autorun", async () => {
  const app = createApp(undefined, undefined, undefined, undefined, undefined, undefined, undefined, {
    fixtures: "stub",
    sqlEditor: { baseUrl: BASE, dbId: 1 },
  });
  const body = queryContextSchema.parse(await (await app.request("/api/v1/data-assets/asset-table-orders/query-context")).json());
  const url = new URL(body.sqlEditorUrl!);
  expect(`${url.origin}${url.pathname}`).toBe(BASE);
  // Single source of truth: the editor receives the very statement the UI shows.
  expect(url.searchParams.get("sql")).toBe(body.sampleSql);
  expect(url.searchParams.get("catalog")).toBe("beluga_lake");
  expect(url.searchParams.get("schema")).toBe("analytics");
  expect(url.searchParams.get("dbid")).toBe("1");
  expect(url.searchParams.get("new")).toBe("true");
  expect(url.searchParams.has("autorun")).toBe(false);
  // D-MQH-4: the user's own SQL Lab history sits next to the editor and carries no statement.
  expect(body.sqlHistoryUrl).toBe("https://superset.local.beluga.internal/sqllab/history/");
});

test("buildSqlHistoryUrl resolves history/ under the editor base with or without a trailing slash", () => {
  expect(buildSqlHistoryUrl({ baseUrl: BASE })).toBe("https://superset.local.beluga.internal/sqllab/history/");
  expect(buildSqlHistoryUrl({ baseUrl: "https://superset.local.beluga.internal/sqllab" })).toBe(
    "https://superset.local.beluga.internal/sqllab/history/",
  );
  expect(buildSqlHistoryUrl({ baseUrl: "https://superset.example:8443/sqllab/?dbid=3", dbId: 1 })).toBe(
    "https://superset.example:8443/sqllab/history/",
  );
  expect(buildSqlHistoryUrl({ baseUrl: "http://editor.local/" })).toBe("http://editor.local/history/");
});

test("buildSqlEditorUrl encodes identifiers and SQL safely and omits dbid when unset", () => {
  const link = buildSqlEditorUrl({ baseUrl: BASE }, { catalog: "c&t", schema: "s#x", sql: 'SELECT * FROM "a"."b" -- &x=1' });
  const url = new URL(link);
  expect(url.searchParams.get("catalog")).toBe("c&t");
  expect(url.searchParams.get("schema")).toBe("s#x");
  expect(url.searchParams.get("sql")).toBe('SELECT * FROM "a"."b" -- &x=1');
  expect(url.searchParams.has("dbid")).toBe(false);
  expect(url.searchParams.has("x")).toBe(false);
  expect(url.hash).toBe("");
});

test("loadSqlEditorConfig accepts http(s) bases and an optional positive dbid", () => {
  expect(loadSqlEditorConfig({})).toBeUndefined();
  expect(loadSqlEditorConfig({ BELUGA_SQL_EDITOR_URL: "" })).toBeUndefined();
  expect(loadSqlEditorConfig({ BELUGA_SQL_EDITOR_URL: BASE })).toEqual({ baseUrl: BASE });
  expect(loadSqlEditorConfig({ BELUGA_SQL_EDITOR_URL: BASE, BELUGA_SQL_EDITOR_DB_ID: "1" })).toEqual({ baseUrl: BASE, dbId: 1 });
});

test("loadSqlEditorConfig fails closed on unsafe or malformed values", () => {
  for (const env of [
    { BELUGA_SQL_EDITOR_URL: "javascript:alert(1)" },
    { BELUGA_SQL_EDITOR_URL: "ftp://superset.local/sqllab/" },
    { BELUGA_SQL_EDITOR_URL: "https://user:pass@superset.local/sqllab/" },
    { BELUGA_SQL_EDITOR_URL: "https://superset.local/sqllab/#frag" },
    { BELUGA_SQL_EDITOR_URL: "not a url" },
    { BELUGA_SQL_EDITOR_URL: BASE, BELUGA_SQL_EDITOR_DB_ID: "0" },
    { BELUGA_SQL_EDITOR_URL: BASE, BELUGA_SQL_EDITOR_DB_ID: "-1" },
    { BELUGA_SQL_EDITOR_URL: BASE, BELUGA_SQL_EDITOR_DB_ID: "1x" },
    { BELUGA_SQL_EDITOR_DB_ID: "1" },
  ]) {
    expect(() => loadSqlEditorConfig(env), JSON.stringify(env)).toThrow(ConfigError);
  }
});

test("createAppFromEnv wires BELUGA_SQL_EDITOR_URL into the query context and rejects bad values at startup", async () => {
  const { app } = createAppFromEnv({ AUTH_MODE: "disabled", BELUGA_SQL_EDITOR_URL: BASE, BELUGA_SQL_EDITOR_DB_ID: "1" });
  const body = queryContextSchema.parse(await (await app.request("/api/v1/data-assets/asset-table-orders/query-context")).json());
  expect(new URL(body.sqlEditorUrl!).searchParams.get("sql")).toBe(body.sampleSql);
  expect(() => createAppFromEnv({ AUTH_MODE: "disabled", BELUGA_SQL_EDITOR_URL: "javascript:x" })).toThrow(ConfigError);
});
