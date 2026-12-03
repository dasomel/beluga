// D-MALERT-3: alerts Alertmanager delivers to the Manager portal (manager-db tables alert_occurrence / alert_heartbeat,
// migration 0002_alerts.sql). Alertmanager stays the authority on alert state; these rows are what the portal has
// been told, used for the console view only.
import type pg from "pg";
import type { AlertSeverity, AlertStatus } from "../schema/alert.js";

export interface AlertOccurrenceInput {
  fingerprint: string;
  /** RFC 3339 string exactly as Alertmanager sent it (Postgres keeps microseconds; the same string maps to the same key). */
  startsAt: string;
  /** null while firing. */
  endsAt: string | null;
  status: AlertStatus;
  alertname: string;
  severity: AlertSeverity;
  labels: Record<string, string>;
  annotations: Record<string, string>;
  generatorUrl: string | null;
  receiver: string;
}

export interface StoredAlert extends AlertOccurrenceInput {
  id: string;
  /** Normalised ISO strings (milliseconds). */
  startsAtIso: string;
  endsAtIso: string | null;
  lastReceivedAt: string;
}

export interface AlertListFilter {
  status?: AlertStatus;
  severity?: AlertSeverity;
  limit: number;
  offset: number;
}

export interface AlertStore {
  /**
   * Idempotent upsert keyed by (fingerprint, startsAt); a resolved occurrence is never reopened. Alertmanager keeps at
   * most one active alert per fingerprint and may move its startsAt earlier when it merges a re-sent alert, so other
   * firing rows of the same fingerprint are reconciled first (see RECONCILE_SQL).
   */
  upsertOccurrences(alerts: AlertOccurrenceInput[]): Promise<number>;
  recordHeartbeat(alertname: string, startsAt: string): Promise<void>;
  list(filter: AlertListFilter): Promise<{ items: StoredAlert[]; total: number }>;
  lastHeartbeat(alertname: string): Promise<string | undefined>;
  /** Deletes resolved occurrences that ended, and firing ones not re-delivered, before `before`. Returns the count. */
  prune(before: Date): Promise<number>;
}

type PoolRunner = <T>(fn: (pool: pg.Pool) => Promise<T>) => Promise<T>;

interface AlertRow {
  id: string;
  fingerprint: string;
  starts_at_text: string;
  starts_at: Date;
  ends_at_text: string | null;
  ends_at: Date | null;
  status: AlertStatus;
  alertname: string;
  severity: AlertSeverity;
  labels: Record<string, string>;
  annotations: Record<string, string>;
  generator_url: string | null;
  receiver: string;
  last_received_at: Date;
}

// One statement per delivery: jsonb_to_recordset keeps it a single round trip. A resolved row keeps its status and
// ends_at (a late or retried firing redelivery cannot reopen it); everything else follows the newest delivery.
const UPSERT_SQL = `INSERT INTO alert_occurrence
    (fingerprint, starts_at, ends_at, status, alertname, severity, labels, annotations, generator_url, receiver, last_received_at)
  SELECT x.fingerprint, x.starts_at, x.ends_at, x.status, x.alertname, x.severity, x.labels, x.annotations, x.generator_url, x.receiver, now()
  FROM jsonb_to_recordset($1::jsonb) AS x(fingerprint text, starts_at timestamptz, ends_at timestamptz, status text,
    alertname text, severity text, labels jsonb, annotations jsonb, generator_url text, receiver text)
  ON CONFLICT ON CONSTRAINT alert_occurrence_identity DO UPDATE SET
    status = CASE WHEN alert_occurrence.status = 'resolved' THEN 'resolved' ELSE EXCLUDED.status END,
    ends_at = CASE WHEN alert_occurrence.status = 'resolved' THEN alert_occurrence.ends_at ELSE EXCLUDED.ends_at END,
    alertname = EXCLUDED.alertname, severity = EXCLUDED.severity, labels = EXCLUDED.labels,
    annotations = EXCLUDED.annotations, generator_url = EXCLUDED.generator_url, receiver = EXCLUDED.receiver,
    last_received_at = now()`;

const RECORDSET = `jsonb_to_recordset($1::jsonb) AS x(fingerprint text, starts_at timestamptz, ends_at timestamptz)`;
// Run before the upsert, in the same transaction, for every delivered (fingerprint F, startsAt S, endsAt E or open):
// 1. a firing row of F that started inside [S, E] but at another instant is the same alert whose startsAt
//    Alertmanager moved (merge of overlapping alerts): it is deleted, the upsert keeps (F, S);
// 2. a firing row of F that started before S is an older occurrence whose resolution never reached the portal: it is
//    closed with ends_at = S (the latest it can have ended).
const RECONCILE_SQL = [
  `DELETE FROM alert_occurrence o USING ${RECORDSET}
   WHERE o.fingerprint = x.fingerprint AND o.status = 'firing' AND o.starts_at > x.starts_at
     AND (x.ends_at IS NULL OR o.starts_at <= x.ends_at)`,
  `UPDATE alert_occurrence o SET status = 'resolved', ends_at = x.starts_at, last_received_at = now() FROM ${RECORDSET}
   WHERE o.fingerprint = x.fingerprint AND o.status = 'firing' AND o.starts_at < x.starts_at`,
];

const SELECT_COLUMNS = `id::text, fingerprint, starts_at, starts_at::text AS starts_at_text, ends_at, ends_at::text AS ends_at_text,
  status, alertname, severity, labels, annotations, generator_url, receiver, last_received_at`;

export class PgAlertStore implements AlertStore {
  constructor(private readonly run: PoolRunner) {}

  async upsertOccurrences(alerts: AlertOccurrenceInput[]): Promise<number> {
    if (alerts.length === 0) return 0;
    // ON CONFLICT cannot touch the same row twice in one statement: keep the last entry per key.
    const byKey = new Map<string, AlertOccurrenceInput>();
    for (const alert of alerts) byKey.set(`${alert.fingerprint}@${alert.startsAt}`, alert);
    const rows = [...byKey.values()].map((a) => ({
      fingerprint: a.fingerprint,
      starts_at: a.startsAt,
      ends_at: a.endsAt,
      status: a.status,
      alertname: a.alertname,
      severity: a.severity,
      labels: a.labels,
      annotations: a.annotations,
      generator_url: a.generatorUrl,
      receiver: a.receiver,
    }));
    const json = JSON.stringify(rows);
    return this.run(async (pool) => {
      const client = await pool.connect();
      try {
        await client.query("BEGIN");
        for (const sql of RECONCILE_SQL) await client.query(sql, [json]);
        const res = await client.query(UPSERT_SQL, [json]);
        await client.query("COMMIT");
        return res.rowCount ?? rows.length;
      } catch (error) {
        await client.query("ROLLBACK").catch(() => undefined);
        throw error;
      } finally {
        client.release();
      }
    });
  }

  async recordHeartbeat(alertname: string, startsAt: string): Promise<void> {
    await this.run((pool) =>
      pool.query(
        `INSERT INTO alert_heartbeat (alertname, alert_starts_at, last_received_at) VALUES ($1, $2::timestamptz, now())
         ON CONFLICT (alertname) DO UPDATE SET alert_starts_at = EXCLUDED.alert_starts_at, last_received_at = now()`,
        [alertname, startsAt],
      ),
    );
  }

  async list(filter: AlertListFilter): Promise<{ items: StoredAlert[]; total: number }> {
    const where = "($1::text IS NULL OR status = $1) AND ($2::text IS NULL OR severity = $2)";
    const params = [filter.status ?? null, filter.severity ?? null];
    const [rows, count] = await this.run((pool) =>
      Promise.all([
        pool.query<AlertRow>(
          `SELECT ${SELECT_COLUMNS} FROM alert_occurrence WHERE ${where}
           ORDER BY (status = 'firing') DESC, starts_at DESC, id DESC LIMIT $3 OFFSET $4`,
          [...params, filter.limit, filter.offset],
        ),
        pool.query<{ total: number }>(`SELECT count(*)::int AS total FROM alert_occurrence WHERE ${where}`, params),
      ]),
    );
    return { items: rows.rows.map(toStoredAlert), total: count.rows[0]?.total ?? 0 };
  }

  async lastHeartbeat(alertname: string): Promise<string | undefined> {
    const res = await this.run((pool) =>
      pool.query<{ last_received_at: Date }>("SELECT last_received_at FROM alert_heartbeat WHERE alertname = $1", [alertname]),
    );
    return res.rows[0]?.last_received_at.toISOString();
  }

  async prune(before: Date): Promise<number> {
    const res = await this.run((pool) =>
      pool.query(
        `DELETE FROM alert_occurrence
         WHERE (status = 'resolved' AND ends_at < $1) OR (status = 'firing' AND last_received_at < $1)`,
        [before],
      ),
    );
    return res.rowCount ?? 0;
  }
}

function toStoredAlert(row: AlertRow): StoredAlert {
  return {
    id: row.id,
    fingerprint: row.fingerprint,
    startsAt: row.starts_at_text,
    startsAtIso: row.starts_at.toISOString(),
    endsAt: row.ends_at_text,
    endsAtIso: row.ends_at ? row.ends_at.toISOString() : null,
    status: row.status,
    alertname: row.alertname,
    severity: row.severity,
    labels: row.labels,
    annotations: row.annotations,
    generatorUrl: row.generator_url,
    receiver: row.receiver,
    lastReceivedAt: row.last_received_at.toISOString(),
  };
}
