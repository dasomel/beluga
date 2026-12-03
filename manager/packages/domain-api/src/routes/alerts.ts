// D-MALERT-1..4 (ADR-0011 D-ALERT-34): Beluga Manager as the Alertmanager receiver ("internal portal").
//
// POST /api/v1/alerts/alertmanager is Alertmanager's webhook target. It is NOT authenticated with the console's OIDC
// JWT (auth/middleware.ts skips it) but with its own bearer token, read from ALERT_INTAKE_TOKEN_FILE (the Secret
// alertmanager-portal-receiver that Alertmanager also mounts as credentials_file). Alertmanager reaches the pod
// directly through the cluster Service; a request that carries a proxy header (X-Forwarded-For, Forwarded,
// X-Real-IP; APISIX always adds them) came through the public gateway and is answered with the generic 404.
// GET /api/v1/alerts and /api/v1/alerts/heartbeat are ordinary console reads (any signed-in user, like events).
import { createHash, timingSafeEqual } from "node:crypto";
import fs from "node:fs";
import { createRoute, type OpenAPIHono } from "@hono/zod-openapi";
import type { MiddlewareHandler } from "hono";
import { bodyLimit } from "hono/body-limit";
import type { AlertIntakeConfig } from "../config.js";
import { buildListEnvelope } from "../lib/envelope.js";
import { internalErrorResponse, unauthenticatedResponse } from "../lib/errorResponses.js";
import {
  alertHeartbeatSchema,
  alertIntakeResultSchema,
  alertListQuerySchema,
  alertSchema,
  alertmanagerWebhookSchema,
  type Alert,
  type AlertmanagerAlert,
  type AlertSeverity,
} from "../schema/alert.js";
import { errorResponseSchema, listResponseSchema } from "../schema/envelope.js";
import type { AlertOccurrenceInput, AlertStore, StoredAlert } from "../store/alertStore.js";

export const ALERT_INTAKE_PATH = "/api/v1/alerts/alertmanager";
/** The always-firing rule (files/observability/rules) that proves the vmalert -> Alertmanager -> portal path. */
export const HEARTBEAT_ALERTNAME = "Watchdog";
/** The chart routes Watchdog to the portal every 10m (D-ALERT-34); three missed deliveries = stale. */
export const HEARTBEAT_STALE_AFTER_SECONDS = 1800;
/** Root repeat_interval is 4h: a firing alert not re-delivered for 12h is shown as unconfirmed. */
export const ALERT_STALE_AFTER_MS = 12 * 3600 * 1000;
export const ALERT_INTAKE_MAX_BYTES = 1024 * 1024;
const MIN_TOKEN_LENGTH = 32;
const PRUNE_EVERY_MS = 3600 * 1000;
const FORWARDED_HEADERS = ["x-forwarded-for", "forwarded", "x-real-ip"];
const ZERO_TIME = /^0001-01-01T/;

export interface AlertRouteDeps {
  store?: AlertStore;
  intake?: AlertIntakeConfig;
  now?: () => number;
}

const errorContent = { "application/json": { schema: errorResponseSchema } };

const intakeRoute = (deps: AlertRouteDeps) => createRoute({
  method: "post",
  path: ALERT_INTAKE_PATH,
  tags: ["Alerts"],
  summary: "Alertmanager webhook receiver (cluster-internal)",
  description:
    "Alertmanager webhook payload version 4. Authenticated with the intake bearer token, not the console JWT. " +
    "Requests that came through a proxy (X-Forwarded-For, Forwarded or X-Real-IP present) are answered 404. " +
    "Idempotent: redeliveries update the occurrence keyed by fingerprint and startsAt; a resolved occurrence is never reopened.",
  security: [{ alertIntakeToken: [] }],
  // Order matters: proxy guard, then the token, then the size limit; the body is parsed only after all three.
  middleware: [rejectProxied(), requireIntakeToken(deps), bodyLimit({
    maxSize: ALERT_INTAKE_MAX_BYTES,
    onError: (c) => c.json({ error: { code: "PAYLOAD_TOO_LARGE" as const, message: `Request body exceeds ${ALERT_INTAKE_MAX_BYTES} bytes` } }, 413),
  })] as const,
  request: { body: { required: true, content: { "application/json": { schema: alertmanagerWebhookSchema } } } },
  responses: {
    200: { description: "Stored.", content: { "application/json": { schema: alertIntakeResultSchema } } },
    400: { description: "The body is not a valid Alertmanager webhook payload (not retried by Alertmanager).", content: errorContent },
    401: { description: "Missing or wrong intake token.", content: errorContent },
    404: { description: "Reached through a proxy: the receiver is cluster-internal.", content: errorContent },
    413: { description: "Body larger than 1 MiB.", content: errorContent },
    503: { description: "Intake token not configured, or the alert store is unavailable (Alertmanager retries).", content: errorContent },
    500: internalErrorResponse,
  },
});

const listRoute = createRoute({
  method: "get",
  path: "/api/v1/alerts",
  tags: ["Alerts"],
  summary: "Alerts delivered to the portal by Alertmanager",
  description:
    "Firing alerts first, then resolved ones (kept for the retention period), newest first. Alertmanager remains the authority; " +
    "`stale` marks a firing alert that has not been re-delivered for 12 hours.",
  request: { query: alertListQuerySchema },
  responses: {
    200: { description: "Paginated alerts.", content: { "application/json": { schema: listResponseSchema(alertSchema, "AlertListResponse") } } },
    400: { description: "Query validation failed.", content: errorContent },
    401: unauthenticatedResponse,
    503: { description: "The alert store is not configured or unavailable.", content: errorContent },
    500: internalErrorResponse,
  },
});

const heartbeatRoute = createRoute({
  method: "get",
  path: "/api/v1/alerts/heartbeat",
  tags: ["Alerts"],
  summary: "Last Watchdog delivery (alerting pipeline heartbeat)",
  responses: {
    200: { description: "Heartbeat state.", content: { "application/json": { schema: alertHeartbeatSchema } } },
    401: unauthenticatedResponse,
    503: { description: "The alert store is not configured or unavailable.", content: errorContent },
    500: internalErrorResponse,
  },
});

function rejectProxied(): MiddlewareHandler {
  return async (c, next) => {
    if (FORWARDED_HEADERS.some((name) => c.req.header(name) !== undefined)) {
      return c.json({ error: { code: "NOT_FOUND" as const, message: `No route matches ${c.req.method} ${c.req.path}` } }, 404);
    }
    return next();
  };
}

function requireIntakeToken(deps: AlertRouteDeps): MiddlewareHandler {
  return async (c, next) => {
    const expected = deps.intake ? readToken(deps.intake.tokenFile) : undefined;
    if (expected === undefined) {
      return c.json({ error: { code: "ALERT_INTAKE_UNCONFIGURED" as const, message: "Alert intake token is not configured" } }, 503);
    }
    const match = /^Bearer (\S+)$/i.exec(c.req.header("Authorization") ?? "");
    if (!match || !sameToken(match[1] as string, expected)) {
      c.header("WWW-Authenticate", 'Bearer realm="alert-intake"');
      return c.json({ error: { code: "UNAUTHENTICATED" as const, message: "Invalid alert intake token" } }, 401);
    }
    return next();
  };
}

/** Undefined when the file is missing, unreadable or the token is too short: never "accept anything". */
function readToken(file: string): string | undefined {
  try {
    const token = fs.readFileSync(file, "utf8").replace(/[\r\n]+$/, "");
    return token.length >= MIN_TOKEN_LENGTH ? token : undefined;
  } catch {
    return undefined;
  }
}

function sameToken(given: string, expected: string): boolean {
  const a = createHash("sha256").update(given).digest();
  const b = createHash("sha256").update(expected).digest();
  return timingSafeEqual(a, b);
}

function severityOf(labels: Record<string, string>): AlertSeverity {
  const value = labels["severity"];
  return value === "critical" || value === "warning" || value === "info" ? value : "unknown";
}

function toOccurrence(alert: AlertmanagerAlert, receiver: string): AlertOccurrenceInput {
  const resolved = alert.status === "resolved";
  return {
    fingerprint: alert.fingerprint,
    startsAt: alert.startsAt,
    // While firing endsAt is the zero time or Alertmanager's estimate; only a resolved alert has a real end.
    endsAt: resolved && !ZERO_TIME.test(alert.endsAt) ? alert.endsAt : resolved ? new Date().toISOString() : null,
    status: alert.status,
    alertname: alert.labels["alertname"] as string,
    severity: severityOf(alert.labels),
    labels: alert.labels,
    annotations: alert.annotations,
    generatorUrl: alert.generatorURL ?? null,
    receiver,
  };
}

function safeUrl(value: string | undefined): string | null {
  if (value === undefined || !/^https?:\/\//i.test(value)) return null;
  try {
    new URL(value);
    return value;
  } catch {
    return null;
  }
}

export function toAlert(row: StoredAlert, nowMs: number): Alert {
  return {
    id: row.id,
    fingerprint: row.fingerprint,
    alertname: row.alertname,
    severity: row.severity,
    status: row.status,
    summary: row.annotations["summary"] ?? null,
    description: row.annotations["description"] ?? null,
    runbookUrl: safeUrl(row.annotations["runbook_url"]),
    labels: row.labels,
    startsAt: row.startsAtIso,
    endsAt: row.endsAtIso,
    lastReceivedAt: row.lastReceivedAt,
    stale: row.status === "firing" && nowMs - Date.parse(row.lastReceivedAt) > ALERT_STALE_AFTER_MS,
  };
}

const storeUnavailable = { error: { code: "ALERT_STORE_UNAVAILABLE" as const, message: "Alert store unavailable" } };

export function registerAlertRoutes(app: OpenAPIHono, deps: AlertRouteDeps = {}): void {
  const now = deps.now ?? Date.now;
  let lastPruneMs = 0;

  app.openapi(intakeRoute(deps), async (c) => {
    const payload = c.req.valid("json");
    if (!deps.store) return c.json(storeUnavailable, 503);
    const occurrences: AlertOccurrenceInput[] = [];
    let heartbeats = 0;
    try {
      for (const alert of payload.alerts) {
        if (alert.labels["alertname"] === HEARTBEAT_ALERTNAME) {
          // A resolved Watchdog means the pipeline stopped firing it: it must not count as a heartbeat.
          if (alert.status === "firing") {
            await deps.store.recordHeartbeat(HEARTBEAT_ALERTNAME, alert.startsAt);
            heartbeats++;
          }
          continue;
        }
        occurrences.push(toOccurrence(alert, payload.receiver));
      }
      const stored = await deps.store.upsertOccurrences(occurrences);
      if (payload.truncatedAlerts > 0) {
        console.warn(`[alerts] Alertmanager truncated ${payload.truncatedAlerts} alert(s) in one notification (max_alerts)`);
      }
      if (deps.intake && now() - lastPruneMs >= PRUNE_EVERY_MS) {
        lastPruneMs = now();
        const before = new Date(now() - deps.intake.retentionDays * 86_400_000);
        deps.store.prune(before).catch((error: unknown) => console.error("[alerts] retention prune failed:", error));
      }
      return c.json({ stored, heartbeats }, 200);
    } catch (error) {
      console.error("[alerts] could not store an Alertmanager notification:", error);
      return c.json(storeUnavailable, 503);
    }
  });

  app.openapi(listRoute, async (c) => {
    const { page, pageSize, state, severity } = c.req.valid("query");
    if (!deps.store) return c.json(storeUnavailable, 503);
    try {
      const { items, total } = await deps.store.list({
        ...(state === "active" ? { status: "firing" as const } : state === "resolved" ? { status: "resolved" as const } : {}),
        ...(severity ? { severity } : {}),
        limit: pageSize,
        offset: (page - 1) * pageSize,
      });
      const nowMs = now();
      return c.json(buildListEnvelope(items.map((row) => toAlert(row, nowMs)), { total, page, pageSize }, []), 200);
    } catch (error) {
      console.error("[alerts] list failed:", error);
      return c.json(storeUnavailable, 503);
    }
  });

  app.openapi(heartbeatRoute, async (c) => {
    if (!deps.store) return c.json(storeUnavailable, 503);
    try {
      const last = await deps.store.lastHeartbeat(HEARTBEAT_ALERTNAME);
      const state = last === undefined ? "never" : now() - Date.parse(last) > HEARTBEAT_STALE_AFTER_SECONDS * 1000 ? "stale" : "ok";
      return c.json({ state, lastReceivedAt: last ?? null, staleAfterSeconds: HEARTBEAT_STALE_AFTER_SECONDS } as const, 200);
    } catch (error) {
      console.error("[alerts] heartbeat read failed:", error);
      return c.json(storeUnavailable, 503);
    }
  });
}
