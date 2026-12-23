// CVE-2026-143945 (critical, JSON.parse memory corruption): Node 26 up to 26.15.0 is affected. The
// VERSIONS.md base lock only proves that a Dockerfile and its record agree, and does not read
// compose.yaml, so a revert of both to an affected tag would pass it.
// https://nodejs.org/en/blog/vulnerability/december-2026-json-parse-vulnerability
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const manager = resolve(import.meta.dirname, "..");
const FILES = ["packages/domain-api/Dockerfile", "packages/web/Dockerfile", "compose.yaml"];
const FIXED = [26, 15, 1] as const;
const NODE_IMAGE = /^\s*(?:FROM\s+(?:--\S+\s+)*|image:\s*["']?)(node(?::|@)[^\s"']*)/gim;

// Returns why the reference is not acceptable, or null. Only exact X.Y.Z tags can be judged.
function rejection(ref: string): string | null {
  const tag = /^node:(\d+)\.(\d+)\.(\d+)(?:-[a-z0-9.]+)?@sha256:[0-9a-f]{64}$/.exec(ref);
  if (!tag) return `expected node:X.Y.Z[-variant]@sha256:<64 hex>, got ${ref}`;
  const version = [Number(tag[1]), Number(tag[2]), Number(tag[3])];
  if (version[0] !== FIXED[0]) return null;
  const older = version[1]! < FIXED[1] || (version[1] === FIXED[1] && version[2]! < FIXED[2]);
  return older ? `expected Node ${FIXED.join(".")} or later on the 26 line, got ${ref}` : null;
}

const references = (text: string) => [...text.matchAll(NODE_IMAGE)].map((match) => match[1]!);
const digest = `@sha256:${"a".repeat(64)}`;

describe("Node 26 base floor (CVE-2026-143945)", () => {
  it.each(FILES)("%s uses no affected Node 26 image", (file) => {
    const found = references(readFileSync(resolve(manager, file), "utf8"));
    expect(found.length, `${file}: expected at least one node image reference, got none`).toBeGreaterThan(0);
    expect(found.map(rejection).filter(Boolean), file).toEqual([]);
  });

  it.each([
    `node:26.15.0-alpine${digest}`,
    `node:26.14.9${digest}`,
    `node:26-alpine${digest}`,
    `node:alpine${digest}`,
    "node:26.15.1-alpine",
    `node${digest}`,
  ])("rejects %s", (ref) => {
    expect(rejection(ref)).not.toBeNull();
  });

  it.each([`node:26.15.1-alpine${digest}`, `node:26.16.0${digest}`, `node:22.24.0-alpine${digest}`])("accepts %s", (ref) => {
    expect(rejection(ref)).toBeNull();
  });

  it("reads FROM flags and quoted compose images", () => {
    expect(references(`FROM --platform=$BUILDPLATFORM node:26.15.0 AS b\n    image: "node:26.15.0-alpine"\n`))
      .toEqual(["node:26.15.0", "node:26.15.0-alpine"]);
  });
});
