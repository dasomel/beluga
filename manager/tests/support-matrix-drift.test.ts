// #258: the support matrix must not drift from the repo-root VERSIONS.md (single version source),
// must cover every registry service id, and the stub fixtures must report the pinned versions.
import { readFileSync } from "node:fs";
import { expect, test } from "vitest";
import { evaluateCompatibility, inSupportedRange, parseVersion } from "../packages/domain-api/src/compat/evaluate.js";
import { SUPPORT_MATRIX, supportEntryFor } from "../packages/domain-api/src/compat/supportMatrix.js";
import { createRuntime } from "../packages/domain-api/src/adapters/runtime.js";
import { services } from "../packages/domain-api/src/stub-data/services.js";

const versionsMd = readFileSync(new URL("../../VERSIONS.md", import.meta.url), "utf8");

function rowLine(row: string): string {
  const lines = versionsMd.split("\n").filter((line) => line.startsWith(`| ${row} |`));
  expect(lines, `VERSIONS.md row '${row}'`).toHaveLength(1);
  return lines[0]!;
}

test("one matrix entry per service id, no duplicates or strays", async () => {
  const ids = SUPPORT_MATRIX.map((entry) => entry.serviceId);
  expect(new Set(ids).size).toBe(ids.length);
  const registryIds = (await createRuntime({}).registry.listServices()).map((svc) => svc.id);
  expect([...ids].sort()).toEqual([...registryIds].sort());
  expect([...ids].sort()).toEqual(services.map((svc) => svc.id).sort());
});

test.each(SUPPORT_MATRIX.map((entry) => [entry.serviceId, entry] as const))("%s: pinned equals VERSIONS.md", (_id, entry) => {
  const line = rowLine(entry.versionsMd.row);
  // #675: the pin also counts as tested and supported, so a bump needs a review, not only a new number.
  const review = `${entry.serviceId}: VERSIONS.md row '${entry.versionsMd.row}' does not match pinned ${entry.pinned}. ` +
    "Review what the adapter was tested against, then update packages/domain-api/src/compat/supportMatrix.ts " +
    "and the evidence list in docs/api-reference.md and docs/api-reference-ko.md.";
  if (entry.versionsMd.pattern) {
    const captures = [...line.matchAll(entry.versionsMd.pattern)].map((match) => match[1]);
    expect(captures.length, `pattern ${entry.versionsMd.pattern} in row '${entry.versionsMd.row}'`).toBeGreaterThan(0);
    for (const captured of captures) expect(captured, review).toBe(entry.pinned);
  } else {
    expect(line.split("|")[2]!.trim(), review).toBe(entry.pinned);
  }
});

test.each(SUPPORT_MATRIX.map((entry) => [entry.serviceId, entry] as const))("%s: pinned is tested, supported and parseable", (_id, entry) => {
  const pinned = parseVersion(entry.pinned);
  expect(pinned).not.toBeNull();
  expect(entry.tested).toContain(entry.pinned);
  expect(inSupportedRange(entry.supported, pinned!)).toBe(true);
  for (const version of [...entry.tested, entry.supported.min, entry.supported.max, entry.supported.maxExclusive].filter((v): v is string => v !== undefined)) {
    expect(parseVersion(version), version).not.toBeNull();
  }
  for (const requirement of Object.values(entry.capabilities ?? {})) {
    if (requirement.min !== undefined) expect(parseVersion(requirement.min)).not.toBeNull();
  }
  expect(evaluateCompatibility(entry, entry.pinned).verdict).toBe("supported");
});

test("fixture versions equal the pin (null only where the fixture models an unknown version)", () => {
  for (const svc of services) {
    const entry = supportEntryFor(svc.id)!;
    if (svc.version === null) {
      expect(["svc-kubernetes", "svc-observability"]).toContain(svc.id);
    } else {
      expect(svc.version, svc.id).toBe(entry.pinned);
    }
  }
});
