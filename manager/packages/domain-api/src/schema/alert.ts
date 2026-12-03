import { z } from "@hono/zod-openapi";
import { paginationQuerySchema } from "./query.js";

// D-MALERT-2: the Alertmanager webhook payload (version "4", https://prometheus.io/docs/alerting/latest/configuration/#webhook_config).
// Validated strictly before anything is written: bounded counts and lengths so one request cannot grow a row past a
// few tens of KiB, and only the fields the Manager stores are read (unknown keys are dropped by zod).
const MAX_LABELS = 64;
const labelMapSchema = z
  .record(z.string().min(1).max(128), z.string().max(4096))
  .refine((map) => Object.keys(map).length <= MAX_LABELS, { message: `at most ${MAX_LABELS} labels or annotations per map` });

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
