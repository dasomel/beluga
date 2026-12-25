// Fixtures follow Trino's documented client protocol (QueryResults: id, nextUri, columns, data, error); the row
// shape follows dbt_run_audit.sql. They are not recorded from a live cluster.
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { DataAssetSource } from "../src/adapters/dataAssetSource.js";
import { expectedQuality } from "../src/adapters/dataStandards.generated.js";
import { evaluateQuality, withMeasuredQuality, type ExpectedQuality } from "../src/adapters/measuredQuality.js";
import { createDbtRunReader, LATEST_RUN_SQL, type DbtRun } from "../src/adapters/upstream/dbtRunReader.js";
import { loadUpstreamWiring } from "../src/adapters/upstream/config.js";
import { UpstreamHttpClient } from "../src/adapters/upstream/httpClient.js";
import { staticTokenProvider } from "../src/adapters/upstream/tokenProvider.js";
import { dataAssetDetailSchema, dataAssetQualitySchema } from "../src/schema/dataAsset.js";
import { hangForever, json, mockFetch, type Responder } from "./helpers/mockUpstream.js";

const HOUR = 3_600_000;
const STARTED = Date.parse("2026-12-25T00:00:02.884Z");
const expected: ExpectedQuality = { maxAgeMs: 36 * HOUR, tests: [
  { name: "not_null_orders_id", idPrefix: "test.beluga.not_null_orders_id" },
  { name: "accepted_values_orders_status", idPrefix: "test.beluga.accepted_values_orders_status" },
] };
const ALL = { "iceberg.a.orders": expected };
const run = (...tests: [string, string, (number | null)?][]): DbtRun => ({
  startedAt: new Date(STARTED), revision: "abc", tests: tests.map(([nodeId, status, failures = 0]) => ({ nodeId, status, failures })),
});
const ID = "test.beluga.not_null_orders_id.1a2b3c4d5e";
const STATUS = "test.beluga.accepted_values_orders_status__paid__shipped.1a2b3c4d5e";

let logged: ReturnType<typeof vi.spyOn>;
beforeEach(() => { logged = vi.spyOn(console, "error").mockImplementation(() => {}); });
afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); });

test("pass needs every expected test, passed, in a recent run", () => {
  const all = run([ID, "pass"], [STATUS, "pass"]);
  const at = (value: DbtRun | undefined, age = HOUR, tests: ExpectedQuality | undefined = expected) => {
    const quality = dataAssetQualitySchema.parse(evaluateQuality(tests, value, STARTED + age, ALL));
    return [quality.state, quality.reason, quality.tests.map(({ state }) => state)];
  };
  expect(at(all)).toEqual(["pass", undefined, ["pass", "pass"]]);
  expect(at(all, 36 * HOUR)[0]).toBe("pass");
  expect(at(all, 36 * HOUR + 1)).toEqual(["unknown", "stale_run", ["pass", "pass"]]);
  expect(at(run([ID, "pass"]))).toEqual(["unknown", "tests_not_run", ["pass", "not_run"]]);
  expect(at(run([ID, "pass"], [STATUS, "skipped"]))).toEqual(["unknown", "tests_not_run", ["pass", "not_run"]]);
  expect(at(run([ID, "pass"], [STATUS, "a-new-dbt-status"]))[0]).toBe("unknown");
  for (const status of ["fail", "error", "warn"]) expect(at(run([ID, "pass"], [STATUS, status, 3]))).toEqual(["fail", undefined, ["pass", "fail"]]);
  expect(at(run([ID, "fail", 1]), 100 * HOUR)[0]).toBe("fail");
  expect(at(undefined)).toEqual(["unknown", "no_run", ["not_run", "not_run"]]);
  expect(evaluateQuality(undefined, all, STARTED, ALL)).toMatchObject({ state: "unknown", reason: "no_tests", tests: [] });
  expect(evaluateQuality({ maxAgeMs: HOUR, tests: [] }, all, STARTED, ALL).state).toBe("unknown");
});

test("a test this image does not know, passing or failing, never leaves the table at pass", () => {
  for (const status of ["pass", "fail"]) {
    const newer = run([ID, "pass"], [STATUS, "pass"], ["test.beluga.not_null_orders_customer_id.1a2b3c4d5e", status, 5]);
    expect(evaluateQuality(expected, newer, STARTED, ALL)).toMatchObject({ state: "unknown", reason: "unexpected_tests" });
  }
  const other = { ...ALL, "iceberg.a.other": { maxAgeMs: HOUR, tests: [{ name: "x", idPrefix: "test.beluga.x", exact: true as const }] } };
  expect(evaluateQuality(expected, run([ID, "pass"], [STATUS, "pass"], ["test.beluga.x", "fail", 1]), STARTED, other).state).toBe("pass");
});

test("a run from the future is not fresh; a small clock difference is tolerated", () => {
  const all = run([ID, "pass"], [STATUS, "pass"]);
  expect(evaluateQuality(expected, all, STARTED - 5 * 60_000, ALL).state).toBe("pass");
  expect(evaluateQuality(expected, all, STARTED - 5 * 60_000 - 1, ALL)).toMatchObject({ state: "unknown", reason: "future_run" });
});

test("a singular test is matched by its exact id", () => {
  const singular: ExpectedQuality = { maxAgeMs: HOUR, tests: [{ name: "check", idPrefix: "test.beluga.check", exact: true }] };
  expect(evaluateQuality(singular, run(["test.beluga.check", "pass"]), STARTED, { t: singular }).state).toBe("pass");
  expect(evaluateQuality(singular, run(["test.beluga.check__strict", "pass"]), STARTED, { t: singular }).tests[0]!.state).toBe("not_run");
});

test("a test is not satisfied by another test whose name starts the same", () => {
  const quality = evaluateQuality(expected, run(["test.beluga.not_null_orders_id_extra.1a2b3c4d5e", "pass"], [STATUS, "pass"]), STARTED);
  expect(quality.tests[0]!.state).toBe("not_run");
  const twice = evaluateQuality(expected, run([ID, "pass"], [STATUS, "pass"], [STATUS.replace("paid", "new"), "fail", 2]), STARTED);
  expect(twice.tests[1]).toEqual({ name: "accepted_values_orders_status", state: "fail", failures: 2 });
});

const row = (node: string, status = "pass", failures: number | null = 0, type = "test") =>
  [node, type, status, failures, "2026-12-25 00:00:02.884000", "abc"];
const base = "https://trino.test";
const page = (path?: string, data?: unknown[]) => json({ id: "q", ...(path ? { nextUri: `${base}${path}` } : {}), ...(data ? { data } : {}) });
function reader(responder: Responder, options = {}) {
  const { impl, calls } = mockFetch(responder);
  const client = new UpstreamHttpClient({ upstream: "trino", baseUrl: base, tokenProvider: staticTokenProvider("SECRET-TOKEN"), fetchImpl: impl });
  return { reader: createDbtRunReader({ client, cacheTtlMs: 0, negativeCacheTtlMs: 0, ...options }), calls };
}

test("reads all pages of one constant statement, tests only", async () => {
  const { reader: subject, calls } = reader(({ url, method }) => {
    if (method === "POST") return page("/v1/statement/queued/q/y1/1");
    if (url.pathname.endsWith("/1")) return page("/v1/statement/executing/q/y2/2", [row(ID)]);
    return page(undefined, [row("model.beluga.orders", "success", null, "model"), row(STATUS, "fail", 2)]);
  });
  expect(await subject.latest()).toEqual({ startedAt: new Date(STARTED), revision: "abc",
    tests: [{ nodeId: ID, status: "pass", failures: 0 }, { nodeId: STATUS, status: "fail", failures: 2 }] });
  expect(calls.map(({ method }) => method)).toEqual(["POST", "GET", "GET"]);
  expect(calls[0]!.body).toBe(LATEST_RUN_SQL);
  expect(calls.every(({ headers, redirect }) => headers.get("authorization") === "Bearer SECRET-TOKEN" && redirect === "error")).toBe(true);
  expect(LATEST_RUN_SQL.match(/iceberg\.[a-z_.]+/g)).toEqual(["iceberg.gold_shop.dbt_run_audit", "iceberg.gold_shop.dbt_run_audit"]);
});

test("an empty audit table is 'no run', not an error", async () => {
  expect(await reader(() => page(undefined, [])).reader.latest()).toBeUndefined();
});

test("nextUri cannot send the token to another host or path", async () => {
  const { reader: subject, calls } = reader(({ method }) => method === "POST"
    ? json({ nextUri: "https://evil.test/v1/statement/queued/q/y/1" }) : page(undefined, [row(ID)]));
  await subject.latest();
  expect(calls.map(({ url }) => url.origin)).toEqual([base, base]);
  for (const nextUri of [`${base}/v1/query/q`, `${base}/v1/statement/q?x=1`, `${base}/v1/statement/../query/q`, "nonsense"]) {
    await expect(reader(() => json({ nextUri })).reader.latest(), nextUri).rejects.toThrow();
  }
});

test("a query error, malformed rows, too many rows and endless paging are failures", async () => {
  const cases: Responder[] = [
    () => json({ error: { message: "Access Denied: SECRET" } }),
    () => json({}, 401),
    () => page(undefined, [[ID, "test"]]),
    () => page(undefined, [[ID, "test", "pass", 0, "yesterday", "abc"]]),
    () => page(undefined, Array.from({ length: 1001 }, () => row(ID))),
    () => page("/v1/statement/queued/q/y/1"),
  ];
  for (const responder of cases) await expect(reader(responder).reader.latest()).rejects.toThrow();
});

test("results are cached for a minute", async () => {
  let now = 0;
  const { reader: subject, calls } = reader(() => page(undefined, [row(ID)]), { cacheTtlMs: undefined, now: () => now });
  await Promise.all([subject.latest(), subject.latest()]);
  now = 59_999;
  await subject.latest();
  expect(calls).toHaveLength(1);
  now = 60_001;
  await subject.latest();
  expect(calls).toHaveLength(2);
});

const TABLE = "asset-table-iceberg.silver_shop.orders";
const detail = { id: TABLE, name: "silver_shop.orders", kind: "table" } as never;
const source: DataAssetSource = { emitsItemHealthWarnings: false, list: async () => ({ items: [], total: 0 }) as never, get: async () => detail };

test("the catalog page never fails or hangs because of quality", async () => {
  const failing = withMeasuredQuality(source, { latest: async () => { throw new Error("down"); } });
  expect((await failing.get(TABLE))!.quality).toEqual({ basis: "measured", source: "gold_shop.dbt_run_audit", state: "unknown",
    reason: "source_unavailable", tests: [] });
  expect(logged).toHaveBeenCalledTimes(1);
  vi.useFakeTimers();
  const pending = withMeasuredQuality(source, { latest: () => new Promise(() => {}) }).get(TABLE);
  await vi.advanceTimersByTimeAsync(5000);
  expect((await pending)!.quality!.reason).toBe("source_unavailable");
});

test("a missing table stays missing, an outage stays an outage, and schemas carry no quality", async () => {
  const latest = vi.fn(async () => undefined);
  expect(await withMeasuredQuality({ ...source, get: async () => undefined }, { latest }).get(TABLE)).toBeUndefined();
  await expect(withMeasuredQuality({ ...source, get: async () => { throw new Error("catalog down"); } }, { latest }).get(TABLE)).rejects.toThrow("catalog down");
  latest.mockClear();
  expect((await withMeasuredQuality(source, { latest }).get("asset-schema-iceberg.lake"))!.quality).toBeUndefined();
  expect((await withMeasuredQuality(source, { latest }).get("asset-table-iceberg.lake.orders"))!.quality!.reason).toBe("no_tests");
  expect(latest).not.toHaveBeenCalled();
});

const env = { BELUGA_LAKEKEEPER_ENABLED: "true", BELUGA_LAKEKEEPER_BASE_URL: "https://catalog.test", BELUGA_LAKEKEEPER_WAREHOUSES: "iceberg=lake",
  BELUGA_LAKEKEEPER_TOKEN: "catalog-token", BELUGA_LAKEKEEPER_NAMES_ONLY: "true", BELUGA_DBT_QUALITY_ENABLED: "true",
  BELUGA_DBT_QUALITY_BASE_URL: base, BELUGA_DBT_QUALITY_TOKEN_ENDPOINT: "https://sso.test/token",
  BELUGA_DBT_QUALITY_CLIENT_ID: "manager-quality-reader", BELUGA_DBT_QUALITY_CLIENT_SECRET: "SECRET" };

test("wired from the environment, each upstream gets its own token and the detail carries both parts", async () => {
  vi.useFakeTimers({ now: STARTED + HOUR, toFake: ["Date"] });
  const nodes = expectedQuality["iceberg.silver_shop.orders"]!.tests.map(({ idPrefix, exact }) => row(exact ? idPrefix : `${idPrefix}.1a2b3c4d5e`));
  const { impl, calls } = mockFetch(({ url, method }) => {
    if (url.host === "sso.test") return json({ access_token: "quality-token", expires_in: 300, token_type: "bearer" });
    if (url.host === "trino.test") return method === "POST" ? page(undefined, nodes) : json({}, 500);
    if (url.pathname.endsWith("/config")) return json({ overrides: { prefix: "wh" } });
    if (url.pathname.endsWith("/namespaces")) return json({ namespaces: url.searchParams.has("parent") ? [] : [["silver_shop"]] });
    return json({ identifiers: [{ namespace: ["silver_shop"], name: "orders" }] });
  });
  const result = dataAssetDetailSchema.parse(await loadUpstreamWiring(env, impl).dataAssetSource!.get(TABLE));
  expect(result.governance!.basis).toBe("declared");
  expect(result.quality).toMatchObject({ state: "pass", runStartedAt: "2026-12-25T00:00:02.884Z", revision: "abc" });
  expect(result.quality!.tests).toHaveLength(7);
  for (const { url, headers } of calls) {
    if (url.host === "trino.test") expect(headers.get("authorization")).toBe("Bearer quality-token");
    if (url.host === "catalog.test") expect(headers.get("authorization")).toBe("Bearer catalog-token");
  }
});

test("disabled means no quality field; a wrong configuration stops the start", async () => {
  expect(() => loadUpstreamWiring({ BELUGA_DBT_QUALITY_ENABLED: "true" })).toThrow("requires BELUGA_LAKEKEEPER_ENABLED");
  for (const name of ["BASE_URL", "TOKEN_ENDPOINT", "CLIENT_ID", "CLIENT_SECRET"]) {
    expect(() => loadUpstreamWiring({ ...env, [`BELUGA_DBT_QUALITY_${name}`]: "" }), name).toThrow(`BELUGA_DBT_QUALITY_${name}`);
  }
});
