import { initializeMonitoringSqlite } from "../../../monitoring/schema.js";
import { execFile } from "node:child_process";
import { promisify } from "node:util";
import { mkdtemp, mkdir, writeFile, appendFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import Database from "better-sqlite3";
import express from "express";
import { beforeEach, afterEach, expect, it, vi } from "vitest";
import { SqliteDatabase, runMigrations } from "@avernet/clawweb-shared/server/db";
import { EvolveRepository } from "@avernet/clawevolve/server/repositories/evolve-repository";
import type { BotRuntime, ResolvedBotTarget } from "@avernet/clawweb-shared/server/services/bot-runtime";
import { RuntimeRepairRepository } from "../../../../repositories/repair/runtime-repair-repository.js";
import { SessionRecoveryTaskRepository } from "../../../../repositories/repair/session-recovery-task-repository.js";
import { guardTicketWrite } from "../../../../repositories/repair/ticket-write-guard.js";
const exec = promisify(execFile),
  flush = () => new Promise((resolve) => setImmediate(resolve));
const actor = { userId: "owner", isAdmin: false };
const request = {
  event_id: "event-fixture",
  tc_fault_label: "TC.MCP.PERMISSION",
  delivery_key: "initial-1",
  diagnosis: "原 MCP 操作失败",
  error_location: "原会话第1行",
  target: { entity_id: "owner", bot_id: "default", env: "prod", engine: "OC" },
  session_key: "agent:main:session:original",
};
const plan: RecoveryPlan = {
  summary: "修正局部配置并重试",
  basis: "原工具调用失败，引用原会话证据",
  scope: "本任务目标的局部配置",
  verification: "原先失败的 MCP 操作成功并继续原任务",
  actions: [
    {
      actionId: "fix",
      type: "container_command",
      operationScope: { operation: "file.write", target: "/workspace/memory.md" },
      command: "printf repaired",
      summary: "修正配置",
      risk: "局部修改",
      rollback: "恢复原值",
      verification: "读取配置确认",
    },
  ],
  owner_cooperation: [],
};
import { createRuntimeRepairRuntime, type RuntimeRepairRuntime } from "../index.js";
import { createRepairRouter } from "../../../../routes/repair-v2.js";
import { ticketView } from "../ticket.js";
import type { RepairTask } from "../contracts.js";
import type { RecoveryPlan } from "../../common/execution-contracts.js";
import { recoveryTargetSnapshot } from "../../common/runtime-target.js";
import { recoveryEventRemark } from "../../../../repositories/repair/recovery-event-remark.js";
let host: RuntimeRepairRuntime,
  db: SqliteDatabase,
  repo: EvolveRepository,
  runtime: BotRuntime,
  directory: string,
  sessionFile: string,
  now: number,
  target: ResolvedBotTarget,
  submissions: any[],
  ais: any,
  notifier: any;
let artifactStore: ConstructorParameters<typeof SessionRecoveryTaskRepository>[2];
const current = (id: string) => host.tasks.detail(id, actor);
const inspect = (task: RepairTask, key = "read-1") =>
  host.agent.sessionRead(task, { clientRequestId: key, purpose: "核验原会话" });
function assignment(input: {
  ticketId: string;
  description: string;
  occurredAt: number;
  sessionKey?: string;
  target: unknown;
}) {
  return {
    event_id: input.ticketId,
    description: input.description,
    fault_at_ms: input.occurredAt,
    target: { bot_id: "default", env: "prod", entity_id: "owner" },
    ...(input.sessionKey ? { session_id: "original" } : {}),
  };
}
beforeEach(async () => {
  now = Date.now();
  submissions = [];
  db = new SqliteDatabase(new Database(":memory:"));
  await runMigrations(db, "sqlite");
  await initializeMonitoringSqlite(db);
  repo = new EvolveRepository(db);
  const objects = new Map<string, Buffer>();
  artifactStore = {
    putObject: async (key, content) => {
      objects.set(key, Buffer.from(content));
      return { etag: null };
    },
    getObject: async (key) => ({ content: objects.get(key)!, etag: null, contentType: "application/json" }),
  };
  directory = await mkdtemp(join(tmpdir(), "recovery-session-fixture-"));
  const root = join(directory, "agents/main/sessions");
  await mkdir(root, { recursive: true });
  sessionFile = join(root, "original.jsonl");
  await writeFile(
    join(root, "sessions.json"),
    JSON.stringify({ [request.session_key]: { sessionId: "original", sessionFile: "original.jsonl" } }),
  );
  await writeFile(
    sessionFile,
    JSON.stringify({ type: "message", id: "failed-operation", message: { role: "assistant", content: "MCP返回权限不足" } }) +
      "\n",
  );
  target = {
    provider: "arca",
    environment: "prod",
    ownerId: "owner",
    botId: "default",
    deviceId: "fixture",
    bindingId: "binding",
    sandboxId: "sandbox",
    activeEngine: "openclaw",
  };
  runtime = {
    sendMessage: vi.fn(async (input) => {
      await appendFile(
        sessionFile,
        JSON.stringify({ type: "message", id: input.deliveryKey, message: { role: "user", content: input.message } }) + "\n",
      );
      return { status: "accepted" as const, platformMessageId: "provider-id" };
    }),
    request: vi.fn(),
    executeShell: vi.fn(async (input) => {
      if (!input.command.startsWith("node -e"))
        return { status: "success" as const, exitCode: 0, stdout: "repaired", stderr: "", durationMs: 1 };
      const result = await exec("/bin/bash", ["-c", input.command], { env: { ...process.env, OPENCLAW_STATE_DIR: directory } });
      return { status: "success" as const, exitCode: 0, stdout: result.stdout, stderr: result.stderr, durationMs: 1 };
    }),
  };
  const targets = { resolve: vi.fn(async () => target) };

  ais = {
    execute: vi.fn(async (_owner, params) => {
      submissions.push(JSON.parse(params["${clawevolve_params}"]));
      return `job-${submissions.length}`;
    }),
    getJobStatusDetail: vi.fn(async () => ({ status: "running", rawStatus: "RUNNING", errorMessage: null })),
    stopExecution: vi.fn(),
    getJobStatus: vi.fn(),
  };
  notifier = { sendGroup: vi.fn(), sendCard: vi.fn(), updateCard: vi.fn() };
  await db.exec("INSERT INTO ce_app_config (config_key,config_json,enabled,version) VALUES (?, ?, 1, 1), (?,?,1,1)", [
    "runtime_repair_quota",
    JSON.stringify({ bot: 5, total: 1000 }),
    "runtime_repair_cards",
    JSON.stringify({ pre: { template_id: "repair-template", callback_route_key: "callback" } }),
  ]);
  host = createRuntimeRepairRuntime({
    db,
    repo,
    artifactStore,
    targets,
    runtime,
    ais,
    snapshotId: 1,
    observationMs: 20000,
    publicBaseUrl: "https://service.invalid",
    lookup: async () => ({ sessionKey: request.session_key, sessionId: "original" }),
    notificationSender: notifier,
    groupSender: { send: notifier.sendGroup },
    nasRoots: [directory],
    peers: new SessionRecoveryTaskRepository(db, repo, artifactStore),
  })!;
});
afterEach(async () => {
  vi.restoreAllMocks();
  await host.dispose();
  await db.close();
  await rm(directory, { recursive: true, force: true });
});
function fixture() {
  return {
    service: host.tasks,
    agent: host.agent,
    current,
    inspect,
    now,
    notifier,
    actor,
    runtime,
    plan,
    submissions,
    request,
    db,
    target,
  };
}
it.each([undefined, request.session_key])("checks runtime after permission confirmation (%s)", async (sessionKey) => {
  const { service, agent, current, actor, now, request } = fixture();
  const repair = assignment({
    ticketId: "permission", sessionKey, target: request.target, description: "启动故障", occurredAt: now,
  });
  const { task_id: id } = await service.submit(repair, new AbortController().signal);
  await vi.waitFor(async () => expect((await current(id)).execution?.jobId).toBeTruthy());
  const probe = { operation: "process_list", purpose: "核实启动状态", clientRequestId: "before" };
  const first = await agent.inspect(await current(id), probe);
  await agent.report(await current(id), {
    phase: "assess",
    kind: "owner_handoff",
    summary: "需要权限",
    evidence_ids: [first.evidenceId],
    owner_request: { reason: "permission", instructions: "请申请权限后确认" },
  });
  await service.confirmOwner(id, (await current(id)).ownerRequest!.requestId, actor);
  expect((await current(id)).requiresFreshObservation).toBe(true);
  const check = await agent.inspect(await current(id), { ...probe, clientRequestId: "after" });
  if (sessionKey) {
    const assessment = {
      phase: "assess",
      kind: "assessment",
      decision: "observe",
      summary: "核实权限",
      goals: { runtime: { effect: "unknown", evidence_ids: [] } },
    };
    await expect(agent.report(await current(id), { ...assessment, evidence_ids: [first.evidenceId] })).rejects.toMatchObject({
      status: 409,
    });
    await expect(
      agent.report(await current(id), {
        ...assessment,
        evidence_ids: [check.evidenceId],
        goals: { ...assessment.goals, session: { effect: "unknown", evidence_ids: [] } },
      }),
    ).rejects.toMatchObject({ status: 409 });
  } else expect((await current(id)).requiresFreshObservation).toBe(false);
  await agent.report(await current(id), {
    phase: "assess",
    kind: "assessment",
    decision: "observe",
    summary: "已核实权限反馈",
    evidence_ids: [check.evidenceId],
    goals: { runtime: { effect: "unknown", evidence_ids: [] } },
  });
  expect(await current(id)).toMatchObject({ phase: "observe", requiresFreshObservation: false });
});

it("runs a sessionless V2 environment repair with real storage and the existing approval and action gates", async () => {
  const { service, agent, current, inspect, now, notifier, actor, runtime, plan, submissions, request } = fixture();
  const ticket = assignment({ ticketId: "test-1", target: request.target, description: "启动故障", occurredAt: now });
  const signal = new AbortController().signal;
  const { task_id: id } = await service.submit(ticket, signal);
  await vi.waitFor(async () => expect((await current(id)).execution?.jobId).toBeTruthy());
  expect((await service.submit(ticket, signal)).task_id).toBe(id);
  await expect(service.submit({ ...ticket, fault_at_ms: now + 1 }, signal)).rejects.toMatchObject({ status: 409 });
  const task = await current(id);
  expect(submissions).toHaveLength(1);
  expect(submissions[0]).toMatchObject({
    taskType: "runtime_repair",
    runtime: { package: { packageId: "clawevolve-repair-v2" } },
  });
  expect(await agent.bootstrap(task)).toMatchObject({
    tools: { session_read: false, trajectory_read: false, retry_message: false },
    task: { request: { description: "启动故障" } },
  });
  await expect(
    agent.retryMessage(task, { clientRequestId: "message", purpose: "测试禁止发送", message: "继续" }),
  ).rejects.toMatchObject({ status: 403 });
  await expect(inspect(task)).rejects.toMatchObject({ status: 403 });
  await expect(
    agent.inspect(task, { operation: "bcs_session", sessionKey: "other", clientRequestId: "bcs", purpose: "检查消息目标" }),
  ).rejects.toMatchObject({ status: 403 });
  await expect(
    agent.inspect(task, {
      operation: "fs_read",
      path: "/work/.openclaw/agents/main/sessions/log.jsonl",
      clientRequestId: "session-files",
      purpose: "检查会话文件",
    }),
  ).rejects.toMatchObject({ status: 403 });
  const probe = await agent.inspect(task, { operation: "process_list", clientRequestId: "before", purpose: "检查进程状态" });
  await agent.report(await current(id), {
    kind: "assessment",
    phase: "assess",
    decision: "environment",
    goals: { runtime: { effect: "unknown", evidence_ids: [] } },
    summary: "检查原环境的启动状态",
    evidence_ids: [probe.evidenceId],
  });
  await agent.report(await current(id), {
    kind: "plan",
    phase: "plan",
    plan: { ...plan, owner_cooperation: [{ request: "申请服务权限", basis: "服务明确拒绝访问" }] },
  });
  const detail = await service.detail(id, actor);
  expect(detail.request.event_id).toBe("test-1");
  expect(detail.plan?.owner_cooperation).toHaveLength(1);
  await expect(service.detail(id, { userId: "other", isAdmin: false })).rejects.toMatchObject({ status: 403 });
  const waiting = await current(id);
  expect(notifier.sendCard).toHaveBeenCalledWith(
    expect.objectContaining({
      templateId: "repair-template",
      recipientUserId: "owner",
      cardParamMap: expect.objectContaining({ confirm_visible: "false", title: "请确认任务修复方案" }),
    }),
  );
  expect(ticketView(waiting, "https://host.invalid").outcome).toBe("waiting_owner");
  const action = { actionId: "fix", clientRequestId: "fix", purpose: "修正原配置" };
  await expect(agent.apply(waiting, action)).rejects.toMatchObject({ status: 403 });
  await service.decide(id, waiting.plan!.digest, false, actor, false, "补充回退条件");
  const revision = await current(id);
  expect(revision).toMatchObject({ status: "running", phase: "plan", plan: null });
  await agent.report(revision, { kind: "plan", phase: "plan", plan });
  const next = await current(id);
  expect(next.plan!.digest).not.toBe(waiting.plan!.digest);
  await expect(service.decide(id, waiting.plan!.digest, true, actor)).rejects.toMatchObject({ status: 409 });
  await service.decide(id, next.plan!.digest, true, actor);
  expect((await agent.apply(await current(id), action)).status).toBe("succeeded");
  await agent.report(await current(id), {
    kind: "apply",
    phase: "apply",
    applicable: true,
    success: true,
    summary: "修正配置",
  });
  await expect(
    agent.report(await current(id), {
      kind: "observation",
      phase: "verify",
      judgment: {
        effect: "recovered",
        summary: "使用过期证据",
        evidence_ids: [probe.evidenceId],
        goals: { runtime: { effect: "recovered", evidence_ids: [probe.evidenceId] } },
      },
    }),
  ).rejects.toMatchObject({ status: 422 });
  const after = await agent.inspect(await current(id), {
    operation: "process_list",
    clientRequestId: "after",
    purpose: "检查启动结果",
  });
  await agent.report(await current(id), {
    kind: "observation",
    phase: "verify",
    judgment: {
      effect: "recovered",
      summary: "原启动入口运行正常",
      goals: { runtime: { effect: "recovered", evidence_ids: [after.evidenceId] } },
      evidence_ids: [after.evidenceId],
    },
  });
  expect(ticketView(await current(id), "https://host.invalid").outcome).toBe("resolved");
  expect(runtime.sendMessage).not.toHaveBeenCalled();
  const review = { layer: "effect" as const, correct: false, reason: "进程仍然定期退出", evidence_ids: [after.evidenceId] };
  await service.annotate(id, actor, review);
  const view = ticketView(await current(id), "https://host.invalid");
  expect(view.ownerReview).toMatchObject({ correct: false, reason: review.reason, evidenceIds: review.evidence_ids });
  expect(await db.query("SELECT task_id FROM ce_tasks WHERE task_type = 'session_recovery'")).toEqual([]);
});

it.each(["applied", "not_applied"])(
  "reconciles a stopped environment write as %s without replay or revival",
  async (outcome) => {
    const { service, agent, current, now, actor, runtime, plan, request, db, target } = fixture();
    async function approved(ticketId: string) {
      const ticket = assignment({ ticketId, target: request.target, description: "启动异常", occurredAt: now });
      const { task_id: id } = await service.submit(
        { ...ticket, trace_id: ticketId === "second" ? "other" : "same" },
        new AbortController().signal,
      );
      await vi.waitFor(async () => expect((await current(id)).execution?.jobId).toBeTruthy());
      const read = await agent.inspect(await current(id), {
        operation: "process_list",
        clientRequestId: "inspect",
        purpose: "核实进程",
      });
      await agent.report(await current(id), {
        kind: "assessment",
        phase: "assess",
        decision: "environment",
        goals: { runtime: { effect: "unknown", evidence_ids: [] } },
        summary: "核实启动异常",
        evidence_ids: [read.evidenceId],
      });
      await agent.report(await current(id), { kind: "plan", phase: "plan", plan });
      await service.decide(id, (await current(id)).plan!.digest, true, actor);
      return { task: await current(id), read };
    }
    const source = await approved("first"),
      successor = await approved("second");
    const action = { actionId: "fix", clientRequestId: "fix", purpose: "执行修复" };
    let finish!: () => void;
    vi.mocked(runtime.executeShell).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = () => resolve({ status: "success", exitCode: 0, stdout: "late", stderr: "", durationMs: 1 });
        }),
    );
    const pending = agent.apply(source.task, action);
    await vi.waitFor(() => expect(finish).toBeTypeOf("function"));
    await service.terminate(source.task.taskId, actor);
    finish();
    const unknown = await pending;
    expect(unknown.status).toBe("unknown");
    const blocked = () => expect(agent.apply(successor.task, action)).rejects.toMatchObject({ code: "runtime_write_busy" });
    await blocked();
    const original = await current(source.task.taskId);
    const app = express();
    let principal = actor;
    app.use(createRepairRouter(host, async () => principal));
    const server = app.listen(0, "127.0.0.1");
    await new Promise((resolve) => server.once("listening", resolve));
    const url =
      "http://127.0.0.1:" + (server.address() as { port: number }).port + "/repairs/" + original.taskId + "/reconcile-write";
    const post = async (evidence: string, decision = outcome) => {
      const response = await fetch(url, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          sourceToolCallId: unknown.toolCallId,
          evidenceToolCallId: evidence,
          summary: "已核实现场进程与操作结果",
          outcome: decision,
        }),
      });
      return { status: response.status, body: await response.json() };
    };
    try {
      expect((await post(successor.read.toolCallId)).status).toBe(422);
      // Audit timestamps have second precision. Advance beyond the interrupted write.
      const clock = vi.spyOn(Date, "now").mockReturnValue(Date.now() + 2000);
      const device = target.deviceId;
      const check = await (async () => {
        try {
          target.deviceId = "different-instance";
          const foreign = await approved("other-instance");
          target.deviceId = device;
          expect((await post(foreign.read.toolCallId)).status).toBe(422);
          return await agent.inspect(successor.task, {
            operation: "process_list",
            clientRequestId: "after",
            purpose: "核实取消结果",
          });
        } finally {
          target.deviceId = device;
          clock.mockRestore();
        }
      })();
      expect((await post(check.toolCallId, "unknown")).status).toBe(422);
      principal = { userId: "other", isAdmin: true };
      expect((await post(check.toolCallId)).status).toBe(403);
      principal = actor;
      target.deviceId = "changed";
      expect((await post(check.toolCallId)).status).toBe(409);
      target.deviceId = device;
      await blocked();
      const [settled, retry] = await Promise.all([post(check.toolCallId), post(check.toolCallId)]);
      expect(settled.status).toBe(200);
      expect(retry).toEqual(settled);
      expect((await post(check.toolCallId, outcome === "applied" ? "not_applied" : "applied")).status).toBe(409);
      expect((await agent.toolGet(original, unknown.toolCallId)).status).toBe("unknown");
      expect((await agent.toolGet(original, settled.body.toolCallId)).result).toMatchObject({
        sourceToolCallId: unknown.toolCallId,
        outcome,
        evidenceToolCallIds: [check.toolCallId],
      });
      expect((await current(original.taskId)).status).toBe("canceled");
      const related = await approved("same-incident");
      if (outcome === "applied")
        await expect(agent.apply(related.task, action)).rejects.toMatchObject({ code: "related_repair" });
      else expect((await agent.apply(related.task, action)).status).toBe("succeeded");
      expect((await agent.apply(successor.task, action)).status).toBe("succeeded");
    } finally {
      server.close();
    }
  },
);

it("keeps a mixed V2 ticket open after a workaround and routes a proven code defect upstream", async () => {
  const { service, agent, current, inspect, now, runtime, request } = fixture();
  const ticket = assignment({
    ticketId: "mixed",
    target: request.target,
    sessionKey: request.session_key,
    description: "查询结果并修复 CLI",
    occurredAt: now,
  });

  const { task_id: id } = await service.submit(ticket, new AbortController().signal);
  await vi.waitFor(async () => expect((await current(id)).execution?.jobId).toBeTruthy());
  const read = await inspect(await current(id));
  const sent = await agent.retryMessage(await current(id), {
    clientRequestId: "advice",
    purpose: "继续查询",
    message: "使用备用入口查询",
  });
  await agent.report(await current(id), {
    kind: "assessment",
    phase: "assess",
    decision: "message",
    goals: { session: { effect: "unknown", evidence_ids: [] }, runtime: { effect: "unknown", evidence_ids: [] } },
    summary: "先恢复查询",
    evidence_ids: [read.evidenceId, sent.evidenceId],
  });
  const record = await inspect(await current(id), "after");
  const session = { effect: "recovered", evidence_ids: [record.evidenceId] };
  const runtimeGoal = { effect: "not_recovered", evidence_ids: [record.evidenceId] };
  for (const goals of [{ session }, { session, runtime: runtimeGoal }, { session, runtime: session }]) {
    await expect(
      agent.report(await current(id), {
        kind: "observation",
        phase: "observe",
        judgment: {
          delivery: "confirmed",
          response: "acted",
          effect: "recovered",
          summary: "只完成查询",
          evidence_ids: [record.evidenceId],
          goals,
        },
      }),
    ).rejects.toMatchObject({ status: 422 });
  }
  await agent.report(await current(id), {
    kind: "observation",
    phase: "observe",
    judgment: {
      delivery: "confirmed",
      response: "acted",
      effect: "not_recovered",
      summary: "数据已交付，CLI 仍失败",
      goals: { session, runtime: runtimeGoal },
      evidence_ids: [record.evidenceId],
    },
  });
  const task = await current(id);
  expect(ticketView(task, "https://host.invalid")).toMatchObject({
    outcome: "processing",
    phase: "plan",
    summary: "数据已交付，CLI 仍失败",
  });
  const blocked = { kind: "blocked", phase: "plan", reason: "code_defect", summary: "CLI 固定参数有误，交由上游修复" };
  await expect(agent.report(task, { ...blocked, evidence_ids: [] })).rejects.toMatchObject({ status: 422 });
  await agent.report(task, { ...blocked, evidence_ids: [record.evidenceId] });
  expect(ticketView(await current(id), "https://host.invalid")).toMatchObject({
    outcome: "code_defect",
    nextActor: "upstream",
  });
  expect(runtime.sendMessage).toHaveBeenCalledTimes(1);
});

it("deduplicates original event IDs even after target changes, and rejects a conflicting body", async () => {
  const body = assignment({ ticketId: "a", target: request.target, description: "定位", occurredAt: now });
  const signal = new AbortController().signal;
  const first = await host.tasks.submit(body, signal);
  await host.dispose();
  target.deviceId = "other";
  expect(await host.tasks.submit(body, signal)).toEqual(first);
  expect(submissions).toHaveLength(1);
  await expect(host.tasks.submit({ ...body, fault_at_ms: now + 1 }, signal)).rejects.toMatchObject({ status: 409 });
  const row = await current(first.task_id);
  const before = ticketView(row, host.publicBaseUrl).version;
  await host.agent.heartbeat(row.taskId, row.execution!.executionId, submissions[0].input.credentials.executionTicket);
  expect(ticketView(await current(row.taskId), host.publicBaseUrl).version).toBe(before);
  const [stored] = await db.query<{ config_json: string }>("SELECT config_json FROM ce_tasks WHERE task_id=?", [row.taskId]);
  const changed = { ...JSON.parse(stored.config_json), controlPlaneEnvironment: "prod" };
  await db.exec("UPDATE ce_tasks SET config_json=? WHERE task_id=?", [JSON.stringify(changed), row.taskId]);
  await expect(current(row.taskId)).rejects.toMatchObject({ status: 404 });
});
it("retains per-action receipts for the same fault and does not suppress unrelated actions", async () => {
  const { service, agent } = fixture();
  const submit = async (id: string) => {
    const body = {
      ...assignment({
        ticketId: id,
        description: "同一故障",
        target: request.target,
        occurredAt: now,
        sessionKey: request.session_key,
      }),
      trace_id: "trace",
    };
    const { task_id } = await service.submit(body, new AbortController().signal);
    await host.dispose();
    return current(task_id);
  };
  const earlier = await submit("a"),
    later = await submit("b");
  await guardTicketWrite(db, earlier, "retry_message", undefined, "runtime_repair");
  await expect(guardTicketWrite(db, later, "retry_message", undefined, "runtime_repair")).rejects.toMatchObject({
    code: "related_repair",
  });
  await expect(guardTicketWrite(db, later, "apply_action", undefined, "runtime_repair")).rejects.toMatchObject({
    code: "related_repair",
  });
  const sent = await agent.retryMessage(earlier, { clientRequestId: "m", message: "继续查询", purpose: "恢复查询" });
  await agent.report(await current(earlier.taskId), {
    kind: "assessment",
    phase: "assess",
    decision: "message",
    goals: { session: { effect: "unknown", evidence_ids: [] } },
    summary: "继续查询",
    evidence_ids: [sent.evidenceId],
  });
  const read = await agent.sessionRead(await current(earlier.taskId), { clientRequestId: "read", purpose: "核实验效" });
  await agent.report(await current(earlier.taskId), {
    kind: "observation",
    phase: "observe",
    judgment: {
      delivery: "confirmed",
      response: "acted",
      effect: "recovered",
      summary: "任务已恢复",
      goals: { session: { effect: "recovered", evidence_ids: [read.evidenceId] } },
      evidence_ids: [read.evidenceId],
    },
  });
  expect((await current(earlier.taskId)).status).toBe("completed");
  await expect(guardTicketWrite(db, later, "retry_message", undefined, "runtime_repair")).rejects.toMatchObject({
    code: "related_repair",
  });
  await guardTicketWrite(db, later, "apply_action", undefined, "runtime_repair");
});

it("blocks duplicate V2 intervention for an active diagnosis on the exact runtime", async () => {
  const { service, agent } = fixture();
  const first = {
    taskId: "SR-first",
    request,
    status: "running",
    controlPlaneEnvironment: "pre",
    level: "approval",
    runtimeTarget: recoveryTargetSnapshot(target),
    phase: "assess",
    timeline: [],
    evidence: [],
    version: 1,
  };
  await repo.createTaskWithStep({
    task: {
      taskId: first.taskId,
      taskType: "session_recovery",
      userId: "owner",
      botId: "default",
      createdBy: "system",
      taskName: "会话自愈",
      remark: recoveryEventRemark(request.event_id),
      configJson: JSON.stringify(first),
    },
    step: { stepId: "SR-first-1", stepType: "session_recovery_assess", stepNo: 1, command: "session_recovery" },
  });
  const ticket = assignment({
    ticketId: request.event_id,
    target: request.target,
    sessionKey: request.session_key,
    description: "查询失败",
    occurredAt: now,
  });
  const { task_id } = await service.submit(ticket, new AbortController().signal);
  await vi.waitFor(async () => expect((await current(task_id)).execution?.jobId).toBeTruthy());
  const later = await current(task_id);
  const baseline = await agent.bootstrap(later);
  expect(baseline).toMatchObject({ relatedRecovery: { taskId: first.taskId, status: "running" } });
  expect(baseline.task.request).not.toHaveProperty("diagnosis");
  await expect(guardTicketWrite(db, later, "retry_message", undefined, "runtime_repair")).rejects.toMatchObject({
    code: "related_repair",
  });
  await guardTicketWrite(db, first, "retry_message", undefined, "session_recovery");
  await guardTicketWrite(
    db,
    { ...later, runtimeTarget: { ...later.runtimeTarget!, fingerprint: "different" } },
    "retry_message",
    undefined,
    "runtime_repair",
  );
  expect(runtime.sendMessage).not.toHaveBeenCalled();
});

async function active(id: string, sessionKey?: string) {
  const { task_id } = await host.tasks.submit(
    assignment({ ticketId: id, sessionKey, description: "启动失败", occurredAt: now, target: request.target }),
    new AbortController().signal,
  );
  await host.dispose();
  const task = await current(task_id);
  const read = await host.agent.inspect(task, { operation: "process_list", clientRequestId: "before", purpose: "核实进程" });
  return { task: await current(task_id), id: task_id, ids: [read.evidenceId] };
}
async function waitingPlan(id: string) {
  const s = await active(id);
  await host.agent.report(s.task, {
    kind: "assessment",
    phase: "assess",
    decision: "environment",
    summary: "修复环境",
    evidence_ids: s.ids,
    goals: { runtime: { effect: "not_recovered", evidence_ids: s.ids } },
  });
  await host.agent.report(await current(s.id), { phase: "plan", kind: "plan", plan });
  return current(s.id);
}

it("rejects changed instances before resuming an approved plan and rejects cross-business IDs", async () => {
  const task = await waitingPlan("change");
  target.deviceId = "replaced";
  await expect(host.tasks.decide(task.taskId, task.plan!.digest, true, actor)).rejects.toMatchObject({ status: 409 });
  expect((await current(task.taskId)).status).toBe("waiting_owner");
  expect(submissions).toHaveLength(1);
  await expect(current("SR-" + task.taskId.slice(3))).rejects.toMatchObject({ status: 404 });
  expect(await new SessionRecoveryTaskRepository(db, repo, artifactStore).find(task.taskId)).toBeNull();
});
it("holds capacity until remote exit, defers an accepted resumption when full, and stops dispatch on lease loss", async () => {
  const task = await waitingPlan("waiting");
  const schedule = async () =>
    (
      await db.query<{ capacity_state: string; capacity_retry_at_ms: number | null }>(
        "SELECT * FROM insight_session_recovery_schedule WHERE task_id=?",
        [task.taskId],
      )
    )[0];
  await host.agent.report(task, { kind: "release", phase: "plan" });
  await host.tasks.maintenance(() => {});
  expect((await schedule()).capacity_state).toBe("releasing");
  ais.getJobStatusDetail.mockResolvedValue({ status: "success", rawStatus: "SUCCESS" });
  await db.exec("UPDATE insight_session_recovery_schedule SET next_check_at_ms=0 WHERE task_id=?", [task.taskId]);
  await host.tasks.maintenance(() => {});
  expect((await schedule()).capacity_state).toBe("free");
  await db.exec("UPDATE ce_app_config SET config_json=? WHERE config_key='runtime_repair_quota'", [
    JSON.stringify({ bot: 1, total: 1000 }),
  ]);
  await active("other");
  await host.tasks.decide(task.taskId, task.plan!.digest, true, actor);
  await host.dispose();
  expect(submissions).toHaveLength(2);
  expect((await current(task.taskId)).phase).toBe("apply");
  expect((await schedule()).capacity_retry_at_ms).toBeGreaterThan(Date.now());
  await db.exec("UPDATE ce_app_config SET config_json=? WHERE config_key='runtime_repair_quota'", [
    JSON.stringify({ bot: 5, total: 1000 }),
  ]);
  await db.exec("UPDATE insight_session_recovery_schedule SET capacity_retry_at_ms=0,next_check_at_ms=0 WHERE task_id=?", [
    task.taskId,
  ]);
  const lost = () => {
    throw new Error("lost");
  };
  await expect(host.tasks.maintenance(lost)).rejects.toThrow("lost");
  expect(submissions).toHaveLength(2);
  await host.tasks.maintenance(() => {});
  expect(submissions).toHaveLength(3);
  expect((await schedule()).capacity_state).toBe("held");
});
it.each(["materials", "transfer", "failure", "permission"])("notifies only for actionable cases: %s", async (kind) => {
  const { task, ids, id } = await active(kind);
  const handoff = { summary: "缺少资料", instructions: "请在原会话提供文件", reason: "owner_material_needed" };
  await host.agent.report(task, {
    phase: "assess",
    kind: kind === "failure" ? "blocked" : "owner_handoff",
    summary: "无法继续",
    evidence_ids: ids,
    ...(kind === "materials" && { handoff }),
    ...(kind === "permission" && { owner_request: { reason: "permission", instructions: "申请文档权限" } }),
  });
  const saved = await current(id);
  if (kind === "failure" || kind === "transfer") {
    expect(notifier.sendCard).not.toHaveBeenCalled();
    expect(saved.status).not.toBe("waiting_owner");
    return;
  }
  expect(notifier.sendCard).toHaveBeenCalledTimes(1);
  const card = notifier.sendCard.mock.calls[0][0];
  expect(JSON.stringify(card)).not.toMatch(/自愈|V2/);
  expect(card.cardParamMap.task_url).toContain("/evolve/repair-runs/" + id);
  expect(card.cardParamMap.confirm_visible).toBe(String(kind === "permission"));
  expect(saved.status).toBe(kind === "permission" ? "waiting_owner" : "completed");
  if (kind === "permission") {
    expect(card.outTrackId).toBe("rr-owner:pre:" + id);
    await host.tasks.confirmOwner(id, saved.ownerRequest!.requestId, actor);
    await host.tasks.confirmOwner(id, saved.ownerRequest!.requestId, actor);
    expect(notifier.updateCard).toHaveBeenCalledTimes(1);
  }
});
it.each([undefined, request.session_key])("resumes an unknown result with runtime evidence (%s)", async (sessionKey) => {
  const { task, id, ids } = await active("verify", sessionKey);
  await host.agent.report(task, {
    phase: "assess",
    kind: "assessment",
    decision: "observe",
    summary: "核实运行",
    evidence_ids: ids,
    goals: { runtime: { effect: "unknown", evidence_ids: [] } },
  });
  const clock = vi.spyOn(Date, "now").mockReturnValue(Date.now() + 21000);
  try {
    const currentTask = await current(id);
    await host.agent.report(currentTask, {
      kind: "observation",
      phase: "observe",
      judgment: {
        effect: "unknown",
        summary: "仍在观察",
        goals: { runtime: { effect: "unknown", evidence_ids: [] } },
        evidence_ids: [],
      },
    });
    expect((await current(id)).status).toBe("waiting_effect");
    ais.getJobStatusDetail.mockResolvedValue({ status: "success", rawStatus: "SUCCESS" });
    await host.tasks.maintenance(() => {});
    expect(submissions).toHaveLength(2);
    const fresh = await current(id);
    expect(fresh.requiresFreshObservation).toBe(true);
    const read = await host.agent.inspect(fresh, {
      operation: "process_list",
      clientRequestId: "again",
      purpose: "再次核实进程",
    });
    await host.agent.report(await current(id), {
      kind: "observation",
      phase: "observe",
      judgment: {
        effect: "recovered",
        summary: "恢复",
        goals: { runtime: { effect: "recovered", evidence_ids: [read.evidenceId] } },
        evidence_ids: [read.evidenceId],
      },
    });
    expect(ticketView(await current(id), host.publicBaseUrl).outcome).toBe("resolved");
    expect(notifier.sendCard).not.toHaveBeenCalled();
  } finally {
    clock.mockRestore();
  }
});

it("allows administrators to inspect but never to decide or write as the owner", async () => {
  const task = await waitingPlan("readonly"),
    id = task.taskId,
    admin = { userId: "admin", isAdmin: true };
  expect((await host.tasks.detail(id, admin)).taskId).toBe(id);
  for (const run of [
    () => host.tasks.decide(id, task.plan!.digest, true, admin),
    () => host.tasks.confirmOwner(id, "unknown", admin),
    () => host.tasks.annotate(id, admin, { layer: "effect", correct: true, reason: "checked" }),
    () => host.tasks.terminate(id, admin),
  ])
    await expect(run()).rejects.toMatchObject({ status: 403 });
  expect((await current(id)).version).toBe(task.version);
});
it("rejects re-labeled pre-message evidence and still requires delivery fields after sending", async () => {
  const { task_id: id } = await host.tasks.submit(
    assignment({
      ticketId: "fresh",
      target: request.target,
      description: "恢复查询",
      occurredAt: now,
      sessionKey: request.session_key,
    }),
    new AbortController().signal,
  );
  await host.dispose();
  const before = await inspect(await current(id));
  const sent = await host.agent.retryMessage(await current(id), {
    clientRequestId: "advice",
    purpose: "继续查询",
    message: "请继续查询",
  });
  await host.agent.report(await current(id), {
    kind: "assessment",
    phase: "assess",
    decision: "message",
    summary: "继续查询",
    goals: { session: { effect: "not_recovered", evidence_ids: [before.evidenceId] } },
    evidence_ids: [before.evidenceId, sent.evidenceId],
  });
  const task = await current(id);
  expect((await host.agent.bootstrap(task)).hasDelivery).toBe(true);
  const observe = async (evidenceId: string, fields: object) =>
    host.agent.report(await current(id), {
      phase: "observe",
      kind: "observation",
      judgment: {
        ...fields,
        summary: "已完成",
        effect: "recovered",
        goals: { session: { effect: "recovered", evidence_ids: [evidenceId] } },
        evidence_ids: [evidenceId],
      },
    });
  await expect(observe(before.evidenceId, { delivery: "unconfirmed", response: "none" })).rejects.toMatchObject({
    status: 422,
  });
  const after = await inspect(task, "after");
  await expect(observe(after.evidenceId, {})).rejects.toMatchObject({ status: 422 });
  await expect(observe(before.evidenceId, { delivery: "confirmed", response: "acted" })).rejects.toMatchObject({ status: 422 });
  await observe(after.evidenceId, { delivery: "confirmed", response: "acted" });
  expect(ticketView(await current(id), host.publicBaseUrl).outcome).toBe("resolved");
});
it("distinguishes failed apply from an earlier negative observation without message receipts", async () => {
  const { task, id, ids } = await active("failure");
  expect((await host.agent.bootstrap(task)).hasDelivery).toBe(false);
  const goals = { runtime: { effect: "not_recovered", evidence_ids: ids } };
  await host.agent.report(task, {
    phase: "assess",
    kind: "assessment",
    decision: "observe",
    summary: "核实",
    evidence_ids: ids,
    goals,
  });
  await host.agent.report(await current(id), {
    phase: "observe",
    kind: "observation",
    judgment: { summary: "服务异常", effect: "not_recovered", evidence_ids: ids, goals },
  });
  expect((await current(id)).judgment).not.toHaveProperty("delivery");
  await host.agent.report(await current(id), { phase: "plan", kind: "plan", plan });
  await host.tasks.decide(id, (await current(id)).plan!.digest, true, actor);
  await host.dispose();
  await host.agent.report(await current(id), {
    phase: "apply",
    kind: "apply",
    summary: "执行失败",
    success: false,
    applicable: true,
  });
  expect(ticketView(await current(id), host.publicBaseUrl)).toMatchObject({
    outcome: "failed",
    summary: "执行失败",
    unresolved: ["runtime"],
  });
});

import { monitorExecutionType, reconcileAgentExecutions } from "../../common/agent-execution-monitor.js";
it("only one instance scans and stops per business, and a busy Repair scan does not block self-healing", async () => {
  const { task } = await active("lease");
  const report = vi.fn();
  const deps = {
    db,
    repo,
    nowSeconds: () => task.execution!.leaseExpiresAt + 1,
    controlPlaneEnvironment: "pre" as const,
    providers: { runtime_repair: ais, session_recovery: ais },
    handlers: { runtime_repair: report, session_recovery: report },
  };
  let finish!: () => void;
  ais.getJobStatusDetail.mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        finish = () => resolve({ status: "running" });
      }),
  );
  const first = monitorExecutionType(deps, "runtime_repair");
  await vi.waitFor(() => expect(finish).toBeTypeOf("function"));
  const scan = vi.spyOn(db, "query");
  try {
    await monitorExecutionType(deps, "runtime_repair");
    await monitorExecutionType(deps, "session_recovery");
    expect(
      scan.mock.calls.filter(([sql]) => sql.includes("FROM ce_steps s JOIN ce_tasks")).map(([, args]) => args?.[0]),
    ).toEqual(["session_recovery"]);
  } finally {
    finish();
    await first;
  }
  await monitorExecutionType(deps, "runtime_repair");
  expect(ais.stopExecution).toHaveBeenCalledOnce();
  expect(report).toHaveBeenCalledOnce();
});
it("rolls back failed execution registration, then takes over expired never-dispatched work", async () => {
  await db.exec(
    "CREATE TRIGGER interrupt_step BEFORE INSERT ON ce_steps WHEN NEW.step_type='agent_execution' BEGIN SELECT RAISE(ABORT,'crash'); END",
  );
  const { task_id: id } = await host.tasks.submit(
    assignment({ ticketId: "crash", description: "接管", occurredAt: now, target: request.target }),
    new AbortController().signal,
  );
  await host.dispose();
  expect((await current(id)).execution).toBeUndefined();
  expect(submissions).toHaveLength(0);
  await db.exec("DROP TRIGGER interrupt_step");
  // Simulate a worker dying immediately after the reservation commit without a dispatch.
  const reserve = RuntimeRepairRepository.prototype.reserveExecution;
  vi.spyOn(RuntimeRepairRepository.prototype, "reserveExecution").mockImplementationOnce(async function (
    this: RuntimeRepairRepository,
    ...args
  ) {
    await reserve.call(this, ...args);
    return null;
  });
  await host.tasks.maintenance(() => {});
  const pending = await current(id);
  expect(pending.execution?.dispatchState).toBe("not_sent");
  const expiry = pending.execution!.leaseExpiresAt * 1000;
  const [scheduled] = await db.query(
    "SELECT next_check_at_ms,capacity_state FROM insight_session_recovery_schedule WHERE task_id=?",
    [id],
  );
  expect(scheduled).toMatchObject({ next_check_at_ms: expiry, capacity_state: "held" });
  expect(await db.query("SELECT step_id FROM ce_steps WHERE task_id=? AND step_type='agent_execution'", [id])).toHaveLength(1);
  // Even loss of the execution row cannot strand the original reservation.
  await db.exec("DELETE FROM ce_steps WHERE task_id=? AND step_type='agent_execution'", [id]);
  const clock = vi.spyOn(Date, "now").mockReturnValue(expiry - 1);
  await host.tasks.maintenance(() => {});
  expect((await current(id)).execution?.state).not.toBe("ended");
  expect(submissions).toHaveLength(0);
  clock.mockReturnValue(expiry + 1);
  await host.tasks.maintenance(() => {});
  const retry = await current(id);
  expect(retry.execution!.state).toBe("ended");
  expect(retry.executionRetry?.retryAt).toBeGreaterThan(Date.now());
  clock.mockReturnValue(retry.executionRetry!.retryAt + 1);
  await host.tasks.maintenance(() => {});
  expect(submissions).toHaveLength(1);
  expect((await current(id)).executionNo).toBe(2);
});

it("routes actionable Repair notices by plane and own switch only, even when cards are off", async () => {
  const configure = async (key: string, enabled: number, routes: object) => {
    await db.exec("INSERT OR REPLACE INTO ce_app_config(config_key,config_json,enabled,version) VALUES(?,?,?,1)", [
      key,
      JSON.stringify({ routes }),
      enabled,
    ]);
  };
  const route = (name: string) => ({ webhook: "https://group.invalid/" + name, timeout_seconds: 5 });
  await configure("session_recovery_notification_routes", 1, { pre: route("self-healing") });
  await waitingPlan("missing");
  await configure("runtime_repair_notification_routes", 0, { pre: route("disabled") });
  await waitingPlan("disabled");
  await configure("runtime_repair_notification_routes", 1, { prod: route("prod") });
  await waitingPlan("wrong-plane");
  expect(notifier.sendGroup).not.toHaveBeenCalled();
  expect(notifier.sendCard).toHaveBeenCalledTimes(3);
  await configure("runtime_repair_notification_routes", 1, { pre: route("repair"), prod: route("prod") });
  await db.exec("UPDATE ce_app_config SET enabled=0 WHERE config_key='runtime_repair_cards'");
  notifier.sendGroup.mockRejectedValueOnce(new Error("delivery unavailable"));
  const pending = await waitingPlan("configured");
  expect(pending.status).toBe("waiting_owner");
  expect(notifier.sendGroup).toHaveBeenCalledExactlyOnceWith(
    expect.objectContaining({
      webhook: "https://group.invalid/repair",
      timeoutSeconds: 5,
      text: expect.stringContaining(pending.taskId),
    }),
  );
  expect(JSON.stringify(notifier.sendGroup.mock.calls)).not.toMatch(/自愈|V2/);
  expect(notifier.sendCard).toHaveBeenCalledTimes(3);
  const { task, ids } = await active("silent");
  await host.agent.report(task, { kind: "blocked", phase: "assess", summary: "无法修复", evidence_ids: ids });
  expect(notifier.sendGroup).toHaveBeenCalledOnce();
});

it("never dispatches or reserves after a failed governance link and redelivers exactly once", async () => {
  const input = assignment({ ticketId: "governance:atomic", description: "环境异常", target: request.target, occurredAt: now });
  const signal = new AbortController().signal;
  const failure = new Error("stale governance version");
  const submit = host.governance.submit;
  await expect(
    submit(input, signal, async (tx, id) => {
      expect(await tx.query("SELECT task_id FROM ce_tasks WHERE task_id=?", [id])).toHaveLength(1);
      expect(submissions).toHaveLength(0);
      throw failure;
    }),
  ).rejects.toBe(failure);
  await host.dispose();
  for (const table of ["ce_tasks", "ce_steps", "insight_session_recovery_schedule"]) {
    expect(await db.query("SELECT task_id FROM " + table)).toHaveLength(0);
  }
  expect(submissions).toHaveLength(0);
  const link = vi.fn();
  const accepted = await submit(input, signal, link);
  await host.dispose();
  expect(await submit(input, signal, link)).toEqual(accepted);
  expect(link).toHaveBeenCalledOnce();
  expect(submissions).toHaveLength(1);
});
it("reports unresolved for a negative verification after successful apply", async () => {
  const task = await waitingPlan("unresolved");
  const id = task.taskId;
  await host.tasks.decide(id, task.plan!.digest, true, actor);
  await host.dispose();
  await host.agent.report(await current(id), {
    kind: "apply",
    phase: "apply",
    applicable: true,
    success: true,
    summary: "完成环境修复",
  });
  const read = await host.agent.inspect(await current(id), {
    operation: "process_list",
    purpose: "确认原服务",
    clientRequestId: "verify",
  });
  const ids = [read.evidenceId];
  await host.agent.report(await current(id), {
    kind: "observation",
    phase: "verify",
    judgment: {
      effect: "not_recovered",
      summary: "进程仍未启动",
      evidence_ids: ids,
      goals: { runtime: { effect: "not_recovered", evidence_ids: ids } },
    },
  });
  expect(ticketView(await current(id), host.publicBaseUrl)).toMatchObject({ outcome: "unresolved", unresolved: ["runtime"] });
});

it.each([
  "AIS token/projectName 未配置",
  'AIS executeSnapshot 失败: {"success":false,"errorCode":"DENIED"}',
  "AIS executeSnapshot HTTP 403: denied",
])("retries a proven dispatch rejection exactly once when due: %s", async (message) => {
  ais.execute.mockRejectedValueOnce(new Error(message));
  const { task_id: id } = await host.tasks.submit(
    assignment({ ticketId: "rejected", target: request.target, occurredAt: now, description: "显式拒绝" }),
    new AbortController().signal,
  );
  await host.dispose();
  const pending = await current(id);
  expect(pending).toMatchObject({
    status: "running",
    execution: { dispatchState: "not_sent", state: "ended" },
    executionRetry: { failures: 1 },
  });
  expect(ais.execute).toHaveBeenCalledOnce();
  vi.spyOn(Date, "now").mockReturnValue(pending.executionRetry!.retryAt + 1);
  await host.tasks.maintenance(() => {});
  await host.tasks.maintenance(() => {});
  expect(ais.execute).toHaveBeenCalledTimes(2);
  expect((await current(id)).execution).toMatchObject({ dispatchState: "submitted", jobId: "job-1" });
});
it.each([
  "timeout",
  "AIS executeSnapshot HTTP 503: unavailable",
  'AIS executeSnapshot 失败: {"success":true,"data":{}}',
  "AIS executeSnapshot 返回非 JSON: invalid",
])("does not promise a retry or release capacity after an uncertain dispatch: %s", async (message) => {
  ais.execute.mockRejectedValueOnce(new Error(message));
  const { task_id: id } = await host.tasks.submit(
    assignment({ ticketId: "lost", target: request.target, occurredAt: now, description: "无派发回执" }),
    new AbortController().signal,
  );
  await host.dispose();
  const failed = await current(id);
  expect(failed).toMatchObject({ status: "failed", execution: { dispatchState: "unknown", state: "ended" } });
  expect(failed.executionRetry).toBeUndefined();
  expect(ticketView(failed, host.publicBaseUrl)).toMatchObject({
    outcome: "failed",
    summary: expect.stringContaining("未确认"),
  });
  expect(
    await db.query("SELECT error_code,retryable FROM ce_steps WHERE task_id=? AND step_type='agent_execution'", [id]),
  ).toEqual([{ error_code: "AIS_DISPATCH_UNKNOWN", retryable: 0 }]);
  vi.spyOn(Date, "now").mockReturnValue(Date.now() + 3600000);
  await host.tasks.maintenance(() => {});
  await host.tasks.maintenance(() => {});
  expect(ais.execute).toHaveBeenCalledOnce();
  expect(
    (await db.query("SELECT capacity_state FROM insight_session_recovery_schedule WHERE task_id=?", [id]))[0],
  ).toMatchObject({ capacity_state: "releasing" });
});

it("does not retry when the monitor finds an expired dispatch with no receipt", async () => {
  let reject!: (error: Error) => void;
  ais.execute.mockImplementationOnce(
    () =>
      new Promise((_resolve, fail) => {
        reject = fail;
      }),
  );
  const { task_id: id } = await host.tasks.submit(
    assignment({ ticketId: "monitor", target: request.target, occurredAt: now, description: "派发中断" }),
    new AbortController().signal,
  );
  await vi.waitFor(() => expect(reject).toBeTypeOf("function"));
  try {
    const pending = await current(id);
    expect(pending.execution?.dispatchState).toBe("unknown");
    await reconcileAgentExecutions({
      db,
      repo,
      controlPlaneEnvironment: "pre",
      nowSeconds: () => pending.execution!.leaseExpiresAt + 1,
      handlers: { runtime_repair: host.agent.handleAisStatus },
      providers: { runtime_repair: ais },
    });
    expect(await current(id)).toMatchObject({ status: "failed", execution: { state: "ended", dispatchState: "unknown" } });
    await host.tasks.maintenance(() => {});
    expect(ais.execute).toHaveBeenCalledOnce();
  } finally {
    reject(new Error("lost receipt"));
    await host.dispose();
  }
});
