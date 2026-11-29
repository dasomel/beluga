// Sink-table freshness for live Pipelines (D-MCAT-8, ADR-0010).
//
// The Flink adapter reports the Iceberg sink tables a job writes, but nothing about those tables, so their
// stages were always "unknown". This decorator asks a TableFreshnessProbe (Lakekeeper metadata, see
// upstream/lakekeeperFreshness.ts) how long ago each sink table last received a commit and turns that into
// a stage status. It only ever touches stages that carry `entity.kind === "iceberg-table"`.
//
// Status semantics (architecture.md principle 6: uncertain facts are never shown as authoritative):
//   fresh       -> healthy      last snapshot is a data commit within the stale threshold
//   stale       -> stale        no data commit within the threshold (idle source OR stalled checkpoints)
//   replace     -> unknown      the newest snapshot is a maintenance compaction; data freshness unknown
//   missing     -> unavailable  the catalog says the table does not exist
//   unmapped    -> unknown      no catalog mapping for the Flink catalog name
//   unavailable -> unknown      catalog unreachable/timeout/malformed; a SINK_FRESHNESS_UNAVAILABLE warning
// pipeline.status is NOT recomputed: it is defined by the Flink job state (mapping.ts) and stays so.
// Never throws: PipelineAdapter implementations must not throw (pipelineAdapter.ts).
import type { ListWarning } from "../schema/envelope.js";
import type { HealthStatus } from "../schema/health.js";
import type { Pipeline, PipelineStage } from "../schema/pipeline.js";
import type { PipelineAdapter, PipelineLookup, PipelineSnapshot } from "./pipelineAdapter.js";

export type FreshnessResult =
  | { state: "fresh"; ageMs: number; operation: string }
  | { state: "stale"; ageMs: number; operation: string }
  | { state: "replace"; ageMs: number }
  | { state: "missing" }
  | { state: "unmapped" }
  | { state: "unavailable" };

export interface TableFreshnessProbe {
  /** `qualifiedName` is the sink name from the Flink job graph, e.g. `lakekeeper.lake.events_enriched`. Never throws. */
  probe(qualifiedName: string): Promise<FreshnessResult>;
}

export interface SinkFreshnessOptions {
  /** Probe results are reused this long (single-flight within the window). */
  cacheTtlMs?: number;
  /** At most this many probes run at once. */
  maxConcurrency?: number;
  /** Overall budget for enriching one snapshot; probes still pending afterwards leave stages "unknown". */
  budgetMs?: number;
  now?: () => number;
}

export const SINK_FRESHNESS_WARNING_CODE = "SINK_FRESHNESS_UNAVAILABLE";
export const DEFAULT_SINK_FRESHNESS_CACHE_TTL_MS = 30_000;
export const DEFAULT_SINK_FRESHNESS_MAX_CONCURRENCY = 4;
export const DEFAULT_SINK_FRESHNESS_BUDGET_MS = 2500;

export function formatAge(ageMs: number): string {
  const seconds = Math.max(0, Math.round(ageMs / 1000));
  if (seconds < 120) return `${seconds}s`;
  const minutes = Math.round(seconds / 60);
  if (minutes < 120) return `${minutes}m`;
  return `${Math.round(minutes / 60)}h`;
}

export function stageFor(result: FreshnessResult): { status: HealthStatus; detail: string } {
  switch (result.state) {
    case "fresh":
      return { status: "healthy", detail: `Last Iceberg commit ${formatAge(result.ageMs)} ago (${result.operation}), from Lakekeeper metadata` };
    case "stale":
      if (!Number.isFinite(result.ageMs)) return { status: "stale", detail: "The table has no committed snapshot yet" };
      return {
        status: "stale",
        detail: `No Iceberg commit for ${formatAge(result.ageMs)} (last: ${result.operation}); the source may be idle or the job's checkpoints stalled`,
      };
    case "replace":
      return { status: "unknown", detail: "Last commit was a maintenance compaction; data freshness not determinable" };
    case "missing":
      return { status: "unavailable", detail: "Table not found in the Lakekeeper catalog" };
    case "unmapped":
      return { status: "unknown", detail: "No Lakekeeper warehouse is mapped for this sink's Flink catalog; freshness not checked" };
    case "unavailable":
      return { status: "unknown", detail: "Lakekeeper catalog could not be read; sink freshness unknown" };
  }
}

const UNAVAILABLE: FreshnessResult = { state: "unavailable" };

export function withSinkFreshness(adapter: PipelineAdapter, probe: TableFreshnessProbe, options: SinkFreshnessOptions = {}): PipelineAdapter {
  const cacheTtlMs = options.cacheTtlMs ?? DEFAULT_SINK_FRESHNESS_CACHE_TTL_MS;
  const maxConcurrency = Math.max(1, options.maxConcurrency ?? DEFAULT_SINK_FRESHNESS_MAX_CONCURRENCY);
  const budgetMs = options.budgetMs ?? DEFAULT_SINK_FRESHNESS_BUDGET_MS;
  const now = options.now ?? Date.now;
  const cache = new Map<string, { promise: Promise<FreshnessResult>; expires: number }>();

  // Single-flight + TTL. Failed probes ("unavailable") are not kept beyond the in-flight window, so a
  // recovering catalog is seen on the next request.
  function cached(name: string): Promise<FreshnessResult> {
    const hit = cache.get(name);
    if (hit && hit.expires > now()) return hit.promise;
    const promise = probe.probe(name).catch(() => UNAVAILABLE);
    const entry = { promise, expires: Number.POSITIVE_INFINITY };
    cache.set(name, entry);
    promise.then((result) => {
      if (cache.get(name) !== entry) return;
      if (result.state === "unavailable") cache.delete(name);
      else entry.expires = now() + cacheTtlMs;
    });
    if (cache.size > 256) {
      for (const [key, value] of cache) if (value.expires <= now()) cache.delete(key);
    }
    return promise;
  }

  async function resolveAll(names: readonly string[]): Promise<Map<string, FreshnessResult>> {
    const results = new Map<string, FreshnessResult>();
    let next = 0;
    let timedOut = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const deadline = new Promise<void>((resolve) => {
      timer = setTimeout(() => { timedOut = true; resolve(); }, budgetMs);
    });
    const worker = async () => {
      while (!timedOut && next < names.length) {
        const name = names[next++]!;
        const result = await Promise.race([cached(name), deadline.then(() => UNAVAILABLE)]);
        if (!timedOut) results.set(name, result);
      }
    };
    try {
      await Promise.race([Promise.all(Array.from({ length: Math.min(maxConcurrency, names.length) }, worker)), deadline]);
    } finally {
      clearTimeout(timer);
    }
    for (const name of names) if (!results.has(name)) results.set(name, UNAVAILABLE);
    return results;
  }

  function sinkNames(pipelines: readonly Pipeline[]): string[] {
    const names = new Set<string>();
    for (const pipeline of pipelines) {
      for (const stage of pipeline.stages) if (stage.entity?.kind === "iceberg-table") names.add(stage.entity.name);
    }
    return [...names];
  }

  function apply(pipeline: Pipeline, results: ReadonlyMap<string, FreshnessResult>): Pipeline {
    let changed = false;
    const stages = pipeline.stages.map((stage): PipelineStage => {
      if (stage.entity?.kind !== "iceberg-table") return stage;
      const result = results.get(stage.entity.name);
      if (!result) return stage;
      changed = true;
      return { ...stage, ...stageFor(result) };
    });
    return changed ? { ...pipeline, stages } : pipeline;
  }

  async function enrich(pipelines: readonly Pipeline[]): Promise<{ pipelines: Pipeline[]; warnings: ListWarning[] }> {
    const names = sinkNames(pipelines);
    if (names.length === 0) return { pipelines: [...pipelines], warnings: [] };
    let results: Map<string, FreshnessResult>;
    try {
      results = await resolveAll(names);
    } catch {
      results = new Map(names.map((name) => [name, UNAVAILABLE]));
    }
    const failed = [...results.values()].filter((r) => r.state === "unavailable").length;
    const warnings: ListWarning[] = failed > 0
      ? [{
          code: SINK_FRESHNESS_WARNING_CODE,
          message: `Sink table freshness could not be read from the Lakekeeper catalog for ${failed} table(s); their stages stay unknown`,
          serviceId: "svc-iceberg",
        }]
      : [];
    return { pipelines: pipelines.map((pipeline) => apply(pipeline, results)), warnings };
  }

  return {
    async listPipelines(): Promise<PipelineSnapshot> {
      const snapshot = await adapter.listPipelines();
      try {
        const { pipelines, warnings } = await enrich(snapshot.pipelines);
        return { ...snapshot, pipelines, warnings: [...snapshot.warnings, ...warnings] };
      } catch {
        return snapshot;
      }
    },
    async getPipeline(id: string): Promise<PipelineLookup> {
      const lookup = await adapter.getPipeline(id);
      if (!lookup.pipeline) return lookup;
      try {
        // The single-pipeline response has no warnings field; failed probes simply leave stages "unknown".
        const { pipelines } = await enrich([lookup.pipeline]);
        return { ...lookup, pipeline: pipelines[0]! };
      } catch {
        return lookup;
      }
    },
  };
}
