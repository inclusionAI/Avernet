import express from "express";
import { stoppedWriteReconciler } from "../../repair-v2/stopped-write.js";
import { createSessionRecoveryRouter } from "../../../../routes/session-recovery.js";
import type { ResolvedBotTarget } from "@avernet/clawweb-shared/server/services/bot-runtime";
import { expect, it, vi } from "vitest";
import { guardTicketWrite } from "../../../../repositories/repair/ticket-write-guard.js";
import { parseRequest } from "../validation.js";
import { ticketView } from "../../repair-v2/ticket.js";
import type { SessionRecoveryTaskService } from "../task-service.js";
import type { SessionRecoveryAgentService } from "../agent-service.js";
import type { RecoveryStoredTask, RecoveryPlan } from "../task-contracts.js";
import type { IDatabase } from "@avernet/clawweb-shared/server/db";

// Stored V2 tasks must still be executable after retiring the old HTTP transport.
function storedRepair(input: { ticketId: string; target: unknown; description: string; occurredAt: number;
  sessionKey?: string; diagnosisEventId?: string }) {
  const key = "rv2-" + input.ticketId;
  return { ...parseRequest({ event_id: key, delivery_key: key, tc_fault_label: null, target: input.target,
    session_key: input.sessionKey, diagnosis: input.description, fault_at_ms: input.occurredAt, execution_level: "approval" },
    { allowMissingSession: true }),
    ticket: { ticketId: input.ticketId, description: input.description, diagnosisEventId: input.diagnosisEventId } };
}

export function registerTicketTests(fixture: () => {
  service: SessionRecoveryTaskService;
  agent: SessionRecoveryAgentService;
  current: (id: string) => Promise<RecoveryStoredTask>;
  inspect: (task: RecoveryStoredTask, key?: string) => Promise<{ evidenceId: string }>;
  now: number;
  notifier: { notify: unknown };
  actor: { userId: string; isAdmin: boolean };
  runtime: { sendMessage: unknown };
  plan: RecoveryPlan;
  submissions: unknown[];
  callbacks: unknown[];
  create: () => Promise<RecoveryStoredTask>;
  db: IDatabase;
  target: ResolvedBotTarget;
  request: { session_key: string; event_id: string; target: unknown };
}) {
  it("requires a new successful runtime check after permission confirmation without a session", async () => {
    const { service, agent, current, actor, now, request } = fixture();
    const repair = storedRepair({ ticketId: "permission", target: request.target, description: "启动故障", occurredAt: now });
    const { task_id: id } = await service.submitTicket({ ...repair, ticket: { ...repair.ticket, inputDigest: "permission" } }, new AbortController().signal);
    await vi.waitFor(async () => expect((await current(id)).execution?.jobId).toBeTruthy());
    const probe = { operation: "process_list", purpose: "核实启动状态", clientRequestId: "before" };
    const first = await agent.inspect(await current(id), probe);
    await agent.report(await current(id), { phase: "assess", kind: "owner_handoff", summary: "需要权限", evidence_ids: [first.evidenceId],
      owner_request: { reason: "permission", instructions: "请申请权限后确认" } });
    await service.confirmOwner(id, (await current(id)).ownerRequest!.requestId, actor);
    expect((await current(id)).requiresFreshObservation).toBe(true);
    const check = await agent.inspect(await current(id), { ...probe, clientRequestId: "after" });
    expect((await current(id)).requiresFreshObservation).toBe(false);
    await agent.report(await current(id), { phase: "assess", kind: "assessment", decision: "observe", summary: "已核实权限反馈",
      evidence_ids: [check.evidenceId], goals: { runtime: { effect: "unknown", evidence_ids: [] } } });
    expect((await current(id)).phase).toBe("observe");
  });

  it("runs a sessionless V2 environment repair with real storage and the existing approval and action gates", async () => {
    const { service, agent, current, inspect, now, notifier, actor, runtime, plan, submissions, callbacks, request } = fixture();
    const ticket = storedRepair({ ticketId: "test-1", target: request.target, description: "启动故障", occurredAt: now });
    const signal = new AbortController().signal;
    const { task_id: id } = await service.submitTicket(ticket, signal);
    await vi.waitFor(async () => expect((await current(id)).execution?.jobId).toBeTruthy());
    expect((await service.submitTicket(ticket, signal)).task_id).toBe(id);
    await expect(service.submitTicket({ ...ticket, fault_at_ms: now + 1 }, signal)).rejects.toMatchObject({ status: 409 });
    const task = await current(id);
    expect(submissions).toHaveLength(1);
    expect(submissions[0]).toMatchObject({ taskType: "session_recovery",
      runtime: { package: { packageId: "clawevolve-repair-v2" } } });
    expect(await agent.bootstrap(task)).toMatchObject({ tools: { session_read: false, trajectory_read: false, retry_message: false },
      task: { request: { ticket: { description: "启动故障" } } } });
    await expect(agent.retryMessage(task, { clientRequestId: "message", purpose: "测试禁止发送", message: "继续" })).rejects.toMatchObject({ status: 403 });
    await expect(inspect(task)).rejects.toMatchObject({ status: 403 });
    await expect(agent.inspect(task, { operation: "bcs_session", sessionKey: "other",
      clientRequestId: "bcs", purpose: "检查消息目标" })).rejects.toMatchObject({ status: 403 });
    await expect(agent.inspect(task, { operation: "fs_read", path: "/work/.openclaw/agents/main/sessions/log.jsonl",
      clientRequestId: "session-files", purpose: "检查会话文件" })).rejects.toMatchObject({ status: 403 });
    const probe = await agent.inspect(task, { operation: "process_list", clientRequestId: "before", purpose: "检查进程状态" });
    await agent.report(await current(id), { kind: "assessment", phase: "assess", decision: "environment",
      summary: "检查原环境的启动状态", evidence_ids: [probe.evidenceId] });
    await agent.report(await current(id), { kind: "plan", phase: "plan", plan: { ...plan,
      owner_cooperation: [{ request: "申请服务权限", basis: "服务明确拒绝访问" }] } });
    const detail = await service.detail(id, actor);
    expect(detail.request.ticket?.ticketId).toBe("test-1");
    expect(detail.plan?.owner_cooperation).toHaveLength(1);
    expect(detail.canOperate).toBe(true);
    const waiting = await current(id);
    expect(notifier.notify).toHaveBeenCalledWith(expect.objectContaining({ kind: "plan", ownerId: "owner", repairTicket: true, planDigest: waiting.plan!.digest }));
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
    await agent.report(await current(id), { kind: "apply", phase: "apply", applicable: true, success: true, summary: "修正配置" });
    const after = await agent.inspect(await current(id), { operation: "process_list", clientRequestId: "after", purpose: "检查启动结果" });
    await agent.report(await current(id), { kind: "observation", phase: "verify", judgment: { delivery: "unconfirmed", response: "none",
      effect: "recovered", summary: "原启动入口运行正常", evidence_ids: [after.evidenceId] } });
    expect(ticketView(await current(id), "https://host.invalid").outcome).toBe("resolved");
    expect(runtime.sendMessage).not.toHaveBeenCalled();
    const review = { layer: "effect" as const, correct: false, reason: "进程仍然定期退出", evidence_ids: [after.evidenceId] };
    await service.annotate(id, actor, review);
    const view = ticketView(await current(id), "https://host.invalid");
    expect(view.ownerReview).toMatchObject({ correct: false, reason: review.reason, evidenceIds: review.evidence_ids });
    expect(callbacks).toEqual([]);
  });

  it.each(["applied", "not_applied"])("reconciles a stopped environment write as %s without replay or revival", async outcome => {
    const { service, agent, current, now, actor, runtime, plan, request, db, target } = fixture();
    async function approved(ticketId: string) {
      const ticket = storedRepair({ ticketId, diagnosisEventId: ticketId === "second" ? "different" : "same", target: request.target,
        description: "启动异常", occurredAt: now });
      const { task_id: id } = await service.submitTicket(ticket, new AbortController().signal);
      await vi.waitFor(async () => expect((await current(id)).execution?.jobId).toBeTruthy());
      const read = await agent.inspect(await current(id), { operation: "process_list", clientRequestId: "inspect", purpose: "核实进程" });
      await agent.report(await current(id), { kind: "assessment", phase: "assess", decision: "environment",
        summary: "核实启动异常", evidence_ids: [read.evidenceId] });
      await agent.report(await current(id), { kind: "plan", phase: "plan", plan });
      await service.decide(id, (await current(id)).plan!.digest, true, actor);
      return { task: await current(id), read };
    }
    const source = await approved("first"), successor = await approved("second");
    const action = { actionId: "fix", clientRequestId: "fix", purpose: "执行修复" };
    let finish!: () => void;
    vi.mocked(runtime.executeShell).mockImplementationOnce(() => new Promise(resolve => {
      finish = () => resolve({ status: "success", exitCode: 0, stdout: "late", stderr: "", durationMs: 1 });
    }));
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
    app.use(createSessionRecoveryRouter({ service, tasks: service, agent, resolveActor: async () => principal,
      reconcileStoppedWrite: stoppedWriteReconciler(db, "pre", { resolve: async () => target }, service) }));
    const server = app.listen(0, "127.0.0.1");
    await new Promise(resolve => server.once("listening", resolve));
    const url = "http://127.0.0.1:" + (server.address() as { port: number }).port +
      "/monitoring/session-recoveries/" + original.taskId + "/reconcile-write";
    const post = async (evidence: string, decision = outcome) => {
      const response = await fetch(url, { method: "POST", headers: { "content-type": "application/json" },
        body: JSON.stringify({ sourceToolCallId: unknown.toolCallId, evidenceToolCallId: evidence,
          summary: "已核实现场进程与操作结果", outcome: decision }) });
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
          return await agent.inspect(successor.task, { operation: "process_list", clientRequestId: "after", purpose: "核实取消结果" });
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
        sourceToolCallId: unknown.toolCallId, outcome, evidenceToolCallIds: [check.toolCallId] });
      expect((await current(original.taskId)).status).toBe("canceled");
      const related = await approved("same-incident");
      if (outcome === "applied") await expect(agent.apply(related.task, action)).rejects.toMatchObject({ code: "related_repair" });
      else expect((await agent.apply(related.task, action)).status).toBe("succeeded");
      expect((await agent.apply(successor.task, action)).status).toBe("succeeded");
    } finally { server.close(); }
  });

  it("keeps a mixed V2 ticket open after a workaround and routes a proven code defect upstream", async () => {
    const { service, agent, current, inspect, now, runtime, request } = fixture();
    const mixed = storedRepair({ ticketId: "mixed", target: request.target, sessionKey: request.session_key,
      description: "查询结果并修复 CLI", occurredAt: now });
    const ticket = { ...mixed, ticket: { ...mixed.ticket, inputDigest: "fixture" } };
    const { task_id: id } = await service.submitTicket(ticket, new AbortController().signal);
    await vi.waitFor(async () => expect((await current(id)).execution?.jobId).toBeTruthy());
    const read = await inspect(await current(id));
    const sent = await agent.retryMessage(await current(id), { clientRequestId: "advice", purpose: "继续查询", message: "使用备用入口查询" });
    await agent.report(await current(id), { kind: "assessment", phase: "assess", decision: "message",
      goals: { session: { effect: "unknown", evidence_ids: [] }, runtime: { effect: "unknown", evidence_ids: [] } },
      summary: "先恢复查询", evidence_ids: [read.evidenceId, sent.evidenceId] });
    const record = await inspect(await current(id), "after");
    const session = { effect: "recovered", evidence_ids: [record.evidenceId] };
    const runtimeGoal = { effect: "not_recovered", evidence_ids: [record.evidenceId] };
    for (const goals of [{ session }, { session, runtime: runtimeGoal }, { session, runtime: session }]) {
      await expect(agent.report(await current(id), { kind: "observation", phase: "observe", judgment: {
        delivery: "confirmed", response: "acted", effect: "recovered", summary: "只完成查询", evidence_ids: [record.evidenceId], goals } }))
        .rejects.toMatchObject({ status: 422 });
    }
    await agent.report(await current(id), { kind: "observation", phase: "observe", judgment: { delivery: "confirmed",
      response: "acted", effect: "not_recovered", summary: "数据已交付，CLI 仍失败", goals: { session, runtime: runtimeGoal }, evidence_ids: [record.evidenceId] } });
    const task = await current(id);
    expect(ticketView(task, "https://host.invalid")).toMatchObject({ outcome: "processing", phase: "plan", summary: "数据已交付，CLI 仍失败" });
    const blocked = { kind: "blocked", phase: "plan", reason: "code_defect", summary: "CLI 固定参数有误，交由上游修复" };
    await expect(agent.report(task, { ...blocked, evidence_ids: [] })).rejects.toMatchObject({ status: 422 });
    await agent.report(task, { ...blocked, evidence_ids: [record.evidenceId] });
    expect(ticketView(await current(id), "https://host.invalid")).toMatchObject({ outcome: "code_defect", nextActor: "upstream" });
    expect(runtime.sendMessage).toHaveBeenCalledTimes(1);
  });

  it("guards two V2 tickets for one diagnosis without a trace or matching timestamps", async () => {
    const { service, current, now, db, request, agent } = fixture();
    const submit = async (ticketId: string, occurredAt: number) => {
      const ticket = storedRepair({ ticketId, target: request.target, occurredAt,
        sessionKey: request.session_key, diagnosisEventId: "diag-1", description: "同一故障" });
      const { task_id } = await service.submitTicket(ticket, new AbortController().signal);
      await vi.waitFor(async () => expect((await current(task_id)).execution?.jobId).toBeTruthy());
      return current(task_id);
    };
    const earlier = await submit("a", now);
    const later = await submit("b", now + 1);
    await guardTicketWrite(db, earlier, "retry_message");
    await expect(guardTicketWrite(db, later, "retry_message")).rejects.toMatchObject({ code: "related_repair" });
    await expect(guardTicketWrite(db, later, "apply_action")).rejects.toMatchObject({ code: "related_repair" });
    const sent = await agent.retryMessage(earlier, { clientRequestId: "m", message: "继续查询", purpose: "恢复查询" });
    await agent.report(await current(earlier.taskId), { kind: "assessment", phase: "assess", decision: "message",
      goals: { session: { effect: "unknown", evidence_ids: [] }, runtime: { effect: "unknown", evidence_ids: [] } },
      summary: "先恢复查询", evidence_ids: [sent.evidenceId] });
    const read = await agent.sessionRead(await current(earlier.taskId), { clientRequestId: "read", purpose: "核实验效" });
    await agent.report(await current(earlier.taskId), { kind: "observation", phase: "observe", judgment: {
      delivery: "confirmed", response: "acted", effect: "recovered", summary: "任务已恢复", evidence_ids: [read.evidenceId] } });
    expect((await current(earlier.taskId)).status).toBe("completed");
    await expect(guardTicketWrite(db, later, "retry_message")).rejects.toMatchObject({ code: "related_repair" });
    await guardTicketWrite(db, later, "apply_action");
  });

  it("blocks duplicate V2 intervention for an active diagnosis on the exact runtime", async () => {
    const { service, agent, current, now, runtime, create, db, request } = fixture();
    const first = await create();
    const ticket = storedRepair({ ticketId: "case-2", target: request.target,
      sessionKey: request.session_key, diagnosisEventId: request.event_id, description: "查询失败", occurredAt: now });
    const { task_id } = await service.submitTicket(ticket, new AbortController().signal);
    await vi.waitFor(async () => expect((await current(task_id)).execution?.jobId).toBeTruthy());
    const later = await current(task_id);
    const baseline = await agent.bootstrap(later);
    expect(baseline).toMatchObject({ relatedRecovery: { taskId: first.taskId, status: "running" } });
    const optedIn = await agent.bootstrap(later, true);
    expect(optedIn.task.request).not.toHaveProperty("diagnosis");
    expect(optedIn).toEqual(baseline);
    await expect(guardTicketWrite(db, later, "retry_message")).rejects.toMatchObject({ code: "related_repair" });
    await guardTicketWrite(db, first, "retry_message");
    await guardTicketWrite(db, { ...later, runtimeTarget: { ...later.runtimeTarget!, fingerprint: "different" } }, "retry_message");
    expect(runtime.sendMessage).not.toHaveBeenCalled();
  });
}
