import { migrations } from '@avernet/clawweb-shared/server/schema';
import { requireRecoveryEnabled } from '../../services/repair/session-recovery/bot-configuration.js';
import { botDiagnosisRecoveryMigrations } from '@avernet/clawweb-shared/server/schema-bot-diagnosis-recovery';
import { BotDiagnosisRecoveryConfigRepository } from '../../repositories/bot-diagnosis-recovery-config-repository.js';
import { initializeMonitoringSqlite } from "../../services/monitoring/schema.js";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import express from "express";
import { readFileSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { request } from "node:http";
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import { runMigrations } from "@avernet/clawweb-shared/server/db";
import { AppConfigRepository } from "@avernet/clawevolve/server/repositories/app-config-repository";
import { EvolveRepository } from "@avernet/clawevolve/server/repositories/evolve-repository";
import { SessionRecoveryTaskRepository } from "../../repositories/repair/session-recovery-task-repository.js";
import { SessionRecoveryTaskService } from "../../services/repair/session-recovery/task-service.js";
import { createMonitoringRecoveryTrigger } from "../../services/monitoring/session-recovery-trigger.js";
import { DIAGNOSIS_V3_VERSION, DIAGNOSIS_V4_VERSION } from "../../services/monitoring/contracts.js";
import { runtimeIdentity } from "../../services/monitoring/__tests__/runtime-identity-fixture.js";
import { MonitoringError } from "../../services/monitoring/contracts.js";
import type { MonitoringRecoveryTrigger } from "../../services/monitoring/contracts.js";
import { database } from "../../services/monitoring/__tests__/test-database.js";
import { fixtureIntegration } from "../../services/monitoring/__tests__/identity-fixtures.js";
import { createMonitoringRuntime } from "../../services/monitoring/monitoring-runtime.js";
import { createInsightRouter } from "../insight.js";

const fixture = (name: string) =>
  JSON.parse(
    readFileSync(
      join(process.cwd(), "server/fixtures/monitoring", `${name}.json`),
      "utf8",
    ),
  );
const alert = fixture("alert"), pass = fixture("pass"), unresolved = fixture("unresolved");
const now = Date.parse("2026-09-10T09:00:00Z");
const check = { schemaVersion: "claw-monitoring/bot-check/v2", entityId: "001234", env: "test", botId: "mock-bot-te", engine: "TE",
  checkedAt: new Date(now).toISOString(), lastSuccessfulCheckAt: new Date(now).toISOString(), status: "HEALTHY" };
let db: IDatabase, dir: string, url: string;
let server: ReturnType<express.Application["listen"]> | undefined;
let clock: number;
let principal: import('../../services/monitoring/directory-contracts.js').MonitoringPrincipal = { staffId: '001234', isAuthenticated: true, isClawInsightAdmin: true, tenant: 'test', allowedTargetEnvs: ['test'] };
let env: Record<string, string | undefined>;
let clawInsightAdmin: boolean | undefined = true;
let recovery: MonitoringRecoveryTrigger | undefined;
async function start(parent = true, defaultFactory = false, getDb = () => db, unassembled = false) {
  const app = express();
  app.use((req, _res, next) => { req.isClawInsightAdmin = clawInsightAdmin; next(); });
  if (parent) app.use(express.json({ limit: "10mb" }));
  for (const [key, value] of Object.entries(env)) vi.stubEnv(key, value);
  const runtime = unassembled ? { service: null } : createMonitoringRuntime(getDb, () => clock, { ...fixtureIntegration,
    scope: { ...fixtureIntegration.scope, allowedTargetEnvs: ["test", "prod"] },
    ...(recovery ? { recovery } : {}), principal: async () => principal });
  app.use("/api/insight/v1", defaultFactory ? createInsightRouter(null) : createInsightRouter(null, { monitoring: runtime }));
  server = await new Promise<ReturnType<express.Application["listen"]>>((resolve, reject) => {
    const s = app.listen(0, "127.0.0.1", (error?: Error) => error ? reject(error) : resolve(s));
    s.once("error", reject);
  });
  url = `http://127.0.0.1:${(server.address() as { port: number }).port}/api/insight/v1`;
}
async function stop() {
  if (server) { await new Promise<void>((resolve, reject) => server!.close((error) => error ? reject(error) : resolve())); server = undefined; }
}
async function call(path: string, init?: RequestInit) {
  const response = await fetch(url + path, init);
  const body = await response.json();
  return { status: response.status, body, cache: response.headers.get("cache-control") };
}
async function post(event: Record<string, unknown>, path = "diagnosis-events", headers: Record<string, string> = {}) {
  return call(`/internal/monitoring/${path}`, { method: "POST", headers: {
    "Content-Type": "application/json", ...(path === "diagnosis-events" ? { "Idempotency-Key": String(event.eventId) } : {}), ...headers,
  }, body: JSON.stringify(event) });
}
async function get(bot = "mock-bot-te", query = "") { return call(`/monitoring/bots/${bot}/diagnoses${query}`); }
beforeEach(async () => {
  clock = now;
  principal = { staffId: '001234', isAuthenticated: true, isClawInsightAdmin: true, tenant: 'test', allowedTargetEnvs: ['test'] };
  clawInsightAdmin = true;
  recovery = undefined;
  env = {};
  dir = mkdtempSync(join(tmpdir(), "monitoring-contract-"));
  db = database(join(dir, "runtime.sqlite3"));
  await initializeMonitoringSqlite(db);
  await botDiagnosisRecoveryMigrations[0].migrate!(db);
  const configMigration = migrations.find(m => m.version === 134)!;
  await configMigration.migrate?.(db);
  for (const ddl of configMigration.sql) await db.exec(db.dialect.renderDdl(ddl));
  await start();
}, 30000);
afterEach(async () => {
  await stop();
  await db?.close();
  if (dir) rmSync(dir, { recursive: true, force: true });
  vi.unstubAllEnvs(); vi.restoreAllMocks();
});

describe("monitoring HTTP -> module schema -> repository -> GET", () => {
  it("accepts type filters and returns database-derived choices over HTTP", async () => {
    await post(alert); await post(pass);
    const params = new URLSearchParams({ businessProblemCategory: alert.businessProblemCategory, businessProblemSubtype: alert.businessProblemSubtype });
    const result = await get("mock-bot-te", `?${params}`);
    expect(result.status).toBe(200);
    expect(result.body.total).toBe(1);
    expect(result.body.problemTypes).toContainEqual({ category: alert.businessProblemCategory, subtypes: [alert.businessProblemSubtype] });
    expect((await get("mock-bot-te", "?businessProblemSubtype=orphan")).status).toBe(400);
  });
  it.each([{}, { CLAWWEB_MONITORING_ENABLED: "false", CLAWWEB_MONITORING_BOTS_JSON: "invalid-json" },
    { CLAWWEB_MONITORING_ENABLED: "true", CLAWWEB_MONITORING_BOTS_JSON: '[{"botId":"old-only","engine":"TE"}]' },
  ])("discovers 26 bots from real writes without a restart or configuration: %j", async (legacy) => {
    await stop(); env = legacy; await start();
    expect((await call("/monitoring/bots")).body).toEqual({ items: [] });
    const expected: { botId: string; entityId: string; env: string }[] = [];
    for (let i = 0; i < 26; i++) {
      const botId = `bot-${String(i).padStart(2, "0")}`, engine = i < 17 ? "OC" : "TE";
      expected.push({ botId, entityId: "001234", env: "test" });
      expect((await post({ ...check, botId, engine }, "bot-checks")).status).toBe(200);
      const eventId = `event-${i}`;
      expect((await post({ ...alert, botId, engine, eventId, diagnosisId: eventId })).status).toBe(201);
    }
    expect((await call("/monitoring/bots")).body).toEqual({ items: expected });
    expect((await get("bot-25")).body.total).toBe(1);
    await stop(); await db.close(); db = database(join(dir, "runtime.sqlite3")); await start();
    expect((await call("/monitoring/bots")).body).toEqual({ items: expected });
  });
  it.each([undefined, "", "0", "-1", "invalid", "1.5", " 300 ", "1", "600", "9007199254740992"])(
    "keeps GET/POST available and preserves stored status despite stale env %s", async (seconds) => {
      await stop(); env.CLAWWEB_MONITORING_STALE_SECONDS = seconds; await start();
      expect(await call("/monitoring/bots")).toMatchObject({ status: 200, body: { items: [] } });
      expect((await post(check, "bot-checks")).status).toBe(200);
      expect((await post(alert)).status).toBe(201);
      clock = now + 300000;
      expect((await call("/monitoring/bots/mock-bot-te/status")).body.status).toBe("HEALTHY");
      clock++;
      expect(await call("/monitoring/bots/mock-bot-te/status")).toMatchObject({ status: 200,
        body: { status: "HEALTHY", lastSuccessfulCheckAt: check.lastSuccessfulCheckAt } });
      // An explicitly reported ERROR stays visible even without another check.
      expect((await post({ ...check, checkedAt: new Date(clock).toISOString(), status: "ERROR" }, "bot-checks")).status).toBe(200);
      clock += 7 * 86400000;
      expect((await call("/monitoring/bots/mock-bot-te/status")).body.status).toBe("ERROR");
      clock++;
      expect((await post({ ...check, checkedAt: new Date(clock).toISOString(), status: "PAUSED" }, "bot-checks")).status).toBe(200);
      clock += 300001;
      expect((await call("/monitoring/bots/mock-bot-te/status")).body.status).toBe("PAUSED");
      expect((await call("/monitoring/bots")).body.items).toEqual([{ botId: check.botId, entityId: check.entityId, env: check.env }]);
    },
  );
  it("discovers historical diagnosis-only bots and keeps case-sensitive identities", async () => {
    await post({ ...alert, botId: "Case" });
    expect((await post({ ...check, botId: "case" }, "bot-checks")).status).toBe(200);
    expect((await call("/monitoring/bots")).body.items).toEqual(["Case", "case"].map(botId => ({ botId, entityId: "001234", env: "test" })));
    expect((await call("/monitoring/bots/Case/status")).body).toMatchObject({ status: "UNKNOWN", diagnosisCount: 1 });
    expect((await get("never-reported")).status).toBe(404);
  });
  it("does not discover rejected or failed writes and propagates list storage errors", async () => {
    expect((await post({ ...alert, engine: "OTHER" })).status).toBe(400);
    const exec = vi.spyOn(db, "exec").mockRejectedValue(new Error("write denied"));
    expect((await post(alert)).status).toBe(503);
    expect((await post(check, "bot-checks")).status).toBe(503);
    exec.mockRestore();
    expect((await call("/monitoring/bots")).body).toEqual({ items: [] });
    const query = vi.spyOn(db, "query").mockRejectedValue(new Error("read denied"));
    expect((await call("/monitoring/bots")).status).toBe(503);
    query.mockRestore();
    expect((await call("/monitoring/bots")).body).toEqual({ items: [] });
  });
  it.each([false, undefined])("protects all browser reads for flag %s but allows both internal reports", async (flag) => {
    clawInsightAdmin = flag;
    principal.isClawInsightAdmin = flag === true;
    expect((await post(alert)).status).toBe(201);
    expect((await post(check, "bot-checks")).status).toBe(200);
    for (const path of ["/monitoring/bots", "/monitoring/bots/mock-bot-te/status", "/monitoring/bots/mock-bot-te/diagnoses"]) {
      const denied = await call(path);
      expect(denied.status).toBe(403);
      expect(denied.cache).toBe("no-store");
    }
    // Governance keeps its existing readiness behavior, not the monitoring role guard.
    expect((await call("/overview")).status).toBe(503);
    clawInsightAdmin = true;
    principal.isClawInsightAdmin = true;
    for (const path of ["/monitoring/bots", "/monitoring/bots/mock-bot-te/status", "/monitoring/bots/mock-bot-te/diagnoses"]) {
      expect((await call(path)).status).toBe(200);
    }
  });
  it("persists all decisions and both intervention values, including same Session/different Trace", async () => {
    for (const event of [alert, pass, unresolved]) expect((await post(event)).status).toBe(201);
    const { body, cache } = await get();
    expect(cache).toBe("no-store");
    expect(body).toMatchObject({ total: 2, counts: { all: 2, alert: 1, pass: 1, unresolved: 0 } });
    expect(body.items.map((x: { humanIntervention: boolean }) => x.humanIntervention)).toEqual([false, true]);
    expect(body.items[0]).not.toHaveProperty("notificationStatus");
    for (const field of ["eventId", "engine"]) expect(body.items[0]).not.toHaveProperty(field);
    expect((await db.query("SELECT event_id FROM insight_monitoring_diagnose")).length).toBe(3);
    expect((await get("mock-bot-oc")).body.items[0].occurredAt).toBeNull();
  });
  it("deduplicates 20 concurrent requests and refuses changed content", async () => {
    const results = await Promise.all(Array.from({ length: 20 }, () => post(alert)));
    expect(results.filter((r) => r.status === 201)).toHaveLength(1);
    expect(results.filter((r) => r.status === 200 && r.body.duplicate)).toHaveLength(19);
    expect((await post({ ...alert, businessDiagnosis: "changed" })).status).toBe(409);
    const equivalent = { ...alert, diagnosedAt: "2026-09-09T17:00:18+08:00" }; delete equivalent.handlerName;
    expect((await post(equivalent)).body.duplicate).toBe(true);
    expect((await get()).body.total).toBe(1);
  });
  it("round-trips confidence precisely, 255-char locators, unicode, and case-sensitive IDs", async () => {
    const first = { ...alert, eventId: "Case", diagnosisId: "Case", confidence: 0.12345678901234568, traceId: "中".repeat(255) };
    expect((await post(first)).status).toBe(201);
    expect((await post(first)).body.duplicate).toBe(true);
    expect((await post({ ...first, eventId: "case", diagnosisId: "case" })).status).toBe(201);
    expect((await get()).body.items.map((r: { diagnosisId: string }) => r.diagnosisId)).toEqual(["case", "Case"]);
    expect((await get()).body.items[0].confidence).toBe(first.confidence);
  });
  it("queries 25 rows with DB pagination, decision-independent counts and out-of-range pages", async () => {
    for (let i = 0; i < 25; i++) {
      const base = i % 2 ? pass : alert;
      expect((await post({ ...base, eventId: `diag-${i}`, diagnosisId: `diag-${i}` })).status).toBe(201);
    }
    const result = await get("mock-bot-te", "?page=3&pageSize=10");
    expect(result.body).toMatchObject({ total: 25, totalPages: 3, page: 3 });
    expect(result.body.items).toHaveLength(5);
    const filtered = await get("mock-bot-te", "?decision=ALERT");
    expect(filtered.body).toMatchObject({ total: 13, counts: { all: 25, alert: 13, pass: 12, unresolved: 0 } });
    expect((await get("mock-bot-te", "?page=99")).body).toMatchObject({ total: 25, page: 99, items: [] });
  });
  it("handles Beijing date boundaries and nulls last", async () => {
    for (const [index, time] of [null, "2026-09-08T15:59:59.999Z", "2026-09-08T16:00:00Z", "2026-09-09T15:59:59.999Z", "2026-09-09T16:00:00Z"].entries()) {
      await post({ ...alert, eventId: `boundary-${index}`, diagnosisId: `boundary-${index}`, occurredAt: time });
    }
    expect((await get()).body.items.at(-1).occurredAt).toBeNull();
    expect((await get("mock-bot-te", "?startDate=2026-09-09&endDate=2026-09-09")).body.total).toBe(2);
    expect((await get("mock-bot-te", "?startDate=2026-09-09")).body.total).toBe(3);
    expect((await get("mock-bot-te", "?endDate=2026-09-09")).body.total).toBe(3);
  });
  it("searches literal percent, underscore, backslash and case-insensitive ASCII", async () => {
    await post({ ...alert, sessionKey: "AbC%_\\!中文" });
    await post(pass);
    for (const keyword of ["abc", "%", "_", "\\", "!", "中文"]) {
      expect((await get("mock-bot-te", `?keyword=${encodeURIComponent(keyword)}`)).body.total).toBe(1);
    }
    expect((await get("mock-bot-te", `?keyword=${encodeURIComponent("%' OR 1=1 --")}`)).body.total).toBe(0);
  });
  it("reports fresh/no-conversation checks, preserves status and prevents out-of-order overwrite", async () => {
    expect((await post(check, "bot-checks")).body.applied).toBe(true);
    expect((await post(check, "bot-checks")).body.applied).toBe(false);
    expect((await post({ ...check, status: "ERROR" }, "bot-checks")).status).toBe(409);
    expect((await call("/monitoring/bots/mock-bot-te/status")).body).toMatchObject({ status: "HEALTHY", diagnosisCount: 0 });
    const versions = Array.from({ length: 20 }, (_, i) => ({ ...check, checkedAt: new Date(now - i * 1000).toISOString(), lastSuccessfulCheckAt: null, status: "ERROR" }));
    await Promise.all(versions.slice(1).map((c) => post(c, "bot-checks")));
    expect((await call("/monitoring/bots/mock-bot-te/status")).body.status).toBe("HEALTHY");
    clock += 300001;
    expect((await call("/monitoring/bots/mock-bot-te/status")).body).toMatchObject({ status: "HEALTHY", lastSuccessfulCheckAt: check.lastSuccessfulCheckAt });
  });
  it("atomically selects the newest of concurrent first checks", async () => {
    const responses = await Promise.all(Array.from({ length: 20 }, (_, i) => post({ ...check,
      checkedAt: new Date(now - i * 1000).toISOString(), lastSuccessfulCheckAt: null }, "bot-checks")));
    expect(responses.every((r) => r.status === 200)).toBe(true);
    const rows = await db.query("SELECT * FROM insight_monitoring_bot_check");
    expect(rows).toHaveLength(1);
    expect(Number(rows[0].checked_at_ms)).toBe(now);
  });
  it("retains history on close and reopen", async () => {
    await post(alert); await stop(); await db.close();
    db = database(join(dir, "runtime.sqlite3")); await start();
    expect((await get()).body.total).toBe(1);
  });
  it("discovers checks-only bots and separates their data", async () => {
    await post(alert); await post(check, "bot-checks");
    await post({ ...check, botId: "empty-bot", status: "UNKNOWN", lastSuccessfulCheckAt: null }, "bot-checks");
    expect((await call("/monitoring/bots")).body.items).toHaveLength(2);
    expect((await get("empty-bot")).body).toMatchObject({ total: 0, totalPages: 0, items: [] });
    expect((await call("/monitoring/bots/empty-bot/status")).body.status).toBe("UNKNOWN");
    expect((await get("MOCK-BOT-TE")).status).toBe(404);
  });
  it("rejects missing idempotency header, unknown fields and invalid queries", async () => {
    expect((await post(alert, "diagnosis-events", { "Idempotency-Key": "wrong" })).status).toBe(400);
    expect((await post({ ...alert, notificationStatus: "SENT" })).status).toBe(400);
    expect((await post({ ...alert, botId: "bad/id" })).status).toBe(400);
    for (const query of ["?page=1&page=2", "?pageSize=100", "?startDate=2026-02-30", "?extra=x"]) {
      expect((await get("mock-bot-te", query)).status).toBe(400);
    }
  });
  it("accepts both reporting endpoints without token configuration or Authorization", async () => {
    expect(env.MONITORING_REPORT_TOKEN).toBeUndefined();
    expect((await post(alert)).status).toBe(201);
    expect((await post(check, "bot-checks")).status).toBe(200);
    expect((await get()).body.total).toBe(1);
  });
  it("ignores legacy reporting credentials without re-enabling token checks", async () => {
    await stop(); env.MONITORING_REPORT_TOKEN = "dummy"; await start();
    expect((await post(alert, "diagnosis-events", { Authorization: "Bearer legacy-other" })).status).toBe(201);
    expect((await post(check, "bot-checks", { Authorization: "Bearer legacy-other" })).status).toBe(200);
  });
  it("fails closed on missing table, missing index and actual write failures", async () => {
    await db.exec("DROP INDEX idx_monitor_diag_target_time");
    expect((await post(alert)).status).toBe(503);
    expect((await get()).status).toBe(503);
    await db.exec("CREATE INDEX idx_monitor_diag_target_time ON insight_monitoring_diagnose (bot_id, entity_id, env, occurred_at_ms, event_id)");
    expect((await post(alert)).status).toBe(201);
    const exec = vi.spyOn(db, "exec").mockRejectedValue(new Error("write denied"));
    expect((await post(pass)).status).toBe(503); exec.mockRestore();
    await db.exec("DROP TABLE insight_monitoring_diagnose");
    expect((await get()).status).toBe(503);
  });
  it("still rejects explicitly unassembled monitoring without blaming removed configuration", async () => {
    await stop(); await start(true, false, () => db, true);
    expect(await call("/monitoring/bots")).toMatchObject({ status: 503,
      body: { error: { code: "MONITORING_NOT_READY", message: "监控模块未装配。" } } });
    expect((await post(check, "bot-checks")).status).toBe(503);
    expect((await post(alert)).status).toBe(503);
  });
  it("does not ACK a noop database", async () => {
    await stop();
    await start(true, false, () => ({ ...db, dbType: "noop" } as IDatabase));
    expect((await post(alert)).status).toBe(503);
    expect((await get()).status).toBe(503);
  });
  it("rejects malformed JSON at the host boundary and enforces original byte limits", async () => {
    const headers = { "Content-Type": "application/json", "Idempotency-Key": alert.eventId };
    // An upstream Express parser error skips normally mounted child routers. The current
    // host rejects it, but cannot promise our JSON envelope without a host error adapter.
    const bad = await fetch(url + "/internal/monitoring/diagnosis-events", { method: "POST", headers, body: "{" });
    expect(bad.status).toBe(400);
    expect((await call("/monitoring/bots")).body).toEqual({ items: [] });
    const huge = " ".repeat(128 * 1024) + JSON.stringify(alert);
    expect((await call("/internal/monitoring/diagnosis-events", { method: "POST", headers, body: huge })).status).toBe(413);
    await stop(); await start(false);
    const ownBad = await call("/internal/monitoring/diagnosis-events", { method: "POST", headers, body: "{" });
    expect(ownBad.status).toBe(400); expect(ownBad.body.error.code).toBe("MONITORING_INVALID_EVENT");
    expect((await call("/internal/monitoring/diagnosis-events", { method: "POST", headers, body: huge })).status).toBe(413);
  });
  it("rejects unverifiable already-parsed chunked input, but accepts chunking before any parent parser", async () => {
    const chunked = () => new Promise<number>((resolve, reject) => {
      const req = request(url + "/internal/monitoring/diagnosis-events", { method: "POST", headers: {
        "Content-Type": "application/json", "Idempotency-Key": alert.eventId,
        "Transfer-Encoding": "chunked",
      } }, (res) => { res.resume(); res.on("end", () => resolve(res.statusCode!)); });
      req.on("error", reject); req.write(JSON.stringify(alert)); req.end();
    });
    expect(await chunked()).toBe(503);
    await stop(); await start(false);
    expect(await chunked()).toBe(201);
  });
  it("keeps the old factory callable without new OCB parameters, independent of governance readiness", async () => {
    await stop();
    for (const [key, value] of Object.entries(env)) vi.stubEnv(key, value);
    await start(true, true);
    expect((await call("/monitoring/bots")).status).toBe(503);
    // The default factory uses getRepositories(); no initialized shared DB must never fake an ACK.
    expect((await post(alert)).status).toBe(503);
    expect((await call("/overview")).status).toBe(503);
  });
});


describe('monitoring browser HTTP identity and enrollment boundary', () => {
  beforeEach(() => { principal.isClawInsightAdmin = false; });
  it('lets authenticated owners configure Bots without admin access and rejects stale or foreign writes', async () => {
    clawInsightAdmin = false;
    principal.allowedTargetEnvs = ['test', 'prod'];
    const { createMonitoringReferences } = await import('../../services/monitoring/target-ref.js');
    const ref = createMonitoringReferences().encode({ botId: 'mock-bot-oc', entityId: '001234', env: 'prod' }, 'test');
    const configure = (version: number) => call('/monitoring/configurations', { method: 'POST',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ botRef: ref, enabled: true, version }) });
    expect(await configure(0)).toMatchObject({ status: 200, body: { updated: 1, failed: [] } });
    const stored = await new BotDiagnosisRecoveryConfigRepository(db).find({ botId: 'mock-bot-oc', entityId: '001234', env: 'prod' });
    expect(stored).toMatchObject({ diagnosisEnabled: true, recoveryEnabled: true, version: 1 });
    expect(JSON.parse(stored!.configJson)).toEqual({ team_key: 'default',
      active_engine: 'openclaw', bot_type: 'personal', high_protection: false,
      notifications: { owner: { enabled: true }, group: { enabled: true } } });
    expect((await configure(0)).status).toBe(409);
    principal.staffId = 'another-owner'; principal.isClawInsightAdmin = true;
    expect((await configure(1)).status).toBe(403);
    principal.isAuthenticated = false;
    expect((await configure(1)).status).toBe(401);
  });
  it.each(['insight', 'global'])('lets %s administrators replace and read only the specified Bot configuration', async role => {
    principal.allowedTargetEnvs = ['test', 'prod'];
    const { createMonitoringReferences } = await import('../../services/monitoring/target-ref.js');
    const refs = createMonitoringReferences();
    const configPath = (botId: string) => '/monitoring/configurations/'
      + refs.encode({ botId, entityId: '001234', env: 'prod' }, 'test');
    const path = configPath('mock-bot-oc');
    const configJson = JSON.stringify({ notifications: {
      owner: { enabled: true }, group: { enabled: true, route_id: 'private-group' },
    } });
    const input = { diagnosisEnabled: false, recoveryEnabled: true, version: 0, configJson };
    const put = (body: unknown) => call(path, { method: 'PUT',
      headers: { 'Content-Type': 'application/json', 'X-User-Id': 'claimed-admin' }, body: JSON.stringify(body) });

    // The existing host flag and caller-supplied identity do not authorize this API.
    expect((await put(input)).status).toBe(403);
    expect((await call(path)).status).toBe(403);
    principal.isAuthenticated = false;
    expect((await put(input)).status).toBe(401);
    principal = { ...principal, isAuthenticated: true, isClawInsightAdmin: role === 'insight', isGlobalAdmin: role === 'global', staffId: 'admin' };
    expect(await call(path)).toMatchObject({ status: 200, body: { configuration: null } });

    // New-team validation occurs before persistence. Global role does not grant broad monitoring reads.
    if (role === 'global') expect((await call('/monitoring/bot-options?scope=all')).status).toBe(403);
    expect((await put({ ...input, configJson: '{"team_key":"missing"}' })).status).toBe(503);
    expect(await call(path)).toMatchObject({ body: { configuration: null } });
    const teams = new AppConfigRepository(db);
    await teams.create({ config_key: 'session_recovery_teams', config_json: '{"teams":{"97":{}}}' });
    input.configJson = JSON.stringify({ team_key: '97', notifications: {
      owner: { enabled: true }, group: { enabled: true },
    } });
    const expectedJson = JSON.stringify({ ...JSON.parse(input.configJson),
      active_engine: 'openclaw', bot_type: 'personal', high_protection: false });
    const written = { ...input, configJson: expectedJson, version: 1 };
    expect(await put(input)).toMatchObject({ status: 200, body: { configuration: written }, cache: 'no-store' });
    expect(await call(path)).toMatchObject({ status: 200, body: { configuration: written } });
    expect(await call(configPath('mock-bot-te'))).toMatchObject({ status: 200, body: { configuration: null } });
    expect((await put({ ...input, all: true })).status).toBe(400);
    expect((await put({ ...input, configJson: '{' })).status).toBe(400);
    expect((await put({ ...written, configJson: '{"notifications":{"group":{"enabled":true,"webhook":"https://example.invalid"}}}' })).status).toBe(400);
    expect((await put(input)).status).toBe(409);

    // A normal owner can still operate the page switch without erasing notification policy.
    principal = { ...principal, isClawInsightAdmin: false, isGlobalAdmin: false, staffId: '001234' };
    expect(await call('/monitoring/configurations', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ botRef: path.split('/').at(-1), enabled: false, version: 1 }) })).toMatchObject({ status: 200 });
    principal = { ...principal, isClawInsightAdmin: true, staffId: 'admin' };
    expect(await call(path)).toMatchObject({ status: 200,
      body: { configuration: { diagnosisEnabled: false, recoveryEnabled: false, version: 2, configJson: expectedJson } } });
    expect(await put({ ...input, version: 2, configJson: '{}' })).toMatchObject({ status: 200,
      body: { configuration: { diagnosisEnabled: false, recoveryEnabled: true, version: 3, configJson: JSON.stringify({
        active_engine: 'openclaw', bot_type: 'personal', high_protection: false, diagnosis_team_key: 'default',
      }) } } });
    expect(await call(configPath('mock-bot-te'), { method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(input) })).toMatchObject({ status: 200 });
    principal.tenant = 'another-tenant';
    expect((await put(input)).status).toBe(403);
  });
  it('does not grant legacy reads from a forged host role flag', async () => {
    clawInsightAdmin = true;
    expect((await call('/monitoring/bots')).status).toBe(403);
  });
  it('allows members without the legacy admin flag, rejects scope escalation and ignores forged headers', async () => {
    clawInsightAdmin = false;
    expect((await call('/monitoring/bot-options')).status).toBe(200);
    expect((await call('/monitoring/bot-options?scope=all')).status).toBe(403);
    expect((await call('/monitoring/bots')).status).toBe(403);
    principal.isAuthenticated = false;
    const denied = await call('/monitoring/bot-options', { headers: { 'X-User-Id': '001234', Authorization: 'Bearer fake' } });
    expect(denied).toMatchObject({ status: 401, body: { error: { code: 'MONITORING_UNAUTHENTICATED' } }, cache: 'no-store' });
  });
  it('returns the exact 501 placeholder without writes and reauthorizes every detail request', async () => {
    const { createMonitoringReferences } = await import('../../services/monitoring/target-ref.js');
    const ref = createMonitoringReferences().encode({ botId: 'mock-bot-te', entityId: '001234', env: 'test' }, 'test');
    const path = `/monitoring/targets/${ref}`;
    const enroll = () => call('/monitoring/enrollments', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ botRef: ref }) });
    expect((await call(`${path}/status`)).body).toMatchObject({ enrollmentState: 'NOT_ENROLLED', monitoring: null });
    expect((await call(`${path}/diagnoses`)).status).toBe(200);
    const exec = vi.spyOn(db, 'exec');
    expect(await enroll()).toMatchObject({ status: 501, body: { error: { code: 'MONITORING_ENROLLMENT_NOT_IMPLEMENTED' } } });
    expect(exec).not.toHaveBeenCalled();
    await post(check, 'bot-checks');
    expect((await enroll()).status).toBe(409);
    expect((await call(`${path}/status`)).body.enrollmentState).toBe('ENROLLED');
    principal.staffId = 'other';
    for (const suffix of ['/status', '/diagnoses']) expect((await call(path + suffix)).status).toBe(404);
    expect((await enroll()).status).toBe(404);
  });
});

describe("diagnosis report -> Bot recovery switch -> durable recovery task", () => {
  // Schema creation is fixture setup; keep the normal test timeout for the HTTP and persistence assertions.
  beforeEach(async () => { await runMigrations(db, "sqlite"); }, 30000);

  async function automaticRecovery(botId = "mock-bot-te") {
    await stop();
    await db.exec('CREATE TABLE ac_bots (bot_id TEXT, entity_id TEXT, owner_id TEXT, env TEXT, is_delete INTEGER DEFAULT 0)');
    await db.exec("INSERT INTO ac_bots (bot_id, entity_id, owner_id, env) VALUES (?, '001234', '001234', 'prod')", [botId]);
    const config = new BotDiagnosisRecoveryConfigRepository(db);
    await config.setSwitches({ botId, entityId: '001234', env: 'prod' }, { diagnosisEnabled: true, recoveryEnabled: true, expectedVersion: 0, updatedBy: '001234' });
    const objects = new Map<string, Buffer>();
    const artifacts = {
      putObject: async (key: string, content: Buffer) => { objects.set(key, Buffer.from(content)); return { etag: null }; },
      getObject: async (key: string) => ({ content: objects.get(key)!, etag: null, contentType: "application/json" }),
    };
    const tasks = new SessionRecoveryTaskRepository(db, new EvolveRepository(db), artifacts);
    const agent = { start: vi.fn().mockResolvedValue(undefined), release: vi.fn().mockResolvedValue(undefined), listExecutions: vi.fn().mockResolvedValue([]),
      terminate: vi.fn().mockResolvedValue({ status: "remote_stopped", aisJobId: "job" }) };
    const service = new SessionRecoveryTaskService({ controlPlaneEnvironment: "pre", tasks, agent,
      authorizeCreation: request => requireRecoveryEnabled(config, request, new AppConfigRepository(db)),
      notifier: { notify: vi.fn() }, reporter: { report: vi.fn() }, observationMs: 3600000 });
    recovery = createMonitoringRecoveryTrigger({ config, service });
    await start();
    return { config, tasks, service, agent, artifacts,
      input: { ...alert, botId, schemaVersion: DIAGNOSIS_V4_VERSION, runtimeIdentity: null, humanIntervention: false, env: "prod", handlerName: "NOT_COMPLETED", sessionKey: "agent:main:session:original:user:001234" } };
  }

  it("keeps the diagnosis on task storage failure, then creates exactly one task on duplicate retry", async () => {
    const { input, artifacts, tasks, agent } = await automaticRecovery();
    const upload = vi.spyOn(artifacts, "putObject").mockRejectedValueOnce(new Error("object store unavailable"));
    expect(await post(input)).toMatchObject({ status: 503, body: { error: { code: "MONITORING_NOT_READY" } } });
    expect(await db.query("SELECT event_id FROM insight_monitoring_diagnose")).toHaveLength(1);
    expect(await db.query("SELECT task_id FROM ce_tasks WHERE task_type = 'session_recovery'")).toHaveLength(0);
    expect(await post(input)).toMatchObject({ status: 200, body: { stored: true, duplicate: true } });
    expect(await post(input)).toMatchObject({ status: 200, body: { duplicate: true } });
    const rows = await db.query<{ task_id: string }>("SELECT task_id FROM ce_tasks WHERE task_type = 'session_recovery'");
    expect(rows).toHaveLength(1);
    expect(await tasks.find(rows[0].task_id)).toMatchObject({ level: "approval", phase: "assess",
      request: { event_id: input.eventId, target: { bot_id: input.botId, entity_id: input.entityId, env: "prod", engine: "TE" } } });
    await vi.waitFor(() => expect(agent.start).toHaveBeenCalledTimes(1));
    expect(upload).toHaveBeenCalled();
    expect((await post({ ...input, businessDiagnosis: "changed" })).status).toBe(409);
    expect(await db.query("SELECT task_id FROM ce_tasks WHERE task_type = 'session_recovery'")).toHaveLength(1);
  });

  it.each([
    { humanIntervention: true },
    { decision: "PASS", tcFaultLabel: null, confidence: null },
    { decision: "PASS", tcFaultLabel: null, confidence: null, humanIntervention: true },
  ])("creates one durable recovery task for eligible v4 policy labels: %j", async patch => {
    const { input, tasks, agent } = await automaticRecovery();
    const value = { ...input, ...patch };
    expect((await post(value)).status).toBe(201);
    expect((await post(value)).body.duplicate).toBe(true);
    const rows = await db.query<{ task_id: string }>("SELECT task_id FROM ce_tasks WHERE task_type = 'session_recovery'");
    expect(rows).toHaveLength(1);
    expect(await tasks.find(rows[0].task_id)).toMatchObject({
      request: { event_id: value.eventId, tc_fault_label: value.tcFaultLabel },
    });
    await vi.waitFor(() => expect(agent.start).toHaveBeenCalledTimes(1));
  });

  it.each([
    { decision: "PASS", handlerName: "COMPLETED" },
    { decision: "PASS", handlerName: "COMPLETED", humanIntervention: true },
    { decision: "PASS", handlerName: "COMPLETED", tcFaultLabel: null, confidence: null },
    { decision: "PASS", handlerName: "COMPLETED", tcFaultLabel: null, confidence: null, humanIntervention: true },
    { schemaVersion: "claw-monitoring/diagnosis-event/v3" },
  ])("stores valid ineligible reports without creating recovery: %j", async patch => {
    const { input, agent } = await automaticRecovery();
    const value = { ...input, ...patch };
    expect((await post(value)).status).toBe(201);
    expect((await post(value)).body.duplicate).toBe(true);
    expect(await db.query("SELECT task_id FROM ce_tasks WHERE task_type = 'session_recovery'")).toHaveLength(0);
    expect(agent.start).not.toHaveBeenCalled();
    const rows = await db.query("SELECT schema_version, tc_fault_label, decision FROM insight_monitoring_diagnose");
    expect(rows[0]).toMatchObject({ schema_version: value.schemaVersion, tc_fault_label: value.tcFaultLabel, decision: value.decision });
    expect((await post({ ...check, env: "prod", botId: input.botId }, "bot-checks")).status).toBe(200);
    principal.allowedTargetEnvs = ["test", "prod"];
    const { createMonitoringReferences } = await import('../../services/monitoring/target-ref.js');
    const ref = createMonitoringReferences().encode({ botId: input.botId, entityId: input.entityId, env: 'prod' }, 'test');
    const page = await call(`/monitoring/targets/${ref}/diagnoses?start=all&end=all`);
    expect(page.status).toBe(200);
    expect(page.body.items[0]).toMatchObject({ schemaVersion: value.schemaVersion, tcFaultLabel: value.tcFaultLabel, confidence: value.confidence, humanIntervention: value.humanIntervention });
  });

  it("deduplicates concurrent reports and retries after an acknowledgment is lost", async () => {
    const { input, agent } = await automaticRecovery();
    const responses = await Promise.all(Array.from({ length: 10 }, () => post(input)));
    expect(responses.every(response => response.status === 200 || response.status === 201)).toBe(true);
    expect(responses.filter(response => response.status === 201)).toHaveLength(1);
    expect((await post(input)).body.duplicate).toBe(true);
    expect(await db.query("SELECT task_id FROM ce_tasks WHERE task_type = 'session_recovery'")).toHaveLength(1);
    await vi.waitFor(() => expect(agent.start).toHaveBeenCalledTimes(1));
  });

  it("creates one durable OC v4 recovery task with normalized instance locators", async () => {
    const { input, tasks, agent } = await automaticRecovery("mock-bot-oc");
    const event = { ...input, schemaVersion: DIAGNOSIS_V4_VERSION, engine: "OC",
      runtimeIdentity: { ...runtimeIdentity, BOT_ID: input.botId, OWNER_ID: input.entityId } };
    expect((await post(event)).status).toBe(201);
    expect((await post(event)).body.duplicate).toBe(true);
    const rows = await db.query<{ task_id: string }>("SELECT task_id FROM ce_tasks WHERE task_type = 'session_recovery'");
    expect(rows).toHaveLength(1);
    const task = await tasks.find(rows[0].task_id);
    expect(task?.request.target).toEqual({ bot_id: input.botId, entity_id: input.entityId, env: "prod", engine: "OC",
      runtime_identity: { stage: "online", deviceUuid: runtimeIdentity.CLIENT_ID, version: "V16" } });
    const [stored] = await db.query("SELECT runtime_identity FROM insight_monitoring_diagnose WHERE event_id = ?", [event.eventId]);
    expect(JSON.parse(String(stored.runtime_identity))).toEqual(event.runtimeIdentity);
    expect(task?.request.target.runtime_identity).not.toHaveProperty("TOKEN");
    await vi.waitFor(() => expect(agent.start).toHaveBeenCalledTimes(1));
  });

  it("corrects online service CLIENT_ID from the persisted NAS path while retaining the stored credentials", async () => {
    const warning = vi.spyOn(console, "warn").mockImplementation(() => {});
    const { input, tasks, agent } = await automaticRecovery("mock-bot-oc");
    const deviceUuid = `DEVICE-${"b".repeat(32)}`;
    const event = { ...input, engine: "OC", sessionId: "physical-session",
      runtimeIdentity: { ...runtimeIdentity, BOT_ID: input.botId, OWNER_ID: input.entityId },
      sessionNasPath: `/nas/prod/prod_staff_different-entity_openclaw_${input.botId}_${deviceUuid}/.openclaw/agents/main/sessions/physical-session.jsonl`,
    };
    expect((await post(event)).status).toBe(201);
    expect(await post(event)).toMatchObject({ status: 200, body: { duplicate: true } });
    const rows = await db.query<{ task_id: string }>("SELECT task_id FROM ce_tasks WHERE task_type = 'session_recovery'");
    expect(rows).toHaveLength(1);
    const task = await tasks.find(rows[0].task_id);
    expect(task?.request.target.runtime_identity).toEqual({ stage: "online", version: "V16", deviceUuid });
    expect(task?.request).not.toHaveProperty("sessionNasPath");
    const [stored] = await db.query("SELECT runtime_identity, session_nas_path FROM insight_monitoring_diagnose WHERE event_id = ?", [event.eventId]);
    expect(JSON.parse(String(stored.runtime_identity))).toEqual(event.runtimeIdentity);
    expect(stored.session_nas_path).toBe(event.sessionNasPath);
    await vi.waitFor(() => expect(agent.start).toHaveBeenCalledTimes(1));
    expect(warning.mock.calls.filter(([message]) => message === "[monitoring] recovery instance corrected")).toHaveLength(2);
    // Existing task idempotency rejects a later hint that tries to switch instances.
    expect((await post({ ...event, sessionNasPath: event.sessionNasPath.replace(deviceUuid, `DEVICE-${"c".repeat(32)}`) })).status).toBe(409);
    const [replayed] = await db.query("SELECT session_nas_path FROM insight_monitoring_diagnose WHERE event_id = ?", [event.eventId]);
    expect(replayed.session_nas_path).toBe(event.sessionNasPath);
    expect(await db.query("SELECT task_id FROM ce_tasks WHERE task_type = 'session_recovery'")).toHaveLength(1);
  });

  it("acknowledges nonmembers normally and retries enabled configuration failures without losing diagnostics", async () => {
    const { input, config, agent } = await automaticRecovery();
    expect((await post({ ...input, entityId: "another-owner" })).status).toBe(201);
    expect(agent.start).not.toHaveBeenCalled();
    const lookup = vi.spyOn(config, "find").mockRejectedValue(new Error("storage unavailable"));
    expect((await post(input)).status).toBe(409);
    const next = { ...input, eventId: "another-event", diagnosisId: "another-event" };
    expect((await post(next)).status).toBe(503);
    lookup.mockRestore();
    await config.setSwitches({ botId: input.botId, entityId: '001234', env: 'prod' }, { diagnosisEnabled: true, recoveryEnabled: false, expectedVersion: 1, updatedBy: '001234' });
    expect(await post(next)).toMatchObject({ status: 200, body: { duplicate: true } });
    expect(await db.query("SELECT task_id FROM ce_tasks WHERE task_type = 'session_recovery'")).toHaveLength(0);
    expect(agent.start).not.toHaveBeenCalled();
  });
});


describe("recovery result receiver HTTP contract", () => {
  const result = { event_id: alert.eventId, task_id: "SR-http", result_version: 3,
    status: "completed", phase: "verify", waiting_reason: null, effect: "recovered", result_text: "已恢复", evidence_ids: [] };
  const report = (body: Record<string, unknown>) => post(body, "session-recovery-results");
  beforeEach(async () => {
    await db.exec("CREATE TABLE ce_tasks(task_id TEXT PRIMARY KEY, task_type TEXT, config_json TEXT)");
    await db.exec("INSERT INTO ce_tasks VALUES (?, 'session_recovery', ?)", [result.task_id, JSON.stringify({ request: { event_id: alert.eventId } })]);
  });
  it.each(["none", "performed", "unknown"])("accepts and stores intervention_status=%s over HTTP with legacy results", async intervention_status => {
    await post(alert);
    expect((await report(result)).status).toBe(200);
    const updated = { ...result, result_version: 4, intervention_status };
    expect(await report(updated)).toMatchObject({ status: 200, body: { accepted: true, duplicate: false } });
    expect(await report(updated)).toMatchObject({ status: 200, body: { duplicate: true } });
    const [row] = await db.query("SELECT self_healing_results FROM insight_monitoring_diagnose WHERE event_id = ?", [alert.eventId]);
    expect(JSON.parse(String(row.self_healing_results))).toEqual([result, updated]);
    expect((await report({ ...updated, result_version: 5, intervention_status: true })).status).toBe(422);
  });
  it("persists and acknowledges identical replay without requiring an extra token", async () => {
    await post(alert);
    expect(await report(result)).toMatchObject({ status: 200, body: { accepted: true, eventId: alert.eventId, taskId: "SR-http", resultVersion: 3, duplicate: false } });
    expect(await report(result)).toMatchObject({ status: 200, body: { duplicate: true } });
    expect(await report({ ...result, result_text: "conflict" })).toMatchObject({ status: 409, body: { error: { code: "MONITORING_RESULT_CONFLICT" } } });
    expect(await post(alert)).toMatchObject({ status: 200, body: { duplicate: true } });
  });
  it("returns actionable errors without fabricating success", async () => {
    expect(await report(result)).toMatchObject({ status: 404, body: { error: { code: "MONITORING_RESULT_TARGET_NOT_FOUND" } } });
    expect(await report({ ...result, result_version: 0 })).toMatchObject({ status: 422, body: { error: { code: "MONITORING_INVALID_RESULT" } } });
    await post(alert);
    await db.exec("UPDATE insight_monitoring_diagnose SET self_healing_results = ?", ["broken"]);
    expect(await report(result)).toMatchObject({ status: 503, body: { error: { code: "MONITORING_NOT_READY" } } });
  });
  it.each([true, false])("enforces exact 128 KiB bytes with host parser=%s", async parent => {
    await stop(); await start(parent); await post(alert);
    const base = { ...result, result_text: "" };
    const padding = 128 * 1024 - Buffer.byteLength(JSON.stringify(base));
    expect((await report({ ...base, result_text: "x".repeat(padding) })).status).toBe(200);
    expect((await report({ ...base, result_text: "x".repeat(padding + 1) })).status).toBe(413);
  });
});


it("stores the complete v3 snapshot without leaking it in ACKs, UI DTOs or rejection responses", async () => {
  await stop();
  recovery = { trigger: vi.fn().mockRejectedValue(new MonitoringError("INVALID_EVENT", "Recovery rejected; diagnostic saved")) };
  await start();
  const event = { ...unresolved, decision: "ALERT", handlerName: "NOT_COMPLETED", schemaVersion: DIAGNOSIS_V3_VERSION,
    runtimeIdentity: { ...runtimeIdentity, BOT_ID: unresolved.botId } };
  const rejected = await post(event);
  expect(rejected.status).toBe(400);
  const [stored] = await db.query("SELECT runtime_identity, entity_id FROM insight_monitoring_diagnose WHERE event_id = ?", [event.eventId]);
  expect(JSON.parse(String(stored.runtime_identity))).toEqual(event.runtimeIdentity);
  expect(stored.entity_id).toBe(event.entityId);
  expect(recovery.trigger).toHaveBeenCalledWith(expect.objectContaining({ runtimeIdentity: event.runtimeIdentity, entityId: event.entityId }), expect.any(AbortSignal));
  await stop(); recovery = undefined; await start();
  const ack = await post(event);
  expect(ack.status).toBe(200);
  expect(ack.body.duplicate).toBe(true);
  const page = await get(event.botId);
  expect(page.body.items[0]).not.toHaveProperty("runtimeIdentity");
  for (const response of [rejected, ack, page]) {
    expect(JSON.stringify(response)).not.toContain(runtimeIdentity.TOKEN);
    expect(JSON.stringify(response)).not.toContain(runtimeIdentity.CLIENT_ID);
  }
});

describe("diagnosticExt monitoring storage", () => {
  const diagnosticExt = { usage: { input_tokens: 20, output_tokens: null } };
  const cases: { id: string; valid: boolean; eventPatch: { diagnosticExt?: unknown } }[] = JSON.parse(
    readFileSync(new URL("./diagnostic-ext-cases.json", import.meta.url), "utf8"));
  it.each(cases)("checks wire case $id through storage", async ({ valid, eventPatch }) => {
    const reply = await post({ ...unresolved, ...eventPatch });
    expect(reply.status).toBe(valid ? 201 : 400);
    const rows = await db.query("SELECT diagnostic_ext_json FROM insight_monitoring_diagnose");
    expect(rows).toHaveLength(valid ? 1 : 0);
    if (valid) {
      const value = rows[0].diagnostic_ext_json;
      if (eventPatch.diagnosticExt === undefined) expect(value).toBeNull();
      else expect(JSON.parse(String(value))).toEqual(eventPatch.diagnosticExt);
    }
  });
  it.each([true, false])("keeps the first extension across mixed-version replay (newFirst=%s)", async newFirst => {
    const measured = { ...diagnosticExt, context: { input_chars: 99 } };
    const event = { ...unresolved, diagnosticExt: newFirst ? measured : diagnosticExt };
    expect((await post(event)).status).toBe(201);
    const replay = await post({ ...event, diagnosticExt: newFirst ? diagnosticExt : measured });
    expect(replay.status).toBe(200);
    expect(replay.body.duplicate).toBe(true);
    expect(replay.body).not.toHaveProperty("diagnosticExt");
    expect((await get(event.botId)).body.items[0]).not.toHaveProperty("diagnosticExt");
    const rows = await db.query("SELECT diagnostic_ext_json FROM insight_monitoring_diagnose");
    expect(rows).toHaveLength(1);
    expect(JSON.parse(String(rows[0].diagnostic_ext_json))).toEqual(event.diagnosticExt);
  });
  it("stores partial usage for UNRESOLVED and keeps the first value on replay", async () => {
    const event = { ...unresolved, diagnosticExt };
    const first = await post(event);
    expect(first.status).toBe(201);
    expect(first.body).not.toHaveProperty("diagnosticExt");
    expect((await post({ ...unresolved, diagnosticExt: { usage: { input_tokens: 0, output_tokens: 0 } } })).body)
      .toMatchObject({ accepted: true, duplicate: true });
    const rows = await db.query("SELECT diagnostic_ext_json FROM insight_monitoring_diagnose WHERE event_id = ?", [event.eventId]);
    expect(rows).toHaveLength(1);
    expect(JSON.parse(String(rows[0].diagnostic_ext_json))).toEqual(diagnosticExt);
    expect((await get(event.botId)).body.items[0]).not.toHaveProperty("diagnosticExt");
    expect((await post({ ...event, systemDiagnosis: "changed diagnosis" })).status).toBe(409);
  });
  it("keeps SQL NULL when an old event is replayed with measured context", async () => {
    expect((await post(unresolved)).status).toBe(201);
    const replay = await post({ ...unresolved, diagnosticExt: { ...diagnosticExt, context: { input_chars: 99 } } });
    expect(replay.status).toBe(200);
    expect(replay.body.duplicate).toBe(true);
    expect((await db.query("SELECT diagnostic_ext_json FROM insight_monitoring_diagnose"))[0].diagnostic_ext_json)
      .toBeNull();
  });
  it("upgrades an existing local table without changing existing diagnoses", async () => {
    expect((await post(unresolved)).status).toBe(201);
    await db.exec("ALTER TABLE insight_monitoring_diagnose DROP COLUMN diagnostic_ext_json");
    await initializeMonitoringSqlite(db);
    const rows = await db.query("SELECT event_id, diagnostic_ext_json FROM insight_monitoring_diagnose");
    expect(rows).toEqual([{ event_id: unresolved.eventId, diagnostic_ext_json: null }]);
  });
  it.each([null, { ...diagnosticExt, context: [] }, { ...diagnosticExt, context: { input_chars: [] } },
    { usage: { input_tokens: -1, output_tokens: 2 } }, { usage: { input_tokens: 2 } },
    { usage: { input_tokens: 2, output_tokens: 3, total_tokens: 5 } }])("rejects invalid usage (%j)", async value => {
    expect((await post({ ...unresolved, diagnosticExt: value })).status).toBe(400);
    expect((await db.query("SELECT COUNT(*) AS n FROM insight_monitoring_diagnose"))[0].n).toBe(0);
  });
});

describe("sessionNasPath monitoring storage and trigger boundary", () => {
  const path = "/nas/instance-b/.openclaw/agents/main/sessions/original.jsonl";
  const event = { ...unresolved, schemaVersion: DIAGNOSIS_V4_VERSION, runtimeIdentity,
    handlerName: null, sessionNasPath: path };
  it("persists before triggering, retries original metadata after 503 and omits it from ACK/pages", async () => {
    await stop();
    const trigger = vi.fn(async (input) => {
      expect(input.sessionNasPath).toBe(path);
      expect(input.runtimeIdentity).toEqual(runtimeIdentity);
      const [row] = await db.query("SELECT session_nas_path FROM insight_monitoring_diagnose WHERE event_id = ?", [input.eventId]);
      expect(row.session_nas_path).toBe(path);
      if (trigger.mock.calls.length === 1) throw new MonitoringError("NOT_READY", "temporary");
    });
    recovery = { trigger }; await start();
    expect((await post(event)).status).toBe(503);
    const retry = await post(event);
    expect(retry.status).toBe(200);
    expect(retry.body).toMatchObject({ accepted: true, stored: true, duplicate: true });
    expect(retry.body).not.toHaveProperty("sessionNasPath");
    expect(trigger).toHaveBeenCalledTimes(2);
    expect(trigger.mock.calls[0][0]).toEqual(trigger.mock.calls[1][0]);
    const page = await get(event.botId);
    expect(page.status).toBe(200);
    expect(page.body.items[0]).not.toHaveProperty("sessionNasPath");
    expect(JSON.stringify(page.body)).not.toContain(path);
    expect((await db.query("SELECT COUNT(*) AS n FROM insight_monitoring_diagnose"))[0].n).toBe(1);
  });
  it("returns 201 then 200 without changing the ACK schema", async () => {
    const first = await post(event), duplicate = await post(event);
    expect(first.status).toBe(201); expect(duplicate.status).toBe(200);
    expect(first.body).toEqual({ ...duplicate.body, duplicate: false });
    expect(first.body).not.toHaveProperty("sessionNasPath");
  });
  it.each([null, undefined])("persists absent/null as SQL NULL and keeps the original trigger behavior (%j)", async value => {
    await stop(); const trigger = vi.fn().mockResolvedValue(undefined); recovery = { trigger }; await start();
    expect((await post({ ...event, sessionNasPath: value })).status).toBe(201);
    expect((await db.query("SELECT session_nas_path FROM insight_monitoring_diagnose"))[0].session_nas_path).toBeNull();
    expect(trigger).toHaveBeenCalledTimes(1);
    expect(trigger.mock.calls[0][0]).not.toHaveProperty("sessionNasPath");
  });
  it.each([42, {}, "", "relative/file", "/a\\b", "/a/./b", "/a/../b", "/a\n", "/a\u0000", "/a\u007f", "/a\u0085", "/a\u009f", "/a\ud800", "/" + "😀".repeat(4096)])(
    "rejects invalid metadata without writes or trigger (%j)", async value => {
      await stop(); const trigger = vi.fn(); recovery = { trigger }; await start();
      const result = await post({ ...event, sessionNasPath: value });
      expect(result.status).toBe(typeof value === "string" && [...value].length > 4096 ? 413 : 400);
      expect(trigger).not.toHaveBeenCalled();
      expect((await db.query("SELECT COUNT(*) AS n FROM insight_monitoring_diagnose"))[0].n).toBe(0);
    });
  it("does not trigger or acknowledge storage when the new column is missing", async () => {
    await stop(); const trigger = vi.fn(); recovery = { trigger }; await start();
    await db.exec("ALTER TABLE insight_monitoring_diagnose RENAME COLUMN session_nas_path TO missing_nas_path");
    expect((await post(event)).status).toBe(503);
    expect(trigger).not.toHaveBeenCalled();
  });
});
