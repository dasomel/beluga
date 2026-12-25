import { describe, expect, it } from "vitest";
import type { DataAssetSource } from "../src/adapters/dataAssetSource.js";
import { withDeclaredGovernance } from "../src/adapters/declaredGovernance.js";
import { catalogAsset, tableAsset } from "../src/adapters/upstream/lakekeeperMapping.js";
import type { DataAssetDetail } from "../src/schema/dataAsset.js";

const sourceOf = (detail: DataAssetDetail | undefined): DataAssetSource => ({
  emitsItemHealthWarnings: false,
  list: async () => ({ assets: detail ? [detail] : [], warnings: [] }),
  get: async () => detail,
});
const get = (detail: DataAssetDetail | undefined) => withDeclaredGovernance(sourceOf(detail)).get("any");

describe("withDeclaredGovernance", () => {
  it("adds the declaration to a declared table and keeps the live fields", async () => {
    const live = tableAsset("iceberg", ["gold_shop"], "daily_revenue");
    const detail = await get(live);
    expect(detail).toMatchObject({ ...live, governance: { basis: "declared", owner: "data-platform", freshnessTarget: "P1D" } });
  });

  it("leaves undeclared tables, other catalogs, non-tables and misses alone", async () => {
    for (const asset of [
      tableAsset("iceberg", ["gold_shop"], "dbt_run_audit"),
      tableAsset("other", ["gold_shop"], "daily_revenue"),
      catalogAsset("iceberg"),
    ]) expect(await get(asset)).toEqual(asset);
    expect(await get(undefined)).toBeUndefined();
  });

  it("does not add governance to list items", async () => {
    const source = withDeclaredGovernance(sourceOf(tableAsset("iceberg", ["lake"], "orders")));
    expect((await source.list({})).assets[0]).not.toHaveProperty("governance");
  });

  it("propagates source failures", async () => {
    const failing = withDeclaredGovernance({ ...sourceOf(undefined), get: async () => { throw new Error("down"); } });
    await expect(failing.get("any")).rejects.toThrow("down");
  });
});
