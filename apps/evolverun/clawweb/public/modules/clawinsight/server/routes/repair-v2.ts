import { Router, json, type Request, type Response, type NextFunction } from "express";
import { BotRuntimeError } from "@avernet/clawweb-shared/server/services/bot-runtime";
import {
  AgentToolCallIdempotencyConflictError,
  AgentToolCallWorkloadConflictError,
} from "../repositories/repair/agent-tool-call-record.js";
import { RuntimeTaskError } from "../services/repair/common/runtime-error.js";
import { AgentToolError } from "../services/repair/common/agent-tools/errors.js";
import { logRepairEvent, repairLogError } from "../services/repair/common/logging.js";
import type { RecoveryActor } from "../services/repair/common/execution-contracts.js";
import type { RuntimeRepairRuntime } from "../services/repair/repair-v2/index.js";
import { ticketView } from "../services/repair/repair-v2/ticket.js";
import { withRequestCancellation } from "./request-cancellation.js";
import { mountAgentExecutions } from "./agent-execution.js";

export function createRepairRouter(
  runtime: RuntimeRepairRuntime,
  resolveActor?: (req: Request) => Promise<RecoveryActor | null>,
) {
  const router = Router(),
    { agent, tasks } = runtime;
  const internal = "/internal/monitoring/repairs",
    user = "/repairs/:taskId";
  const actor = async (req: Request) => {
    const identity = await resolveActor?.(req);
    if (!identity) throw new RuntimeTaskError(401, "repair_unauthorized", "请先登录");
    return identity;
  };
  router.use([internal, "/repairs"], (_req, res, next) => {
    res.set("Cache-Control", "no-store");
    next();
  });
  router.post(internal, json({ limit: "32kb", inflate: false }), async (req, res, next) => {
    try {
      const { task_id } = await withRequestCancellation(req, res, (signal) => tasks.submit(req.body, signal));
      res.status(202).json({ task_id, status: "accepted" });
    } catch (error) {
      if (!res.headersSent && !res.destroyed) next(error);
    }
  });
  router.get(internal + "/:taskId", async (req, res, next) => {
    try {
      const task = await tasks.detail(String(req.params.taskId), await actor(req));
      const { ticketId, taskId, ...view } = ticketView(task, runtime.publicBaseUrl);
      res.json({ event_id: ticketId, task_id: taskId, ...view });
    } catch (error) {
      next(error);
    }
  });
  mountAgentExecutions(router, internal, () => agent, {
    invalidCode: "invalid_repair",
    rateLimitCode: "repair_bootstrap_rate_limited",
    label: "修复",
  });
  router.get(user, async (req, res, next) => {
    try {
      const principal = await actor(req);
      const task = await tasks.detail(String(req.params.taskId), principal);
      const { taskId, request, status, phase, final_summary, plan, judgment, ownerRequest, evidence, timeline } = task;
      const { inputDigest, ...assignment } = request;
      const { bot_id: botId, entity_id: ownerId, env } = request.target;
      const sessionKey = request.session_key;
      const sessionUrl = sessionKey?.trim() && botId.trim() && ownerId.trim()
        ? runtime.resolveSessionUrl?.({ botId, ownerId, sessionKey, env })
        : undefined;
      res.json({
        taskId,
        request: assignment,
        sessionUrl,
        status,
        phase,
        final_summary,
        plan,
        judgment,
        ownerRequest,
        evidence,
        timeline,
        canOperate: principal.userId === request.target.entity_id,
      });
    } catch (error) {
      next(error);
    }
  });
  router.get(user + "/tool-calls/:toolCallId", async (req, res, next) => {
    try {
      const task = await tasks.detail(String(req.params.taskId), await actor(req));
      const call = await agent.toolGet(task, String(req.params.toolCallId));
      res.json({ toolCallId: call.callId, status: call.status, request: call.request, result: call.result });
    } catch (error) {
      next(error);
    }
  });
  const action = (path: string, run: (id: string, actor: RecoveryActor, req: Request) => Promise<unknown>) => {
    router.post(user + path, json({ limit: "64kb", inflate: false }), async (req, res, next) => {
      try {
        res.json((await run(String(req.params.taskId), await actor(req), req)) ?? { ok: true });
      } catch (error) {
        next(error);
      }
    });
  };
  action("/decision", (id, who, { body }) =>
    tasks.decide(id, body?.plan_digest, body?.approved, who, body?.cooperation_done === true, body?.feedback ?? ""),
  );
  action("/owner-requests/:requestId/confirm", (id, who, req) =>
    tasks.confirmOwner(id, String(req.params.requestId), who, req.body?.feedback ?? ""),
  );
  action("/annotations", (id, who, req) => tasks.annotate(id, who, req.body));
  action("/terminate", (id, who, req) => tasks.terminate(id, who, req.body?.reason));
  action("/reconcile-write", (id, who, req) => runtime.reconcileStoppedWrite(id, who, req.body));
  router.use([internal, "/repairs"], (error: unknown, _req: Request, res: Response, _next: NextFunction) => {
    const type = (error as { type?: string })?.type;
    const failure =
      error instanceof RuntimeTaskError || error instanceof BotRuntimeError || error instanceof AgentToolError
        ? error
        : error instanceof AgentToolCallIdempotencyConflictError || error instanceof AgentToolCallWorkloadConflictError
          ? new RuntimeTaskError(409, "repair_execution_conflict", "执行授权或请求内容已变化")
          : type === "entity.too.large"
            ? new RuntimeTaskError(413, "invalid_repair", "请求过大")
            : type === "encoding.unsupported" || type === "charset.unsupported"
              ? new RuntimeTaskError(415, "invalid_repair", "不支持的请求编码或字符集")
              : type === "entity.parse.failed"
                ? new RuntimeTaskError(422, "invalid_repair", "JSON 格式无效")
                : new RuntimeTaskError(503, "repair_unavailable", "任务修复服务暂不可用");
    if (failure.status >= 500) logRepairEvent("runtime-repair", "runtime_repair_request", "failed", repairLogError(error));
    res.status(failure.status).json({ error: failure.code, message: failure.message });
  });
  return router;
}
