import { cpSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { expect, test } from "vitest";
import { generatedDataStandardsModule, generateDataStandards } from "../scripts/generate-data-standards.js";
import { dataAssetGovernanceSchema } from "../packages/domain-api/src/schema/dataAsset.js";

test("the committed projection matches policies/data-standards.yaml", () => {
  expect(readFileSync(new URL("../packages/domain-api/src/adapters/dataStandards.generated.ts", import.meta.url), "utf8"))
    .toBe(generatedDataStandardsModule());
});

test("lineage is ordered from the nearest node to the system of record", () => {
  const all = generateDataStandards();
  for (const entry of Object.values(all)) dataAssetGovernanceSchema.parse(entry);
  const gold = all["iceberg.gold_shop.daily_revenue"]!;
  expect(gold.upstream.map((node) => [node.id, node.distance])).toEqual([
    ["iceberg.silver_shop.orders", 1], ["iceberg.lake.orders", 2], ["flink.cdc_orders", 3],
    ["kafka.cdc.shop.public.orders", 4], ["postgres.public.orders", 5],
  ]);
  expect(gold.downstream).toEqual([]);
  expect(all["iceberg.lake.orders"]!.downstream.map((node) => node.id))
    .toEqual(["iceberg.silver_shop.orders", "iceberg.gold_shop.daily_revenue"]);
  expect(all["iceberg.lake.customers"]!.columns.find((column) => column.name === "email")!.classification).toBe("pii");
  expect(Object.keys(all).some((id) => id.startsWith("postgres."))).toBe(false);
});

test("generation fails on an unknown parent and on a cycle", () => {
  const dir = mkdtempSync(join(tmpdir(), "data-standards-"));
  try {
    mkdirSync(join(dir, "policies"));
    const file = join(dir, "policies/data-standards.yaml");
    cpSync(new URL("../../policies/data-standards.yaml", import.meta.url), file);
    const original = readFileSync(file, "utf8");
    const root = pathToFileURL(`${dir}/`);
    writeFileSync(file, original.replace("derived_from: [iceberg.lake.orders]", "derived_from: [iceberg.lake.nope]"));
    expect(() => generateDataStandards(root)).toThrow("iceberg.lake.nope");
    writeFileSync(file, original.replace("derived_from: [iceberg.lake.orders]", "derived_from: [iceberg.gold_shop.daily_revenue]"));
    expect(() => generateDataStandards(root)).toThrow("lineage cycle");
  } finally { rmSync(dir, { recursive: true, force: true }); }
});
