import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { parse } from "yaml";
import { afterAll, expect, test } from "vitest";
import { POLICY_OPERATION_ACCESS_TYPE } from "../src/accessType.js";
import { compileAll } from "../src/compiler/index.js";
import { declarationSchema, queryOwnerGrantSchema } from "../src/schema.js";
import type { Declaration } from "../src/schema.js";
import { validateDeclaration } from "../src/validate.js";

// issue #14: admins, and only admins, may view and kill other users' Trino queries.
const OPERATIONS = ["ViewQueryOwnedBy", "FilterViewQueryOwnedBy", "KillQueryOwnedBy"] as const;
const declaration = declarationSchema.parse(Object.assign({}, ...[
  "roles", "groups", "resources", "catalog",
].map((name) => parse(readFileSync(new URL(`../../../../policies/${name}.yaml`, import.meta.url), "utf8")))));
const artifacts = compileAll(declaration);
const workDir = mkdtempSync(join(tmpdir(), "query-owner-grants-"));
const regoPath = join(workDir, "trino.rego");
writeFileSync(regoPath, artifacts.rego);
afterAll(() => rmSync(workDir, { recursive: true, force: true }));
const semanticTest = test.skipIf(spawnSync("opa", ["version"]).status !== 0);

function allowed(operation: string, groups: string[], resource: object = { user: { user: "bob", groups: ["analysts"] } }): boolean {
  const result = spawnSync("opa", ["eval", "--stdin-input", "--data", regoPath, "--format", "raw", "data.trino.allow"], {
    encoding: "utf8",
    input: JSON.stringify({ context: { identity: { user: "u", groups } }, action: { operation, resource } }),
  });
  expect(result.status, result.stderr).toBe(0);
  expect(result.stdout.trim()).toMatch(/^(true|false)$/);
  return result.stdout.trim() === "true";
}

test("the real policies grant the three query-owner operations to admins only", () => {
  expect(declaration.queryOwnerGrants).toEqual([{ roles: ["admins"], operations: [...OPERATIONS] }]);
});

semanticTest("admins may view, filter and kill other users' queries", () => {
  for (const operation of OPERATIONS) {
    expect(allowed(operation, ["admins"]), operation).toBe(true);
    expect(allowed(operation, ["admins", "engineers", "analysts"]), operation).toBe(true);
  }
});

semanticTest("every other group is denied all three operations", () => {
  for (const operation of OPERATIONS) {
    for (const groups of [["engineers"], ["analysts"], ["engineers", "analysts"], ["transformers"],
      ["maintainers"], [], ["unknown"], ["Admins"]]) {
      expect(allowed(operation, groups), `${operation} ${groups.join("+")}`).toBe(false);
    }
  }
});

semanticTest("the grant adds no neighbouring system or impersonation operation", () => {
  for (const operation of ["ReadSystemInformation", "WriteSystemInformation", "ImpersonateUser", "ExecuteProcedure"]) {
    expect(allowed(operation, ["admins"]), operation).toBe(false);
  }
});

test("query owner grants reject unknown operations, unknown roles, empty sets, extra keys and duplicates", () => {
  const grant = { roles: ["admins"], operations: ["KillQueryOwnedBy"] };
  const codes = (queryOwnerGrants: unknown[]) =>
    validateDeclaration({ ...declaration, queryOwnerGrants } as Declaration).map((e) => e.code);
  for (const patch of [
    { operations: [] }, { operations: ["ReadSystemInformation"] }, { operations: ["ImpersonateUser"] },
    { operations: ["*"] }, { roles: [] }, { catalog: "iceberg" },
  ]) {
    const invalid = { ...grant, ...patch };
    expect(queryOwnerGrantSchema.safeParse(invalid).success, JSON.stringify(patch)).toBe(false);
    expect(codes([invalid])).toContain("INVALID_QUERY_OWNER_GRANT");
  }
  expect(codes([{ ...grant, roles: ["admin"] }])).toContain("UNKNOWN_ROLE");
  expect(codes([{ ...grant, roles: ['a"}'] }])).toContain("INVALID_IDENTIFIER");
  expect(codes([grant, grant])).toContain("DUPLICATE_QUERY_OWNER_GRANT");
  expect(codes([grant])).toEqual([]);
});

test("viewing is read-only, killing is mutating, and declarations without the grant emit no rule", () => {
  expect(OPERATIONS.map((o) => POLICY_OPERATION_ACCESS_TYPE[o])).toEqual(["read-only", "read-only", "mutating"]);
  const without = compileAll({ ...declaration, queryOwnerGrants: undefined }).rego;
  expect(without).not.toContain("QueryOwnedBy");
  const block = /# queryOwnerGrants[^\n]*\nallow if \{\n[^}]*\{[^}]*\}\n\tsome g in groups\n\tg in \{"admins"\}\n\}\n\n/;
  expect(artifacts.rego).toMatch(block);
  expect(artifacts.rego.replace(block, "")).toBe(without);
});
