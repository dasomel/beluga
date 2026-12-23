import { cmp } from "../compare.js";
import type { Declaration } from "../schema.js";
import { holdersOf } from "../validate.js";

const set = (values: string[]) => `{${[...new Set(values)].sort(cmp).map((v) => JSON.stringify(v)).join(", ")}}`;

// Trino 484 trino-opa OpaAccessControl sends these names with the query owner in
// input.action.resource.user ({user, groups}); FilterViewQueryOwnedBy is one request per owner
// because the chart sets no opa.policy.batched-uri. Additive: no declaration, no output.
export function compileQueryOwnerGrants(d: Declaration): string[] {
  const grants = [...(d.queryOwnerGrants ?? [])]
    .map((g) => ({ roles: set(g.roles.flatMap((r) => holdersOf(d, r))), operations: set(g.operations) }))
    .sort((a, b) => cmp(JSON.stringify(a), JSON.stringify(b)));
  return grants.flatMap((grant) => [
    "# queryOwnerGrants — view and kill other users' queries",
    "allow if {",
    `\tinput.action.operation in ${grant.operations}`,
    "\tsome g in groups",
    `\tg in ${grant.roles}`,
    "}",
    "",
  ]);
}
