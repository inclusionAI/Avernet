import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { readFileSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import type { RecoveryTaskState } from "../../repair/session-recovery/task-contracts.js";
import { recoveryTaskResult } from "../../repair/session-recovery/task-state.js";
import { parseRecoveryResult } from "../recovery-result-validation.js";
import { MonitoringRepository } from "../../../repositories/monitoring-repository.js";
import { appendRecoveryResult } from "../../../repositories/monitoring-recovery-results.js";
import { initializeMonitoringSqlite } from "../schema.js";
import { parseDiagnosis } from "../validation.js";
import { resolved } from "./identity-fixtures.js";
import { database } from "./test-database.js";

const event = JSON.parse(readFileSync(join(process.cwd(), "server/fixtures/monitoring/alert.json"), "utf8"));
const result = { event_id: event.eventId, task_id: "SR-test", result_version: 3,
  status: "waiting_effect" as const, phase: "observe" as const, waiting_reason: "effect" as const,
  effect: "unknown" as const, result_text: "等待效果", evidence_ids: [] };
let db: IDatabase, repo: MonitoringRepository, dir: string;
beforeEach(async () => {
  dir = mkdtempSync(join(tmpdir(), "monitoring-recovery-")); db = database(join(dir, "db.sqlite3"));
  await initializeMonitoringSqlite(db); repo = new MonitoringRepository(db);
  await db.exec("CREATE TABLE ce_tasks(task_id TEXT PRIMARY KEY, task_type TEXT, config_json TEXT)");
  for (const id of ["SR-test", "SR-other", "SR-another", "sr-test", "SR-generated"]) {
    await db.exec("INSERT INTO ce_tasks VALUES (?, 'session_recovery', ?)", [id, JSON.stringify({ request: { event_id: event.eventId } })]);
  }
  await repo.insertDiagnosis(resolved(parseDiagnosis(event, event.eventId)), 123);
});
afterEach(async () => { vi.restoreAllMocks(); await db?.close(); if (dir) rmSync(dir, { recursive: true, force: true }); });
const read = async () => (await db.query("SELECT * FROM insight_monitoring_diagnose WHERE event_id = ?", [event.eventId]))[0];
const history = async () => JSON.parse(String((await read()).self_healing_results));

describe("recovery callback durable append contract", () => {
  it("rejects a different task type or event before changing recovery history or effect", async () => {
    await repo.appendRecoveryResult(result);
    const before = await read();
    await db.exec("INSERT INTO ce_tasks VALUES (?, 'runtime_repair', ?)", ["same-event", JSON.stringify({ request: { event_id: event.eventId } })]);
    await db.exec("INSERT INTO ce_tasks VALUES (?, 'session_recovery', ?)", ["different-event", JSON.stringify({ request: { event_id: "different" } })]);
    for (const task_id of ["same-event", "different-event", "missing"]) {
      await expect(repo.appendRecoveryResult({ ...result, task_id, effect: "recovered" }))
        .rejects.toMatchObject({ code: "RESULT_TARGET_NOT_FOUND" });
    }
    expect(await read()).toEqual(before);
  });
  it("appends JSON objects without changing original diagnosis or its idempotency", async () => {
    const before = await read();
    expect(await repo.appendRecoveryResult(result)).toBe(true);
    expect(await history()).toEqual([result]);
    const after = await read();
    for (const key of Object.keys(before).filter(k => !["self_healing_results", "latest_recovery_effect", "gmt_modified"].includes(k))) expect(after[key]).toEqual(before[key]);
    expect(await repo.insertDiagnosis(resolved(parseDiagnosis(event, event.eventId)), 999)).toBe(false);
    expect(await history()).toEqual([result]);
  });
  it("deduplicates reordered object keys; conflicts never overwrite", async () => {
    await repo.appendRecoveryResult(result);
    expect(await repo.appendRecoveryResult(Object.fromEntries(Object.entries(result).reverse()) as typeof result)).toBe(false);
    await expect(repo.appendRecoveryResult({ ...result, result_text: "不同结果" })).rejects.toMatchObject({ code: "RESULT_CONFLICT" });
    expect(await history()).toHaveLength(1);
  });
  it("preserves out-of-order versions and multiple tasks across concurrent connections", async () => {
    const otherDb = database(join(dir, "db.sqlite3"));
    try {
      const other = new MonitoringRepository(otherDb);
      await Promise.all([repo.appendRecoveryResult(result), other.appendRecoveryResult({ ...result, result_version: 5, effect: "recovered" })]);
      expect((await read()).latest_recovery_effect).toBe("recovered");
      await other.appendRecoveryResult({ ...result, result_version: 1 });
      expect((await read()).latest_recovery_effect).toBe("recovered");
      await repo.appendRecoveryResult({ ...result, task_id: "SR-another" });
      expect((await read()).latest_recovery_effect).toBe("unknown");
      const rows = await history();
      expect(rows).toHaveLength(4);
      expect(rows.map((r: typeof result) => `${r.task_id}:${r.result_version}`).sort()).toEqual(["SR-another:3", "SR-test:1", "SR-test:3", "SR-test:5"]);
    } finally { await otherDb.close(); }
  });
  it("keeps one diagnosis effect across tasks without comparing their version numbers", async () => {
    await repo.appendRecoveryResult({ ...result, result_version: 12, effect: "recovered" });
    await repo.appendRecoveryResult({ ...result, task_id: "SR-other", result_version: 1, effect: "not_recovered" });
    expect((await read()).latest_recovery_effect).toBe("not_recovered");
    await repo.appendRecoveryResult({ ...result, result_version: 2, effect: "unknown" });
    expect((await read()).latest_recovery_effect).toBe("not_recovered");
    expect(await repo.appendRecoveryResult({ ...result, result_version: 12, effect: "recovered" })).toBe(false);
    expect((await read()).latest_recovery_effect).toBe("not_recovered");
    await repo.appendRecoveryResult({ ...result, result_version: 13, effect: "not_intervened" });
    expect((await read()).latest_recovery_effect).toBe("not_intervened");
    await repo.appendRecoveryResult({ ...result, task_id: "sr-test", result_version: 1, effect: "recovered" });
    expect((await read()).latest_recovery_effect).toBe("recovered");
    expect(await history()).toHaveLength(5);
  });
  it("does not fabricate a diagnosis when event_id is missing", async () => {
    await expect(repo.appendRecoveryResult({ ...result, event_id: "missing" })).rejects.toMatchObject({ code: "RESULT_TARGET_NOT_FOUND" });
    expect(await read()).toMatchObject({ self_healing_results: null, latest_recovery_effect: null });
  });
  it.each(['not-json', '{}', '["json-string"]', '[{}]'])("preserves corrupt stored history: %s", async text => {
    await db.exec("UPDATE insight_monitoring_diagnose SET self_healing_results = ?", [text]);
    await expect(repo.appendRecoveryResult(result)).rejects.toMatchObject({ code: "NOT_READY" });
    expect((await read()).self_healing_results).toBe(text);
  });
  it("propagates write failures and bounded CAS exhaustion, never false success", async () => {
    const exec = vi.spyOn(db, "exec").mockRejectedValueOnce(new Error("write failed"));
    await expect(repo.appendRecoveryResult(result)).rejects.toMatchObject({ code: "NOT_READY" });
    exec.mockResolvedValue({ affectedRows: 0 });
    await expect(repo.appendRecoveryResult(result)).rejects.toMatchObject({ code: "NOT_READY" });
    expect(exec).toHaveBeenCalledTimes(9);
    expect(await read()).toMatchObject({ self_healing_results: null, latest_recovery_effect: null });
  });
  it("uses binary comparison for non-null MySQL history and parameterized event ids", async () => {
    const old = JSON.stringify([{ ...result, result_version: 1 }]);
    const query = vi.fn().mockResolvedValue([{ self_healing_results: old }]);
    const exec = vi.fn().mockResolvedValue({ affectedRows: 1 });
    await appendRecoveryResult({ dbType: "mysql", query, exec } as unknown as IDatabase, result);
    expect(exec.mock.calls[0][0]).toContain("CAST(self_healing_results AS BINARY) = CAST(? AS BINARY)");
    expect(exec.mock.calls[0][1]).toEqual([JSON.stringify([{ ...result, result_version: 1 }, result]), result.effect, result.event_id, old]);
  });
});

describe("existing sender/receiver compatibility", () => {
  it.each(["none", "performed", "unknown"] as const)("preserves intervention_status=%s alongside legacy history", async intervention_status => {
    await repo.appendRecoveryResult(result);
    const input = { ...result, result_version: 4, intervention_status };
    expect(parseRecoveryResult(input)).toEqual(input);
    expect(await repo.appendRecoveryResult(input)).toBe(true);
    expect(await history()).toEqual([result, input]);
    expect(await repo.appendRecoveryResult(result)).toBe(false);
    expect(await repo.appendRecoveryResult(input)).toBe(false);
    await expect(repo.appendRecoveryResult({ ...input, intervention_status: intervention_status === "none" ? "unknown" : "none" })).rejects.toMatchObject({ code: "RESULT_CONFLICT" });
  });
  it.each(["waiting_effect", "completed", "failed", "canceled"] as const)("accepts real generated %s with optional delivery/evidence", async status => {
    const evidence = { evidence_id: "e1", tool_call_id: "call1", source: "session", location: "current", excerpt: "执行结果" };
    const state: RecoveryTaskState = {
      schemaVersion: "session-recovery-task/v1", taskId: "SR-generated", version: 5, status, phase: "verify", level: "approval",
      request: { event_id: event.eventId, tc_fault_label: null, target: { bot_id: "bot", entity_id: "owner", env: "prod", engine: "OC" },
        session_key: "agent:main:session", delivery_key: "key", diagnosis: "未完成" },
      observationDeadlineAt: null, ownerDeadlineAt: null, plan: null,
      judgment: { delivery: "confirmed", response: "acted", effect: status === "completed" ? "recovered" : "unknown", summary: "结果", evidence_ids: ["e1"] },
      evidence: [evidence], delivery: { event_id: event.eventId, delivery: { delivery_key: "key", status: "accepted", result_text: "已投递",
        result_payload: { message_id: "message1" }, started_at_ms: 100, finished_at_ms: 200, error: null } },
    };
    const generated = recoveryTaskResult(state);
    expect(parseRecoveryResult(generated)).toEqual(generated);
    await repo.appendRecoveryResult(generated);
    expect(await history()).toEqual([generated]);
  });
  it("does not invent an evidence-count limit or silently remove optional fields", () => {
    const input = { ...result, error: null, evidence: Array.from({ length: 70 }, (_, i) => ({ evidence_id: `${i}`, tool_call_id: "c", source: "s", location: "l", excerpt: "e" })) };
    expect(parseRecoveryResult(input)).toEqual(input);
  });
  it.each([{ result_version: 0 }, { result_version: 1.1 }, { result_version: true }, { status: ["completed"] },
    { status: "running" }, { waiting_reason: null }, { evidence_ids: [1] }, { evidence: [{}] }, { delivery: {} }, { error: 1 },
    { intervention_status: true }, { intervention_status: null }, { intervention_status: "accepted" }, { intervention_status: ["none"] }, { unrecognized: "none" }])("rejects invalid patch %j", patch => {
    expect(() => parseRecoveryResult({ ...result, ...patch })).toThrowError(expect.objectContaining({ code: "INVALID_RESULT" }));
  });
});


it.each(["none", "performed", "unknown"] as const)("stores normal user handoff with actual intervention_status=%s and keeps legacy history", async intervention_status => {
  await repo.appendRecoveryResult(result);
  const input = { ...result, result_version: 4, status: "completed" as const, waiting_reason: null,
    completion_reason: "user_continued" as const, intervention_status, result_text: "用户已接手，本次自愈已让路" };
  expect(parseRecoveryResult(input)).toEqual(input);
  expect(await repo.appendRecoveryResult(input)).toBe(true);
  expect(await history()).toEqual([result, input]);
  expect(await repo.appendRecoveryResult(input)).toBe(false);
});

it("stores confirmed target unavailability as normal completion without claiming recovery", async () => {
  const input = { ...result, result_version: 7, status: "completed" as const, waiting_reason: null,
    completion_reason: "target_unavailable" as const, effect: "unknown" as const, intervention_status: "none" as const,
    result_text: "目标沙箱已销毁，本次自愈结束" };
  expect(parseRecoveryResult(input)).toEqual(input);
  expect(await repo.appendRecoveryResult(input)).toBe(true);
  expect(await history()).toEqual([input]);
});

it("stores assessment completion without intervention", async () => {
  const input = { ...result, result_version: 7, status: "completed" as const, waiting_reason: null,
    completion_reason: "no_recovery_needed" as const, effect: "unknown" as const, intervention_status: "none" as const,
    result_text: "原任务按业务规则等待人工确认" };
  expect(parseRecoveryResult(input)).toEqual(input);
  expect(await repo.appendRecoveryResult(input)).toBe(true);
  expect(await history()).toEqual([input]);
  expect(() => parseRecoveryResult({ ...input, intervention_status: "unknown" }))
    .toThrowError(expect.objectContaining({ code: "INVALID_RESULT" }));
});

it("stores evidence-limited completion without rewriting the prior failure history", async () => {
  const prior = { ...result, status: "failed" as const, waiting_reason: null, effect: "unknown" as const };
  await repo.appendRecoveryResult(prior);
  const input = { ...prior, result_version: 7, status: "completed" as const,
    completion_reason: "insufficient_evidence" as const, intervention_status: "none" as const,
    result_text: "核查依据不足，本次调查结束，原任务效果未知" };
  expect(parseRecoveryResult(input)).toEqual(input);
  expect(await repo.appendRecoveryResult(input)).toBe(true);
  expect(await history()).toEqual([prior, input]);
});

it.each([{ completion_reason: "other", status: "completed", waiting_reason: null },
  { completion_reason: null, status: "completed", waiting_reason: null },
  { completion_reason: "user_continued" }])("rejects an invalid normal completion reason: %j", patch => {
  expect(() => parseRecoveryResult({ ...result, ...patch })).toThrowError(expect.objectContaining({ code: "INVALID_RESULT" }));
});


it.each(["owner_handoff", "mcp_permission_required"].flatMap(reason => ["recovered", "not_recovered", "unknown"].map(effect => ({ reason, effect }))))("persists $reason with $effect independently from intervention", async ({ reason, effect }) => {
  const input = { ...result, result_version: 8, status: "completed" as const, waiting_reason: null,
    completion_reason: reason as "owner_handoff" | "mcp_permission_required", effect: effect as "recovered" | "not_recovered" | "unknown", intervention_status: "none" as const,
    result_text: "MCP 权限需 Owner 自行处理，本次自愈已结束" };
  expect(parseRecoveryResult(input)).toEqual(input);
  expect(await repo.appendRecoveryResult(input)).toBe(true);
  expect(await history()).toEqual([input]);
});
