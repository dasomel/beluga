// Lakekeeper-backed TableFreshnessProbe for Flink pipeline sink tables (D-MCAT-8, ADR-0010).
//
// Read-only, Iceberg REST Catalog OpenAPI:
//   GET /v1/config?warehouse=                                  -> overrides.prefix / defaults.prefix
//   GET /v1/{prefix}/namespaces/{ns}/tables/{table}?snapshots=refs  -> LoadTableResult with only referenced snapshots
// Only `metadata["current-snapshot-id"]` and that snapshot's `timestamp-ms` and `summary.operation` are read
// (zod strips everything else). metadata-location, schema, properties, `config` and `storage-credentials`
// are never parsed, returned or logged, and the X-Iceberg-Access-Delegation header is never sent.
// Authorization: the existing D-MCAT-2 `describe` tuple of Manager's catalog reader (no new grant).
import { z } from "@hono/zod-openapi";
import { isSafeUpstreamSegment } from "../../lib/assetId.js";
import type { FreshnessResult, TableFreshnessProbe } from "../sinkFreshness.js";
import { isUpstreamError, UpstreamError } from "./errors.js";
import type { UpstreamHttpClient } from "./httpClient.js";
import type { LakekeeperCatalogMapping } from "./lakekeeperCatalog.js";

const NS_SEP = "\u001F";
const SAFE_PREFIX = /^[A-Za-z0-9_\-~][A-Za-z0-9_.\-~]*$/;
const PREFIX_TTL_MS = 5 * 60 * 1000;
const OPERATION_BUDGET_MS = 2500;
const UPSTREAM = "lakekeeper";
export const DEFAULT_SINK_STALE_AFTER_MS = 15 * 60 * 1000;

const configSchema = z.object({
  defaults: z.record(z.string(), z.string()).optional(),
  overrides: z.record(z.string(), z.string()).optional(),
});
const loadTableSchema = z.object({
  metadata: z.object({
    "current-snapshot-id": z.number().nullish(),
    snapshots: z
      .array(
        z.object({
          "snapshot-id": z.number(),
          "timestamp-ms": z.number(),
          summary: z.object({ operation: z.string().min(1).max(64) }).optional(),
        }),
      )
      .nullish(),
  }),
});

export interface LakekeeperFreshnessOptions {
  client: UpstreamHttpClient; // base URL already includes the /catalog base path
  /** Flink catalog name (first segment of the sink name) -> Lakekeeper warehouse. */
  sinkWarehouses: readonly LakekeeperCatalogMapping[];
  staleAfterMs?: number;
  now?: () => number;
}

/** `<catalog>.<namespace...>.<table>` -> parts, or undefined when any segment is unsafe or missing. */
export function parseSinkName(qualified: string): { catalog: string; namespace: string[]; table: string } | undefined {
  const parts = qualified.split(".");
  if (parts.length < 3 || !parts.every((p) => p !== "" && isSafeUpstreamSegment(p))) return undefined;
  return { catalog: parts[0]!, namespace: parts.slice(1, -1), table: parts[parts.length - 1]! };
}

export function createLakekeeperFreshnessProbe(options: LakekeeperFreshnessOptions): TableFreshnessProbe {
  const { client } = options;
  const staleAfterMs = options.staleAfterMs ?? DEFAULT_SINK_STALE_AFTER_MS;
  const now = options.now ?? Date.now;
  const byCatalog = new Map(options.sinkWarehouses.map((m) => [m.name, m.warehouse]));
  const prefixes = new Map<string, { value: string; expires: number }>();

  async function prefixFor(warehouse: string, deadline: number): Promise<string> {
    const hit = prefixes.get(warehouse);
    if (hit && hit.expires > now()) return hit.value;
    const parsed = configSchema.safeParse(await client.getJson("/v1/config", { warehouse }, deadline));
    if (!parsed.success) throw new UpstreamError("malformed", UPSTREAM);
    const raw = parsed.data.overrides?.["prefix"] ?? parsed.data.defaults?.["prefix"] ?? "";
    if (raw !== "" && (!SAFE_PREFIX.test(raw) || raw === ".." || raw.length > 128)) throw new UpstreamError("malformed", UPSTREAM);
    const value = raw === "" ? "" : `/${raw}`;
    prefixes.set(warehouse, { value, expires: now() + PREFIX_TTL_MS });
    return value;
  }

  return {
    async probe(qualifiedName: string): Promise<FreshnessResult> {
      const parsed = parseSinkName(qualifiedName);
      if (!parsed) return { state: "unmapped" };
      const warehouse = byCatalog.get(parsed.catalog);
      if (warehouse === undefined) return { state: "unmapped" };
      const deadline = Date.now() + OPERATION_BUDGET_MS; // wall clock: compared by the HTTP client
      // A 404 from /v1/config means the warehouse mapping is wrong (NoSuchWarehouseException), not that the
      // table is missing: only a LoadTable 404 may claim absence; a config failure stays unavailable/unknown.
      let prefix: string;
      try {
        prefix = await prefixFor(warehouse, deadline);
      } catch {
        return { state: "unavailable" };
      }
      try {
        const ns = encodeURIComponent(parsed.namespace.join(NS_SEP));
        const table = encodeURIComponent(parsed.table);
        const body = loadTableSchema.safeParse(
          await client.getJson(`/v1${prefix}/namespaces/${ns}/tables/${table}`, { snapshots: "refs" }, deadline),
        );
        if (!body.success) return { state: "unavailable" };
        const currentId = body.data.metadata["current-snapshot-id"];
        if (currentId === null || currentId === undefined) {
          // An existing table that never received a commit is not fresh; report it as stale with no age.
          return { state: "stale", ageMs: Number.POSITIVE_INFINITY, operation: "none" };
        }
        const current = body.data.metadata.snapshots?.find((s) => s["snapshot-id"] === currentId);
        if (!current) return { state: "unavailable" };
        const ageMs = Math.max(0, now() - current["timestamp-ms"]);
        const operation = current.summary?.operation ?? "unknown";
        if (operation === "replace") return { state: "replace", ageMs };
        return ageMs <= staleAfterMs ? { state: "fresh", ageMs, operation } : { state: "stale", ageMs, operation };
      } catch (error) {
        if (isUpstreamError(error) && error.kind === "not_found") return { state: "missing" };
        return { state: "unavailable" };
      }
    },
  };
}
