// D-DQC-2 (ADR-0015): reads the test results of the latest dbt run from gold_shop.dbt_run_audit, as a service
// identity that can select this one table. The SQL is constant; no caller input reaches it.
//
// Protocol (https://trino.io/docs/current/develop/client-protocol.html): POST /v1/statement, then GET `nextUri`
// until it is absent; `error` in any page means the query failed. `nextUri` is absolute: only its path is used,
// under the configured origin, so the bearer token cannot be sent to another host.
import { z } from "@hono/zod-openapi";
import { UpstreamError } from "./errors.js";
import type { UpstreamHttpClient } from "./httpClient.js";
import { createMemo } from "./memo.js";

export interface DbtTestResult { nodeId: string; status: string; failures: number | null }
export interface DbtRun { startedAt: Date; revision: string; tests: DbtTestResult[] }
export interface DbtRunReader { latest(): Promise<DbtRun | undefined> } // undefined: no run is recorded

export const DBT_RUN_AUDIT = "gold_shop.dbt_run_audit";
export const LATEST_RUN_SQL =
  "SELECT node_unique_id, resource_type, status, failures, CAST(run_started_at AS varchar), project_git_revision " +
  `FROM iceberg.${DBT_RUN_AUDIT} WHERE run_started_at = (SELECT max(run_started_at) FROM iceberg.${DBT_RUN_AUDIT}) LIMIT 1001`;
const MAX_ROWS = 1000;
const MAX_PAGES = 100;
const OPERATION_BUDGET_MS = 10_000;
const UPSTREAM = "trino";

const pageSchema = z.object({
  nextUri: z.string().optional(),
  error: z.unknown().optional(),
  data: z.array(z.tuple([z.string(), z.string(), z.string(), z.number().int().nonnegative().nullable(), z.string(), z.string()])).optional(),
});

function parseUtc(value: string): Date {
  // timestamp(6) without a zone; dbt_run_audit.sql writes UTC.
  const match = /^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2})(?:\.(\d{1,12}))?$/.exec(value);
  const date = new Date(match ? `${match[1]}T${match[2]}.${(match[3] ?? "").padEnd(3, "0").slice(0, 3)}Z` : Number.NaN);
  if (Number.isNaN(date.getTime())) throw new UpstreamError("malformed", UPSTREAM);
  return date;
}

function nextPath(uri: string): string {
  let url: URL;
  try { url = new URL(uri); } catch { throw new UpstreamError("malformed", UPSTREAM); }
  if (!/^\/v1\/statement\/[A-Za-z0-9_./-]+$/.test(url.pathname) || url.search !== "") throw new UpstreamError("malformed", UPSTREAM);
  return url.pathname;
}

export function createDbtRunReader(options: { client: UpstreamHttpClient; cacheTtlMs?: number; negativeCacheTtlMs?: number; now?: () => number }): DbtRunReader {
  const { client } = options;
  const { memo } = createMemo({
    ttlMs: options.cacheTtlMs ?? 60_000, negativeTtlMs: options.negativeCacheTtlMs ?? 10_000, maxEntries: 1, maxWeight: MAX_ROWS + 1,
    ...(options.now ? { now: options.now } : {}),
  });
  async function load(): Promise<{ run?: { startedAt: string; revision: string; tests: DbtTestResult[] } }> {
    const deadline = Date.now() + OPERATION_BUDGET_MS;
    const rows: NonNullable<z.infer<typeof pageSchema>["data"]> = [];
    let body = await client.postText("/v1/statement", LATEST_RUN_SQL, deadline);
    for (let page = 0; ; page++) {
      const parsed = pageSchema.safeParse(body);
      if (!parsed.success || page >= MAX_PAGES) throw new UpstreamError("malformed", UPSTREAM);
      if (parsed.data.error !== undefined) throw new UpstreamError("upstream_error", UPSTREAM);
      rows.push(...(parsed.data.data ?? []));
      if (rows.length > MAX_ROWS) throw new UpstreamError("malformed", UPSTREAM); // never judge a truncated run
      if (parsed.data.nextUri === undefined) break;
      body = await client.getJson(nextPath(parsed.data.nextUri), undefined, deadline);
    }
    const first = rows[0];
    if (!first) return {};
    return { run: {
      startedAt: parseUtc(first[4]).toISOString(), revision: first[5],
      tests: rows.filter((row) => row[1] === "test").map(([nodeId, , status, failures]) => ({ nodeId, status, failures })),
    } };
  }
  return {
    async latest() {
      const { run } = await memo("latest", load, { weight: (value) => value.run?.tests.length ?? 1 });
      return run && { ...run, startedAt: new Date(run.startedAt) };
    },
  };
}
