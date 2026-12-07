import Database from "better-sqlite3";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { SqliteDatabase, runMigrations } from "@avernet/clawweb-shared/server/db";
import { AppConfigRepository } from "@avernet/clawevolve/server/repositories/app-config-repository";
import { EvolveRepository } from "@avernet/clawevolve/server/repositories/evolve-repository";
import { SessionRecoveryTaskRepository } from "../../../../repositories/repair/session-recovery-task-repository.js";
import { SessionRecoveryTaskService } from "../task-service.js";
import { AgentExecutionService, agentExecutionContract, createAgentExecutionStep } from "../../common/agent-execution.js";
import { AgentToolCallRepository } from "../../../../repositories/repair/agent-tool-call-repository.js";
import { SessionRecoveryAgentService } from "../agent-service.js";
import type { RecoveryStoredTask } from "../task-contracts.js";

import { logRepairEvent } from "../../common/logging.js";
vi.mock("../../common/logging.js", async original => ({
  ...await original<typeof import("../../common/logging.js")>(), logRepairEvent: vi.fn(),
}));
const hour = 3600000;
const unknown = { delivery: "confirmed", response: "acted", effect: "unknown", summary: "尚无业务结果", evidence_ids: [] } as const;
let db: SqliteDatabase, tasks: SessionRecoveryTaskRepository, repo: EvolveRepository, now: number;
let service: SessionRecoveryTaskService, deps: ConstructorParameters<typeof SessionRecoveryTaskService>[0];
let start: ReturnType<typeof vi.fn<(task: RecoveryStoredTask) => Promise<void>>>, getObject: ReturnType<typeof vi.fn>;

beforeEach(async () => {
  vi.mocked(logRepairEvent).mockClear();
  db = new SqliteDatabase(new Database(":memory:"));
  await runMigrations(db, "sqlite");
  repo = new EvolveRepository(db);
  const objects = new Map<string, Buffer>();
  getObject = vi.fn(async key => ({ content: objects.get(key)!, etag: null, contentType: "application/json" }));
  tasks = new SessionRecoveryTaskRepository(db, repo, {
    getObject,
    putObject: async (key, content) => { objects.set(key, Buffer.from(content)); return { etag: null }; },
  });
  now = 30 * hour;
  start = vi.fn(async (_task: RecoveryStoredTask) => {});
  deps = { tasks, controlPlaneEnvironment: "pre", observationMs: hour, now: () => now,
    agent: { start, release: async () => {}, terminate: async () => ({ status: "remote_stopped", aisJobId: null }), listExecutions: async () => [] },
    notifier: { notify: async () => false }, reporter: { report: vi.fn(async () => {}) } };
  service = new SessionRecoveryTaskService(deps);
});
afterEach(async () => { await service.dispose(); await db.close(); });

async function enable(concurrency = 2) {
  await new AppConfigRepository(db).create({ config_key: "session_recovery_effect_resume_pre", config_json: JSON.stringify({ concurrency }) });
}
async function seed(id: string, patch: Partial<RecoveryStoredTask> = {}) {
  const task: RecoveryStoredTask = {
    schemaVersion: "session-recovery-task/v1", taskId: id, controlPlaneEnvironment: "pre",
    level: "automatic", status: "waiting_effect", phase: "observe", version: 1,
    request: { event_id: id, delivery_key: id, tc_fault_label: null, diagnosis: "fixture", session_key: "original",
      target: { bot_id: "default", entity_id: "owner", env: "prod", engine: "TE" } },
    observationDeadlineAt: now - hour, ownerDeadlineAt: null, plan: null,
    judgment: { ...unknown, evidence_ids: [] }, evidence: [],
    timeline: [], effectWait: { firstAt: now - hour, sinceAt: now - hour, resumes: 0 }, ...patch,
  };
  await tasks.create(task, `${id}-1`);
  await tasks.update(id, 1, value => ({ ...value, version: 2 }));
  return task;
}
const current = async (id: string) => (await tasks.find(id))!;

it("waits a full hour and uses the same task, phase, and original session", async () => {
  await enable();
  const prior = await seed("wait", { phase: "verify", effectWait: { firstAt: now - hour + 1, sinceAt: now - hour + 1, resumes: 0 } });
  await service.maintenance();
  expect(start).not.toHaveBeenCalled();
  now++;
  await service.maintenance();
  const resumed = await current("wait");
  expect(resumed).toMatchObject({ taskId: prior.taskId, request: prior.request, status: "running", phase: "verify",
    requiresFreshObservation: true, effectWait: { firstAt: prior.effectWait!.firstAt, resumes: 1 } });
  await vi.waitFor(() => expect(start).toHaveBeenCalledOnce());
});

it("keeps new starts on later pages ahead of resumption and avoids hydrating the waiting backlog", async () => {
  await enable();
  await seed("000-due");
  for (let index = 0; index < 205; index++) {
    await seed(`backlog-${String(index).padStart(3, "0")}`,
      { effectWait: { firstAt: now - 10, sinceAt: now - 10, resumes: 0 } });
  }
  await seed("zzz-new", { status: "running", phase: "assess", effectWait: undefined });
  getObject.mockClear();
  const query = vi.spyOn(db, "query");
  await service.maintenance();
  await vi.waitFor(() => expect(start.mock.calls.map(([task]) => task.taskId)).toEqual(["zzz-new", "000-due"]));
  expect(getObject.mock.calls.length).toBeLessThan(25);
  expect(query.mock.calls.filter(([sql]) => sql.includes("ORDER BY task_id ASC LIMIT"))).toHaveLength(2);
});

it.each([[0, 1], [181, 1], [200, 2], [201, 2], [400, 3]])(
  "processes all %i maintenance tasks in %i scans without querying past a short page",
  async (count, scans) => {
    const ids = Array.from({ length: count }, (_, index) => `task-${String(index).padStart(3, "0")}`);
    for (const id of ids) await seed(id, { status: "running", phase: "assess", effectWait: undefined });
    const list = vi.spyOn(tasks, "listForMaintenance");
    await service.maintenance();
    expect(start.mock.calls.map(([task]) => task.taskId)).toEqual(ids);
    expect(list).toHaveBeenCalledTimes(scans);
    expect(list.mock.calls.map(([, cursor]) => cursor)).toEqual([
      "", ...ids.filter((_, index) => (index + 1) % 200 === 0),
    ]);
  },
);

it("shares two slots across maintenance workers and holds them until the AIS step is terminal", async () => {
  await enable();
  await seed("a"); await seed("b"); await seed("c");
  const other = new SessionRecoveryTaskService(deps);
  // Both workers must use the same persisted configuration, even when their scans overlap.
  await Promise.all([service.maintenance(), other.maintenance()]);
  await vi.waitFor(() => expect(start).toHaveBeenCalledTimes(2));
  expect((await current("c")).status).toBe("waiting_effect");
  const b = await current("b");
  const executor = new AgentExecutionService({ nowSeconds: () => Math.floor(now / 1000), leaseSeconds: 120 });
  await tasks.update("b", b.version, value => ({ ...value, version: value.version + 1,
    execution: executor.issue("exec-b", "b-AIS-1").execution, executionNo: 1 }));

  await repo.createStep({ stepId: "a-AIS-1", taskId: "a", stepType: "agent_execution", stepNo: -1, command: "session_recovery" });
  await db.exec("UPDATE ce_steps SET status = 'running', bot_run_id = 'job-a' WHERE step_id = ?", ["a-AIS-1"]);
  const active = await current("a");
  await tasks.update("a", active.version, value => ({ ...value, version: value.version + 1, executionNo: 1, requiresFreshObservation: false }));
  await service.observe("a", (await current("a")).version, { ...unknown, evidence_ids: [] }, []);
  await service.maintenance();
  expect(start).toHaveBeenCalledTimes(2);
  await db.exec("UPDATE ce_steps SET status = 'succeeded' WHERE step_id = ?", ["a-AIS-1"]);
  await other.maintenance();
  expect((await current("c")).status).toBe("running");
  await vi.waitFor(() => expect(start).toHaveBeenCalledTimes(3));
});

it("closes aged legacy waits and exhausted rounds with an unknown effect and no new AIS", async () => {
  await enable();
  const old = now - 24 * hour;
  await seed("aged", { effectWait: undefined, observationDeadlineAt: old,
    timeline: [{ event_id: "old-observation", at_ms: old, kind: "observation", actor: "agent", summary: "still waiting", payload: {} }] });
  await seed("exhausted", { effectWait: { firstAt: now - 2 * hour, sinceAt: now, resumes: 3 } });
  await seed("prod", { controlPlaneEnvironment: "prod", effectWait: { firstAt: old, sinceAt: old, resumes: 0 } });
  await service.maintenance();
  for (const id of ["aged", "exhausted"]) {
    const task = await current(id);
    expect(deps.reporter.report).toHaveBeenCalledWith(expect.objectContaining({ status: "completed", effect: "unknown" }));
    expect(task.judgment).toMatchObject({ effect: "unknown", delivery: "confirmed", response: "acted" });
    expect(deps.reporter.report).toHaveBeenCalledWith(expect.objectContaining({ status: "completed", effect: "unknown" }));
  }
  expect((await current("prod")).status).toBe("waiting_effect");
  expect(start).not.toHaveBeenCalled();
});

it("starts a fresh delay on each wait and closes after the third automatic observation", async () => {
  await enable(1);
  await seed("rounds");
  const firstAt = (await current("rounds")).effectWait!.firstAt;
  for (let round = 1; round <= 3; round++) {
    await service.maintenance();
    let task = await current("rounds");
    expect(task.status).toBe("running");
    expect(task.effectWait).toMatchObject({ firstAt, resumes: round });
    await vi.waitFor(() => expect(start).toHaveBeenCalledTimes(round));
    const observationEnds = now + hour;
    await tasks.update(task.taskId, task.version, value => ({ ...value, version: value.version + 1,
      requiresFreshObservation: false, observationDeadlineAt: observationEnds }));
    now = observationEnds;
    task = await current("rounds");
    await service.observe(task.taskId, task.version, { ...unknown, evidence_ids: [] }, []);
    expect((await current("rounds")).effectWait?.sinceAt).toBe(now);
    if (round < 3) {
      now += hour - 1;
      await service.maintenance();
      expect(start).toHaveBeenCalledTimes(round);
      now++;
    }
  }
  await service.maintenance();
  await vi.waitFor(() => expect(start).toHaveBeenCalledTimes(3));
  expect(await current("rounds")).toMatchObject({ status: "completed", judgment: { effect: "unknown" } });
});

it("does not hold the next maintenance scan while a resumed AIS is being dispatched", async () => {
  await enable(1);
  await seed("deferred");
  let finish!: () => void;
  start.mockImplementationOnce(() => new Promise<void>(resolve => { finish = resolve; }));
  try {
    await service.maintenance();
    await vi.waitFor(() => expect(start).toHaveBeenCalledOnce());
    await seed("fresh", { status: "running", phase: "assess", effectWait: undefined });
    await service.maintenance();
    expect(start.mock.calls.map(([task]) => task.taskId)).toEqual(["deferred", "fresh"]);
  } finally {
    finish?.();
  }
});

it("releases the slot when a registered execution is canceled before dispatch after a restart", async () => {
  await enable(1);
  const identity = { taskId: "interrupted", executionId: "exec-interrupted", executionNo: 1, handler: "session_recovery" };
  const contract = agentExecutionContract(identity);
  const executor = new AgentExecutionService({ nowSeconds: () => Math.floor(now / 1000), leaseSeconds: 120 });
  await seed(identity.taskId, { status: "running", effectResumeSlot: { firstExecutionNo: 1 },
    executionNo: 1, execution: executor.issue(identity.executionId, contract.stepId).execution, aisExecution: contract });
  await createAgentExecutionStep(repo, identity);
  await seed("next");
  const ais = { execute: vi.fn(), stopExecution: vi.fn(), getJobStatus: vi.fn(), getJobStatusDetail: vi.fn() };
  const worker = new SessionRecoveryAgentService({ controlPlaneEnvironment: "pre", tasks, repo,
    audit: new AgentToolCallRepository(db, "session_recovery"), ais,
    runtime: { request: vi.fn(), executeShell: vi.fn(), sendMessage: vi.fn() }, targets: { resolve: vi.fn() },
    business: () => service, publicBaseUrl: "https://service.invalid", snapshotId: 1,
    nasRoots: [], leaseSeconds: 120, launchGraceSeconds: 1800, observationMs: hour, now: () => now });
  const restart = new SessionRecoveryTaskService({ ...deps, agent: {
    ...deps.agent, terminate: task => worker.terminate(task), listExecutions: taskId => worker.listExecutions(taskId),
  } });
  const stopped = await restart.terminate(identity.taskId, { userId: "owner", isAdmin: false });
  expect(stopped.termination).toEqual({ status: "remote_stopped", aisJobId: null });
  expect(await tasks.claimEffectResumeDispatch(contract.stepId)).toBe(false);
  await restart.maintenance();
  expect((await current(identity.taskId)).effectResumeSlot).toBeUndefined();
  expect((await current("next")).status).toBe("running");
  expect(ais.stopExecution).not.toHaveBeenCalled();
});

it("applies live interval and closes if the next round cannot fit in the configured window", async () => {
  const settings = new AppConfigRepository(db);
  await settings.create({ config_key: "session_recovery_effect_resume_pre",
    config_json: '{"concurrency":2,"intervalSeconds":600,"windowSeconds":1200,"maxResumes":1}' });
  const first = now - 600000;
  await seed("next-fits", { effectWait: { firstAt: first, sinceAt: first, resumes: 0 } });
  await seed("next-too-late", { effectWait: { firstAt: first, sinceAt: now, resumes: 0 } });
  await service.maintenance();
  expect(await current("next-fits")).toMatchObject({ status: "running", effectWait: { resumes: 1 } });
  expect(await current("next-too-late")).toMatchObject({ status: "completed", judgment: { effect: "unknown" } });
});

it.each(["completed", "failed", "canceled"] as const)("keeps a %s business result indexed until AIS settlement, including with resumption disabled", async status => {
  const slot = { firstExecutionNo: 1, lastExecutionNo: 1 };
  await seed("settlement", { status, effectResumeSlot: slot });
  await repo.createStep({ taskId: "settlement", stepId: "settlement-AIS-1", stepType: "agent_execution", stepNo: -1, command: "session_recovery" });
  await db.exec("UPDATE ce_steps SET status = 'canceled', bot_run_id = 'job', bot_response_json = ? WHERE step_id = ?",
    [JSON.stringify({ evolve_cancel: { status: "remote_stop_failed" } }), "settlement-AIS-1"]);
  const raw = (await repo.findTask("settlement"))!;
  expect(raw.status).toBe("settling");
  expect(JSON.parse(raw.config_json!)).toMatchObject({ status, effectResumeSlot: slot });
  expect((await tasks.listForMaintenance(200, "", "pre")).map(task => task.taskId)).toContain("settlement");
  const before = await current("settlement");
  deps.agent.effectResumeJobEnded = vi.fn().mockResolvedValue(false);
  await service.maintenance();
  expect(await current("settlement")).toMatchObject({ status, effectResumeSlot: slot, version: before.version });
  expect(start).not.toHaveBeenCalled();
  vi.mocked(deps.agent.effectResumeJobEnded).mockResolvedValue(true);
  await service.maintenance();
  const after = await current("settlement");
  expect(after).toMatchObject({ status, version: before.version + 1, timeline: before.timeline });
  expect(after.effectResumeSlot).toBeUndefined();
  expect((await repo.findTask("settlement"))!.status).toBe(status);
  expect(await tasks.settleEffectResumeSlot("settlement", slot, async () => true)).toBe(false);
  expect(await tasks.update("settlement", before.version, value => ({ ...value, version: value.version + 1 }))).toBeNull();
  expect((await tasks.listForMaintenance(200)).map(task => task.taskId)).not.toContain("settlement");
});

it("uses only status predicates for every maintenance candidate page", async () => {
  await seed("ordinary-terminal", { status: "completed" });
  const query = vi.spyOn(db, "query");
  await tasks.listForMaintenance(200);
  await tasks.listForMaintenance(200);
  const scans = query.mock.calls.filter(([sql]) => sql.includes("ORDER BY task_id ASC LIMIT"));
  expect(scans).toHaveLength(2);
  for (const [sql, params] of scans) {
    expect(sql).toContain("'settling'");
    expect(sql).not.toMatch(/LIKE|JSON_EXTRACT|\bOR\b/);
    expect(params).toEqual(["", 200]);
  }
});

it.each([
  [3, 24, "window_expired"],
  [4, 1, "resume_limit_reached"],
  [3, 1, null],
] as const)("classifies an undispatched reserved round: resumes=%s age=%sh", async (resumes, ageHours, reason) => {
  await enable(1);
  await seed("reserved-round", { status: "running", requiresFreshObservation: true,
    executionNo: 2, effectResumeSlot: { firstExecutionNo: 3 },
    effectWait: { firstAt: now - ageHours * hour, sinceAt: now - hour, resumes } });
  await service.maintenance();
  if (reason) {
    await vi.waitFor(async () => expect(await current("reserved-round")).toMatchObject({ status: "completed", judgment: { effect: "unknown" } }));
    expect(start).not.toHaveBeenCalled();
    expect(logRepairEvent).toHaveBeenCalledWith("session-recovery", "session_recovery_effect_resume", "closed",
      expect.objectContaining({ taskId: "reserved-round", resumes, reason }));
  } else {
    await vi.waitFor(() => expect(start).toHaveBeenCalledOnce());
    expect((await current("reserved-round")).status).toBe("running");
    expect(vi.mocked(logRepairEvent).mock.calls.filter(([, , event]) => event === "closed")).toEqual([]);
  }
});

it("keeps the committed closeout reason when the clock advances before logging", async () => {
  await new AppConfigRepository(db).create({ config_key: "session_recovery_effect_resume_pre",
    config_json: '{"concurrency":1,"intervalSeconds":600,"windowSeconds":1200,"maxResumes":3}' });
  await seed("next-outside-window", { effectWait: { firstAt: now - 600000, sinceAt: now, resumes: 0 } });
  const update = tasks.update.bind(tasks);
  vi.spyOn(tasks, "update").mockImplementation(async (...args) => {
    const saved = await update(...args);
    if (saved?.taskId === "next-outside-window" && saved.status === "completed") now += hour;
    return saved;
  });
  // The next interval lies exactly at the window boundary; the window has not expired yet.
  await service.maintenance();
  expect((await current("next-outside-window")).status).toBe("completed");
  expect(logRepairEvent).toHaveBeenCalledWith("session-recovery", "session_recovery_effect_resume", "closed",
    expect.objectContaining({ taskId: "next-outside-window", reason: "next_resume_outside_window" }));
});

it("scans idle Owner waits and live executions using only compact task state", async () => {
  const execution = new AgentExecutionService({ leaseSeconds: 120, nowSeconds: () => now / 1000 }).issue("live", "live-step").execution;
  for (let i = 0; i < 8; i++) await seed(`owner-${i}`, { status: "waiting_owner", ownerRequest: {
    reason: "permission", summary: "等待配合", instructions: "处理权限", evidence_ids: [],
    requestId: `owner-${i}`, revision: 1, status: "pending", resumePhase: "assess", createdAtMs: now,
  } });
  await seed("live", { status: "running", phase: "assess", execution, effectWait: undefined });
  const find = vi.spyOn(tasks, "find"); getObject.mockClear();
  expect((await tasks.listForMaintenance(200, "", "pre")).every(task => "compact" in task)).toBe(true);
  await service.maintenance();
  expect(find).not.toHaveBeenCalled(); expect(getObject).not.toHaveBeenCalled(); expect(start).not.toHaveBeenCalled();
});

it("reconstructs legacy effect waits with no compact deadline before automatic resumption", async () => {
  await enable();
  await seed("legacy-owner-wait", { effectWait: undefined, observationDeadlineAt: null,
    ownerRequest: { reason: "permission", summary: "已核实", instructions: "权限", evidence_ids: [],
      requestId: "owner", revision: 1, status: "confirmed", resumePhase: "observe", createdAtMs: now - 2 * hour },
    timeline: [{ event_id: "old-wait", at_ms: now - 2 * hour, kind: "observation", actor: "agent", summary: "等待效果", payload: { judgment: unknown } }],
  });
  await service.maintenance();
  await vi.waitFor(() => expect(start).toHaveBeenCalledOnce());
  expect(start.mock.calls[0][0]).toMatchObject({ taskId: "legacy-owner-wait", effectWait: { sinceAt: now - 2 * hour, resumes: 1 } });
});

it.each(["running", "legacy-wait"])("does not act after losing the maintenance lease while hydrating %s", async kind => {
  if (kind === "legacy-wait") await enable();
  await seed("lease-task", kind === "running" ? { status: "running", phase: "assess", effectWait: undefined } : {
    effectWait: undefined, observationDeadlineAt: null,
    timeline: [{ event_id: "old-wait", at_ms: now - 2 * hour, kind: "observation", actor: "agent", summary: "等待效果", payload: { judgment: unknown } }],
  });
  let held = true;
  const find = tasks.find.bind(tasks);
  vi.spyOn(tasks, "find").mockImplementation(async (...args) => { const task = await find(...args); held = false; return task; });
  await expect(service.maintenance(() => { if (!held) throw new Error("lease lost"); })).rejects.toThrow("lease lost");
  expect(start).not.toHaveBeenCalled();
  expect((await find("lease-task"))!.status).toBe(kind === "running" ? "running" : "waiting_effect");
});
