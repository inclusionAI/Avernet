import Database from "better-sqlite3";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { SqliteDatabase, runMigrations } from "@avernet/clawweb-shared/server/db";
import { DistributedLockRepository } from "@avernet/clawweb-shared/server/repositories/distributed-lock-repository";
import { EvolveRepository } from "@avernet/clawevolve/server/repositories/evolve-repository";
import { SessionRecoveryTaskRepository } from "../../../../repositories/repair/session-recovery-task-repository.js";
import type { RecoveryStoredTask } from "../task-contracts.js";
import { DingTalkCardNotDispatchedError, DingTalkNotificationSender } from "../../../notifications/dingtalk-sender.js";
import { PLAN_NOTIFICATIONS_KEY } from "../plan-card.js";
import { PlanNotificationObserver } from "../plan-notification.js";
import { logRepairEvent } from "../../common/logging.js";

vi.mock("../../common/logging.js", () => ({ logRepairEvent: vi.fn() }));
let db: SqliteDatabase, tasks: SessionRecoveryTaskRepository, observer: PlanNotificationObserver, now: number;
const objects = new Map<string, Buffer>();
const problem = { basis: "上限耗尽", summary: "修正输出上限", scope: "当前模型" };
const independent = { mergeInto: null, reason: "different remediation", problem };
const enabled = vi.fn(async (_task: RecoveryStoredTask) => true);
const sender = { sendNotification: vi.fn(), sendCard: vi.fn(), updateCard: vi.fn() };
let mode: { enabled: number; config_json: string } | null;
const send = { enabled: 1, config_json: JSON.stringify({ pre: { mode: "send" }, prod: { mode: "observe" } }) };
const defaultCards = { enabled: 1, config_json: '{"pre":{"template_id":"owner-template"}}' };
let cards = defaultCards;
const config = { findByKey: vi.fn(async (key: string) => key === PLAN_NOTIFICATIONS_KEY ? mode :
  key === "session_recovery_cards" ? cards : null) };
const history = new Map<string, RecoveryStoredTask>();
const appendNotification = vi.fn(async (id: string, event: RecoveryStoredTask["timeline"][number]) => {
  history.get(id)!.timeline.push(event);
  return true;
});

beforeEach(async () => {
  vi.clearAllMocks();
  enabled.mockReset().mockResolvedValue(true);
  objects.clear();
  history.clear();
  cards = defaultCards;
  mode = null;
  now = Date.parse("2026-12-23T15:59:59Z");
  db = new SqliteDatabase(new Database(":memory:"));
  await runMigrations(db, "sqlite");
  tasks = new SessionRecoveryTaskRepository(db, new EvolveRepository(db), {
    putObject: async (key, content) => { objects.set(key, Buffer.from(content)); return { etag: null }; },
    getObject: async key => ({ content: objects.get(key)!, etag: null, contentType: "application/json" }),
  });
  observer = new PlanNotificationObserver(tasks.planObservations, {
    config, sender, tasks: { find: async id => history.get(id) ?? null, appendNotification },
    enabled, environment: "pre", now: () => now, taskPageUrl: "https://service.invalid/tasks?tab=recovery",
  });
});
afterEach(async () => { vi.unstubAllGlobals(); await db.close(); });

async function waiting(id: string, bot = "alpha", owner = "owner", taskType = "session_recovery", session = id) {
  const task = { taskId: id, controlPlaneEnvironment: "pre", level: "approval", phase: "apply", status: "waiting_owner",
    request: { target: { entity_id: owner, bot_id: bot, env: "prod" }, session_key: "private-session-" + session },
    plan: { digest: "approved-digest", approvedAt: null, summary: "修正输出上限", scope: "当前模型", basis: "上限耗尽",
      actions: [{ command: "private command" }] }, ownerDeadlineAt: now + 86400000, timeline: [], evidence: [],
  } as unknown as RecoveryStoredTask;
  await db.exec(`INSERT INTO ce_tasks(task_id,task_name,task_type,user_id,bot_id,status,config_json,created_by)
    VALUES (?,?,?,?,?,'waiting_owner',?,'test')`, [id, id, taskType, owner, bot, JSON.stringify(task)]);
  history.set(id, task);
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
  expect(a).toEqual(before);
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

it.each([
  "长摘要".repeat(35),
  "max_output_tokens: 8192",
  "命令执行超时",
])("preserves a valid merge without imposing a vocabulary, length or transcript check (%#)", async basis => {
  const first = await waiting("first"), next = await waiting("next");
  await observer.observe(first, independent);
  const issueId = (await record(first)).issue_id;
  next.evidence.push({ evidence_id: "ev", source: "session_read", location: "user", tool_call_id: "call",
    excerpt: JSON.stringify({ messages: [{ record: { message: { content: "命令执行超时", role: "user" } } }] }) });
  const details = { ...problem, basis };
  await observer.observe(next, { ...independent, problem: details, mergeInto: issueId });
  expect(await record(next)).toMatchObject({ operation: "merge", issue_id: issueId });
  expect(await observer.candidates(planning(await waiting("third")))).toEqual([
    { ...details, issueId, affectedSessions: 2 },
  ]);
});

it.each(["basis", "summary", "scope"])("uses the previous pending summary when a merged suggestion lacks %s", async field => {
  const first = await waiting("first");
  await observer.observe(first, independent);
  const mergeInto = (await record(first)).issue_id;
  for (const value of ["  ", null, ["nested"], 42]) {
    const task = await waiting(String(objects.size));
    await observer.observe(task, { ...independent, mergeInto, problem: { ...problem, [field]: value } });
    expect(await record(task)).toMatchObject({ operation: "merge", issue_id: mergeInto });
  }
  expect(await observer.candidates(planning(first))).toEqual([{ ...problem, issueId: mergeInto, affectedSessions: 5 }]);
});

it("honors the selected issue without requiring a reason or a new problem description", async () => {
  const first = await waiting("first");
  await observer.observe(first, independent);
  const mergeInto = (await record(first)).issue_id;
  await observer.observe(await waiting("empty-reason"), { mergeInto, reason: "", problem });
  for (let i = 0; i < 8; i++) {
    const task = await waiting("repeat-" + i);
    await observer.observe(task, { mergeInto });
    expect(await record(task)).toMatchObject({ operation: "merge", issue_id: mergeInto });
  }
  expect(await observer.candidates(planning(first))).toEqual([{ ...problem, issueId: mergeInto, affectedSessions: 10 }]);
});

it("checks the issue against pending records without imposing an ID pattern", async () => {
  const a = await waiting("first"), b = await waiting("repeat");
  await observer.observe(a, independent);
  const mergeInto = "agent-selected-issue";
  await db.exec("UPDATE insight_session_recovery_plan_observation SET issue_id = ? WHERE task_id = ?", [mergeInto, a.taskId]);
  await observer.observe(b, { mergeInto, reason: "", problem });
  expect(await record(b)).toMatchObject({ operation: "merge", issue_id: mergeInto });
});

it("skips malformed stored summary fields", async () => {
  const task = await waiting("first");
  await observer.observe(task, independent);
  vi.spyOn(tasks.planObservations, "get").mockResolvedValueOnce({
    advice: { ...independent, problem: { ...problem, summary: ["nested"] } },
  });
  expect(await observer.candidates(planning(await waiting("next")))).toEqual([]);
});

it("keeps shared redaction without rejecting a valid merge", async () => {
  const a = await waiting("first"), b = await waiting("next");
  await observer.observe(a, independent);
  const issueId = (await record(a)).issue_id;
  await observer.observe(b, { ...independent, mergeInto: issueId, problem: { ...problem, summary: "电话13800000000" } });
  expect(await record(b)).toMatchObject({ operation: "merge", issue_id: issueId });
  const candidates = await observer.candidates(planning(await waiting("third")));
  expect(candidates).toHaveLength(1);
  expect(candidates![0].summary).not.toContain("13800000000");
});

it.each(["notification", "problem"])("ignores extra %s fields without storing them or losing the merge", async level => {
  const a = await waiting("first"), b = await waiting("again");
  await observer.observe(a, independent);
  const issueId = (await record(a)).issue_id;
  const advice = { ...independent, mergeInto: issueId };
  const extra = { note: "not part of the contract" };
  await observer.observe(b, level === "notification" ? { ...advice, ...extra } :
    { ...advice, problem: { ...problem, ...extra } });
  expect(await record(b)).toMatchObject({ operation: "merge", issue_id: issueId });
  expect(JSON.parse([...objects.values()].at(-1)!.toString()).advice).toEqual(advice);
  expect(await observer.candidates(planning(await waiting("next")))).toEqual([
    { ...problem, issueId, affectedSessions: 2 },
  ]);
});

it("counts only usable summaries towards the eight most recent issues", async () => {
  const valid: string[] = [];
  for (let i = 0; i < 9; i++) {
    const task = await waiting("valid-" + i);
    await observer.observe(task, independent);
    valid.unshift((await record(task)).issue_id);
  }
  for (let i = 0; i < 8; i++) await observer.observe(await waiting("missing-" + i), undefined);
  const candidates = await observer.candidates(planning(await waiting("next")));
  expect(candidates?.map(row => row.issueId)).toEqual(valid.slice(0, 8));
});

it.each(["database", "storage", "timeout"])("keeps usable candidates when a later page fails: %s", async failure => {
  for (let i = 0; i < 9; i++) await observer.observe(await waiting(String(i)), i === 1 ? undefined : independent);
  const records = tasks.planObservations;
  const list = records.candidates.bind(records);
  vi.spyOn(records, "candidates").mockImplementation(async (...args) => {
    if (args[3] !== undefined) {
      if (failure === "database") throw new Error("unavailable");
      if (failure === "storage") vi.spyOn(records, "get").mockRejectedValueOnce(new Error("unavailable"));
      if (failure === "timeout") return new Promise<never>(() => {});
    }
    return list(...args);
  });
  expect(await observer.candidates(planning(await waiting("next")))).toHaveLength(7);
});

it.each([1, 3])("skips unreadable candidate %s and fills the page with older summaries", async failed => {
  const ids: string[] = [];
  for (let i = 0; i < 9; i++) {
    const task = await waiting(String(i));
    await observer.observe(task, independent);
    ids.unshift((await record(task)).issue_id);
  }
  const get = tasks.planObservations.get.bind(tasks.planObservations);
  let reads = 0;
  vi.spyOn(tasks.planObservations, "get").mockImplementation(async ref => {
    if (++reads === failed) throw new Error("unavailable");
    return get(ref);
  });
  ids.splice(failed - 1, 1);
  expect((await observer.candidates(planning(await waiting("next"))))?.map(row => row.issueId)).toEqual(ids);
});

it("does not reserve a card when lock acquisition exceeds the wait deadline", async () => {
  mode = send;
  const task = await waiting("late");
  const clock = vi.spyOn(Date, "now").mockReturnValue(now);
  const claim = DistributedLockRepository.prototype.claim;
  const lock = vi.spyOn(DistributedLockRepository.prototype, "claim").mockImplementationOnce(async function (
    this: DistributedLockRepository, options,
  ) {
    const lease = await claim.call(this, options);
    clock.mockReturnValue(now + 16000);
    return lease;
  });
  try {
    await observer.observe(task, independent);
    expect(lock).toHaveBeenCalledOnce();
    expect(sender.sendCard).not.toHaveBeenCalled();
    expect(await record(task)).toBeUndefined();
  } finally {
    lock.mockRestore();
    clock.mockRestore();
  }
});

it("logs an invalid candidate on send when the selected issue closed", async () => {
  mode = send;
  const a = await waiting("first");
  await observer.observe(a, independent);
  const mergeInto = (await record(a)).issue_id;
  await db.exec("UPDATE ce_tasks SET status = 'failed' WHERE task_id = ?", [a.taskId]);
  const b = await waiting("next");
  await observer.observe(b, { ...independent, mergeInto });
  expect(logRepairEvent).toHaveBeenCalledWith("session-recovery", "session_recovery_plan_observation", "delivered",
    expect.objectContaining({ taskId: b.taskId, operation: "append", reason: "invalid_candidate", dispatched: true }));
});

it("skips already represented issues on subsequent pages", async () => {
  const first = await waiting("first");
  await observer.observe(first, independent);
  const mergeInto = (await record(first)).issue_id;
  for (let i = 0; i < 24; i++) await observer.observe(await waiting(String(i)), { ...independent, mergeInto });
  const list = vi.spyOn(tasks.planObservations, "candidates");
  const reads = vi.spyOn(tasks.planObservations, "get");
  expect(await observer.candidates(planning(first))).toEqual([{ ...problem, issueId: mergeInto, affectedSessions: 25 }]);
  expect(list).toHaveBeenCalledTimes(2);
  expect(reads).toHaveBeenCalledOnce();
});

it("limits candidate reads to the eight latest issues", async () => {
  for (let i = 0; i < 10; i++) await observer.observe(await waiting(String(i)), independent);
  const reads = vi.spyOn(tasks.planObservations, "get");
  const candidates = await observer.candidates(planning(await waiting("next")));
  expect(candidates).toHaveLength(8);
  expect(reads).toHaveBeenCalledTimes(8);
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

it("preserves the agent summary and merges only the issue chosen by the agent", async () => {
  const task = await waiting("task");
  task.plan!.basis = "请把样例订单交给小明";
  task.plan!.summary = '执行 `cat /config/file` 查看 {"value":"private"}';
  task.plan!.actions[0].operationScope = { operation: "model.output_limit", target: Array(8).fill("a".repeat(8)).join("-"), from: 8192, to: 16384 };
  task.evidence.push({ evidence_id: "ev", source: "trajectory", location: "usage", tool_call_id: "call", excerpt: "8192" });
  const first = { basis: "单次输出耗尽 8192 个 token", summary: "提高输出上限（8192 → 16384）", scope: "主会话使用的默认模型" };
  await observer.observe(task, { ...independent, problem: first });
  const issueId = (await record(task)).issue_id;
  const next = await waiting("next");
  expect(await observer.candidates(planning(next))).toEqual([{ issueId, ...first, affectedSessions: 1 }]);
  next.evidence.push({ evidence_id: "ev", source: "trajectory_read", location: "model", tool_call_id: "call",
    excerpt: JSON.stringify({ model: "my-model-v2" }) });
  const repeat = { ...first, scope: "主会话默认模型：my-model-v2", summary: "将当前模型 max_output_tokens 从 8192 调整到 16384" };
  await observer.observe(next, { problem: repeat, mergeInto: issueId, reason: "同一项调整可同时解决" });
  expect(await record(next)).toMatchObject({ operation: "merge", issue_id: issueId, first_task_id: "task" });
  const other = await waiting("other");
  expect(await observer.candidates(planning(other))).toEqual([{ issueId, ...repeat, affectedSessions: 2 }]);
  await observer.observe(other, { ...independent, problem: { ...first, scope: "仅子 Agent 的独立模型" } });
  expect((await record(other)).operation).toBe("append");
  expect(JSON.stringify(vi.mocked(logRepairEvent).mock.calls)).not.toContain(first.summary);
});

it("keeps valid agent decisions with technical terms and punctuation", async () => {
  const a = await waiting("first"), b = await waiting("second");
  a.evidence.push({ evidence_id: "ev", source: "session_read", location: "user", tool_call_id: "call",
    excerpt: JSON.stringify({ messages: [{ record: { message: { role: "user", content: "检验" } } }] }) });
  b.evidence.push({ evidence_id: "ev", source: "session_read", location: "tool", tool_call_id: "call",
    excerpt: JSON.stringify({ messages: [
      { record: { message: { content: "请继续", role: "user" } } },
      { record: { message: { content: [{ type: "text", text: "8192" }], role: "toolResult" } } },
    ] }) });
  const details = { basis: "命令执行超时", summary: "调整 `timeout` 到 90s", scope: "主 Bot 的 A/B 检验任务" };
  await observer.observe(a, { ...independent, problem: details });
  const issueId = (await record(a)).issue_id;
  expect(await observer.candidates(planning(b))).toEqual([{ issueId, ...details, affectedSessions: 1 }]);
  await observer.observe(b, { problem: { ...details, basis: "模型输出达到上限 8192" }, mergeInto: issueId,
    reason: "同一任务只需调整一次" });
  expect(await record(b)).toMatchObject({ operation: "merge", issue_id: issueId });
  const c = await waiting("third");
  c.evidence = [...a.evidence, ...b.evidence];
  await observer.observe(c, { problem: { ...details, basis: "模型输出达到上限：8192", scope: "主 Bot 的 A/B 检验" }, mergeInto: issueId,
    reason: "同一任务只需调整一次" });
  expect(await record(c)).toMatchObject({ operation: "merge", issue_id: issueId });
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

it("observes silently for absent, disabled, invalid, unreadable and other-environment settings", async () => {
  for (const setting of [null, { ...send, enabled: 0 }, { ...send, config_json: "{" },
    { ...send, config_json: '{"prod":{"mode":"send"}}' }, { ...send, config_json: '{"pre":{"mode":"SEND"}}' },
    { ...send, config_json: '{"pre":{"mode":"observe"}}' }, { ...send, config_json: '{"pre":{"mode":"send","other":1}}' }]) {
    mode = setting;
    const task = await waiting(String(history.size));
    await observer.observe(task, independent);
    expect(await record(task)).toBeDefined();
    expect(task.timeline).toEqual([]);
  }
  mode = send;
  config.findByKey.mockRejectedValueOnce(new Error("unreadable"));
  await observer.observe(await waiting("error"), independent);
  expect(sender.sendCard).not.toHaveBeenCalled();
  expect(sender.updateCard).not.toHaveBeenCalled();
  expect(sender.sendNotification).not.toHaveBeenCalled();
  expect(appendNotification).not.toHaveBeenCalled();
});

it("does not count observations as deliveries; sends one real card and updates it across Bots", async () => {
  const muted = await waiting("muted");
  await observer.observe(muted, independent);
  const a = await waiting("a"), b = await waiting("b"), other = await waiting("c", "beta");
  mode = send;
  expect(await observer.candidates(planning(a))).toEqual([]);
  await observer.observe(a, { ...independent, mergeInto: (await record(muted)).issue_id });
  const first = await record(a);
  expect(first.operation).toBe("create");
  expect(first.card_id).not.toBe((await record(muted)).card_id);
  await observer.observe(b, { ...independent, mergeInto: first.issue_id });
  await observer.observe(other, independent);
  await observer.observe(other, independent);
  expect(sender.sendCard).toHaveBeenCalledTimes(1);
  const card = sender.sendCard.mock.calls[0][0];
  expect(card).toMatchObject({ templateId: "owner-template", recipientUserId: "owner",
    cardParamMap: { confirm_visible: "false", task_url: expect.stringContaining("recoveryTaskId=a") } });
  expect(card).not.toHaveProperty("callbackRouteKey");
  expect(sender.updateCard).toHaveBeenCalledTimes(2);
  expect(sender.updateCard.mock.calls[1][0]).toMatchObject({ outTrackId: card.outTrackId,
    cardParamMap: { instructions: expect.stringContaining("alpha · 2 个会话") } });
  expect(a.timeline[0].payload).toMatchObject({ channel: "plan_card", sent: true, operation: "create", card_content: expect.stringContaining(a.plan!.summary) });
  expect(b.timeline[0].payload).toMatchObject({ operation: "merge", first_task_id: a.taskId });
  expect(b.timeline[0].payload).not.toHaveProperty("card_content");
  expect(other.timeline[0].payload).toMatchObject({ operation: "append" });
  expect(muted.timeline).toEqual([]);
  mode = null;
  await observer.observe(await waiting("back-to-mute"), independent);
  expect(sender.sendCard).toHaveBeenCalledTimes(1);
  expect(sender.updateCard).toHaveBeenCalledTimes(2);
  expect(appendNotification).toHaveBeenCalledTimes(3);
});

it("never sends when Owner notifications are disabled or reclassified while preparing a card", async () => {
  mode = send;
  enabled.mockResolvedValueOnce(false);
  await observer.observe(await waiting("disabled"), independent);
  enabled.mockResolvedValueOnce(true).mockResolvedValueOnce(false);
  await observer.observe(await waiting("changed"), independent);
  expect(sender.sendCard).not.toHaveBeenCalled();
  expect(appendNotification).not.toHaveBeenCalled();
});

it("never reports a failed or uncertain delivery as a previous notification", async () => {
  mode = send;
  sender.sendCard.mockRejectedValueOnce(new Error("unconfirmed"));
  const a = await waiting("a"), b = await waiting("b");
  await observer.observe(a, independent);
  await observer.observe(b, { ...independent, mergeInto: (await record(a)).issue_id });
  expect(sender.sendCard).toHaveBeenCalledTimes(1);
  expect(sender.updateCard).not.toHaveBeenCalled();
  expect(appendNotification).not.toHaveBeenCalled();
  expect(a.status).toBe("waiting_owner");
  expect(b.status).toBe("waiting_owner");
});

it("serializes concurrent plan submissions without duplicate delivery", async () => {
  mode = send;
  const a = await waiting("first"), b = await waiting("second", "beta");
  await Promise.all([a, b, a].map(task => observer.observe(task, independent)));
  expect(sender.sendCard).toHaveBeenCalledTimes(1);
  expect(sender.updateCard).toHaveBeenCalledTimes(1);
  expect(appendNotification).toHaveBeenCalledTimes(2);
});

it("does not reserve a real card for a disabled template, muted mode or withdrawn permission", async () => {
  mode = send;
  config.findByKey.mockResolvedValueOnce(send).mockResolvedValueOnce(null);
  const unconfigured = await waiting("unconfigured");
  await observer.observe(unconfigured, independent);
  expect(await record(unconfigured)).toBeUndefined();
  const muted = await waiting("muted");
  enabled.mockResolvedValueOnce(true).mockImplementationOnce(async () => { mode = null; return true; });
  await observer.observe(muted, independent);
  expect(await record(muted)).toBeUndefined();
  mode = send;
  const disabled = await waiting("disabled");
  enabled.mockResolvedValueOnce(true).mockResolvedValueOnce(false);
  await observer.observe(disabled, independent);
  expect(await record(disabled)).toBeUndefined();
  await observer.observe(await waiting("active"), independent);
  expect(sender.sendCard).toHaveBeenCalledTimes(1);
  expect(sender.updateCard).not.toHaveBeenCalled();
});

it("checks that the task is still pending immediately before delivery", async () => {
  mode = send;
  const task = await waiting("closed");
  enabled.mockResolvedValueOnce(true).mockResolvedValueOnce(true).mockImplementationOnce(async () => {
    await db.exec("UPDATE ce_tasks SET status = 'failed' WHERE task_id = ?", [task.taskId]);
    return true;
  });
  await observer.observe(task, independent);
  expect(sender.sendCard).not.toHaveBeenCalled();
  expect(appendNotification).not.toHaveBeenCalled();
});

it.each(["approved", "muted", "not-dispatched"])("frees the daily slot when the first create was never sent (%s)", async reason => {
  mode = send;
  const a = await waiting("old"), b = await waiting("next", "beta");
  if (reason === "not-dispatched") sender.sendCard.mockRejectedValueOnce(new DingTalkCardNotDispatchedError("unavailable"));
  else enabled.mockResolvedValueOnce(true).mockResolvedValueOnce(true).mockImplementationOnce(async () => {
    if (reason === "muted") mode = null;
    else {
      a.plan!.approvedAt = now;
      await db.exec("UPDATE ce_tasks SET config_json = ? WHERE task_id = ?", [JSON.stringify(a), a.taskId]);
    }
    return true;
  });
  await observer.observe(a, independent);
  expect(a.timeline).toEqual([]);
  mode = send;
  await observer.observe(b, independent);
  expect(b.timeline[0]?.payload).toMatchObject({ operation: "create", sent: true });
  expect(sender.updateCard).not.toHaveBeenCalled();
  expect(sender.sendCard.mock.lastCall?.[0].cardParamMap.instructions).not.toContain("alpha");
});

it("omits a disabled Bot and previously skipped or unconfirmed updates when refreshing a card", async () => {
  mode = send;
  const a = await waiting("old", "alpha"), skipped = await waiting("skipped", "gamma");
  await observer.observe(a, independent);
  let gammaChecks = 0;
  enabled.mockImplementation(async task => task.request.target.bot_id !== "gamma" || ++gammaChecks < 3);
  try { await observer.observe(skipped, independent); }
  finally { enabled.mockResolvedValue(true); }
  expect(skipped.timeline).toEqual([]);
  sender.updateCard.mockRejectedValueOnce(new Error("timeout"));
  await observer.observe(await waiting("uncertain", "delta"), independent);
  enabled.mockImplementation(async (task: RecoveryStoredTask) => task.request.target.bot_id !== "alpha");
  try {
    await observer.observe(await waiting("current", "beta"), independent);
    const content = sender.updateCard.mock.lastCall?.[0].cardParamMap.instructions;
    expect(content).toContain("beta");
    expect(content).not.toMatch(/alpha|gamma|delta/);
    expect(content).toContain("待确认问题 1 项");
  } finally { enabled.mockResolvedValue(true); }
});

it("links a duplicate to the first confirmed update after an uncertain append, even after that task closes", async () => {
  mode = send;
  await observer.observe(await waiting("creator"), independent);
  const b = await waiting("b"), b2 = await waiting("b2"), b3 = await waiting("b3");
  sender.updateCard.mockRejectedValueOnce(new Error("unknown"));
  await observer.observe(b, independent);
  const merge = { ...independent, mergeInto: (await record(b)).issue_id };
  await observer.observe(b2, merge);
  expect(b2.timeline[0]?.payload).toMatchObject({ operation: "append" });
  await db.exec("UPDATE ce_tasks SET status = 'failed' WHERE task_id = ?", [b2.taskId]);
  await observer.observe(b3, merge);
  expect(b3.timeline[0]?.payload).toMatchObject({ operation: "merge", first_task_id: b2.taskId });
  expect(b.timeline).toEqual([]);
});

it.each(["plan", "while preparing"])("uses the actual Beijing send day if midnight passes after %s", async phase => {
  mode = send;
  const delayed = await waiting("delayed");
  delayed.timeline.push({ at_ms: now, kind: "plan", event_id: "plan", actor: "agent", summary: "plan", payload: {} });
  if (phase === "plan") now += 1000;
  else enabled.mockResolvedValueOnce(true).mockResolvedValueOnce(true).mockImplementationOnce(async () => {
    now += 1000;
    return true;
  });
  await observer.observe(delayed, independent);
  const next = await waiting("next", "beta");
  await observer.observe(next, independent);
  expect(sender.sendCard).toHaveBeenCalledTimes(1);
  expect(sender.updateCard).toHaveBeenCalledTimes(1);
  expect((await record(delayed)).card_id).toBe((await record(next)).card_id);
  expect(sender.updateCard.mock.calls[0][0].outTrackId).toBe(sender.sendCard.mock.calls[0][0].outTrackId);
});

function nativeSender(onToken: () => Promise<void>, update: unknown = { success: true, result: true }) {
  const sent: { method: string; id: string; at: number; instructions: string }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init: RequestInit) => {
    if (url.endsWith("/accessToken")) {
      await onToken();
      return Response.json({ accessToken: "fixture", expireIn: 7200 });
    }
    const body = JSON.parse(String(init.body));
    sent.push({ method: init.method!, id: body.outTrackId, at: now, instructions: body.cardData.cardParamMap.instructions });
    return Response.json(init.method === "PUT" ? update : { success: true, result: { deliverResults: [{ success: true }] } });
  }));
  observer = new PlanNotificationObserver(tasks.planObservations, {
    config, tasks: { find: async id => history.get(id) ?? null, appendNotification },
    sender: new DingTalkNotificationSender({ appKey: "fixture", appSecret: "fixture", robotCode: "fixture",
      apiBaseUrl: "https://platform.invalid", publicBaseUrl: "https://service.invalid" }),
    enabled, environment: "pre", now: () => now, taskPageUrl: "https://service.invalid/tasks?tab=recovery",
  });
  return sent;
}

it.each(["create", "update"])("rechecks the Beijing day after token acquisition for %s", async operation => {
  mode = send;
  if (operation === "update") await observer.observe(await waiting("yesterday"), independent);
  now += 900;
  const sent = nativeSender(async () => { now += 500; });
  await observer.observe(await waiting("delayed"), independent);
  await observer.observe(await waiting("today"), independent);
  expect(sent.map(item => item.method)).toEqual(["POST", "PUT"]);
  expect(sent[1].id).toBe(sent[0].id);
  expect(sent[0].at).toBe(Date.parse("2026-12-23T16:00:00.400Z"));
});

it.each(["mute", "approve", "disable"])("cancels a card when token acquisition races with %s", async reason => {
  mode = send;
  const a = await waiting("old");
  const sent = nativeSender(async () => {
    if (reason === "mute") mode = null;
    if (reason === "disable") enabled.mockResolvedValueOnce(false);
    if (reason === "approve") await db.exec("UPDATE ce_tasks SET status = 'running' WHERE task_id = ?", [a.taskId]);
  });
  await observer.observe(a, independent);
  expect(sent).toEqual([]);
  expect(a.timeline).toEqual([]);
  mode = send;
  enabled.mockReset().mockResolvedValue(true);
  await observer.observe(await waiting("new"), independent);
  expect(sent.map(item => item.method)).toEqual(["POST"]);
});

it.each([{}, { success: true }, { success: true, result: false }, { success: "true", result: true }])(
  "requires a confirmed native update before recording or linking it (%j)", async response => {
    mode = send;
    const sent = nativeSender(async () => {}, response);
    await observer.observe(await waiting("creator"), independent);
    const b = await waiting("unconfirmed");
    await observer.observe(b, independent);
    expect(sent.map(item => item.method)).toEqual(["POST", "PUT"]);
    expect(b.timeline).toEqual([]);
    nativeSender(async () => {});
    const c = await waiting("confirmed");
    await observer.observe(c, { ...independent, mergeInto: (await record(b)).issue_id });
    expect(c.timeline[0].payload).toMatchObject({ operation: "append", sent: true });
    expect(c.timeline[0].payload).not.toHaveProperty("first_task_id");
  });

it("keeps the current Bot but removes a previous Bot muted while a new token is fetched", async () => {
  mode = send;
  await observer.observe(await waiting("old", "alpha"), independent);
  const sent = nativeSender(async () => {
    enabled.mockImplementation(async task => task.request.target.bot_id !== "alpha");
  });
  await observer.observe(await waiting("new", "beta"), independent);
  expect(sent.map(item => item.method)).toEqual(["PUT"]);
  expect(sent[0].instructions).toContain("beta");
  expect(sent[0].instructions).not.toContain("alpha");
  expect(sent[0].instructions).toContain("待确认问题 1 项");
});

it("does not dispatch when the lease expires during token acquisition", async () => {
  mode = send;
  let lost = false;
  vi.spyOn(tasks.planObservations, "withCard").mockImplementation(async (_task, _at, run) => {
    await run(() => { if (lost) throw new Error("lost lease"); });
  });
  const sent = nativeSender(async () => { lost = true; });
  const a = await waiting("lease");
  await observer.observe(a, independent);
  expect(sent).toEqual([]);
  expect(a.timeline).toEqual([]);
  expect(await record(a)).toBeUndefined();
});

it.each([false, true])("rebuilds issue counts and links after approval during token acquisition (sibling=%s)", async sibling => {
  mode = send;
  const first = await waiting("first", "alpha");
  await observer.observe(first, independent);
  if (sibling) await observer.observe(await waiting("latest", "alpha"), {
    ...independent, mergeInto: (await record(first)).issue_id,
  });
  const closed = sibling ? "latest" : "first";
  const sent = nativeSender(async () => {
    const task = history.get(closed)!;
    task.plan!.approvedAt = now;
    await db.exec("UPDATE ce_tasks SET config_json = ? WHERE task_id = ?", [JSON.stringify(task), closed]);
  });
  await observer.observe(await waiting("other", "beta"), independent);
  expect(sent.map(item => item.method)).toEqual(["PUT"]);
  const content = sent[0].instructions;
  expect(content).toContain("beta · 1 个会话");
  expect(content).not.toContain("recoveryTaskId=" + closed);
  expect(content).toContain(sibling ? "待确认问题 2 项" : "待确认问题 1 项");
  if (sibling) {
    expect(content).toContain("alpha · 1 个会话");
    expect(content).toContain("recoveryTaskId=first");
  } else expect(content).not.toContain("alpha");
});

it.each([
  ["create", "disabled"], ["create", "replaced"], ["update", "disabled"], ["update", "replaced"],
])("cancels %s when the card template is %s while fetching the token", async (operation, change) => {
  mode = send;
  if (operation === "update") await observer.observe(await waiting("creator"), independent);
  const sent = nativeSender(async () => {
    cards = change === "disabled" ? { ...defaultCards, enabled: 0 }
      : { enabled: 1, config_json: '{"pre":{"template_id":"another-template"}}' };
  });
  const a = await waiting("canceled");
  await observer.observe(a, independent);
  expect(sent).toEqual([]);
  expect(a.timeline).toEqual([]);
  expect(await record(a)).toBeUndefined();
  cards = defaultCards;
  await observer.observe(await waiting("next"), independent);
  expect(sent.map(item => item.method)).toEqual([operation === "create" ? "POST" : "PUT"]);
  expect(sent[0].instructions).not.toContain("recoveryTaskId=canceled");
});
