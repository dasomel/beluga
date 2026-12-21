// #258: pure capability/version evaluation against the support matrix. No I/O.
import type { SupportMatrixEntry } from "./supportMatrix.js";

export type CompatibilityVerdict = "supported" | "untested" | "unsupported" | "unknown";

export interface CompatibilityResult {
  verdict: CompatibilityVerdict;
  gatedCapabilities: string[];
}

export interface ParsedVersion {
  parts: [number, number, number];
  // How many numeric parts the string actually had (1-3); missing parts are padded with 0.
  precision: 1 | 2 | 3;
  prerelease: boolean;
}

// Strict parser. Accepted shape, nothing else (anything unrecognised is unparseable -> unknown):
//   [v|V] MAJOR[.MINOR[.PATCH]] [FLAVOUR | PRERELEASE] [+BUILD]
// - No fourth numeric part ("1.20.0.5") and no trailing junk ("1.20.0 junk").
// - FLAVOUR: packaging suffixes taken from the real VERSIONS.md tags; they compare equal to the
//   core version: -python3.11 (Airflow), -scala_2.12[-java17] (Flink), -static (OPA),
//   -debian (APISIX), .Final (Debezium).
// - PRERELEASE: an explicit list of pre-release markers (rc, alpha, beta, a, b, pre, preview, dev,
//   snapshot, m, each optionally followed by digits, with "." or "-" separators) or a numeric
//   identifier ("-0.1"). It sorts below its release. Any other "-" suffix ("-premium") is
//   unrecognised and unparseable, so it can never evaluate as a release by accident.
// - BUILD: semver build metadata ("+k3s1"), ignored for comparison.
const VERSION =
  /^[vV]?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:(-python\d+(?:\.\d+)?|-scala_\d+\.\d+(?:-java\d+)?|-java\d+|-static|-debian|\.Final)|-((?:rc|alpha|beta|a|b|pre|preview|dev|snapshot|m)(?:[.-]?\d+)*|\d+(?:\.\d+)*))?(?:\+[0-9A-Za-z][0-9A-Za-z.-]*)?$/i;

export function parseVersion(raw: string): ParsedVersion | null {
  const match = VERSION.exec(raw.trim());
  if (!match) return null;
  const [, major, minor, patch, , prerelease] = match;
  const parts: [number, number, number] = [Number(major), Number(minor ?? 0), Number(patch ?? 0)];
  if (!parts.every(Number.isSafeInteger)) return null;
  const precision = patch !== undefined ? 3 : minor !== undefined ? 2 : 1;
  return { parts, precision, prerelease: prerelease !== undefined };
}

// A pre-release sorts below its release (semver), so "1.20.0-rc1" is below a "1.20.0" minimum.
export function compareVersions(a: ParsedVersion, b: ParsedVersion): number {
  for (let i = 0; i < 3; i++) {
    const diff = a.parts[i]! - b.parts[i]!;
    if (diff !== 0) return Math.sign(diff);
  }
  return a.prerelease === b.prerelease ? 0 : a.prerelease ? -1 : 1;
}

export function inSupportedRange(supported: SupportMatrixEntry["supported"], version: ParsedVersion): boolean | null {
  const min = parseVersion(supported.min);
  const max = supported.max === undefined ? undefined : parseVersion(supported.max);
  const maxExclusive = supported.maxExclusive === undefined ? undefined : parseVersion(supported.maxExclusive);
  if (!min || max === null || maxExclusive === null) return null;
  return compareVersions(version, min) >= 0
    && (max === undefined || compareVersions(version, max) <= 0)
    && (maxExclusive === undefined || compareVersions(version, maxExclusive) < 0);
}

const unknown = (): CompatibilityResult => ({ verdict: "unknown", gatedCapabilities: [] });

export function evaluateCompatibility(entry: SupportMatrixEntry | undefined, detected: string | null): CompatibilityResult {
  if (!entry || detected === null) return unknown();
  const version = parseVersion(detected);
  const pinned = parseVersion(entry.pinned);
  if (!version || !pinned) return unknown();
  // D-COMPAT-4: a version with fewer numeric parts than the pin ("1.20" against "1.20.0") is
  // ambiguous and gives unknown. Padding applies only up to the pin's own precision, so a bare
  // major pin ("483") matches a bare major detection.
  if (version.precision < pinned.precision) return unknown();
  const inRange = inSupportedRange(entry.supported, version);
  if (inRange === null) return unknown();

  const gatedCapabilities = Object.entries(entry.capabilities ?? {})
    .filter(([, requirement]) => {
      if (requirement.min === undefined) return false;
      const min = parseVersion(requirement.min);
      // An unparseable requirement fails closed for that capability only.
      return !min || compareVersions(version, min) < 0;
    })
    .map(([capability]) => capability)
    .sort();

  const tested = entry.tested.some((candidate) => {
    const parsed = parseVersion(candidate);
    return parsed !== null && compareVersions(parsed, version) === 0;
  });
  // A pre-release is never inside a supported range unless that exact pre-release was tested.
  const verdict: CompatibilityVerdict = tested ? (inRange ? "supported" : "unsupported")
    : !inRange || version.prerelease ? "unsupported" : "untested";
  return { verdict, gatedCapabilities };
}
