import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { parse } from "yaml";
import { afterAll, expect, test } from "vitest";
import { compileAll } from "../src/compiler/index.js";
import { compileRego } from "../src/compiler/rego.js";
import { declarationSchema } from "../src/schema.js";

// D-DQC-2 (ADR-0015): the Manager's quality reader may select one table and nothing else.
const declaration = declarationSchema.parse(Object.assign({}, ...[
  "roles", "groups", "resources", "catalog",
].map((name) => parse(readFileSync(new URL(`../../../../policies/${name}.yaml`, import.meta.url), "utf8")))));
const { rego, pgddl } = compileAll(declaration);
const workDir = mkdtempSync(join(tmpdir(), "quality-reader-"));
const regoPath = join(workDir, "trino.rego");
writeFileSync(regoPath, rego);
afterAll(() => rmSync(workDir, { recursive: true, force: true }));
const semanticTest = test.skipIf(spawnSync("opa", ["version"]).status !== 0);

const blocksFor = (role: string) => rego.split(/\n(?=# )/).filter((block) => block.includes(`"${role}"`));

test("exactly three rules mention the role: run a query, enter iceberg, select the audit table", () => {
  const rules = blocksFor("quality_readers").map((block) =>
    [...block.matchAll(/input\.action\.\S+ == "([^"]+)"/g)].map((match) => match[1]));
  expect(rules).toHaveLength(3);
  expect(rules).toEqual(expect.arrayContaining([
    ["ExecuteQuery"], ["AccessCatalog", "iceberg"],
    ["SelectFromColumns", "iceberg", "gold_shop", "dbt_run_audit"],
  ]));
  expect(pgddl).toContain("CREATE ROLE quality_readers WITH NOLOGIN");
  expect(pgddl).not.toMatch(/GRANT[^;]*quality_readers/);
});

test("splitting the entry gates from the listing operations keeps every analyst rule", () => {
  const joined = structuredClone(declaration);
  joined.catalogGrants = [{ catalog: "iceberg", roles: ["analysts"],
    operations: joined.catalogGrants!.flatMap((grant) => grant.operations) }];
  const normalize = (text: string) => text.replaceAll(', "quality_readers"', "").replaceAll(", quality_readers", "")
    .split(/\n(?=# )/).map((block) => block.trim()).sort();
  expect(normalize(rego)).toEqual(normalize(compileRego(joined)));
});

semanticTest("OPA allows the one select and denies data, metadata, writes and other queries", () => {
  const table = (schemaName: string, tableName: string, catalogName = "iceberg") =>
    ({ table: { catalogName, schemaName, tableName, columns: ["x"] } });
  const audit = table("gold_shop", "dbt_run_audit");
  const cases: Array<[boolean, string, object]> = [
    [true, "ExecuteQuery", {}],
    [true, "AccessCatalog", { catalog: { name: "iceberg" } }],
    [true, "SelectFromColumns", audit],
    [false, "AccessCatalog", { catalog: { name: "system" } }],
    [false, "ShowSchemas", { catalog: { name: "iceberg" } }],
    [false, "FilterSchemas", { schema: { catalogName: "iceberg", schemaName: "gold_shop" } }],
    [false, "ShowTables", { schema: { catalogName: "iceberg", schemaName: "gold_shop" } }],
    [false, "ViewQueryOwnedBy", { user: { user: "beluga-admin" } }],
    [false, "KillQueryOwnedBy", { user: { user: "beluga-admin" } }],
    ...["SelectFromColumns"].flatMap((operation) => [
      table("lake", "customers"), table("lake", "orders"), table("lake", "events_enriched"), table("silver_shop", "orders"),
      table("gold_shop", "daily_revenue"), table("gold_shop", "dbt_run_audit$history"), table("information_schema", "tables"),
      table("metadata", "table_comments", "system"), table("runtime", "queries", "system"), table("gold_shop", "dbt_run_audit", "other"),
    ].map((resource): [boolean, string, object] => [false, operation, resource])),
    ...["InsertIntoTable", "DeleteFromTable", "UpdateTableColumns", "DropTable", "CreateTable", "ShowColumns", "ShowCreateTable",
      "ExecuteTableProcedure"].map((operation): [boolean, string, object] => [false, operation, audit]),
  ];
  for (const [expected, operation, resource] of cases) {
    const result = spawnSync("opa", ["eval", "--stdin-input", "--data", regoPath, "--format", "raw", "data.trino.allow"], {
      encoding: "utf8",
      input: JSON.stringify({ context: { identity: { user: "svc-manager-quality-reader", groups: ["quality_readers"] } },
        action: { operation, resource } }),
    });
    expect(result.status, result.stderr).toBe(0);
    expect([operation, JSON.stringify(resource), result.stdout.trim()]).toEqual([operation, JSON.stringify(resource), String(expected)]);
  }
}, 30_000);
