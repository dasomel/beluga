import { cpSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { expect, test } from "vitest";
import { durationMs, generatedDataStandardsModule, generateDataStandards, generateExpectedQuality } from "../scripts/generate-data-standards.js";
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

function withCopy(run: (root: URL, edit: (file: string, change: (text: string) => string) => void, dir: string) => void) {
  const dir = mkdtempSync(join(tmpdir(), "data-standards-"));
  try {
    mkdirSync(join(dir, "policies"));
    cpSync(new URL("../../policies/data-standards.yaml", import.meta.url), join(dir, "policies/data-standards.yaml"));
    for (const path of ["dbt_project.yml", "models", "tests"]) {
      cpSync(new URL(`../../dbt/${path}`, import.meta.url), join(dir, "dbt", path), { recursive: true });
    }
    // Every edit starts from the committed text and must change it, so a case cannot pass by not applying.
    const edit = (file: string, change: (text: string) => string) => {
      const original = readFileSync(new URL(`../../${file}`, import.meta.url), "utf8");
      const changed = change(original);
      expect(changed).not.toBe(original);
      writeFileSync(join(dir, file), changed);
    };
    run(pathToFileURL(`${dir}/`), edit, dir);
  } finally { rmSync(dir, { recursive: true, force: true }); }
}

test("generation fails on an unknown parent, a cycle, a duplicate id, an unknown key and a missing origin", () => {
  withCopy((root, edit) => {
    const parent = "derived_from: [iceberg.lake.orders]";
    const cases: [string, string, string][] = [
      [parent, "derived_from: [iceberg.lake.nope]", "iceberg.lake.nope"],
      [parent, "derived_from: [iceberg.gold_shop.daily_revenue]", "lineage cycle"],
      ["id: iceberg.lake.customers", "id: iceberg.lake.orders", "duplicate registry id"],
      [parent, "derived_form: [iceberg.lake.orders]", "derived_form"],
      [parent, "", "exactly one of root and derived_from"],
    ];
    for (const [from, to, message] of cases) {
      edit("policies/data-standards.yaml", (text) => text.replace(from, to));
      expect(() => generateDataStandards(root), message).toThrow(message);
    }
  });
});

test("a node reached by two paths is listed at its longest distance", () => {
  withCopy((root, edit) => {
    edit("policies/data-standards.yaml", (text) =>
      text.replace("derived_from: [iceberg.silver_shop.orders]", "derived_from: [iceberg.lake.orders, iceberg.silver_shop.orders]"));
    const upstream = generateDataStandards(root)["iceberg.gold_shop.daily_revenue"]!.upstream;
    expect(upstream.filter(({ id }) => id === "iceberg.lake.orders").map(({ distance }) => distance)).toEqual([2]);
    expect(upstream.at(-1)).toMatchObject({ name: "postgres.public.orders", distance: 5 });
  });
});

test("expected dbt tests come from the dbt project, without the CI-only fixture tests", () => {
  const expected = generateExpectedQuality();
  expect(Object.fromEntries(Object.entries(expected).map(([table, entry]) => [table, entry.tests.length])))
    .toEqual({ "iceberg.silver_shop.orders": 7, "iceberg.gold_shop.daily_revenue": 6 });
  expect(expected["iceberg.silver_shop.orders"]!.maxAgeMs).toBe(36 * 3_600_000);
  expect([durationMs("P1D"), durationMs("PT5M"), durationMs("P1W")]).toEqual([86_400_000, 300_000, 604_800_000]);
  for (const bad of ["P1M", "P", "PT", "1d"]) expect(() => durationMs(bad)).toThrow("unsupported freshness");
});

test("a dbt test the generator cannot place fails generation instead of dropping out", () => {
  withCopy((root, _edit, dir) => {
    const file = join(dir, "dbt/tests/new_check.sql");
    for (const [sql, message] of [
      ["select 1", "cannot tell which model"],
      ["{{ config(enabled=var('x')) }} select * from {{ ref('orders') }}", "unsupported enabled condition"],
      ["select * from {{ ref('unknown_model') }}", "no declared table"],
    ] as const) {
      writeFileSync(file, sql);
      expect(() => generateExpectedQuality(root), sql).toThrow(message);
    }
  });
});

test("tests in unsupported places, misspelled keys and ambiguous names fail generation", () => {
  withCopy((root, edit) => {
    const cases: [string, string, string, string][] = [
      ["dbt/models/sources.yml", "- {name: order_id, data_type: integer}", "- {name: order_id, data_type: integer, data_tests: [not_null]}", "unsupported dbt test location"],
      ["dbt/models/schema.yml", "version: 2", "version: 2\nunit_tests: []", "unit_tests"],
      ["dbt/models/schema.yml", "data_tests: [not_null, unique]", "datatests: [not_null, unique]", "datatests"],
      ["dbt/tests/orders_non_negative.sql", "{{ ref('orders') }}", "{{ ref('orders') }}, {{ ref('beluga', 'daily_revenue') }}", "cannot tell which model"],
    ];
    for (const [file, from, to, message] of cases) {
      edit(file, (text) => text.replace(from, to));
      expect(() => generateExpectedQuality(root), message).toThrow(message);
      cpSync(new URL(`../../${file}`, import.meta.url), new URL(file, root));
    }
    edit("dbt/tests/orders_non_negative.sql", (text) => text.replace("ref('orders')", 'ref("orders")'));
    expect(generateExpectedQuality(root)).toEqual(generateExpectedQuality());
    edit("dbt/models/schema.yml", (text) => text.replace("- name: order_id\n        data_tests: [not_null, unique]",
      "- name: order_id\n        data_tests: [not_null, unique]\n      - name: order_id__x\n        data_tests: [not_null]"));
    expect(() => generateExpectedQuality(root)).toThrow("ambiguous dbt test");
    cpSync(new URL("../../dbt/models/schema.yml", import.meta.url), new URL("dbt/models/schema.yml", root));
    writeFileSync(new URL("dbt/tests/not_null_orders_status__strict.sql", root), "select * from {{ ref('orders') }}");
    expect(() => generateExpectedQuality(root)).toThrow("ambiguous dbt test 'not_null_orders_status'");
  });
});
