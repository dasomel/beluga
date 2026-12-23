// CVE-2026-143945 (critical, JSON.parse memory corruption): Node 26 up to 26.15.0 is affected. The
// VERSIONS.md base lock only proves that a Dockerfile and its record agree, and does not read
// compose files, so a revert of both to an affected tag would pass it.
// https://nodejs.org/en/blog/vulnerability/december-2026-json-parse-vulnerability
//
// Limits (offline text check):
// - The tag is judged, not the bytes. A new tag written next to an old digest pulls the old image and
//   passes here; compare NODE_VERSION in the registry image config when a digest changes.
// - Only the official image names are recognised (node, library/node, <registry>/library/node,
//   docker.io/node), not a re-tagged copy under another name. Compose flow mappings and
//   dockerfile_inline are not read.
import { readFileSync, readdirSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const manager = resolve(import.meta.dirname, "..");
const REQUIRED = ["packages/domain-api/Dockerfile", "packages/web/Dockerfile", "compose.yaml"];
const FILES = [
  ...readdirSync(manager).filter((name) => /^(docker-)?compose.*\.ya?ml$/.test(name)),
  ...readdirSync(resolve(manager, "packages")).flatMap((name) =>
    readdirSync(resolve(manager, "packages", name))
      .filter((file) => /Dockerfile/.test(file))
      .map((file) => `packages/${name}/${file}`),
  ),
];
const FIXED = [26, 15, 1] as const;
const NODE_NAME = /^(?:(?:[^\s/]+\/)*library\/|(?:index\.|registry-1\.)?docker\.io\/)?node(?=[:@]|$)/;

// Returns why the reference is not acceptable, or null. Only exact X.Y.Z tags can be judged.
function rejection(ref: string): string | null {
  if (ref.includes("$")) return `expected a literal image or an ARG/variable default, got unresolved ${ref}`;
  const name = ref.replace(NODE_NAME, "node");
  const tag = /^node:(\d+)\.(\d+)\.(\d+)(?:-[a-z0-9.]+)?@sha256:[0-9a-f]{64}$/.exec(name);
  if (!tag) return `expected node:X.Y.Z[-variant]@sha256:<64 hex>, got ${ref}`;
  const version = [Number(tag[1]), Number(tag[2]), Number(tag[3])];
  if (version[0] !== FIXED[0]) return null;
  const older = version[1]! < FIXED[1] || (version[1] === FIXED[1] && version[2]! < FIXED[2]);
  return older ? `expected Node ${FIXED.join(".")} or later on the 26 line, got ${ref}` : null;
}

// ${X}, $X and ${X:-default} / ${X-default}; a name without a known value stays as written.
function expand(ref: string, values: Map<string, string>): string {
  return ref.replace(
    /\$\{(\w+)(?::?-([^}]*))?\}|\$(\w+)/g,
    (whole, braced: string | undefined, fallback: string | undefined, bare: string | undefined) =>
      values.get((braced ?? bare)!) ?? fallback ?? whole,
  );
}

// Every node image the file pulls, plus every reference that cannot be resolved (fail closed).
function references(file: string, text: string): string[] {
  const found: string[] = [];
  if (/\.ya?ml$/.test(file)) {
    for (const match of text.matchAll(/^\s*(?:-\s+)?image:\s*["']?([^\s"'#]+)/gm)) found.push(expand(match[1]!, new Map()));
  } else {
    const args = new Map<string, string>();
    const stages = new Set<string>();
    for (const line of text.replace(/\\\r?\n/g, " ").split("\n")) {
      const [keyword = "", ...words] = line.trim().split(/\s+/);
      const operands = words.filter((word) => !word.startsWith("--"));
      const sources: string[] = [];
      if (/^arg$/i.test(keyword)) {
        for (const word of words) {
          const [, name, value] = /^(\w+)=["']?([^"']*)["']?$/.exec(word) ?? [];
          if (name) args.set(name, expand(value!, args));
        }
      } else if (/^from$/i.test(keyword) && operands[0]) {
        sources.push(operands[0]);
      } else if (/^(copy|run)$/i.test(keyword)) {
        for (const word of words) {
          const from = /^--(?:from=|mount=(?:[^\s]*,)?from=)([^,]+)/.exec(word);
          if (from) sources.push(from[1]!);
        }
      }
      for (const source of sources) {
        const ref = expand(source, args);
        if (!stages.has(ref.toLowerCase())) found.push(ref);
      }
      if (/^from$/i.test(keyword) && /^as$/i.test(operands[1] ?? "")) stages.add(operands[2]!.toLowerCase());
    }
  }
  return found.filter((ref) => ref.includes("$") || NODE_NAME.test(ref));
}

const digest = `@sha256:${"a".repeat(64)}`;

describe("Node 26 base floor (CVE-2026-143945)", () => {
  it("scans the Dockerfiles and compose files it must", () => {
    expect(FILES).toEqual(expect.arrayContaining(REQUIRED));
  });

  it.each(FILES)("%s uses no affected Node 26 image", (file) => {
    const found = references(file, readFileSync(resolve(manager, file), "utf8"));
    if (REQUIRED.includes(file)) expect(found.length, `${file}: expected a node image reference, got none`).toBeGreaterThan(0);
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
    expect(references("Dockerfile", "FROM --platform=$BUILDPLATFORM node:26.15.0 AS b")).toEqual(["node:26.15.0"]);
    expect(references("compose.yaml", '    image: "node:26.15.0-alpine"')).toEqual(["node:26.15.0-alpine"]);
  });

  it.each([
    ["Dockerfile", "FROM docker.io/library/node:26.15.0-alpine@D AS b"],
    ["Dockerfile", "FROM library/node:26.15.0@D"],
    ["Dockerfile", "COPY --from=node:26.15.0-alpine@D /usr/local/bin/node /usr/local/bin/"],
    ["Dockerfile", "RUN --mount=type=bind,from=node:26.15.0@D true"],
    ["Dockerfile", "ARG BASE=node:26.15.0@D\nFROM ${BASE}"],
    ["Dockerfile", "ARG V=26.15.0\nFROM node:$V@D"],
    ["Dockerfile", "ARG BASE\nFROM ${BASE}"],
    ["compose.yaml", "    image: docker.io/library/node:26.15.0-alpine@D"],
    ["compose.yaml", "    image: library/node:26.15.0@D"],
    ["compose.yaml", "    image: ${NODE_IMAGE}"],
    ["compose.yaml", "    image: ${NODE_IMAGE:-node:26.15.0@D}"],
  ])("finds and rejects in %s: %s", (file, text) => {
    expect(references(file, text.replaceAll("@D", digest)).map(rejection).filter(Boolean)).toHaveLength(1);
  });

  it("ignores stages and other images", () => {
    const text = `ARG BASE=nginx:1.31.11@D\nFROM node:26.15.1@D AS node\nCOPY --from=node /a /b\nFROM \${BASE}\n`;
    expect(references("Dockerfile", text.replaceAll("@D", digest)).map(rejection).filter(Boolean)).toEqual([]);
  });
});
