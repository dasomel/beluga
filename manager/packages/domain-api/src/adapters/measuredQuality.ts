// D-DQC-3 (ADR-0015): turns the latest dbt run into a per-table state. "pass" is given only on positive evidence:
// every expected test is in the run, passed, the run is recent enough, and the run
// holds no test this image does not know (rows carry no table name, so an unknown test may belong to any table). Never throws and never delays the
// catalog page beyond QUALITY_BUDGET_MS: a slow or failing reader gives `unknown`.
import type { DataAssetQuality } from "../schema/dataAsset.js";
import { parseAssetId } from "../lib/assetId.js";
import type { DataAssetSource } from "./dataAssetSource.js";
import { expectedQuality } from "./dataStandards.generated.js";
import { DBT_RUN_AUDIT, type DbtRun, type DbtRunReader } from "./upstream/dbtRunReader.js";

export type ExpectedQuality = (typeof expectedQuality)[string];
export const QUALITY_BUDGET_MS = 5000; // below DATA_ASSET_ROUTE_DEADLINE_MS; starts together with the catalog read

const CLOCK_TOLERANCE_MS = 5 * 60_000;

// dbt node ids: a singular test is `test.<project>.<name>`; a generic one adds `[__<arguments>].<hash>`.
export function isResultOf(test: ExpectedQuality["tests"][number], nodeId: string): boolean {
  return test.exact ? nodeId === test.idPrefix : nodeId.startsWith(`${test.idPrefix}.`) || nodeId.startsWith(`${test.idPrefix}__`);
}

export function evaluateQuality(
  expected: ExpectedQuality | undefined, run: DbtRun | undefined, now: number, all: Readonly<Record<string, ExpectedQuality>> = expectedQuality,
): DataAssetQuality {
  const base = { basis: "measured" as const, source: DBT_RUN_AUDIT };
  if (!expected || expected.tests.length === 0) return { ...base, state: "unknown", reason: "no_tests", tests: [] };
  if (!run) return { ...base, state: "unknown", reason: "no_run", tests: expected.tests.map(({ name }) => ({ name, state: "not_run" as const })) };
  const tests = expected.tests.map((test): DataAssetQuality["tests"][number] => {
    const { name } = test;
    const results = run.tests.filter(({ nodeId }) => isResultOf(test, nodeId));
    const counts = results.flatMap(({ failures }) => (failures === null ? [] : [failures]));
    const failures = counts.length > 0 ? { failures: counts.reduce((sum, count) => sum + count, 0) } : {};
    if (results.some(({ status }) => status === "fail" || status === "error" || status === "warn")) return { name, state: "fail", ...failures };
    if (results.length > 0 && results.every(({ status }) => status === "pass")) return { name, state: "pass", ...failures };
    return { name, state: "not_run" };
  });
  const facts = { ...base, runStartedAt: run.startedAt.toISOString(), revision: run.revision, tests };
  // An old failure is still the last thing known about the table, so it is reported before staleness.
  if (tests.some(({ state }) => state === "fail")) return { ...facts, state: "fail" };
  if (run.startedAt.getTime() - now > CLOCK_TOLERANCE_MS) return { ...facts, state: "unknown", reason: "future_run" };
  if (now - run.startedAt.getTime() > expected.maxAgeMs) return { ...facts, state: "unknown", reason: "stale_run" };
  if (tests.some(({ state }) => state === "not_run")) return { ...facts, state: "unknown", reason: "tests_not_run" };
  const known = Object.values(all).flatMap((entry) => entry.tests);
  if (run.tests.some(({ nodeId }) => !known.some((test) => isResultOf(test, nodeId)))) {
    return { ...facts, state: "unknown", reason: "unexpected_tests" };
  }
  return { ...facts, state: "pass" };
}

export function withMeasuredQuality(
  source: DataAssetSource,
  reader: DbtRunReader,
  options: { expected?: Readonly<Record<string, ExpectedQuality>>; budgetMs?: number; now?: () => number } = {},
): DataAssetSource {
  const { expected = expectedQuality, budgetMs = QUALITY_BUDGET_MS, now = Date.now } = options;

  async function read(tests: ExpectedQuality | undefined): Promise<DataAssetQuality> {
    if (!tests) return evaluateQuality(undefined, undefined, now());
    let timer: ReturnType<typeof setTimeout> | undefined;
    try {
      const run = await Promise.race([
        reader.latest(),
        new Promise<never>((_, reject) => { timer = setTimeout(() => reject(new Error("quality budget exceeded")), budgetMs); }),
      ]);
      return evaluateQuality(tests, run, now(), expected);
    } catch (error) {
      console.error("dbt test results unavailable:", error instanceof Error ? error.message : "unknown error");
      return { basis: "measured", source: DBT_RUN_AUDIT, state: "unknown", reason: "source_unavailable", tests: [] };
    } finally {
      clearTimeout(timer);
    }
  }

  return {
    emitsItemHealthWarnings: source.emitsItemHealthWarnings,
    list: (filter) => source.list(filter),
    async get(id) {
      const asset = parseAssetId(id);
      if (asset?.kind !== "table") return source.get(id);
      const key = asset.segments.join(".");
      const quality = read(Object.hasOwn(expected, key) ? expected[key] : undefined); // never rejects
      const detail = await source.get(id);
      return detail && { ...detail, quality: await quality };
    },
  };
}
