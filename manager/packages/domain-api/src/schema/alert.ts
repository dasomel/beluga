import { z } from "@hono/zod-openapi";
import { paginationQuerySchema } from "./query.js";

// D-MALERT-2: the Alertmanager webhook payload (version "4", https://prometheus.io/docs/alerting/latest/configuration/#webhook_config).
// Validated strictly before anything is written: bounded counts and lengths so one request cannot grow a row past a
// few tens of KiB, and only the fields the Manager stores are read (unknown keys are dropped by zod).
const MAX_LABELS = 64;
const labelMapSchema = z.record(z.string().min(1).max(128), z.string());

// Bound stored maps without rejecting an otherwise useful Alertmanager batch. Sorting makes truncation stable across
// retries; alertname is always retained because it is required for the read model. The marker is stored with annotations.
function boundedMap(input: Record<string, string>): { value: Record<string, string>; truncated: boolean } {
  const keys = Object.keys(input).sort();
  const kept = keys.slice(0, MAX_LABELS);
  const value: Record<string, string> = {};
  let truncated = keys.length > kept.length;
  for (const key of kept) {
    const original = input[key] ?? "";
    if (original.length > 4096) truncated = true;
    value[key] = truncateValue(original);
  }
  return { value, truncated };
}

function truncateValue(value: string): string {
  if (value.length <= 4096) return value;
  const truncated = value.slice(0, 4096);
  // Avoid leaving an unmatched high surrogate at the end of the stored string.
  return /[\uD800-\uDBFF]$/.test(truncated) ? truncated.slice(0, -1) : truncated;
}

const timestampSchema = z
  .string()
  .max(64)
  .refine((value) => /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,9})?(Z|[+-]\d{2}:\d{2})$/.test(value) && !Number.isNaN(Date.parse(value)), {
    message: "must be an RFC 3339 timestamp",
  });

export const ALERTMANAGER_MAX_ALERTS = 200;

export const alertmanagerAlertSchema = z.object({
  status: z.enum(["firing", "resolved"]),
  labels: labelMapSchema.refine((labels) => typeof labels["alertname"] === "string" && labels["alertname"] !== "", {
    message: "labels.alertname is required",
  }),
  annotations: labelMapSchema.optional().default({}),
  startsAt: timestampSchema,
  // Alertmanager sends the zero time (0001-01-01T00:00:00Z) or a future estimate while firing.
  endsAt: timestampSchema,
  generatorURL: z.string().max(2048).optional(),
  fingerprint: z.string().regex(/^[0-9a-f]{16}$/),
}).transform((alert) => {
  const labelsResult = boundedMap(alert.labels);
  // Preserve the identity/display label even if alphabetic truncation would otherwise drop it.
  if (!("alertname" in labelsResult.value)) {
    const alertname = alert.labels["alertname"] as string;
    const key = Object.keys(labelsResult.value).sort().at(-1);
    if (key !== undefined) delete labelsResult.value[key];
    labelsResult.value.alertname = truncateValue(alertname);
    labelsResult.truncated = true;
  }
  const annotationsResult = boundedMap(alert.annotations);
  const truncated = labelsResult.truncated || annotationsResult.truncated;
  const annotations = annotationsResult.value;
  if (truncated) {
    if (!("beluga_truncated" in annotations) && Object.keys(annotations).length >= MAX_LABELS) {
      delete annotations[Object.keys(annotations).sort().at(-1) as string];
    }
    annotations.beluga_truncated = "true";
  }
  return { ...alert, labels: labelsResult.value, annotations };
});

export const alertmanagerWebhookSchema = z
  .object({
    version: z.literal("4"),
    groupKey: z.string().max(4096),
    truncatedAlerts: z.number().int().nonnegative().optional().default(0),
    status: z.enum(["firing", "resolved"]),
    receiver: z.string().min(1).max(256),
    externalURL: z.string().max(2048).optional(),
    alerts: z.array(alertmanagerAlertSchema).min(1).max(ALERTMANAGER_MAX_ALERTS),
  })
  .openapi("AlertmanagerWebhookPayload");

export const alertIntakeResultSchema = z
  .object({
    stored: z.number().int().nonnegative().openapi({ description: "Alert occurrences inserted or updated." }),
    heartbeats: z.number().int().nonnegative().openapi({ description: "Firing Watchdog alerts recorded as heartbeat." }),
  })
  .openapi("AlertIntakeResult");

export const alertSeveritySchema = z.enum(["critical", "warning", "info", "unknown"]).openapi("AlertSeverity");
export const alertStatusSchema = z.enum(["firing", "resolved"]).openapi("AlertStatus");

// Read model for the console. `stale`: still firing but not re-delivered for ALERT_STALE_AFTER_MS, so Alertmanager may
// have resolved it without the Manager hearing about it (shown as unconfirmed, never as authoritative).
export const alertSchema = z
  .object({
    id: z.string().min(1),
    fingerprint: z.string().regex(/^[0-9a-f]{16}$/),
    alertname: z.string().min(1),
    severity: alertSeveritySchema,
    status: alertStatusSchema,
    summary: z.string().nullable(),
    description: z.string().nullable(),
    runbookUrl: z.string().regex(/^[Hh][Tt][Tt][Pp][Ss]?:\/\//).nullable(),
    labels: z.record(z.string(), z.string()),
    startsAt: z.iso.datetime(),
    endsAt: z.iso.datetime().nullable(),
    lastReceivedAt: z.iso.datetime(),
    stale: z.boolean(),
  })
  .openapi("Alert");

export const alertListQuerySchema = paginationQuerySchema.extend({
  state: z.enum(["active", "resolved", "all"]).optional().default("all"),
  severity: alertSeveritySchema.optional(),
});

export const alertHeartbeatSchema = z
  .object({
    state: z.enum(["ok", "stale", "never"]),
    lastReceivedAt: z.iso.datetime().nullable(),
    staleAfterSeconds: z.number().int().positive(),
  })
  .openapi("AlertHeartbeat");

export type AlertmanagerWebhook = z.infer<typeof alertmanagerWebhookSchema>;
export type AlertmanagerAlert = z.infer<typeof alertmanagerAlertSchema>;
export type Alert = z.infer<typeof alertSchema>;
export type AlertSeverity = z.infer<typeof alertSeveritySchema>;
export type AlertStatus = z.infer<typeof alertStatusSchema>;
export type AlertHeartbeat = z.infer<typeof alertHeartbeatSchema>;
export type AlertListQuery = z.infer<typeof alertListQuerySchema>;
