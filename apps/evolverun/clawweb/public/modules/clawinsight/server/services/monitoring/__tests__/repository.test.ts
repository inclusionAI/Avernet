import { beforeEach, afterEach, describe, expect, it, vi } from "vitest";
import { readFileSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import { mysqlDialect, zdasDialect } from "@avernet/clawweb-shared/server/db/dialect";
import { initializeMonitoringSqlite, renderMonitoringDdl } from "../schema.js";
import { MonitoringRepository } from "../../../repositories/monitoring-repository.js";
import { parseDiagnosis, parseQuery, parseCheck } from "../validation.js";
import { resolved, testTarget } from "./identity-fixtures.js";
import { database } from "./test-database.js";
import { DIAGNOSIS_V3_VERSION } from "../contracts.js";
import { runtimeIdentity } from "./runtime-identity-fixture.js";
import type { RecoveryRequest } from "../../repair/session-recovery/contracts.js";
const fixture = (name: string) =>
  JSON.parse(
    readFileSync(
      join(process.cwd(), "server/fixtures/monitoring", `${name}.json`),
      "utf8",
    ),
  );
const alert = fixture("alert"), pass = fixture("pass"), unresolved = fixture("unresolved");
const now = Date.parse("2026-09-10T09:00:00Z");
let db: IDatabase, repo: MonitoringRepository, dir: string;
beforeEach(async () => {
  dir = mkdtempSync(join(tmpdir(), "monitoring-repository-")); db = database(join(dir, "db.sqlite3"));
  await initializeMonitoringSqlite(db);
  repo = new MonitoringRepository(db);
}, 30000);
afterEach(async () => { await db?.close(); if (dir) rmSync(dir, { recursive: true, force: true }); vi.restoreAllMocks(); });
const insert = (event = alert) => repo.insertDiagnosis(resolved(parseDiagnosis(event, event.eventId)), now);
const list = (query = {}, bot = "mock-bot-te") => repo.listDiagnoses(testTarget(bot), parseQuery(query));
describe("monitoring real SQL persistence (no HTTP listener)", () => {
  it("projects the diagnosis only when the event belongs to the same recovery Bot and session", async () => {
    const event = { ...alert, env: "prod", sessionKey: "agent:main:example" };
    const wire = parseDiagnosis(event, event.eventId);
    await repo.insertDiagnosis({ wire, target: { botId: event.botId, entityId: event.entityId, env: event.env } }, now);
    const request: RecoveryRequest = { event_id: event.eventId, delivery_key: "delivery", diagnosis: "", tc_fault_label: null,
      session_key: event.sessionKey, target: { bot_id: event.botId, entity_id: event.entityId, env: "prod", engine: "TE" } };
    const projection = await repo.diagnosisForRecovery(request);
    expect(projection).toMatchObject({ diagnosisId: event.eventId, businessDiagnosis: event.businessDiagnosis, systemDiagnosis: event.systemDiagnosis });
    expect(projection).not.toHaveProperty("runtimeIdentity");
    expect(await repo.diagnosisForRecovery({ ...request, session_key: "agent:main:different" })).toBeNull();
    expect(await repo.diagnosisForRecovery({ ...request, target: { ...request.target, entity_id: "different" } })).toBeNull();
  });
  it("filters before pagination and derives choices independently of selected filters", async () => {
    for (let i = 0; i < 25; i++) await insert({ ...alert, eventId: `filter-${i}`, diagnosisId: `filter-${i}`, businessProblemCategory: "外部服务异常", businessProblemSubtype: i % 2 ? "请求超时" : "数据获取失败" });
    await insert({ ...alert, eventId: "other", diagnosisId: "other", businessProblemCategory: "任务执行异常", businessProblemSubtype: "执行路径缺失" });
    await insert({ ...pass, businessProblemCategory: null, businessProblemSubtype: null });
    const filtered = await list({ businessProblemCategory: "外部服务异常", businessProblemSubtype: "数据获取失败", pageSize: "10", page: "2" });
    expect(filtered).toMatchObject({ total: 13, totalPages: 2, counts: { all: 13, alert: 13, pass: 0 } });
    expect(filtered.items).toHaveLength(3);
    expect(filtered.items.every(row => row.businessProblemSubtype === "数据获取失败")).toBe(true);
    expect(filtered.problemTypes).toHaveLength(2);
    expect(filtered.problemTypes).toContainEqual({ category: "任务执行异常", subtypes: ["执行路径缺失"] });
    const empty = await list({ businessProblemCategory: "' OR 1=1 --" });
    expect(empty.total).toBe(0);
    expect(empty.problemTypes).toHaveLength(2);
    expect((await list({ startDate: "2030-01-01" })).problemTypes).toEqual([]);
    expect((await list({}, "another-bot")).problemTypes).toEqual([]);
  });
  it("initializes only module tables, is repeatable and preserves existing records", async () => {
    await insert();
    await initializeMonitoringSqlite(db);
    expect((await list()).total).toBe(1);
    const tables = await db.query<{ name: string }>("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name");
    expect(tables.map(row => row.name)).toEqual(["insight_monitoring_bot_check", "insight_monitoring_diagnose"]);
  });
  it("adds the latest-effect column to existing local tables without inventing historical effects", async () => {
    await insert();
    await db.exec("ALTER TABLE insight_monitoring_diagnose DROP COLUMN latest_recovery_effect");
    await initializeMonitoringSqlite(db);
    await initializeMonitoringSqlite(db);
    expect((await db.query("SELECT latest_recovery_effect FROM insight_monitoring_diagnose"))[0].latest_recovery_effect).toBeNull();
    expect((await list()).total).toBe(1);
  });
  it("requires the latest-effect column before accepting results", async () => {
    await db.exec("ALTER TABLE insight_monitoring_diagnose DROP COLUMN latest_recovery_effect");
    await expect(insert()).rejects.toMatchObject({ code: "NOT_READY" });
  });
  it("refuses local initialization on a managed database without executing DDL", async () => {
    const exec = vi.fn();
    await expect(initializeMonitoringSqlite({ dbType: "zdas", exec } as unknown as IDatabase)).rejects.toThrow("requires SQLite");
    expect(exec).not.toHaveBeenCalled();
  });
  it("stores all three decisions and intervention, isolates bots and survives reopen", async () => {
    for (const event of [alert, pass, unresolved]) expect(await insert(event)).toBe(true);
    expect(await list()).toMatchObject({ total: 2, counts: { all: 2, alert: 1, pass: 1, unresolved: 0 } });
    expect((await list()).items.map(x => x.humanIntervention)).toEqual([false, true]);
    expect((await list({}, "mock-bot-oc")).items[0].occurredAt).toBeNull();
    await db.close(); db = database(join(dir, "db.sqlite3")); repo = new MonitoringRepository(db);
    expect((await list()).total).toBe(2);
  });
  it("discovers persisted checks and diagnoses across connections without caching the roster", async () => {
    expect(await repo.listTargets()).toEqual([]);
    await insert({ ...alert, botId: "diagnosis-only" });
    const check = parseCheck({ schemaVersion: "claw-monitoring/bot-check/v2", entityId: "001234", env: "test", botId: "check-only", engine: "OC",
      checkedAt: new Date(now).toISOString(), lastSuccessfulCheckAt: null, status: "HEALTHY" }, now);
    await repo.applyCheck(resolved(check), now);
    const otherDb = database(join(dir, "db.sqlite3"));
    try {
      const other = new MonitoringRepository(otherDb);
      expect(await other.listTargets()).toEqual([testTarget("check-only"), testTarget("diagnosis-only")]);
      // The second connection writes both a duplicate identity and new case-sensitive identities.
      await other.applyCheck(resolved({ ...check, botId: "diagnosis-only" }), now);
      for (const botId of ["Case", "case"]) await other.applyCheck(resolved({ ...check, botId }), now);
      const expected = ["Case", "case", "check-only", "diagnosis-only"].map(testTarget);
      expect(await repo.listTargets()).toEqual(expected);
      expect(await other.listTargets()).toEqual(expected);
    } finally { await otherDb.close(); }
  });
  it("deduplicates concurrent writes, normalizes timezones and rejects conflicts", async () => {
    const results = await Promise.all(Array.from({ length: 20 }, () => insert()));
    expect(results.filter(Boolean)).toHaveLength(1);
    expect(await insert({ ...alert, diagnosedAt: "2026-09-09T17:00:18+08:00" })).toBe(false);
    await expect(insert({ ...alert, businessDiagnosis: "changed" })).rejects.toMatchObject({ code: "EVENT_CONFLICT" });
    expect((await list()).total).toBe(1);
  });
  it("preserves case-sensitive IDs, 255 codepoint locators and confidence", async () => {
    for (const id of ["Case", "case"]) await insert({ ...alert, eventId: id, diagnosisId: id, confidence: 0.12345678901234568, traceId: "中".repeat(255) });
    expect((await list()).items.map(x => x.diagnosisId)).toEqual(["case", "Case"]);
    expect((await list()).items[0].confidence).toBe(0.12345678901234568);
  });
  it("paginates with unfiltered counts and keeps counts on empty pages", async () => {
    for (let i = 0; i < 25; i++) await insert({ ...(i % 2 ? pass : alert), eventId: `d-${i}`, diagnosisId: `d-${i}` });
    expect(await list({ page: "3" })).toMatchObject({ total: 25, totalPages: 3 });
    expect((await list({ page: "3" })).items).toHaveLength(5);
    expect(await list({ decision: "ALERT", page: "99" })).toMatchObject({ total: 13, items: [], counts: { all: 25, pass: 12 } });
  });
  it("serves pages beyond five with stable ordering and honest out-of-range metadata", async () => {
    for (let i = 0; i < 125; i++) {
      const eventId = `page-${String(i).padStart(3, "0")}`;
      await insert({ ...alert, eventId, diagnosisId: eventId });
    }
    const sixth = await list({ page: "6", pageSize: "20" });
    expect(sixth).toMatchObject({ page: 6, pageSize: 20, total: 125, totalPages: 7 });
    expect(sixth.items).toHaveLength(20);
    expect(sixth.items[0].diagnosisId).toBe("page-024");
    expect((await list({ page: "7", pageSize: "20" })).items).toHaveLength(5);
    expect(await list({ page: "2147483647", pageSize: "50" })).toMatchObject({ page: 2147483647, total: 125, totalPages: 3, items: [] });
  });
  it("uses Beijing bounds and nulls-last ordering", async () => {
    for (const [i, time] of [null, "2026-09-08T15:59:59.999Z", "2026-09-08T16:00:00Z", "2026-09-09T15:59:59.999Z", "2026-09-09T16:00:00Z"].entries()) await insert({ ...alert, eventId: `t-${i}`, diagnosisId: `t-${i}`, occurredAt: time });
    expect((await list()).items.at(-1)?.occurredAt).toBeNull();
    expect((await list({ startDate: "2026-09-09", endDate: "2026-09-09" })).total).toBe(2);
  });
  it.each(['sessionId', 'sessionKey', 'traceId'])('searches literal %s across all dates without confusing history with filtered totals', async field => {
    await insert({ ...alert, [field]: 'lookup_%_sample' }); await insert(pass);
    expect((await list({ keyword: 'lookup_%_' })).items.map(row => row.diagnosisId)).toEqual([alert.eventId]);
    expect((await list({ keyword: 'absent' })).total).toBe(0);
    expect(await repo.hasDiagnosisHistory(testTarget(alert.botId))).toBe(true);
    expect(await repo.hasDiagnosisHistory({ ...testTarget(alert.botId), entityId: 'other' })).toBe(false);
  });
  it("escapes literal search metacharacters", async () => {
    await insert({ ...alert, sessionKey: "AbC%_\\!中文" }); await insert(pass);
    for (const keyword of ["abc", "%", "_", "\\", "!", "中文"]) expect((await list({ keyword })).total).toBe(1);
    expect((await list({ keyword: "%' OR 1=1 --" })).total).toBe(0);
  });
  it("keeps the newest concurrent BotCheck and rejects equal-time conflict", async () => {
    const checks = Array.from({ length: 20 }, (_, i) => parseCheck({ schemaVersion: "claw-monitoring/bot-check/v2", entityId: "001234", env: "test", botId: "mock-bot-te", engine: "TE", checkedAt: new Date(now - i * 1000).toISOString(), lastSuccessfulCheckAt: null, status: "HEALTHY" }, now));
    await Promise.all(checks.map(c => repo.applyCheck(resolved(c), now)));
    expect((await repo.readStatus(testTarget("mock-bot-te"))).check?.checkedAt).toBe(checks[0].checkedAt);
    expect(await repo.applyCheck(resolved(checks[0]), now)).toBe(false);
    await expect(repo.applyCheck(resolved({ ...checks[0], status: "ERROR" }), now)).rejects.toMatchObject({ code: "CHECK_CONFLICT" });
  });
  it("fails closed on noop/missing indexes/write failure and recovers", async () => {
    await expect(new MonitoringRepository({ ...db, dbType: "noop" } as IDatabase).readStatus(testTarget("x"))).rejects.toMatchObject({ code: "NOT_READY" });
    await db.exec("DROP INDEX idx_monitor_diag_target_time");
    await expect(insert()).rejects.toMatchObject({ code: "NOT_READY" });
    await db.exec("CREATE INDEX idx_monitor_diag_target_time ON insight_monitoring_diagnose(bot_id, entity_id, env, occurred_at_ms, event_id)");
    expect(await insert()).toBe(true);
    const exec = vi.spyOn(db, "exec").mockRejectedValue(new Error("write unavailable"));
    await expect(insert(pass)).rejects.toMatchObject({ code: "NOT_READY" }); exec.mockRestore();
    await db.exec("DROP TABLE insight_monitoring_diagnose");
    await expect(list()).rejects.toMatchObject({ code: "NOT_READY" });
  });
  it.each(['bot_id', 'bot_id, entity_id', 'bot_id, env'])('rejects a stricter UNIQUE (%s) without executing migrations', async columns => {
    await db.exec(`CREATE UNIQUE INDEX unintended_identity ON insight_monitoring_bot_check (${columns})`);
    const exec = vi.spyOn(db, 'exec');
    await expect(repo.readStatus(testTarget('default'))).rejects.toMatchObject({ code: 'NOT_READY' });
    expect(exec).not.toHaveBeenCalled();
  });
  it('requires the full ordered target/time index and entity column, never recreating them', async () => {
    await db.exec('DROP INDEX idx_monitor_diag_target_time');
    await db.exec('CREATE INDEX idx_monitor_diag_target_time ON insight_monitoring_diagnose(bot_id, env, entity_id, occurred_at_ms, event_id)');
    const exec = vi.spyOn(db, 'exec');
    await expect(repo.readStatus(testTarget('default'))).rejects.toMatchObject({ code: 'NOT_READY' });
    expect(exec).not.toHaveBeenCalled(); exec.mockRestore();
    await db.exec('DROP INDEX idx_monitor_diag_target_time');
    await db.exec('CREATE INDEX idx_monitor_diag_target_time ON insight_monitoring_diagnose(bot_id, entity_id, env, occurred_at_ms, event_id)');
    await db.exec('ALTER TABLE insight_monitoring_bot_check RENAME COLUMN entity_id TO missing_entity');
    await expect(repo.readStatus(testTarget('default'))).rejects.toMatchObject({ code: 'NOT_READY' });
  });
  it.each([mysqlDialect, zdasDialect])("renders reviewed monitoring types without changing legacy VARCHAR policy ($name)", dialect => {
    const sql = renderMonitoringDdl(dialect).join("\n");
    expect(sql).toContain("VARCHAR(255)"); expect(sql).toContain("CHARACTER SET latin1 COLLATE latin1_bin");
    expect(sql).toContain("utf8mb4"); expect(sql).toContain("AUTO_INCREMENT");
    expect(sql).toContain("session_nas_path TEXT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin DEFAULT NULL");
    expect(sql).toContain("(bot_id, entity_id, env, decision, occurred_at_ms, event_id)");
    expect(sql).not.toContain("unixepoch"); expect(sql).not.toContain("VARCHAR(190)");
    expect(dialect.renderDdl("CREATE TABLE IF NOT EXISTS legacy (name VARCHAR(255))")).toContain("VARCHAR(190)");
  });
});


describe("runtime identity persistence boundary", () => {
  it("stores JSON once, tolerates key order replay and omits secrets from page DTOs", async () => {
    const event = { ...alert, schemaVersion: DIAGNOSIS_V3_VERSION, runtimeIdentity };
    expect(await insert(event)).toBe(true);
    const [row] = await db.query("SELECT runtime_identity FROM insight_monitoring_diagnose WHERE event_id = ?", [event.eventId]);
    expect(typeof row.runtime_identity).toBe("string");
    expect(JSON.parse(String(row.runtime_identity))).toEqual(runtimeIdentity);
    await db.close(); db = database(join(dir, "db.sqlite3")); repo = new MonitoringRepository(db);
    expect(await insert({ ...event, runtimeIdentity: Object.fromEntries(Object.entries(runtimeIdentity).reverse()) })).toBe(false);
    await expect(insert({ ...event, runtimeIdentity: { ...runtimeIdentity, VERSION: "V17" } })).rejects.toMatchObject({ code: "EVENT_CONFLICT" });
    const page = await list();
    expect(page.items[0]).not.toHaveProperty("runtimeIdentity");
    expect(JSON.stringify(page)).not.toContain(runtimeIdentity.TOKEN);
    expect(JSON.stringify(page)).not.toContain(runtimeIdentity.CLIENT_ID);
  });
  it("stores SQL NULL for explicit null and old v2, and reads historical v1 as v2", async () => {
    await insert(alert);
    await insert({ ...pass, schemaVersion: DIAGNOSIS_V3_VERSION, runtimeIdentity: null });
    expect((await db.query("SELECT runtime_identity FROM insight_monitoring_diagnose")).every(row => row.runtime_identity === null)).toBe(true);
    await db.exec("UPDATE insight_monitoring_diagnose SET schema_version = ? WHERE event_id = ?", ["claw-monitoring/diagnosis-event/v1", alert.eventId]);
    expect((await list()).items).toHaveLength(2);
  });
  it("fails safely on corrupt stored JSON without returning credential text", async () => {
    await insert({ ...alert, schemaVersion: DIAGNOSIS_V3_VERSION, runtimeIdentity });
    await db.exec("UPDATE insight_monitoring_diagnose SET runtime_identity = ?", ["corrupt-" + runtimeIdentity.TOKEN]);
    await expect(list()).rejects.toMatchObject({ code: "NOT_READY" });
    await expect(list()).rejects.not.toThrow(runtimeIdentity.TOKEN);
  });
  it("requires the already-provisioned runtime column without trying to migrate it", async () => {
    await db.exec("ALTER TABLE insight_monitoring_diagnose RENAME COLUMN runtime_identity TO missing_identity");
    const exec = vi.spyOn(db, "exec");
    await expect(insert()).rejects.toMatchObject({ code: "NOT_READY" });
    expect(exec).not.toHaveBeenCalled();
  });
});

describe("session NAS metadata persistence", () => {
  const path = "/nas/实例 B/.openclaw/agents/main/sessions/原文😀.jsonl";
  it("stores the original string and credentials atomically, survives reopen and stays private", async () => {
    const event = { ...unresolved, schemaVersion: "claw-monitoring/diagnosis-event/v4", runtimeIdentity,
      handlerName: null, sessionNasPath: path };
    expect(await insert(event)).toBe(true);
    const [row] = await db.query("SELECT session_nas_path, runtime_identity FROM insight_monitoring_diagnose WHERE event_id = ?", [event.eventId]);
    expect(row.session_nas_path).toBe(path);
    expect(JSON.parse(String(row.runtime_identity))).toEqual(runtimeIdentity);
    await db.close(); db = database(join(dir, "db.sqlite3")); repo = new MonitoringRepository(db);
    expect(await insert(event)).toBe(false); // Exercises row-to-event with a stored path.
    const page = await list({}, "mock-bot-oc");
    expect(page.items[0]).not.toHaveProperty("sessionNasPath");
    expect(JSON.stringify(page)).not.toContain(path);
    await expect(insert({ ...event, systemDiagnosis: "changed" })).rejects.toMatchObject({ code: "EVENT_CONFLICT" });
    await expect(insert({ ...event, runtimeIdentity: { ...runtimeIdentity, CLIENT_ID: "changed" } })).rejects.toMatchObject({ code: "EVENT_CONFLICT" });
  });
  it.each([undefined, null, path])("never updates first-write metadata (%j), without adding a new conflict rule", async first => {
    const event = { ...alert, sessionNasPath: first };
    expect(await insert(event)).toBe(true);
    for (const value of [undefined, null, path, "/nas/another.jsonl"]) expect(await insert({ ...event, sessionNasPath: value })).toBe(false);
    expect((await db.query("SELECT session_nas_path FROM insight_monitoring_diagnose"))[0].session_nas_path).toBe(first ?? null);
  });
  it("retains all 4096 Unicode codepoints, including supplementary characters", async () => {
    const sessionNasPath = "/" + "😀".repeat(4095);
    expect(await insert({ ...alert, sessionNasPath })).toBe(true);
    expect((await db.query("SELECT session_nas_path FROM insight_monitoring_diagnose"))[0].session_nas_path).toBe(sessionNasPath);
    expect(await insert({ ...alert, sessionNasPath })).toBe(false);
  });
  it("requires the externally provisioned nullable TEXT column without executing DDL", async () => {
    await db.exec("ALTER TABLE insight_monitoring_diagnose RENAME COLUMN session_nas_path TO missing_nas_path");
    const exec = vi.spyOn(db, "exec");
    await expect(insert({ ...alert, sessionNasPath: path })).rejects.toMatchObject({ code: "NOT_READY" });
    expect(exec).not.toHaveBeenCalled();
  });
  it("propagates a path-column write failure without leaving a half-written diagnosis", async () => {
    await db.exec("CREATE TRIGGER fail_nas BEFORE INSERT ON insight_monitoring_diagnose WHEN NEW.session_nas_path IS NOT NULL BEGIN SELECT RAISE(ABORT, 'injected'); END");
    await expect(insert({ ...alert, sessionNasPath: path })).rejects.toMatchObject({ code: "NOT_READY" });
    expect((await db.query("SELECT COUNT(*) AS n FROM insight_monitoring_diagnose"))[0].n).toBe(0);
  });
  it("does not turn corrupt non-string SQL metadata into a path", async () => {
    await insert({ ...alert, sessionNasPath: path });
    await db.exec("UPDATE insight_monitoring_diagnose SET session_nas_path = ?", [Buffer.from("/nas/corrupt")]);
    await expect(list()).rejects.toMatchObject({ code: "NOT_READY" });
  });
});
