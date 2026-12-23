import Database from "better-sqlite3";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { SqliteDatabase, runMigrations } from "@avernet/clawweb-shared/server/db";
import { EvolveRepository } from "@avernet/clawevolve/server/repositories/evolve-repository";
import { SessionRecoveryTaskRepository } from "../../../../repositories/repair/session-recovery-task-repository.js";
import type { RecoveryStoredTask } from "../task-contracts.js";
import { PlanNotificationObserver } from "../plan-notification.js";
import { logRepairEvent } from "../../common/logging.js";

vi.mock("../../common/logging.js", () => ({ logRepairEvent: vi.fn() }));
let db: SqliteDatabase, tasks: SessionRecoveryTaskRepository, observer: PlanNotificationObserver, now: number;
const objects = new Map<string, Buffer>();
const problem = { basis: "上限耗尽", summary: "修正输出上限", scope: "当前模型" };
const independent = { mergeInto: null, reason: "different remediation", problem };
const enabled = vi.fn(async () => true);

beforeEach(async () => {
  vi.clearAllMocks();
  objects.clear();
  now = Date.parse("2026-12-23T15:59:59Z");
  db = new SqliteDatabase(new Database(":memory:"));
  await runMigrations(db, "sqlite");
  tasks = new SessionRecoveryTaskRepository(db, new EvolveRepository(db), {
    putObject: async (key, content) => { objects.set(key, Buffer.from(content)); return { etag: null }; },
    getObject: async key => ({ content: objects.get(key)!, etag: null, contentType: "application/json" }),
  });
  observer = new PlanNotificationObserver(tasks.planObservations, {
    enabled, environment: "pre", now: () => now, taskPageUrl: "https://service.invalid/tasks?tab=recovery",
  });
});
afterEach(async () => { await db.close(); });

async function waiting(id: string, bot = "alpha", owner = "owner", taskType = "session_recovery", session = id) {
  const task = { taskId: id, controlPlaneEnvironment: "pre", level: "approval", phase: "apply", status: "waiting_owner",
    request: { target: { entity_id: owner, bot_id: bot, env: "prod" }, session_key: "private-session-" + session },
    plan: { digest: "approved-digest", approvedAt: null, summary: "修正输出上限", scope: "当前模型", basis: "上限耗尽",
      actions: [{ command: "private command" }] }, ownerDeadlineAt: now + 86400000, timeline: [],
  } as unknown as RecoveryStoredTask;
  await db.exec(`INSERT INTO ce_tasks(task_id,task_name,task_type,user_id,bot_id,status,config_json,created_by)
    VALUES (?,?,?,?,?,'waiting_owner',?,'test')`, [id, id, taskType, owner, bot, JSON.stringify(task)]);
  return task;
}
const planning = (task: RecoveryStoredTask): RecoveryStoredTask => ({ ...task, phase: "plan", status: "running", plan: null });
const record = (task: RecoveryStoredTask) => tasks.planObservations.find(task.taskId);

it("creates once across concurrent Bots, counts duplicates once and starts a new day at Beijing midnight", async () => {
  const a = await waiting("a"), b = await waiting("b", "beta"), c = await waiting("c", "alpha", "other");
  await Promise.all([a, b, a, c].map(task => observer.observe(task, independent)));
  expect([(await record(a)).operation, (await record(b)).operation].sort()).toEqual(["append", "create"]);
  expect((await record(c)).operation).toBe("create");
  expect(await db.query("SELECT COUNT(*) AS n FROM insight_session_recovery_plan_observation")).toEqual([{ n: 3 }]);
  const candidate = (await observer.candidates(planning(a)))!;
  expect(candidate).toEqual([{ issueId: (await record(a)).issue_id, basis: "上限耗尽", scope: "当前模型", summary: "修正输出上限", affectedSessions: 1 }]);
  now += 1000;
  const next = await waiting("next");
  expect(await observer.candidates(planning(next))).toEqual([]);
  await observer.observe(next, { ...independent, mergeInto: candidate[0].issueId });
  expect(await record(next)).toMatchObject({ operation: "create", first_task_id: "next" });
});

it("links each issue to its own first task, stores drafts privately and counts distinct sessions", async () => {
  const a = await waiting("a"), b = await waiting("b"), c = await waiting("c"), d = await waiting("d", "alpha", "owner", "session_recovery", "c");
  await observer.observe(a, independent);
  await observer.observe(b, independent);
  const merge = { problem, mergeInto: (await record(b)).issue_id, reason: "same corrective action" };
  for (const task of [c, d]) await observer.observe(task, merge);
  expect(await record(c)).toMatchObject({ operation: "merge", issue_id: merge.mergeInto, first_task_id: "b" });
  expect((await observer.candidates(planning(d)))?.map(issue => issue.affectedSessions)).toEqual([2, 1]);
  const [event] = await observer.timeline(c, true);
  expect(event.payload).toEqual({ kind: "plan", simulated: true, operation: "merge", channel: "owner_text", first_task_id: "b" });
  expect((await observer.timeline(c, false))[0].payload).not.toHaveProperty("first_task_id");
  const contents = [...objects.values()].map(data => JSON.parse(data.toString()));
  expect(contents).toHaveLength(4);
  expect(contents[2]).toMatchObject({ advice: merge, draft: { text: expect.stringContaining("recoveryTaskId=c") } });
  expect(JSON.stringify(vi.mocked(logRepairEvent).mock.calls)).not.toMatch(/same corrective action|修正输出上限|private-session/);
});

it.each(["approved", "rejected", "expired", "other-bot", "other-owner", "other-env"])("rechecks %s before merging", async mode => {
  const a = await waiting("a");
  await observer.observe(a, independent);
  const b = await waiting("b", mode === "other-bot" ? "beta" : "alpha", mode === "other-owner" ? "other" : "owner");
  if (mode === "other-env") b.request.target.env = "pre";
  if (mode === "approved") a.plan!.approvedAt = now;
  if (mode === "rejected") a.status = "failed";
  if (mode === "expired") a.ownerDeadlineAt = now;
  await db.exec("UPDATE ce_tasks SET config_json = ? WHERE task_id = ?", [JSON.stringify(a), a.taskId]);
  expect(await observer.candidates(planning(b))).toEqual([]);
  await observer.observe(b, { ...independent, mergeInto: (await record(a)).issue_id });
  expect(await record(b)).toMatchObject({ first_task_id: "b", operation: mode === "other-owner" ? "create" : "append" });
  expect(logRepairEvent).toHaveBeenCalledWith("session-recovery", "session_recovery_plan_observation", "observed",
    expect.objectContaining({ reason: "invalid_candidate" }));
});

it("does not observe Repair, disabled notifications, simulation, rechecks or automatically approved tasks", async () => {
  const repair = await waiting("repair", "alpha", "owner", "runtime_repair");
  const a = await waiting("a");
  await observer.observe(repair, independent);
  enabled.mockResolvedValueOnce(false);
  await observer.observe(a, independent);
  for (const change of [{ simulation: {} }, { execution: { effectRecheck: {} } }, { level: "debug" }, { controlPlaneEnvironment: "prod" }]) {
    await observer.observe({ ...a, ...change } as RecoveryStoredTask, independent);
    expect(await observer.candidates({ ...planning(a), ...change } as RecoveryStoredTask)).toBeUndefined();
  }
  await observer.observe({ ...a, status: "running" }, independent);
  expect(await record(a)).toBeUndefined();
  expect(await record(repair)).toBeUndefined();
  await observer.observe(a, undefined);
  expect((await record(a)).operation).toBe("create");
  expect(logRepairEvent).toHaveBeenCalledWith("session-recovery", "session_recovery_plan_observation", "observed",
    expect.objectContaining({ reason: "missing_suggestion" }));
});

it("contains storage failures and never changes the task", async () => {
  const a = await waiting("a");
  const before = structuredClone(a);
  vi.spyOn(tasks.planObservations, "put").mockRejectedValueOnce(new Error("private content"));
  await observer.observe(a, independent);
  expect(await record(a)).toBeUndefined();
  await db.exec("DROP TABLE insight_session_recovery_plan_observation");
  await observer.observe(a, independent);
  expect(await observer.candidates(planning(a))).toBeUndefined();
  expect(await observer.timeline(a, true)).toEqual([]);
  expect(a).toEqual(before);
  expect(JSON.stringify(vi.mocked(logRepairEvent).mock.calls)).not.toContain("private content");
});

it("keeps the first link while any member still needs confirmation", async () => {
  const a = await waiting("a"), b = await waiting("b"), c = await waiting("c");
  await observer.observe(a, independent);
  const issueId = (await record(a)).issue_id;
  const merge = { problem, mergeInto: issueId, reason: "same corrective action" };
  await observer.observe(b, { ...merge, problem: { ...problem, summary: "修正配置" } });
  const close = (id: string) => db.exec("UPDATE ce_tasks SET status = 'failed' WHERE task_id = ?", [id]);
  await close("a");
  expect(await observer.candidates(planning(c))).toEqual([expect.objectContaining({
    issueId, summary: "修正配置", affectedSessions: 2,
  })]);
  await observer.observe(c, merge);
  expect(await record(c)).toMatchObject({ first_task_id: "a", operation: "merge", issue_id: issueId });
  await close("b");
  await close("c");
  expect(await observer.candidates(planning(c))).toEqual([]);
});

it("does not forward raw dialogue, commands, configuration or credentials as candidate summaries", async () => {
  const values = ['用户原话：请把样例订单交给小明', '用户说请重发报告', '调整 `cat /tmp/config` 输出',
    'cat /tmp/config.yaml', 'echo private', '{"value":"private"}', '执行 curl https://example.invalid',
    'max_output_tokens: 8192', '电话13800000000'];
  for (const [id, value] of values.entries()) {
    const a = await waiting(String(id));
    const field = ["basis", "summary", "scope"][id % 3];
    await observer.observe(a, { ...independent, problem: { ...problem, [field]: value } });
  }
  const b = await waiting("b");
  expect(await observer.candidates(planning(b))).toEqual([]);
});

it.each(["basis", "summary", "scope"])("rejects unmarked dialogue and business data in %s", async field => {
  const first = await waiting("first");
  await observer.observe(first, independent);
  const mergeInto = (await record(first)).issue_id;
  for (const value of ["请把样例订单交给小明", "华东渠道订单尾款八万元", "Send the invoice to Alice", "当前模型 客户甲"]) {
    const task = await waiting(String(objects.size));
    await observer.observe(task, { ...independent, mergeInto, problem: { ...problem, [field]: value } });
    expect((await record(task)).operation).toBe("append");
  }
  const candidates = await observer.candidates(planning(first));
  expect(candidates).toEqual([{ ...problem, issueId: mergeInto, affectedSessions: 1 }]);
});

it("validates stored summaries again before crossing a session boundary", async () => {
  const task = await waiting("first");
  await observer.observe(task, independent);
  vi.spyOn(tasks.planObservations, "get").mockResolvedValueOnce({
    advice: { ...independent, problem: { ...problem, summary: "请把样例订单交给小明" } },
  });
  expect(await observer.candidates(planning(await waiting("next")))).toEqual([]);
});

it("limits both candidate reads and prompt size", async () => {
  for (let i = 0; i < 10; i++) await observer.observe(await waiting(String(i)), independent);
  const reads = vi.spyOn(tasks.planObservations, "get");
  const candidates = await observer.candidates(planning(await waiting("next")));
  expect(candidates).toHaveLength(8);
  expect(reads).toHaveBeenCalledTimes(8);
  expect(Buffer.byteLength(JSON.stringify(candidates))).toBeLessThan(8192);
});

it("returns without candidates when the configuration, database or object store stalls", async () => {
  const a = await waiting("a");
  await observer.observe(a, independent);
  const stall = () => new Promise<never>(() => {});
  for (const mock of [enabled, vi.spyOn(tasks.planObservations, "candidates"), vi.spyOn(tasks.planObservations, "get")]) {
    mock.mockImplementationOnce(stall);
    expect(await observer.candidates(planning(a))).toBeUndefined();
  }
  expect(logRepairEvent).toHaveBeenCalledWith("session-recovery", "session_recovery_plan_observation", "candidates_failed",
    expect.objectContaining({ reason: "timeout" }));
}, 6000);

it("uses only dedicated descriptions, including model limits, and rejects unsafe copied payloads", async () => {
  const task = await waiting("task");
  task.plan!.basis = "请把样例订单交给小明";
  task.plan!.summary = '执行 `cat /config/file` 查看 {"value":"private"}';
  const summary = "将当前模型 max_output_tokens 从 8192 调整到 16384";
  task.plan!.actions[0].operationScope = { operation: "model.output_limit", target: Array(8).fill("a".repeat(8)).join("-"), from: 8192, to: 16384 };
  await observer.observe(task, independent);
  const next = await waiting("next");
  await observer.observe(next, { ...independent, problem: { ...problem, summary: task.plan!.summary } });
  expect(await observer.candidates(planning(next))).toEqual([{ issueId: (await record(task)).issue_id,
    basis: problem.basis, summary, scope: problem.scope, affectedSessions: 1 }]);
});

it("uses the plan time for a delayed observation without extending its approval deadline", async () => {
  const first = await waiting("first");
  first.timeline.push({ actor: "agent", at_ms: now, event_id: "plan", kind: "plan", summary: "", payload: {} });
  now += 1000;
  await observer.observe(first, independent);
  const next = await waiting("next");
  await observer.observe(next, { ...independent, problem: { ...problem, scope: "子 Agent 模型" } });
  expect((await record(next)).operation).toBe("create");
  expect(await observer.candidates(planning(next))).toEqual([
    expect.objectContaining({ ...problem, scope: "子 Agent 模型" }),
  ]);
});
