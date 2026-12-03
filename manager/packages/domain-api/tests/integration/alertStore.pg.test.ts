// D-MALERT-3 against a REAL Postgres: migrations 0001 + 0002 applied as manager_owner (twice), the store runs as
// manager_writer with exactly the cluster grants. Same switch as store.pg.test.ts (MANAGER_TEST_DATABASE_URL;
// skipped locally when unset, the suite fails in CI without it).
import fs from "node:fs";
import path from "node:path";
import { randomBytes } from "node:crypto";
import pg from "pg";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { PgAlertStore, type AlertOccurrenceInput } from "../../src/store/alertStore.js";

const SUPER_URL = process.env["MANAGER_TEST_DATABASE_URL"];
const MIGRATIONS = path.resolve(__dirname, "../../../../../gitops/charts/beluga-platform/files/manager-db/migrations");

if (SUPER_URL === undefined && process.env["CI"]) {
  describe("alertStore.pg (real Postgres)", () => {
    it("MANAGER_TEST_DATABASE_URL must be set in CI", () => {
      throw new Error("MANAGER_TEST_DATABASE_URL is not set but CI is: the integration test would be silently skipped");
    });
  });
}

describe.skipIf(SUPER_URL === undefined)("alertStore.pg (real Postgres)", () => {
  const dbName = `malert_${randomBytes(6).toString("hex")}`;
  let superPool: pg.Pool;
  let ownerPool: pg.Pool;
  let writerPool: pg.Pool;
  let store: PgAlertStore;

  const urlFor = (user: string, password: string, db: string): string => {
    const u = new URL(SUPER_URL as string);
    u.username = user;
    u.password = password;
    u.pathname = `/${db}`;
    return u.toString();
  };
  const migrate = async () => {
    for (const file of fs.readdirSync(MIGRATIONS).filter((f) => f.endsWith(".sql")).sort()) {
      await ownerPool.query(fs.readFileSync(path.join(MIGRATIONS, file), "utf8"));
    }
  };
  const occurrence = (over: Partial<AlertOccurrenceInput> = {}): AlertOccurrenceInput => ({
    fingerprint: "0123456789abcdef",
    startsAt: "2026-12-03T01:02:03.123456789Z",
    endsAt: null,
    status: "firing",
    alertname: "DataFilesystemLow",
    severity: "warning",
    labels: { alertname: "DataFilesystemLow", severity: "warning" },
    annotations: { summary: "s" },
    generatorUrl: null,
    receiver: "manager-portal",
    ...over,
  });

  beforeAll(async () => {
    superPool = new pg.Pool({ connectionString: SUPER_URL, max: 2 });
    for (const role of ["manager_owner", "manager_writer"]) {
      await superPool.query(
        `DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '${role}') THEN CREATE ROLE ${role} LOGIN PASSWORD 'pw'; END IF; END $$`,
      ).catch((error: { code?: string }) => {
        // The other integration file may create the same cluster-wide role concurrently (vitest runs files in parallel).
        if (error.code !== "23505") throw error;
      });
    }
    await superPool.query(`CREATE DATABASE ${dbName} OWNER manager_owner`);
    ownerPool = new pg.Pool({ connectionString: urlFor("manager_owner", "pw", dbName), max: 2 });
    ownerPool.on("error", () => undefined);
    await migrate();
    await migrate(); // every Job run applies all files again
    writerPool = new pg.Pool({ connectionString: urlFor("manager_writer", "pw", dbName), max: 4 });
    writerPool.on("error", () => undefined);
    store = new PgAlertStore((fn) => fn(writerPool));
  });

  afterAll(async () => {
    await writerPool?.end();
    await ownerPool?.end();
    await superPool?.query(`DROP DATABASE IF EXISTS ${dbName} WITH (FORCE)`);
    await superPool?.end();
  });

  it("upserts idempotently, keeps microseconds in the key and never reopens a resolved occurrence", async () => {
    await ownerPool.query("TRUNCATE alert_occurrence");
    expect(await store.upsertOccurrences([occurrence(), occurrence()])).toBe(1);
    await store.upsertOccurrences([occurrence()]);
    await store.upsertOccurrences([occurrence({ status: "resolved", endsAt: "2026-12-03T01:30:00Z" })]);
    await store.upsertOccurrences([occurrence({ annotations: { summary: "late" } })]);
    const { items, total } = await store.list({ limit: 10, offset: 0 });
    expect(total).toBe(1);
    expect(items[0]).toMatchObject({ status: "resolved", endsAtIso: "2026-12-03T01:30:00.000Z", annotations: { summary: "late" } });
    await store.upsertOccurrences([occurrence({ startsAt: "2026-12-03T02:00:00Z", severity: "critical" })]);
    const firing = await store.list({ status: "firing", limit: 10, offset: 0 });
    expect(firing.items.map((i) => i.severity)).toEqual(["critical"]);
    expect((await store.list({ severity: "warning", limit: 10, offset: 0 })).total).toBe(1);
    const all = await store.list({ limit: 10, offset: 0 });
    expect(all.items.map((i) => i.status)).toEqual(["firing", "resolved"]);
  });

  it("follows Alertmanager moving startsAt earlier, and closes a firing row whose resolution was missed", async () => {
    await ownerPool.query("TRUNCATE alert_occurrence");
    const f = "4444444444444444";
    // Observed with Alertmanager v0.34.2: a re-sent overlapping alert keeps the earlier startsAt in the resolved notification.
    await store.upsertOccurrences([occurrence({ fingerprint: f, startsAt: "2026-12-03T01:10:00Z" })]);
    await store.upsertOccurrences([occurrence({ fingerprint: f, startsAt: "2026-12-03T01:00:00Z", status: "resolved", endsAt: "2026-12-03T01:20:00Z" })]);
    let rows = (await store.list({ limit: 10, offset: 0 })).items;
    expect(rows.map((r) => [r.status, r.startsAtIso, r.endsAtIso])).toEqual([["resolved", "2026-12-03T01:00:00.000Z", "2026-12-03T01:20:00.000Z"]]);
    await store.upsertOccurrences([occurrence({ fingerprint: f, startsAt: "2026-12-03T03:00:00Z" })]);
    await store.upsertOccurrences([occurrence({ fingerprint: f, startsAt: "2026-12-03T04:00:00Z" })]); // 03:00 resolution never arrived
    rows = (await store.list({ limit: 10, offset: 0 })).items;
    expect(rows.map((r) => [r.status, r.startsAtIso, r.endsAtIso])).toEqual([
      ["firing", "2026-12-03T04:00:00.000Z", null],
      ["resolved", "2026-12-03T03:00:00.000Z", "2026-12-03T04:00:00.000Z"],
      ["resolved", "2026-12-03T01:00:00.000Z", "2026-12-03T01:20:00.000Z"],
    ]);
    expect((await store.list({ status: "firing", limit: 10, offset: 0 })).total).toBe(1);
  });

  it("records the heartbeat and prunes old resolved and silent rows only", async () => {
    await store.recordHeartbeat("Watchdog", "2026-12-03T00:00:00Z");
    await store.recordHeartbeat("Watchdog", "2026-12-03T00:00:00Z");
    expect(await store.lastHeartbeat("Watchdog")).toMatch(/^\d{4}-/);
    expect(await store.lastHeartbeat("Other")).toBeUndefined();
    await ownerPool.query("TRUNCATE alert_occurrence");
    await store.upsertOccurrences([
      occurrence({ fingerprint: "1111111111111111", status: "resolved", endsAt: "2026-10-01T00:00:00Z", startsAt: "2026-09-30T00:00:00Z" }),
      occurrence({ fingerprint: "2222222222222222" }),
      occurrence({ fingerprint: "3333333333333333", status: "resolved", endsAt: new Date().toISOString() }),
      occurrence({ fingerprint: "4444444444444444" }),
    ]);
    await ownerPool.query("UPDATE alert_occurrence SET last_received_at = now() - interval '40 days' WHERE fingerprint IN ('2222222222222222', '4444444444444444')");
    await store.upsertOccurrences([occurrence({ fingerprint: "4444444444444444" })]);
    expect(await store.prune(new Date(Date.now() - 30 * 86_400_000))).toBe(2);
    expect((await store.list({ limit: 10, offset: 0 })).items.map((i) => i.fingerprint)).toEqual(["4444444444444444", "3333333333333333"]);
    expect(await store.lastHeartbeat("Watchdog")).toMatch(/^\d{4}-/); // heartbeat is in its own table, never occurrence-pruned
  });

  it("rechecks the prune predicate after a concurrent firing redelivery", async () => {
    await ownerPool.query("TRUNCATE alert_occurrence");
    await store.upsertOccurrences([occurrence({ fingerprint: "5555555555555555" })]);
    await ownerPool.query("UPDATE alert_occurrence SET last_received_at = now() - interval '40 days' WHERE fingerprint = '5555555555555555'");
    const lockClient = await writerPool.connect();
    try {
      await lockClient.query("BEGIN");
      await lockClient.query("SELECT id FROM alert_occurrence WHERE fingerprint = '5555555555555555' FOR UPDATE");
      const prune = store.prune(new Date(Date.now() - 30 * 86_400_000));
      let waiting = false;
      for (let attempt = 0; attempt < 50; attempt += 1) {
        const activity = await writerPool.query<{ waiting: boolean }>(
          "SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE usename = 'manager_writer' AND wait_event_type = 'Lock' AND query LIKE 'DELETE FROM alert_occurrence%') AS waiting",
        );
        if (activity.rows[0]?.waiting) {
          waiting = true;
          break;
        }
        await new Promise((resolve) => setTimeout(resolve, 10));
      }
      expect(waiting).toBe(true);
      await lockClient.query("UPDATE alert_occurrence SET last_received_at = now() WHERE fingerprint = '5555555555555555'");
      await lockClient.query("COMMIT");
      expect(await prune).toBe(0);
      expect((await store.list({ status: "firing", limit: 10, offset: 0 })).items.map((row) => row.fingerprint)).toContain("5555555555555555");
    } finally {
      await lockClient.query("ROLLBACK").catch(() => undefined);
      lockClient.release();
    }
  });

  it("writer cannot forge generated columns, touch the audit tables differently or create objects", async () => {
    for (const sql of [
      "INSERT INTO alert_occurrence (id, fingerprint, starts_at, status, alertname, severity, labels, annotations, receiver) OVERRIDING SYSTEM VALUE VALUES (9, '0123456789abcdef', now(), 'firing', 'x', 'info', '{}', '{}', 'r')",
      "INSERT INTO alert_occurrence (fingerprint, starts_at, status, alertname, severity, labels, annotations, receiver, first_received_at) VALUES ('0123456789abcdef', now(), 'firing', 'x', 'info', '{}', '{}', 'r', '2000-01-01')",
      "UPDATE alert_occurrence SET first_received_at = now()",
      "UPDATE alert_occurrence SET fingerprint = 'ffffffffffffffff'",
      "TRUNCATE alert_occurrence",
      "DELETE FROM alert_heartbeat",
      "DELETE FROM sso_change_event",
      "CREATE TABLE public.evil (x int)",
    ]) {
      await expect(writerPool.query(sql), sql).rejects.toMatchObject({ code: "42501" });
    }
  });

  it("CHECK constraints reject a bad fingerprint, status or severity", async () => {
    for (const over of [{ fingerprint: "XYZ" }, { status: "pending" as never }, { severity: "fatal" as never }]) {
      await expect(store.upsertOccurrences([occurrence(over)])).rejects.toMatchObject({ code: "23514" });
    }
  });
});
