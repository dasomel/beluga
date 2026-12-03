// D-MALERT-1..4: Alertmanager intake (token, proxy guard, size, schema, idempotency, Watchdog heartbeat) and the
// console read routes. The store is an in-memory fake with the same "resolved is never reopened" rule as the SQL;
// tests/integration/alertStore.pg.test.ts proves the SQL itself against a real Postgres.
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { createApp } from "../src/app.js";
import { createAuthMiddleware } from "../src/auth/middleware.js";
import { ALERT_INTAKE_MAX_BYTES, ALERT_STALE_AFTER_MS, HEARTBEAT_STALE_AFTER_SECONDS, type AlertRouteDeps } from "../src/routes/alerts.js";
import { alertSchema } from "../src/schema/alert.js";
import { listResponseSchema } from "../src/schema/envelope.js";
import type { AlertListFilter, AlertOccurrenceInput, AlertStore, StoredAlert } from "../src/store/alertStore.js";
import { StoreError } from "../src/store/ssoChangeStore.js";
import { createStubRegistry } from "../src/adapters/stubAdapter.js";
import { createAppFromEnv } from "../src/wiring.js";

const TOKEN = "a".repeat(40);
const INTAKE = "/api/v1/alerts/alertmanager";
const errorCode = async (res: Response): Promise<string> => ((await res.json()) as { error: { code: string } }).error.code;
const listSchema = listResponseSchema(alertSchema, "AlertListResponseTest");

class FakeAlertStore implements AlertStore {
  rows = new Map<string, StoredAlert>();
  heartbeat: string | undefined;
  pruned: Date[] = [];
  fail = false;
  private seq = 0;
  constructor(private readonly clock: () => number) {}

  async upsertOccurrences(alerts: AlertOccurrenceInput[]): Promise<number> {
    if (this.fail) throw new StoreError("UNAVAILABLE", "down");
    for (const a of alerts) {
      const key = `${a.fingerprint}@${a.startsAt}`;
      const old = this.rows.get(key);
      const resolved = old?.status === "resolved";
      this.rows.set(key, {
        ...a,
        id: old?.id ?? String(++this.seq),
        status: resolved ? "resolved" : a.status,
        endsAt: resolved ? old.endsAt : a.endsAt,
        startsAtIso: new Date(a.startsAt).toISOString(),
        endsAtIso: resolved ? old.endsAtIso : a.endsAt ? new Date(a.endsAt).toISOString() : null,
        lastReceivedAt: new Date(this.clock()).toISOString(),
      });
    }
    return alerts.length;
  }
  async recordHeartbeat(): Promise<void> {
    if (this.fail) throw new StoreError("UNAVAILABLE", "down");
    this.heartbeat = new Date(this.clock()).toISOString();
  }
  async list(filter: AlertListFilter) {
    if (this.fail) throw new StoreError("UNAVAILABLE", "down");
    const all = [...this.rows.values()].filter((r) => (!filter.status || r.status === filter.status) && (!filter.severity || r.severity === filter.severity));
    all.sort((a, b) => Number(b.status === "firing") - Number(a.status === "firing") || b.startsAtIso.localeCompare(a.startsAtIso));
    return { items: all.slice(filter.offset, filter.offset + filter.limit), total: all.length };
  }
  async lastHeartbeat() {
    return this.heartbeat;
  }
  async prune(before: Date) {
    this.pruned.push(before);
    return 0;
  }
}

function alert(over: Record<string, unknown> = {}) {
  return {
    status: "firing",
    labels: { alertname: "DataFilesystemLow", severity: "warning", namespace: "database" },
    annotations: { summary: "PVC below 20%", description: "pvc x has 10% free", runbook_url: "https://github.com/dasomel/beluga/blob/main/docs/runbooks/cdc-slot-wal-retention.md" },
    startsAt: "2026-12-03T01:02:03.123456789Z",
    endsAt: "0001-01-01T00:00:00Z",
    generatorURL: "http://vmalert.platform-system.svc.cluster.local:8880/vmalert/alert?group_id=1",
    fingerprint: "0123456789abcdef",
    ...over,
  };
}

function payload(alerts: unknown[], over: Record<string, unknown> = {}) {
  return { version: "4", groupKey: "{}:{alertname=\"x\"}", truncatedAlerts: 0, status: "firing", receiver: "manager-portal", externalURL: "http://alertmanager:9093", alerts, ...over };
}

describe("Alertmanager intake and alert reads", () => {
  let dir: string;
  let tokenFile: string;
  let nowMs: number;
  let store: FakeAlertStore;
  let deps: AlertRouteDeps;

  beforeEach(() => {
    dir = fs.mkdtempSync(path.join(os.tmpdir(), "alert-intake-"));
    tokenFile = path.join(dir, "token");
    fs.writeFileSync(tokenFile, `${TOKEN}\n`);
    nowMs = Date.parse("2026-12-03T02:00:00Z");
    store = new FakeAlertStore(() => nowMs);
    deps = { store, intake: { tokenFile, retentionDays: 30 }, now: () => nowMs };
  });
  afterEach(() => fs.rmSync(dir, { recursive: true, force: true }));

  const app = (d: AlertRouteDeps | undefined = deps) => createApp(undefined, undefined, undefined, undefined, undefined, undefined, undefined, undefined, d);
  const post = (body: unknown, headers: Record<string, string> = { Authorization: `Bearer ${TOKEN}` }, a = app()) =>
    a.request(INTAKE, { method: "POST", headers: { "Content-Type": "application/json", ...headers }, body: typeof body === "string" ? body : JSON.stringify(body) });

  it("stores a firing alert and answers the counts", async () => {
    const res = await post(payload([alert()]));
    expect(res.status).toBe(200);
    expect(await res.json()).toEqual({ stored: 1, heartbeats: 0 });
    const row = [...store.rows.values()][0];
    expect(row).toMatchObject({ status: "firing", endsAt: null, severity: "warning", alertname: "DataFilesystemLow", receiver: "manager-portal" });
  });

  it("is idempotent and never reopens a resolved occurrence", async () => {
    await post(payload([alert()]));
    await post(payload([alert()]));
    expect(store.rows.size).toBe(1);
    await post(payload([alert({ status: "resolved", endsAt: "2026-12-03T01:30:00Z" })], { Authorization: `Bearer ${TOKEN}` }));
    await post(payload([alert()])); // late retry of an older firing notification
    const row = [...store.rows.values()][0];
    expect(row?.status).toBe("resolved");
    expect(row?.endsAtIso).toBe("2026-12-03T01:30:00.000Z");
    // A re-fire has a new startsAt and is a new occurrence.
    await post(payload([alert({ startsAt: "2026-12-03T01:45:00Z" })]));
    expect(store.rows.size).toBe(2);
  });

  it("records a firing Watchdog as heartbeat only, and ignores a resolved Watchdog", async () => {
    const watchdog = alert({ labels: { alertname: "Watchdog", severity: "none" }, fingerprint: "fedcba9876543210" });
    const res = await post(payload([watchdog]));
    expect(await res.json()).toEqual({ stored: 0, heartbeats: 1 });
    expect(store.rows.size).toBe(0);
    const first = store.heartbeat;
    nowMs += 60_000;
    await post(payload([{ ...watchdog, status: "resolved", endsAt: "2026-12-03T02:00:30Z" }]));
    expect(store.heartbeat).toBe(first);
  });

  it("rejects a missing or wrong token with 401 and an unconfigured or short token with 503", async () => {
    expect((await post(payload([alert()]), {})).status).toBe(401);
    expect((await post(payload([alert()]), { Authorization: `Bearer ${"b".repeat(40)}` })).status).toBe(401);
    expect((await post(payload([alert()]), { Authorization: TOKEN })).status).toBe(401);
    // The token is checked before the body is parsed or size-checked: no validation detail leaks to a caller without it.
    expect((await post("{not json", {})).status).toBe(401);
    expect((await post("x".repeat(ALERT_INTAKE_MAX_BYTES + 10), {})).status).toBe(401);
    fs.writeFileSync(tokenFile, "short");
    const short = await post(payload([alert()]));
    expect(short.status).toBe(503);
    expect((await errorCode(short))).toBe("ALERT_INTAKE_UNCONFIGURED");
    fs.rmSync(tokenFile);
    expect((await post(payload([alert()]))).status).toBe(503);
    expect((await post(payload([alert()]), undefined, app({ store }))).status).toBe(503);
    expect(store.rows.size).toBe(0);
  });

  it("picks up a rotated token without a restart", async () => {
    const rotated = "c".repeat(48);
    fs.writeFileSync(tokenFile, rotated);
    expect((await post(payload([alert()]))).status).toBe(401);
    expect((await post(payload([alert()]), { Authorization: `Bearer ${rotated}` })).status).toBe(200);
  });

  it("answers 404 to anything that came through a proxy, even with the right token", async () => {
    for (const header of ["X-Forwarded-For", "Forwarded", "X-Real-IP"]) {
      const res = await post(payload([alert()]), { Authorization: `Bearer ${TOKEN}`, [header]: "203.0.113.9" });
      expect(res.status, header).toBe(404);
      expect((await errorCode(res))).toBe("NOT_FOUND");
    }
    expect(store.rows.size).toBe(0);
  });

  it("rejects bodies over 1 MiB with 413 and invalid payloads with 400", async () => {
    const big = JSON.stringify(payload([alert({ annotations: { description: "x".repeat(ALERT_INTAKE_MAX_BYTES) } })]));
    const tooLarge = await post(big);
    expect(tooLarge.status).toBe(413);
    expect((await errorCode(tooLarge))).toBe("PAYLOAD_TOO_LARGE");
    for (const bad of [
      payload([alert()], { version: "3" }),
      payload([]),
      payload([alert({ fingerprint: "XYZ" })]),
      payload([alert({ labels: { severity: "warning" } })]),
      payload([alert({ startsAt: "yesterday" })]),
      payload(Array.from({ length: 201 }, () => alert())),
    ]) {
      const res = await post(bad);
      expect(res.status).toBe(400);
      expect((await errorCode(res))).toBe("VALIDATION_ERROR");
    }
    expect((await post("{not json")).status).toBe(400);
    expect(store.rows.size).toBe(0);
  });

  it("truncates oversized maps deterministically and accepts the rest of the batch", async () => {
    const oversized = alert({
      labels: Object.fromEntries([["alertname", "DataFilesystemLow"], ...Array.from({ length: 65 }, (_, i) => [`label-${i}`, i === 0 ? "v".repeat(4100) : "v"])]),
      annotations: Object.fromEntries(Array.from({ length: 64 }, (_, i) => [`note-${i}`, i === 0 ? "n".repeat(4100) : "n"])),
    });
    const batch = payload([oversized, alert({ fingerprint: "1111111111111111" })]);
    const first = await post(batch);
    expect(first.status).toBe(200);
    const row = store.rows.get("0123456789abcdef@2026-12-03T01:02:03.123456789Z");
    expect(row?.labels.alertname).toBe("DataFilesystemLow");
    expect(Object.keys(row?.labels ?? {}).length).toBeLessThanOrEqual(64);
    expect(Object.keys(row?.annotations ?? {}).length).toBeLessThanOrEqual(64);
    expect(row?.annotations.beluga_truncated).toBe("true");
    expect(row?.labels["label-0"]).toHaveLength(4096);
    const firstLabels = JSON.stringify(row?.labels);
    const firstAnnotations = JSON.stringify(row?.annotations);
    await post(batch);
    expect(JSON.stringify(store.rows.get("0123456789abcdef@2026-12-03T01:02:03.123456789Z")?.labels)).toBe(firstLabels);
    expect(JSON.stringify(store.rows.get("0123456789abcdef@2026-12-03T01:02:03.123456789Z")?.annotations)).toBe(firstAnnotations);
    expect(store.rows.size).toBe(2);
  });

  it("keeps alertname when it sorts after the kept keys, splits no surrogate pair and ignores key order", async () => {
    const many = Array.from({ length: 64 }, (_, i) => [`A${String(i).padStart(2, "0")}`, "v"] as [string, string]);
    const labels = Object.fromEntries([...many, ["alertname", "DataFilesystemLow"]]);
    const reversed = Object.fromEntries([["alertname", "DataFilesystemLow"], ...[...many].reverse()]);
    const split = "a".repeat(4095) + "\u{1F600}";
    const key = "0123456789abcdef@2026-12-03T01:02:03.123456789Z";
    expect((await post(payload([alert({ labels, annotations: { summary: split } })]))).status).toBe(200);
    const row = store.rows.get(key);
    expect(row?.labels.alertname).toBe("DataFilesystemLow");
    expect(Object.keys(row?.labels ?? {})).toHaveLength(64);
    expect(row?.annotations.beluga_truncated).toBe("true");
    expect(row?.annotations.summary).toHaveLength(4095);
    expect(/[\uD800-\uDBFF]$/.test(row?.annotations.summary ?? "")).toBe(false);
    const first = JSON.stringify(row);
    expect((await post(payload([alert({ labels: reversed, annotations: { summary: split } })]))).status).toBe(200);
    expect(JSON.stringify(store.rows.get(key))).toBe(first);
  });

  it("answers 503 when the store fails so Alertmanager retries", async () => {
    store.fail = true;
    const res = await post(payload([alert()]));
    expect(res.status).toBe(503);
    expect((await errorCode(res))).toBe("ALERT_STORE_UNAVAILABLE");
    expect((await post(payload([alert()]), undefined, app({ intake: deps.intake! }))).status).toBe(503);
  });

  it("prunes at most once an hour with the configured retention", async () => {
    const one = app();
    await post(payload([alert()]), undefined, one);
    await post(payload([alert()]), undefined, one);
    expect(store.pruned).toEqual([new Date(nowMs - 30 * 86_400_000)]);
    nowMs += 3600 * 1000;
    await post(payload([alert()]), undefined, one);
    expect(store.pruned).toHaveLength(2);
  });

  it("lists firing first, filters state and severity, maps annotations and marks stale firing alerts", async () => {
    await post(payload([
      alert(),
      alert({ fingerprint: "1111111111111111", labels: { alertname: "FlinkJobMissing", severity: "critical" }, annotations: { summary: "s", runbook_url: "javascript:alert(1)" } }),
      alert({ fingerprint: "2222222222222222", status: "resolved", endsAt: "2026-12-03T01:59:00Z", labels: { alertname: "NodeMemoryLow", severity: "bogus" } }),
    ]));
    const all = listSchema.parse(await (await app().request("/api/v1/alerts")).json());
    expect(all.meta.total).toBe(3);
    expect(all.data.map((a) => a.status)).toEqual(["firing", "firing", "resolved"]);
    const disk = all.data.find((a) => a.alertname === "DataFilesystemLow");
    expect(disk).toMatchObject({ summary: "PVC below 20%", description: "pvc x has 10% free", stale: false, endsAt: null });
    expect(disk?.runbookUrl).toMatch(/^https:\/\//);
    expect(all.data.find((a) => a.alertname === "FlinkJobMissing")?.runbookUrl).toBeNull();
    expect(all.data.find((a) => a.alertname === "NodeMemoryLow")?.severity).toBe("unknown");
    const active = listSchema.parse(await (await app().request("/api/v1/alerts?state=active&severity=critical")).json());
    expect(active.data.map((a) => a.alertname)).toEqual(["FlinkJobMissing"]);
    const resolved = listSchema.parse(await (await app().request("/api/v1/alerts?state=resolved")).json());
    expect(resolved.data.map((a) => a.alertname)).toEqual(["NodeMemoryLow"]);
    expect((await app().request("/api/v1/alerts?severity=fatal")).status).toBe(400);
    nowMs += ALERT_STALE_AFTER_MS + 1;
    const later = listSchema.parse(await (await app().request("/api/v1/alerts?state=active")).json());
    expect(later.data.every((a) => a.stale)).toBe(true);
  });

  it("reports the heartbeat as never, ok and stale", async () => {
    const read = async () => (await (await app().request("/api/v1/alerts/heartbeat")).json()) as { state: string; staleAfterSeconds: number };
    expect((await read()).state).toBe("never");
    await post(payload([alert({ labels: { alertname: "Watchdog" } })]));
    expect(await read()).toMatchObject({ state: "ok", staleAfterSeconds: HEARTBEAT_STALE_AFTER_SECONDS });
    nowMs += HEARTBEAT_STALE_AFTER_SECONDS * 1000 + 1;
    expect((await read()).state).toBe("stale");
  });

  it("reads answer 503 without a store", async () => {
    const res = await app({}).request("/api/v1/alerts");
    expect(res.status).toBe(503);
    expect((await app({}).request("/api/v1/alerts/heartbeat")).status).toBe(503);
  });

  it("the console JWT middleware lets only the intake POST through on its own token", async () => {
    const verifier = { verify: async () => ({ sub: "u", username: "u", groups: [] }) } as never;
    const secured = createApp(createStubRegistry(), undefined, undefined, undefined, undefined, verifier, undefined, undefined, deps);
    expect((await post(payload([alert()]), undefined, secured)).status).toBe(200);
    expect((await secured.request("/api/v1/alerts")).status).toBe(401);
    expect((await secured.request(INTAKE)).status).toBe(401); // GET on the intake path still needs a JWT
    expect(createAuthMiddleware).toBeTypeOf("function");
  });

  it("health reports the intake configured only with a token path and a store", async () => {
    const health = async (d?: AlertRouteDeps) => ((await (await app(d).request("/api/v1/health")).json()) as { components: { alertIntake: string } }).components.alertIntake;
    expect(await health()).toBe("configured");
    expect(await health({ store })).toBe("unconfigured");
    expect(await health({ intake: deps.intake! })).toBe("unconfigured");
  });

  it("wiring reads ALERT_INTAKE_TOKEN_FILE and rejects a relative path", () => {
    const base = { NODE_ENV: "test", AUTH_MODE: "disabled" };
    expect(createAppFromEnv(base).diagnostics).toContain("Alertmanager intake not configured (ALERT_INTAKE_TOKEN_FILE)");
    expect(createAppFromEnv({ ...base, ALERT_INTAKE_TOKEN_FILE: tokenFile }).diagnostics.some((d) => d.includes("no alert store"))).toBe(true);
    expect(() => createAppFromEnv({ ...base, ALERT_INTAKE_TOKEN_FILE: "token" })).toThrow(/absolute path/);
    expect(() => createAppFromEnv({ ...base, ALERT_INTAKE_TOKEN_FILE: tokenFile, ALERT_RETENTION_DAYS: "0" })).toThrow(/ALERT_RETENTION_DAYS/);
  });
});
