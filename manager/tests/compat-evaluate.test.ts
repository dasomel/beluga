import { describe, expect, test } from "vitest";
import { compareVersions, evaluateCompatibility, parseVersion } from "../packages/domain-api/src/compat/evaluate.js";
import type { SupportMatrixEntry } from "../packages/domain-api/src/compat/supportMatrix.js";

const entry = (overrides: Partial<SupportMatrixEntry> = {}): SupportMatrixEntry => ({
  serviceId: "svc-x", versionsMd: { row: "X" }, pinned: "1.20.0", tested: ["1.20.0"],
  supported: { min: "1.20.0", max: "1.20.0" }, ...overrides,
});

describe("parseVersion", () => {
  test.each([
    ["1.20.0", [1, 20, 0], false],
    ["v0.13.1", [0, 13, 1], false],
    ["V1.36.6", [1, 36, 6], false],
    ["483", [483, 0, 0], false],
    ["3.3", [3, 3, 0], false],
    ["3.3.0-python3.11", [3, 3, 0], false],
    ["1.20.0-scala_2.12-java17", [1, 20, 0], false],
    ["v1.36.6+k3s1", [1, 36, 6], false],
    ["3.6.1.Final", [3, 6, 1], false],
    ["1.19.0-static", [1, 19, 0], false],
    ["1.20.0-rc1", [1, 20, 0], true],
    ["2.0.0-SNAPSHOT", [2, 0, 0], true],
    [" 4.3.0 ", [4, 3, 0], false],
    ["1.20.0-b1", [1, 20, 0], true],
    ["1.20.0-0.1", [1, 20, 0], true],
    ["v1.36.7-rc.0", [1, 36, 7], true],
    ["1.20.0-scala_2.12", [1, 20, 0], false],
    ["1.20", [1, 20, 0], false],
  ] as const)("%s", (raw, parts, prerelease) => {
    expect(parseVersion(raw)).toMatchObject({ parts, prerelease });
  });

  test.each(["", "latest", "sha-7b897d2", "v", "unknown", "99999999999999999999",
    "1.20.0.5", "1.20.0 junk", "1.20.0-premium", "1.20.0-preview-build", "1.20.0junk", "1.20.0-"])("rejects %j", (raw) => {
    expect(parseVersion(raw)).toBeNull();
  });

  test("pre-release sorts below its release; qualifiers compare equal", () => {
    expect(compareVersions(parseVersion("1.20.0-rc1")!, parseVersion("1.20.0")!)).toBe(-1);
    expect(compareVersions(parseVersion("1.20.0-scala_2.12")!, parseVersion("v1.20.0")!)).toBe(0);
    expect(compareVersions(parseVersion("483")!, parseVersion("482.9.9")!)).toBe(1);
    expect(compareVersions(parseVersion("1.9.0")!, parseVersion("1.10.0")!)).toBe(-1);
  });
});

describe("evaluateCompatibility", () => {
  test("no entry, null or unparseable version gives unknown with nothing gated", () => {
    const gatedEntry = entry({ capabilities: { "job.list": { min: "9.0.0" } } });
    expect(evaluateCompatibility(undefined, "1.20.0")).toEqual({ verdict: "unknown", gatedCapabilities: [] });
    expect(evaluateCompatibility(gatedEntry, null)).toEqual({ verdict: "unknown", gatedCapabilities: [] });
    expect(evaluateCompatibility(gatedEntry, "latest")).toEqual({ verdict: "unknown", gatedCapabilities: [] });
  });

  test("an unparseable matrix range gives unknown rather than a verdict", () => {
    expect(evaluateCompatibility(entry({ supported: { min: "n/a" } }), "1.20.0").verdict).toBe("unknown");
    expect(evaluateCompatibility(entry({ supported: { min: "1.0.0", maxExclusive: "n/a" } }), "1.20.0").verdict).toBe("unknown");
  });

  test.each([
    ["1.20.0", "supported"],
    ["v1.20.0", "supported"],
    ["1.20.0-scala_2.12-java17", "supported"],
    ["1.20.1", "unsupported"],
    ["1.19.9", "unsupported"],
    ["2.1.0", "unsupported"],
    ["1.20.0-rc1", "unsupported"],
  ] as const)("exact pin range: %s is %s", (detected, verdict) => {
    expect(evaluateCompatibility(entry(), detected).verdict).toBe(verdict);
  });

  test.each([
    ["1.20.1-rc1", "unsupported"],
    ["1.20.0-b1", "unsupported"],
    ["1.20.0-0.1", "unsupported"],
    ["1.20.0.5", "unknown"],
    ["1.20.0 junk", "unknown"],
    ["1.20.0-premium", "unknown"],
    ["1.20", "unknown"],
    ["1.20.0", "supported"],
  ] as const)("exact pin 1.20.0, probed: %s is %s", (detected, verdict) => {
    expect(evaluateCompatibility(entry(), detected)).toEqual({ verdict, gatedCapabilities: [] });
  });

  test("Kubernetes pin accepts build metadata but not a next-patch pre-release", () => {
    const kube = entry({ pinned: "v1.36.6", tested: ["v1.36.6"], supported: { min: "v1.36.6", max: "v1.36.6" } });
    expect(evaluateCompatibility(kube, "v1.36.6+k3s1").verdict).toBe("supported");
    expect(evaluateCompatibility(kube, "v1.36.7-rc.0").verdict).toBe("unsupported");
    expect(evaluateCompatibility(kube, "v1.36").verdict).toBe("unknown");
  });

  test("a pre-release inside a wider range is unsupported unless tested", () => {
    const wide = entry({ supported: { min: "1.18.0", maxExclusive: "2.0.0" }, tested: ["1.20.0", "1.19.0-rc1"] });
    expect(evaluateCompatibility(wide, "1.21.0-rc1").verdict).toBe("unsupported");
    expect(evaluateCompatibility(wide, "1.19.0-rc1").verdict).toBe("supported");
  });

  test("inside a wider range but not tested is untested; no max means open-ended", () => {
    const wide = entry({ supported: { min: "1.18.0", maxExclusive: "2.0.0" } });
    expect(evaluateCompatibility(wide, "1.19.2").verdict).toBe("untested");
    expect(evaluateCompatibility(wide, "1.20.0").verdict).toBe("supported");
    expect(evaluateCompatibility(wide, "2.0.0").verdict).toBe("unsupported");
    expect(evaluateCompatibility(entry({ supported: { min: "1.20.0" } }), "7.0.0").verdict).toBe("untested");
  });

  test("bare majors work end to end", () => {
    const trino = entry({ pinned: "483", tested: ["483"], supported: { min: "483", max: "483" } });
    expect(evaluateCompatibility(trino, "483").verdict).toBe("supported");
    expect(evaluateCompatibility(trino, "484").verdict).toBe("unsupported");
    expect(evaluateCompatibility(trino, "483.0.1-rc1").verdict).toBe("unsupported");
    expect(evaluateCompatibility(trino, "483.0.0").verdict).toBe("supported");
  });

  test("capabilities below their minimum are gated, sorted; independent of the verdict", () => {
    const gated = entry({
      supported: { min: "1.0.0" },
      capabilities: { "z.new": { min: "1.21.0" }, "a.newer": { min: "2.0.0" }, "job.list": { min: "1.0.0" }, "free": {}, "bad": { min: "?" } },
    });
    expect(evaluateCompatibility(gated, "1.20.0")).toEqual({ verdict: "supported", gatedCapabilities: ["a.newer", "bad", "z.new"] });
    expect(evaluateCompatibility(gated, "2.0.0").gatedCapabilities).toEqual(["bad"]);
    expect(evaluateCompatibility(gated, "0.9.0")).toEqual({ verdict: "unsupported", gatedCapabilities: ["a.newer", "bad", "job.list", "z.new"] });
  });
});
