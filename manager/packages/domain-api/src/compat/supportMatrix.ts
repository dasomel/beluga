// #258: explicit version compatibility matrix, one entry per registry service id.
//
// `pinned` is exactly what the repo-root VERSIONS.md pins (the single source of truth for
// component versions). `versionsMd.row` is the first cell of that table row; when the runtime
// version lives in the row's notes instead of its version cell (Kafka inside the Strimzi row,
// the Flink runtime inside the Beluga Flink row), `pattern` is matched against the whole row
// line and every capture group 1 must equal `pinned`. manager/tests/support-matrix-drift.test.ts
// reads VERSIONS.md and fails on any drift, so a version bump must update this file too.
//
// D-COMPAT-1: `supported` is the pinned (= tested) version only. Declaring a broader support
// range (other patches, minors) is an owner decision that needs test evidence; until then any
// other detected version evaluates to `unsupported`. Escape hatch: widen `supported` (and add
// the evidence to `tested`) once the owner approves a range.
//
// D-COMPAT-2: no entry declares `capabilities` yet. There is no recorded evidence of which
// upstream version introduced which operation capability, and inventing minimums would gate
// real capabilities. The evaluator supports per-capability minimums for when that evidence exists.

export interface SupportMatrixEntry {
  serviceId: string;
  versionsMd: { row: string; pattern?: RegExp };
  pinned: string;
  tested: readonly string[];
  // `max` is inclusive, `maxExclusive` exclusive; give at most one. Neither = open-ended.
  supported: { min: string; max?: string; maxExclusive?: string };
  capabilities?: Readonly<Record<string, { min?: string }>>;
}

// Exactly one version: inclusive equality [pinned, pinned]. Any other version, including a
// pre-release of the next patch (1.20.1-rc1) or of the pin itself, is outside the range.
function exactly(pinned: string): SupportMatrixEntry["supported"] {
  return { min: pinned, max: pinned };
}

function entry(serviceId: string, versionsMd: SupportMatrixEntry["versionsMd"], pinned: string): SupportMatrixEntry {
  return { serviceId, versionsMd, pinned, tested: [pinned], supported: exactly(pinned) };
}

export const SUPPORT_MATRIX: readonly SupportMatrixEntry[] = [
  entry("svc-trino", { row: "Trino" }, "483"),
  entry("svc-airflow", { row: "Airflow" }, "3.4.0"),
  entry("svc-iceberg", { row: "Lakekeeper" }, "v0.15.1"),
  // Strimzi row: "KRaft 전용 (Kafka 4.3.0)".
  entry("svc-kafka", { row: "Strimzi Kafka Operator", pattern: /\(Kafka (\d+\.\d+\.\d+)\)/g }, "4.3.0"),
  // Beluga Flink row: base image "flink 1.20.0-scala_2.12-java17" (the deployed image) is the Flink runtime the REST API reports; moves to 2.3.1 in the adoption PR.
  entry("svc-flink", { row: "Beluga Flink", pattern: /\bflink (\d+\.\d+\.\d+)-scala_/g }, "1.20.0"),
  entry("svc-superset", { row: "Superset" }, "6.1.0"),
  // Kubernetes row version cell: "v1.36.7 (k3s v1.36.7+k3s1)"; the API server reports the first part.
  entry("svc-kubernetes", { row: "Kubernetes", pattern: /\| (v\d+\.\d+\.\d+) \(k3s /g }, "v1.36.7"),
  // svc-observability has no live endpoint; it maps to Grafana, the first workload the Kubernetes
  // adapter reads. VictoriaMetrics (also in the stack) is not covered by this entry.
  entry("svc-observability", { row: "Grafana" }, "13.3.2"),
];

export function supportEntryFor(serviceId: string, matrix: readonly SupportMatrixEntry[] = SUPPORT_MATRIX): SupportMatrixEntry | undefined {
  return matrix.find((candidate) => candidate.serviceId === serviceId);
}
