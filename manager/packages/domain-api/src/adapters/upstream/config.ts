// Environment-driven wiring for the optional upstream adapters. Default = everything disabled (stubs /
// 503), so local dev and CI never reach a cluster. No value read here is ever logged; `diagnostics`
// carries only variable names and reasons. Invalid values of an ENABLED adapter throw ConfigError (fail-fast,
// like BELUGA_FLINK_*); booleans are exactly `true`/`false`, integers plain digits within a range.
//
// Trino query history   BELUGA_TRINO_ENABLED=true
//   BELUGA_TRINO_BASE_URL            e.g. http://trino.analytics.svc:8080 (in-cluster) or https://...
//   BELUGA_TRINO_TOKEN_FILE | BELUGA_TRINO_TOKEN   bearer token (file preferred; rotated externally)
//   BELUGA_TRINO_TOKEN_ENDPOINT + CLIENT_ID + CLIENT_SECRET (all prefixed BELUGA_TRINO_)   client_credentials
//   BELUGA_TRINO_USER                optional X-Trino-User (usually unnecessary with a bearer token)
//   BELUGA_TRINO_HISTORY_ACK=shared-service-credential   REQUIRED: acknowledges that history is the
//                                    service credential's view, shared by every caller (no per-caller authz)
//   BELUGA_TRINO_HISTORY_SQL=literals|none   default `literals` (redact literals/comments)
// Lakekeeper catalog    BELUGA_LAKEKEEPER_ENABLED=true
//   BELUGA_LAKEKEEPER_BASE_URL       origin only; the /catalog base path is appended
//   BELUGA_LAKEKEEPER_BASE_PATH      default /catalog
//   BELUGA_LAKEKEEPER_WAREHOUSES     `warehouse` or `trinoCatalog=warehouse`, comma separated
//   BELUGA_LAKEKEEPER_TOKEN_FILE | BELUGA_LAKEKEEPER_TOKEN
//   BELUGA_LAKEKEEPER_TOKEN_ENDPOINT + CLIENT_ID + CLIENT_SECRET (all prefixed BELUGA_LAKEKEEPER_)
//                                    dedicated service account; bounded client_credentials refresh
//   BELUGA_LAKEKEEPER_NAMES_ONLY     default false; chart sets true (names/counts, no metadata loads)
//   BELUGA_LAKEKEEPER_CACHE_TTL_MS   default 5000 (0 = single-flight only)
//   BELUGA_FLINK_SINK_WAREHOUSES     optional `flinkCatalog=warehouse`, comma separated (D-MCAT-8): enables
//                                    freshness of Flink pipeline sink tables (LoadTable ?snapshots=refs only)
//   BELUGA_SINK_FRESHNESS_STALE_AFTER_MS   default 900000; a sink with no data commit for longer is "stale"
//   BELUGA_TRINO_HISTORY_CACHE_TTL_MS   default 5000 (0 = single-flight only)
// dbt test results      BELUGA_DBT_QUALITY_ENABLED=true (D-DQC-2; requires the Lakekeeper catalog)
//   BELUGA_DBT_QUALITY_BASE_URL + the same token variables as Trino, prefixed BELUGA_DBT_QUALITY_
// Shared: BELUGA_UPSTREAM_MAX_CONCURRENT (default 8, per upstream)
//   BELUGA_UPSTREAM_NEGATIVE_CACHE_TTL_MS   default 2000; how long genuine upstream failures are remembered
// Shared: BELUGA_UPSTREAM_TIMEOUT_MS (default 2500), BELUGA_UPSTREAM_ALLOW_INSECURE_BEARER=true
//   (allow bearer over plain http to a non-loopback host, e.g. in-cluster ClusterIP).
import { ConfigError } from "../../config.js";
import type { DataAssetSource } from "../dataAssetSource.js";
import { withDeclaredGovernance } from "../declaredGovernance.js";
import type { QueryHistoryAdapter } from "../queryHistory.js";
import { clientCredentialsProvider } from "./clientCredentials.js";
import { UpstreamHttpClient } from "./httpClient.js";
import { createLakekeeperDataAssetSource, type LakekeeperCatalogMapping } from "./lakekeeperCatalog.js";
import { createLakekeeperFreshnessProbe } from "./lakekeeperFreshness.js";
import type { TableFreshnessProbe } from "../sinkFreshness.js";
import { fileTokenProvider, normalizeToken, staticTokenProvider, verifyTokenFile, type BearerTokenProvider } from "./tokenProvider.js";
import { createTrinoQueryHistoryAdapter } from "./trinoQueryHistory.js";
import { createDbtRunReader } from "./dbtRunReader.js";
import { withMeasuredQuality } from "../measuredQuality.js";

export const TRINO_HISTORY_ACK_VALUE = "shared-service-credential";

export interface UpstreamWiring {
  queryHistoryAdapter?: QueryHistoryAdapter;
  dataAssetSource?: DataAssetSource;
  /** D-MCAT-8: present only when Lakekeeper is enabled and BELUGA_FLINK_SINK_WAREHOUSES is set. */
  tableFreshnessProbe?: TableFreshnessProbe;
  diagnostics: string[];
}

type Env = Readonly<Record<string, string | undefined>>;

// Policy (same as the Flink adapter): an operator who sets BELUGA_*_ENABLED=true intends the adapter to be on,
// so ANY invalid value throws ConfigError at startup instead of silently disabling it or falling back to a
// default. Values are never echoed in messages (they may be secrets). Booleans accept exactly `true`/`false`
// (unset or empty = false); integers accept plain decimal digits within a documented range.
function bool(env: Env, name: string): boolean {
  const raw = env[name];
  if (raw === undefined || raw === "") return false;
  if (raw === "true") return true;
  if (raw === "false") return false;
  throw new ConfigError(`${name} must be exactly 'true' or 'false'`);
}

function int(env: Env, name: string, min: number, max: number): number | undefined {
  const raw = env[name];
  if (raw === undefined || raw === "") return undefined;
  const value = /^\d{1,9}$/.test(raw) ? Number(raw) : NaN;
  if (!(value >= min && value <= max)) throw new ConfigError(`${name} must be an integer between ${min} and ${max}`);
  return value;
}

function required(env: Env, name: string, why: string): string {
  const value = env[name];
  if (!value) throw new ConfigError(`${name} is required (${why})`);
  return value;
}

function tokenProviderFrom(env: Env, prefix: string, diagnostics: string[]): BearerTokenProvider {
  const file = env[`${prefix}_TOKEN_FILE`];
  if (file) {
    // Checked once at startup (fail-fast); the provider still re-reads the file on every call for rotation.
    try {
      for (const warning of verifyTokenFile(file)) diagnostics.push(`warning: ${prefix}_TOKEN_FILE ${warning}`);
    } catch (error) {
      throw new ConfigError(`${prefix}_TOKEN_FILE ${(error as Error).message}`);
    }
    return fileTokenProvider(file);
  }
  const token = env[`${prefix}_TOKEN`];
  if (!token) throw new ConfigError(`${prefix}_TOKEN_FILE or ${prefix}_TOKEN is required`);
  if (normalizeToken(token) === null) throw new ConfigError(`${prefix}_TOKEN is not a valid bearer token (value not shown)`);
  return staticTokenProvider(token);
}

// <PREFIX>_TOKEN_ENDPOINT + _CLIENT_ID + _CLIENT_SECRET (client_credentials, refreshed in-process) or the
// static <PREFIX>_TOKEN_FILE / _TOKEN. The two sources are mutually exclusive (fail-fast).
function serviceTokenProviderFrom(env: Env, prefix: string, why: string, allowInsecureBearer: boolean,
  diagnostics: string[], fetchImpl?: typeof fetch): BearerTokenProvider {
  const endpoint = env[`${prefix}_TOKEN_ENDPOINT`];
  if (!endpoint) {
    if (env[`${prefix}_CLIENT_ID`] || env[`${prefix}_CLIENT_SECRET`]) {
      throw new ConfigError(`${prefix}_TOKEN_ENDPOINT is required for client credentials`);
    }
    return tokenProviderFrom(env, prefix, diagnostics);
  }
  if (env[`${prefix}_TOKEN`] || env[`${prefix}_TOKEN_FILE`]) {
    throw new ConfigError(`${prefix} token sources are mutually exclusive`);
  }
  const clientId = required(env, `${prefix}_CLIENT_ID`, why);
  const clientSecret = required(env, `${prefix}_CLIENT_SECRET`, why);
  try {
    return clientCredentialsProvider({ endpoint, clientId, clientSecret, allowInsecureBearer,
      ...(fetchImpl ? { fetchImpl } : {}) });
  } catch (error) { throw new ConfigError(`${prefix}_TOKEN_ENDPOINT: ${(error as Error).message}`); }
}

export function parseWarehouses(raw: string | undefined): LakekeeperCatalogMapping[] {
  return (raw ?? "")
    .split(",")
    .map((entry) => entry.trim())
    .filter(Boolean)
    .map((entry) => {
      const [name, warehouse] = entry.includes("=") ? entry.split("=", 2) : [entry, entry];
      return { name: (name ?? "").trim(), warehouse: (warehouse ?? "").trim() };
    })
    .filter((m) => m.name !== "" && m.warehouse !== "");
}

function makeClient(upstream: string, baseUrl: string, tokenProvider: BearerTokenProvider, common: Record<string, unknown>, headers?: Record<string, string>) {
  try {
    return new UpstreamHttpClient({ upstream, baseUrl, tokenProvider, ...common, ...(headers ? { headers } : {}) });
  } catch (error) {
    // Messages from the client never contain token values; the URL value itself is not echoed.
    throw new ConfigError(`${upstream} adapter: ${(error as Error).message === "Invalid URL" ? "base URL is not a valid http(s) URL" : (error as Error).message}`);
  }
}

// Throws ConfigError on any invalid value of an enabled adapter (fail-fast, like BELUGA_FLINK_*).
export function loadUpstreamWiring(env: Env, fetchImpl?: typeof fetch): UpstreamWiring {
  const diagnostics: string[] = [];
  const wiring: UpstreamWiring = { diagnostics };
  const trinoEnabled = bool(env, "BELUGA_TRINO_ENABLED");
  const lakekeeperEnabled = bool(env, "BELUGA_LAKEKEEPER_ENABLED");
  if (!lakekeeperEnabled && (env["BELUGA_FLINK_SINK_WAREHOUSES"] ?? "") !== "") {
    diagnostics.push("BELUGA_FLINK_SINK_WAREHOUSES is set but the Lakekeeper reader is disabled; sink freshness is off");
  }
  const qualityEnabled = bool(env, "BELUGA_DBT_QUALITY_ENABLED");
  if (qualityEnabled && !lakekeeperEnabled) {
    throw new ConfigError("BELUGA_DBT_QUALITY_ENABLED requires BELUGA_LAKEKEEPER_ENABLED: results are shown on catalog tables");
  }
  if (!trinoEnabled && !lakekeeperEnabled) return wiring;

  const timeoutMs = int(env, "BELUGA_UPSTREAM_TIMEOUT_MS", 1, 30_000);
  const maxConcurrent = int(env, "BELUGA_UPSTREAM_MAX_CONCURRENT", 1, 32);
  const negativeCacheTtlMs = int(env, "BELUGA_UPSTREAM_NEGATIVE_CACHE_TTL_MS", 0, 600_000);
  const allowInsecureBearer = bool(env, "BELUGA_UPSTREAM_ALLOW_INSECURE_BEARER");
  const common = {
    allowInsecureBearer,
    ...(timeoutMs !== undefined ? { timeoutMs } : {}),
    ...(maxConcurrent !== undefined ? { maxConcurrent } : {}),
    ...(fetchImpl ? { fetchImpl } : {}),
  };

  if (trinoEnabled) {
    const baseUrl = required(env, "BELUGA_TRINO_BASE_URL", "Trino coordinator origin");
    const tokenProvider = serviceTokenProviderFrom(env, "BELUGA_TRINO", "dedicated query-history identity", allowInsecureBearer, diagnostics, fetchImpl);
    if (env["BELUGA_TRINO_HISTORY_ACK"] !== TRINO_HISTORY_ACK_VALUE) {
      throw new ConfigError(`BELUGA_TRINO_HISTORY_ACK=${TRINO_HISTORY_ACK_VALUE} is required: query history is shared by all callers (no per-caller authz)`);
    }
    const sqlMode = env["BELUGA_TRINO_HISTORY_SQL"] ?? "literals";
    if (sqlMode !== "literals" && sqlMode !== "none") throw new ConfigError("BELUGA_TRINO_HISTORY_SQL must be 'literals' or 'none'");
    const cacheTtlMs = int(env, "BELUGA_TRINO_HISTORY_CACHE_TTL_MS", 0, 600_000);
    const user = env["BELUGA_TRINO_USER"];
    if (user !== undefined && !/^[\x21-\x7E]*$/.test(user)) throw new ConfigError("BELUGA_TRINO_USER contains characters not allowed in a header");
    const client = makeClient("trino", baseUrl, tokenProvider, common, user ? { "X-Trino-User": user } : undefined);
    wiring.queryHistoryAdapter = createTrinoQueryHistoryAdapter({
      client, redactSql: sqlMode === "literals",
      ...(cacheTtlMs !== undefined ? { cacheTtlMs } : {}),
      ...(negativeCacheTtlMs !== undefined ? { negativeCacheTtlMs } : {}),
    });
    diagnostics.push("Trino query history adapter enabled (read-only)");
  }

  if (lakekeeperEnabled) {
    const baseUrl = required(env, "BELUGA_LAKEKEEPER_BASE_URL", "Lakekeeper origin");
    const tokenProvider = serviceTokenProviderFrom(env, "BELUGA_LAKEKEEPER", "dedicated reader", allowInsecureBearer, diagnostics, fetchImpl);
    const catalogs = parseWarehouses(env["BELUGA_LAKEKEEPER_WAREHOUSES"]);
    if (catalogs.length === 0) throw new ConfigError("BELUGA_LAKEKEEPER_WAREHOUSES must list at least one `warehouse` or `catalog=warehouse`");
    const basePath = (env["BELUGA_LAKEKEEPER_BASE_PATH"] ?? "/catalog").replace(/\/+$/, "");
    if (!/^(\/[A-Za-z0-9_.~-]+)+$/.test(basePath)) throw new ConfigError("BELUGA_LAKEKEEPER_BASE_PATH must be an absolute path such as /catalog");
    const cacheTtlMs = int(env, "BELUGA_LAKEKEEPER_CACHE_TTL_MS", 0, 600_000);
    const client = makeClient("lakekeeper", `${baseUrl.replace(/\/+$/, "")}${basePath}`, tokenProvider, common);
    wiring.dataAssetSource = withDeclaredGovernance(createLakekeeperDataAssetSource({
      client, catalogs, namesOnly: bool(env, "BELUGA_LAKEKEEPER_NAMES_ONLY"),
      ...(cacheTtlMs !== undefined ? { cacheTtlMs } : {}),
      ...(negativeCacheTtlMs !== undefined ? { negativeCacheTtlMs } : {}),
    }));
    diagnostics.push("Lakekeeper catalog source enabled (read-only; node-level authorization NOT enforced)");
    if (qualityEnabled) {
      const qualityUrl = required(env, "BELUGA_DBT_QUALITY_BASE_URL", "Trino coordinator origin");
      const qualityToken = serviceTokenProviderFrom(env, "BELUGA_DBT_QUALITY", "dedicated quality reader", allowInsecureBearer, diagnostics, fetchImpl);
      const reader = createDbtRunReader({ client: makeClient("trino", qualityUrl, qualityToken, common) });
      wiring.dataAssetSource = withMeasuredQuality(wiring.dataAssetSource, reader);
      diagnostics.push("dbt test results enabled (read-only; gold_shop.dbt_run_audit)");
    }
    const sinkRaw = env["BELUGA_FLINK_SINK_WAREHOUSES"];
    if (sinkRaw !== undefined && sinkRaw.trim() !== "") {
      const sinkWarehouses = parseWarehouses(sinkRaw);
      if (sinkWarehouses.length === 0) throw new ConfigError("BELUGA_FLINK_SINK_WAREHOUSES must list `flinkCatalog=warehouse` entries");
      const staleAfterMs = int(env, "BELUGA_SINK_FRESHNESS_STALE_AFTER_MS", 60_000, 86_400_000);
      wiring.tableFreshnessProbe = createLakekeeperFreshnessProbe({
        client, sinkWarehouses, ...(staleAfterMs !== undefined ? { staleAfterMs } : {}),
      });
      diagnostics.push("Pipeline sink freshness enabled (Lakekeeper LoadTable ?snapshots=refs; current snapshot time/operation only)");
    }
  }
  return wiring;
}
