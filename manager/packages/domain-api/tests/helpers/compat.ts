// #258: the registry appends a Compatibility keyMetric to every Service. Fixture versions equal the
// VERSIONS.md pins (support-matrix-drift test), so a stub service with a version is "supported" and
// one with a null version is "unknown". Spelled out here rather than calling the evaluator.
import type { Service } from "../../src/schema/service.js";

export function withCompatibility<T extends Service>(service: T): T {
  const value = service.version === null ? "unknown" : "supported";
  return { ...service, keyMetrics: [...service.keyMetrics, { name: "Compatibility", value, unit: null }] };
}

export const resolvedFixtures = (list: readonly Service[]): Service[] => list.map(withCompatibility);
