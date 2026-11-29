// D-MCAT-8: pipeline sink-table freshness. Fixtures are SPEC-DERIVED from the Iceberg REST Catalog OpenAPI
// (ConfigResponse, LoadTableResult with `snapshots=refs`) plus the live shape observed on 2026-11-29 with
// Manager's catalog reader (top-level keys metadata-location/metadata, one referenced snapshot).
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { expect, test } from "vitest";
import { loadUpstreamWiring } from "../src/adapters/upstream/config.js";
import { UpstreamHttpClient } from "../src/adapters/upstream/httpClient.js";
import { createLakekeeperFreshnessProbe, parseSinkName } from "../src/adapters/upstream/lakekeeperFreshness.js";
import { staticTokenProvider } from "../src/adapters/upstream/tokenProvider.js";
import {
  SINK_FRESHNESS_WARNING_CODE, stageFor, withSinkFreshness, type FreshnessResult, type TableFreshnessProbe,
} from "../src/adapters/sinkFreshness.js";
import type { PipelineAdapter } from "../src/adapters/pipelineAdapter.js";
import { ConfigError } from "../src/config.js";
import { createAppFromEnv } from "../src/wiring.js";
import { pipelineSchema, type Pipeline } from "../src/schema/pipeline.js";
import { hangForever, json, mockFetch, type Responder } from "./helpers/mockUpstream.js";

const NOW = 1_795_900_000_000;
const PREFIX = "wh-0001";
const TABLE_PATH = `/catalog/v1/${PREFIX}/namespaces/lake/tables/events_enriched`;

const loadTable = (operation: string, ageMs: number, extra: Record<string, unknown> = {}) => ({
  "metadata-location": "s3://beluga-lake/lake/events_enriched/metadata/00042.metadata.json",
  metadata: {
    "format-version": 2,
    location: "s3://beluga-lake/lake/events_enriched",
    "current-snapshot-id": 42,
    snapshots: [{ "snapshot-id": 42, "timestamp-ms": NOW - ageMs, summary: { operation, "added-records": "17" } }],
    properties: { "write.upsert.enabled": "true" },
    schemas: [{ "schema-id": 0, fields: [{ id: 1, name: "user_id", required: false, type: "string" }] }],
  },
  config: { "s3.secret-access-key": "SECRET-LEAK" },
  "storage-credentials": [{ prefix: "s3://beluga-lake", config: { "s3.session-token": "TOKEN-LEAK" } }],
  ...extra,
});

function probeWith(table: Responder, options: { staleAfterMs?: number; timeoutMs?: number } = {}) {
  const { impl, calls } = mockFetch((call) => {
    if (call.url.pathname === "/catalog/v1/config") return json({ defaults: {}, overrides: { prefix: PREFIX } });
    if (call.url.pathname === TABLE_PATH) return table(call);
    return json({ error: { message: "nope", type: "NoSuchTableException", code: 404 } }, 404);
  });
  const client = new UpstreamHttpClient({
    upstream: "lakekeeper", baseUrl: "http://127.0.0.1:8181/catalog", tokenProvider: staticTokenProvider("reader-token"),
    fetchImpl: impl, ...(options.timeoutMs ? { timeoutMs: options.timeoutMs } : {}),
  });
  const probe = createLakekeeperFreshnessProbe({
    client, sinkWarehouses: [{ name: "lakekeeper", warehouse: "lake" }], now: () => NOW,
    ...(options.staleAfterMs ? { staleAfterMs: options.staleAfterMs } : {}),
  });
  return { probe, calls };
}

test("parseSinkName accepts catalog.namespace.table and rejects unsafe or short names", () => {
  expect(parseSinkName("lakekeeper.lake.events_enriched")).toEqual({ catalog: "lakekeeper", namespace: ["lake"], table: "events_enriched" });
  expect(parseSinkName("lakekeeper.a.b.t")).toEqual({ catalog: "lakekeeper", namespace: ["a", "b"], table: "t" });
  expect(parseSinkName("lake.events")).toBeUndefined();
  expect(parseSinkName("lakekeeper..t")).toBeUndefined();
  expect(parseSinkName("lakekeeper.lake/x.t")).toBeUndefined();
});

test("a recent data commit is fresh; only snapshots=refs is requested and no delegation header is sent", async () => {
  const { probe, calls } = probeWith(() => json(loadTable("append", 28_000)));
  expect(await probe.probe("lakekeeper.lake.events_enriched")).toEqual({ state: "fresh", ageMs: 28_000, operation: "append" });
  const call = calls.find((c) => c.url.pathname === TABLE_PATH)!;
  expect(call.url.searchParams.get("snapshots")).toBe("refs");
  expect(call.method).toBe("GET");
  expect(call.headers.has("X-Iceberg-Access-Delegation")).toBe(false);
  expect(calls.find((c) => c.url.pathname === "/catalog/v1/config")!.url.searchParams.get("warehouse")).toBe("lake");
});

test("the result carries only derived fields, never metadata location, schema, properties or credentials", async () => {
  const { probe } = probeWith(() => json(loadTable("overwrite", 20_000)));
  const text = JSON.stringify(await probe.probe("lakekeeper.lake.events_enriched"));
  for (const forbidden of ["s3://", "SECRET-LEAK", "TOKEN-LEAK", "user_id", "upsert", "added-records"]) expect(text).not.toContain(forbidden);
});

test("an old data commit is stale; a compaction (replace) is never reported as fresh", async () => {
  expect(await probeWith(() => json(loadTable("overwrite", 3_600_000))).probe.probe("lakekeeper.lake.events_enriched"))
    .toEqual({ state: "stale", ageMs: 3_600_000, operation: "overwrite" });
  expect(await probeWith(() => json(loadTable("append", 120_000)), { staleAfterMs: 60_000 }).probe.probe("lakekeeper.lake.events_enriched"))
    .toMatchObject({ state: "stale" });
  expect(await probeWith(() => json(loadTable("replace", 10_000))).probe.probe("lakekeeper.lake.events_enriched"))
    .toEqual({ state: "replace", ageMs: 10_000 });
});

test("a table without any snapshot is stale with an explicit detail", async () => {
  const body = { metadata: { "current-snapshot-id": null, snapshots: [] } };
  const result = await probeWith(() => json(body)).probe.probe("lakekeeper.lake.events_enriched");
  expect(result.state).toBe("stale");
  expect(stageFor(result)).toEqual({ status: "stale", detail: "The table has no committed snapshot yet" });
});

test("a 404 from /v1/config (wrong warehouse mapping) is unavailable, never 'table missing'", async () => {
  const { impl, calls } = mockFetch((call) => {
    if (call.url.pathname === "/catalog/v1/config") {
      return json({ error: { message: "nope", type: "NoSuchWarehouseException", code: 404 } }, 404);
    }
    return json(loadTable("append", 1_000));
  });
  const client = new UpstreamHttpClient({
    upstream: "lakekeeper", baseUrl: "http://127.0.0.1:8181/catalog", tokenProvider: staticTokenProvider("reader-token"), fetchImpl: impl,
  });
  const probe = createLakekeeperFreshnessProbe({ client, sinkWarehouses: [{ name: "lakekeeper", warehouse: "nope" }], now: () => NOW });
  expect(await probe.probe("lakekeeper.lake.events_enriched")).toEqual({ state: "unavailable" });
  expect(calls.some((call) => call.url.pathname === TABLE_PATH)).toBe(false);
});

test("404 is missing; unmapped catalogs and unsafe names are unmapped without any call", async () => {
  expect(await probeWith(() => json({ error: { code: 404 } }, 404)).probe.probe("lakekeeper.lake.events_enriched")).toEqual({ state: "missing" });
  const { probe, calls } = probeWith(() => json(loadTable("append", 1)));
  expect(await probe.probe("other.lake.events_enriched")).toEqual({ state: "unmapped" });
  expect(await probe.probe("lakekeeper.lake..x")).toEqual({ state: "unmapped" });
  expect(calls).toHaveLength(0);
});

test("timeouts, 5xx and malformed bodies are unavailable, never thrown", async () => {
  expect(await probeWith(hangForever, { timeoutMs: 50 }).probe.probe("lakekeeper.lake.events_enriched")).toEqual({ state: "unavailable" });
  expect(await probeWith(() => json({}, 503)).probe.probe("lakekeeper.lake.events_enriched")).toEqual({ state: "unavailable" });
  expect(await probeWith(() => json({ metadata: { "current-snapshot-id": "x" } })).probe.probe("lakekeeper.lake.events_enriched")).toEqual({ state: "unavailable" });
  expect(await probeWith(() => json({ metadata: { "current-snapshot-id": 7, snapshots: [] } })).probe.probe("lakekeeper.lake.events_enriched")).toEqual({ state: "unavailable" });
});

// --- decorator -------------------------------------------------------------------------------------------
const pipeline = (id: string, sinks: string[]): Pipeline => pipelineSchema.parse({
  id, name: id,
  stages: [
    { serviceId: "svc-flink", serviceType: "flink", status: "healthy", detail: "Flink job state RUNNING" },
    ...sinks.map((name) => ({
      serviceId: "svc-iceberg", serviceType: "iceberg", status: "unknown",
      detail: `Sink table ${name} reported by the Flink job graph; not verified against the catalog`,
      entity: { kind: "iceberg-table", id: `table-${name.replace(/[^a-z0-9]+/g, "-")}`, name },
    })),
  ],
  jobs: [], correlationLinks: [], status: "healthy",
  correlation: { confidence: 0.6, method: "inferred" }, lastUpdatedAt: new Date(NOW).toISOString(),
});

function fakeAdapter(pipelines: Pipeline[]): PipelineAdapter {
  return {
    listPipelines: async () => ({ pipelines, warnings: [], incompletePipelineIds: [] }),
    getPipeline: async (id) => ({ pipeline: pipelines.find((p) => p.id === id), warnings: [], unavailable: false }),
  };
}

function scriptedProbe(results: Record<string, FreshnessResult | "throw" | "hang">) {
  const calls: string[] = [];
  const probe: TableFreshnessProbe = {
    probe: async (name) => {
      calls.push(name);
      const r = results[name];
      if (r === "throw") throw new Error("boom");
      if (r === "hang") return new Promise<FreshnessResult>(() => {});
      return r ?? { state: "unmapped" };
    },
  };
  return { probe, calls };
}

test("sink stages get freshness-based status/detail; job stages and pipeline.status are untouched", async () => {
  const { probe } = scriptedProbe({
    "lakekeeper.lake.events_enriched": { state: "fresh", ageMs: 28_000, operation: "append" },
    "lakekeeper.lake.orders": { state: "stale", ageMs: 3_600_000, operation: "overwrite" },
    "lakekeeper.lake.customers": { state: "missing" },
    "lakekeeper.lake.compacted": { state: "replace", ageMs: 1000 },
  });
  const adapter = withSinkFreshness(fakeAdapter([
    pipeline("pl-a", ["lakekeeper.lake.events_enriched"]),
    pipeline("pl-b", ["lakekeeper.lake.orders", "lakekeeper.lake.customers", "lakekeeper.lake.compacted"]),
  ]), probe, { now: () => NOW });
  const { pipelines, warnings } = await adapter.listPipelines();
  expect(warnings).toEqual([]);
  const [a, b] = pipelines;
  expect(a!.stages[0]).toMatchObject({ serviceType: "flink", status: "healthy" });
  expect(a!.stages[1]).toMatchObject({ status: "healthy", detail: "Last Iceberg commit 28s ago (append), from Lakekeeper metadata" });
  expect(b!.stages.slice(1).map((s) => s.status)).toEqual(["stale", "unavailable", "unknown"]);
  expect(b!.stages[3]!.detail).toBe("Last commit was a maintenance compaction; data freshness not determinable");
  expect(b!.status).toBe("healthy"); // defined by the Flink job state, not recomputed
  for (const p of pipelines) expect(() => pipelineSchema.parse(p)).not.toThrow();
});

test("probe failures and hangs keep stages unknown, add one warning and never throw; budget is respected", async () => {
  const { probe } = scriptedProbe({ "lakekeeper.lake.a": "throw", "lakekeeper.lake.b": "hang", "lakekeeper.lake.c": { state: "unavailable" } });
  const adapter = withSinkFreshness(fakeAdapter([pipeline("pl-x", ["lakekeeper.lake.a", "lakekeeper.lake.b", "lakekeeper.lake.c"])]), probe, { budgetMs: 50 });
  const started = Date.now();
  const { pipelines, warnings } = await adapter.listPipelines();
  expect(Date.now() - started).toBeLessThan(2000);
  expect(pipelines[0]!.stages.slice(1).map((s) => s.status)).toEqual(["unknown", "unknown", "unknown"]);
  expect(warnings).toHaveLength(1);
  expect(warnings[0]!.code).toBe(SINK_FRESHNESS_WARNING_CODE);
});

test("getPipeline applies the same enrichment", async () => {
  const { probe } = scriptedProbe({ "lakekeeper.lake.orders": { state: "fresh", ageMs: 5000, operation: "overwrite" } });
  const adapter = withSinkFreshness(fakeAdapter([pipeline("pl-a", ["lakekeeper.lake.orders"])]), probe);
  const lookup = await adapter.getPipeline("pl-a");
  expect(lookup.pipeline!.stages[1]!.status).toBe("healthy");
  expect((await adapter.getPipeline("missing")).pipeline).toBeUndefined();
});

test("results are cached (single-flight within the TTL); failures are not cached", async () => {
  let clock = NOW;
  const { probe, calls } = scriptedProbe({
    "lakekeeper.lake.orders": { state: "fresh", ageMs: 5000, operation: "overwrite" },
    "lakekeeper.lake.down": { state: "unavailable" },
  });
  const adapter = withSinkFreshness(fakeAdapter([pipeline("pl-a", ["lakekeeper.lake.orders", "lakekeeper.lake.down"])]), probe,
    { cacheTtlMs: 30_000, now: () => clock });
  await Promise.all([adapter.listPipelines(), adapter.listPipelines()]);
  await adapter.listPipelines();
  expect(calls.filter((c) => c === "lakekeeper.lake.orders")).toHaveLength(1);
  expect(calls.filter((c) => c === "lakekeeper.lake.down").length).toBeGreaterThanOrEqual(2);
  clock += 31_000;
  await adapter.listPipelines();
  expect(calls.filter((c) => c === "lakekeeper.lake.orders")).toHaveLength(2);
});

test("pipelines without sink entities pass through unchanged without probing", async () => {
  const { probe, calls } = scriptedProbe({});
  const original = pipeline("pl-a", []);
  const adapter = withSinkFreshness(fakeAdapter([original]), probe);
  expect((await adapter.listPipelines()).pipelines[0]).toEqual(original);
  expect(calls).toHaveLength(0);
});

// --- config -------------------------------------------------------------------------------------------------
const LK = { BELUGA_LAKEKEEPER_ENABLED: "true", BELUGA_LAKEKEEPER_BASE_URL: "https://catalog.example", BELUGA_LAKEKEEPER_WAREHOUSES: "iceberg=lake", BELUGA_LAKEKEEPER_TOKEN: "t" };

test("sink freshness is wired only with the Lakekeeper reader and BELUGA_FLINK_SINK_WAREHOUSES", () => {
  expect(loadUpstreamWiring(LK).tableFreshnessProbe).toBeUndefined();
  expect(loadUpstreamWiring({ ...LK, BELUGA_FLINK_SINK_WAREHOUSES: "lakekeeper=lake" }).tableFreshnessProbe).toBeDefined();
  const off = loadUpstreamWiring({ BELUGA_FLINK_SINK_WAREHOUSES: "lakekeeper=lake" });
  expect(off.tableFreshnessProbe).toBeUndefined();
  expect(off.diagnostics.join(" ")).toMatch(/Lakekeeper reader is disabled/);
});

test("invalid sink freshness settings fail fast", () => {
  expect(() => loadUpstreamWiring({ ...LK, BELUGA_FLINK_SINK_WAREHOUSES: " , " })).toThrow(ConfigError);
  expect(() => loadUpstreamWiring({ ...LK, BELUGA_FLINK_SINK_WAREHOUSES: "lakekeeper=lake", BELUGA_SINK_FRESHNESS_STALE_AFTER_MS: "10" })).toThrow(/STALE_AFTER_MS/);
  expect(() => loadUpstreamWiring({ ...LK, BELUGA_FLINK_SINK_WAREHOUSES: "lakekeeper=lake", BELUGA_SINK_FRESHNESS_STALE_AFTER_MS: "600000" })).not.toThrow();
});

// --- end-to-end wiring: recorded Flink 1.20 job graphs + spec-shaped Lakekeeper ----------------------------

const flinkFixture = (name: string): unknown =>
  JSON.parse(readFileSync(fileURLToPath(new URL(`./fixtures/flink-1.20/${name}`, import.meta.url)), "utf8"));
const FLINK_JOBS: Record<string, string> = {
  e4ce0083a91b9378cd054e129326abf7: "job-cdc_orders.json",
  "5ec600a747e2a2be1d5bc75b6d5a98ad": "job-cdc_customers.json",
  e1c03f689440a936a1ff5304c6934440: "job-events_sessionization.json",
};

test("GET /api/v1/pipelines shows sink freshness when Flink, Lakekeeper and the sink mapping are configured", async () => {
  const fresh = Date.now() - 20_000;
  const { impl } = mockFetch(({ url }) => {
    if (url.host === "flink.test:8081") {
      if (url.pathname === "/overview") return json(flinkFixture("overview.json"));
      if (url.pathname === "/jobs/overview") return json(flinkFixture("jobs-overview.json"));
      const file = FLINK_JOBS[url.pathname.replace("/jobs/", "")];
      return file ? json(flinkFixture(file)) : json({ errors: ["not found"] }, 404);
    }
    if (url.pathname === "/catalog/v1/config") return json({ overrides: { prefix: PREFIX } });
    if (url.pathname === `/catalog/v1/${PREFIX}/namespaces/lake/tables/orders`) {
      return json({ metadata: { "current-snapshot-id": 1, snapshots: [{ "snapshot-id": 1, "timestamp-ms": fresh, summary: { operation: "overwrite" } }] } });
    }
    return json({ error: { code: 404 } }, 404);
  });
  const env = {
    AUTH_MODE: "disabled", BELUGA_FLINK_REST_URL: "http://flink.test:8081",
    BELUGA_LAKEKEEPER_ENABLED: "true", BELUGA_LAKEKEEPER_BASE_URL: "http://127.0.0.1:8181", BELUGA_LAKEKEEPER_WAREHOUSES: "iceberg=lake",
    BELUGA_LAKEKEEPER_TOKEN: "reader", BELUGA_LAKEKEEPER_NAMES_ONLY: "true", BELUGA_FLINK_SINK_WAREHOUSES: "lakekeeper=lake",
  };
  const { app } = createAppFromEnv(env, impl);
  const body = (await (await app.request("/api/v1/pipelines")).json()) as { data: Pipeline[] };
  const sink = (name: string) => body.data.flatMap((p) => p.stages).find((s) => s.entity?.name === name)!;
  expect(sink("lakekeeper.lake.orders")).toMatchObject({ status: "healthy" });
  expect(sink("lakekeeper.lake.orders").detail).toMatch(/^Last Iceberg commit \d+s ago \(overwrite\)/);
  // Not found in the catalog -> unavailable (the mock returns 404 for the other tables).
  expect(sink("lakekeeper.lake.customers").status).toBe("unavailable");

  // Without the sink mapping the stages stay unknown (no LoadTable call at all).
  const plain = createAppFromEnv({ ...env, BELUGA_FLINK_SINK_WAREHOUSES: "" }, impl).app;
  const plainBody = (await (await plain.request("/api/v1/pipelines")).json()) as { data: Pipeline[] };
  expect(plainBody.data.flatMap((p) => p.stages).filter((s) => s.entity).every((s) => s.status === "unknown")).toBe(true);
});
