// D-DQC-1 (ADR-0015): project policies/data-standards.yaml into the domain-api image at build preparation.
// Only Iceberg tables are browsable in the catalog; other nodes appear as lineage. The drift test gates the output.
import { readFileSync, readdirSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { parse } from "yaml";
import { z } from "zod";
import type { DataAssetGovernance, DataAssetLineageNode } from "../packages/domain-api/src/schema/dataAsset.js";

const SOURCE = "policies/data-standards.yaml";
const DBT = "dbt/";
const text = z.string().min(1);
// Strict: a misspelled key such as `derived_form` must fail here, not shorten the lineage.
const origin = { root: text.optional(), derived_from: z.array(text).min(1).optional() };
const hasOneOrigin = (node: { root?: string | undefined; derived_from?: string[] | undefined }) =>
  (node.root === undefined) !== (node.derived_from === undefined);
const ORIGIN_RULE = { error: "exactly one of root and derived_from is required" };
const registrySchema = z.object({
  tables: z.array(z.strictObject({
    id: text, source: z.unknown(), ddl_object: z.unknown(), ...origin,
    metadata: z.strictObject({ owner: text, steward: text, classification: text, description: text, retention: text, freshness: text }),
    columns: z.record(text, z.strictObject({ description: text, classification: text })),
  }).refine(hasOneOrigin, ORIGIN_RULE)).min(1),
  transport_sources: z.array(z.strictObject({
    id: text, kind: z.enum(["kafka_topic", "flink_job"]), name: text, evidence: text, classification: text, description: text, ...origin,
  }).refine(hasOneOrigin, ORIGIN_RULE)),
});
type Node = Omit<DataAssetLineageNode, "distance"> & { parents: string[] };

export function generateDataStandards(root = new URL("../../", import.meta.url)): Record<string, DataAssetGovernance> {
  const registry = registrySchema.parse(parse(readFileSync(new URL(SOURCE, root), "utf8")));
  const nodes = new Map<string, Node>();
  const add = (node: Node) => {
    if (nodes.has(node.id)) throw new Error(`duplicate registry id: ${node.id}`);
    nodes.set(node.id, node);
  };
  for (const table of registry.tables) {
    // Catalog tables are named as in the catalog; a table elsewhere keeps its system (postgres.public.orders).
    add({ id: table.id, kind: "table", name: table.id.replace(/^iceberg\./, ""),
      classification: table.metadata.classification, parents: table.derived_from ?? [] });
  }
  for (const item of registry.transport_sources) {
    add({ id: item.id, kind: item.kind, name: item.name, classification: item.classification, parents: item.derived_from ?? [] });
  }
  const children = new Map<string, string[]>();
  for (const node of nodes.values()) for (const parent of node.parents) {
    if (!nodes.has(parent)) throw new Error(`unknown registry id '${parent}' in derived_from of '${node.id}'`);
    children.set(parent, [...(children.get(parent) ?? []), node.id]);
  }
  // Longest distance, so a node is always listed beyond everything between it and the table.
  const walk = (start: string, next: (id: string) => readonly string[]): DataAssetLineageNode[] => {
    const distances = new Map<string, number>();
    const visit = (id: string, path: readonly string[]) => {
      if (path.includes(id)) throw new Error(`lineage cycle at '${id}'`);
      if (path.length > (distances.get(id) ?? 0)) distances.set(id, path.length);
      for (const other of next(id)) visit(other, [...path, id]);
    };
    visit(start, []);
    return [...distances].map(([id, distance]) => {
      const { parents: _parents, ...node } = nodes.get(id)!;
      return { ...node, distance };
    }).sort((a, b) => a.distance - b.distance || a.id.localeCompare(b.id, "en"));
  };
  return Object.fromEntries(registry.tables.filter((table) => table.id.startsWith("iceberg.")).map((table) => {
    const { freshness, ...metadata } = table.metadata;
    return [table.id, {
      basis: "declared" as const, sourceFile: SOURCE, ...metadata, freshnessTarget: freshness,
      columns: Object.entries(table.columns).map(([name, column]) => ({ name, ...column })),
      upstream: walk(table.id, (id) => nodes.get(id)!.parents),
      downstream: walk(table.id, (id) => children.get(id) ?? []),
    }];
  }));
}

// D-DQC-3 (ADR-0015): the dbt tests each table must show in a run before the Manager calls it "pass". `idPrefix`
// matches the start of dbt's node id (`test.beluga.<name>[__<arguments>].<hash>`); a singular test's id is `exact`.
// Unknown keys and test forms throw, so a new kind of test cannot silently drop out of the expectation.
export interface ExpectedQuality { maxAgeMs: number; tests: { name: string; idPrefix: string; exact?: true }[] }

const DAY_MS = 86_400_000;
export function durationMs(value: string): number {
  const match = /^P(?=.)(?:(\d+)W)?(?:(\d+)D)?(?:T(?=.)(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$/.exec(value);
  if (!match) throw new Error(`unsupported freshness duration: ${value}`);
  const [weeks, days, hours, minutes, seconds] = match.slice(1).map((part) => Number(part ?? 0)) as [number, number, number, number, number];
  return (weeks * 7 + days) * DAY_MS + hours * 3_600_000 + minutes * 60_000 + seconds * 1000;
}

const genericTestSchema = z.union([text, z.record(text, z.unknown())]);
const described = { name: text, description: z.unknown().optional(), data_tests: z.array(genericTestSchema).optional() };
const dbtPropertiesSchema = z.strictObject({
  version: z.literal(2),
  models: z.array(z.strictObject({
    ...described, config: z.unknown().optional(),
    columns: z.array(z.strictObject({ ...described, data_type: text.optional() })).optional(),
  })).default([]),
  sources: z.unknown().optional(), exposures: z.unknown().optional(),
});
function rejectTestKeys(value: unknown, file: string): void {
  if (typeof value !== "object" || value === null) return;
  for (const [key, inner] of Object.entries(value)) {
    if (["tests", "data_tests", "unit_tests", "datatests"].includes(key)) throw new Error(`unsupported dbt test location in dbt/models/${file}: ${key}`);
    rejectTestKeys(inner, file);
  }
}
const dbtProjectSchema = z.object({ models: z.record(text, z.record(text, z.unknown())) });

function genericTestName(test: z.infer<typeof genericTestSchema>): string {
  const [name, ...others] = typeof test === "string" ? [test] : Object.keys(test);
  const options = typeof test === "string" ? undefined : test[name!];
  const unsupported = typeof options === "object" && options !== null &&
    Object.keys(options).some((key) => key !== "arguments" && key !== "config") ||
    JSON.stringify((options as { config?: object } | undefined)?.config ?? {}).includes('"enabled"');
  if (others.length > 0 || !/^[a-z_]+$/.test(name!) || unsupported) throw new Error(`unsupported dbt test form: ${JSON.stringify(test)}`);
  return name!;
}

export function generateExpectedQuality(root = new URL("../../", import.meta.url)): Record<string, ExpectedQuality> {
  const dir = new URL(DBT, root);
  const files = (sub: string, extension: string) => (readdirSync(new URL(sub, dir), { recursive: true }) as string[])
    .map((file) => file.replaceAll("\\", "/")).filter((file) => file.endsWith(extension)).sort();
  const project = dbtProjectSchema.parse(parse(readFileSync(new URL("dbt_project.yml", dir), "utf8"))).models["beluga"]!;
  const tables = new Map(files("models/", ".sql").map((file) => {
    const [folder, model, ...rest] = file.slice(0, -".sql".length).split("/");
    const schema = (project[folder!] as Record<string, unknown> | undefined)?.["+schema"];
    if (!model || rest.length > 0 || typeof schema !== "string") throw new Error(`cannot derive the table of dbt model ${file}`);
    return [model, `iceberg.${schema}.${model}`];
  }));
  const freshness = generateDataStandards(root);
  const expected: Record<string, ExpectedQuality> = {};
  const add = (model: string, name: string, singular = false) => {
    const table = tables.get(model);
    const declared = table === undefined ? undefined : freshness[table];
    if (table === undefined || declared === undefined) throw new Error(`dbt test '${name}' is on '${model}', which has no declared table`);
    const entry = (expected[table] ??= { maxAgeMs: durationMs(declared.freshnessTarget) * 1.5, tests: [] });
    if (entry.tests.some((test) => test.name === name)) throw new Error(`duplicate dbt test '${name}'`);
    entry.tests.push({ name, idPrefix: `test.beluga.${name}`, ...(singular ? { exact: true as const } : {}) });
  };
  for (const file of [...files("models/", ".yml"), ...files("models/", ".yaml")]) {
    const properties = dbtPropertiesSchema.parse(parse(readFileSync(new URL(`models/${file}`, dir), "utf8")));
    rejectTestKeys([properties.sources, properties.exposures], file);
    for (const model of properties.models) {
      rejectTestKeys(model.config, file);
      for (const test of model.data_tests ?? []) add(model.name, `${genericTestName(test)}_${model.name}`);
      for (const column of model.columns ?? []) for (const test of column.data_tests ?? []) {
        add(model.name, `${genericTestName(test)}_${model.name}_${column.name}`);
      }
    }
  }
  for (const file of files("tests/", ".sql")) {
    const sql = readFileSync(new URL(`tests/${file}`, dir), "utf8");
    const enabled = /enabled\s*=\s*([^)]*)\)/.exec(sql)?.[1]?.trim();
    if (enabled === "target.name == 'ci'") continue; // fixtures only, never part of a platform run
    if (enabled !== undefined) throw new Error(`unsupported enabled condition in dbt/tests/${file}: ${enabled}`);
    const refs = [...sql.matchAll(/\bref\(\s*(['"])([a-z_]+)\1\s*\)/g)];
    const models = new Set(refs.map((match) => match[2]!));
    if (models.size === 0 || refs.length !== sql.match(/\bref\s*\(/g)?.length || file.includes("/")) throw new Error(`cannot tell which model dbt/tests/${file} checks`);
    for (const model of models) add(model, file.slice(0, -".sql".length), true);
  }
  // A generic test must not be able to claim another test's node (models `a`/`a_b` with columns `b_c`/`c` share a name).
  // A singular test may cover several tables, so it is compared by name, not by entry.
  const all = Object.values(expected).flatMap((entry) => entry.tests);
  for (const test of all) {
    if (test.exact) continue;
    if (all.some((other) => other !== test && (other.idPrefix === test.idPrefix || other.idPrefix.startsWith(`${test.idPrefix}__`)))) {
      throw new Error(`ambiguous dbt test '${test.name}'`);
    }
  }
  return expected;
}

export function generatedDataStandardsModule() {
  return "// Generated by scripts/generate-data-standards.ts from policies/data-standards.yaml; do not edit. D-DQC-1.\n" +
    'import type { DataAssetGovernance } from "../schema/dataAsset.js";\n' +
    `export const declaredGovernance: Readonly<Record<string, DataAssetGovernance>> = ${JSON.stringify(generateDataStandards(), null, 2)};\n` +
    "// D-DQC-3: dbt tests expected per table, from dbt/models/**/*.yml and dbt/tests/*.sql.\n" +
    "export const expectedQuality: Readonly<Record<string, { maxAgeMs: number; tests: readonly { name: string; idPrefix: string; exact?: true }[] }>> = " +
    `${JSON.stringify(generateExpectedQuality(), null, 2)};\n`;
}
if (process.argv[1] === fileURLToPath(import.meta.url)) {
  writeFileSync(new URL("../packages/domain-api/src/adapters/dataStandards.generated.ts", import.meta.url), generatedDataStandardsModule());
}
