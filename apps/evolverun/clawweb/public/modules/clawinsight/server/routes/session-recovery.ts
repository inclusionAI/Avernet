import { createRepairRouter } from "./repair-v2.js";
import { withRequestCancellation } from './request-cancellation.js';
import { AgentToolCallIdempotencyConflictError, AgentToolCallWorkloadConflictError } from "../repositories/repair/agent-tool-call-record.js";
import { logRepairEvent, repairLogError } from "../services/repair/common/logging.js";
import { resolveRepairRequestActor } from "../services/repair/common/request-actor.js";
import { parseAgentExecutionTicket } from "../services/repair/common/agent-execution.js";
import { AgentToolError } from "../services/repair/common/agent-tools/errors.js";
import type { RecoveryActor, RecoveryRequest } from "../services/repair/session-recovery/contracts.js";
import { MonitoringError, type DiagnosisItem } from "../services/monitoring/contracts.js";
import { createHash } from "node:crypto";
import { Router, json, type Request, type Response } from "express";
import { ipKeyGenerator, rateLimit } from "express-rate-limit";
import { SessionRecoveryError } from "../services/repair/session-recovery/errors.js";
import { parseRequest } from "../services/repair/session-recovery/validation.js";
import { BotRuntimeError } from "@avernet/clawweb-shared/server/services/bot-runtime";
import { redactPersistableText } from "@avernet/clawweb-shared/server/services/redaction";
import type { SessionRecoveryRuntime } from "../services/repair/session-recovery/contracts.js";
export type SessionRecoveryRouterOptions = SessionRecoveryRuntime & {
  resolveActor?: (req: Request) => Promise<RecoveryActor | null>;
  diagnosisForRecovery?: (request: RecoveryRequest) => Promise<Pick<DiagnosisItem,
    "diagnosisId" | "decision" | "diagnosedAt" | "handlerName" | "businessProblemCategory" | "businessDiagnosis" | "systemDiagnosis"> | null>;
};
export function createSessionRecoveryRouter(supplied?: SessionRecoveryRouterOptions): Router {
  const router = Router();
  const runtime = () => {
    const value = supplied;
    if (!value) throw new SessionRecoveryError(503, "recovery_not_ready", "自愈发送服务未配置");
    return value;
  };
  router.post("/internal/monitoring/session-recoveries", json({ limit: "64kb", inflate: false }), async (req, res, next) => {
    try {
      if (!supplied) {
        try {
          const request = parseRequest(req.body);
          if (request.execution_level !== "debug") logRepairEvent("session-recovery", "session_recovery_task", "CREATE_FAILED", {
            eventId: request.event_id, botId: request.target.bot_id, targetEnvironment: request.target.env,
            ownerId: request.target.entity_id, pool: "unknown",
            phase: "create", outcome: "failed", count: 1, errorCode: "recovery_not_ready" });
        } catch { /* Invalid input is not a failed online creation; preserve the existing unavailable response below. */ }
      }
      const deps = runtime();
      res.set("Cache-Control", "no-store");
      res.status(202).json(await withRequestCancellation(req, res, signal => deps.service.create(req.body, { userId: "session-recovery-service", isAdmin: true }, signal)));
    } catch (error) { next(error); }
  });
  const actor = async (req: Request): Promise<RecoveryActor> => {
    const resolved = supplied?.resolveActor ? await supplied.resolveActor(req)
      : await resolveRepairRequestActor(req).then(value => value ? { userId: value.userId, isAdmin: req.isAdmin === true } : null);
    if (!resolved) throw new SessionRecoveryError(401, "recovery_login_required", "需要登录");
    return resolved;
  };
  const tasks = () => {
    if (!supplied?.tasks) throw new SessionRecoveryError(503, "recovery_not_ready", "自愈任务服务未配置");
    return supplied.tasks;
  };
  if (supplied?.repair) router.use("/internal/monitoring/repairs",
    createRepairRouter(supplied.repair, async (id, req) => tasks().detail(id, await actor(req))));
  router.get("/monitoring/session-recoveries", async (req, res, next) => {
    try { res.json({ items: await tasks().list(String(req.query.event_id ?? ""), await actor(req)) }); }
    catch (error) { next(error); }
  });
  router.post("/monitoring/session-recoveries/simulations", json({ limit: "1mb", inflate: false }), async (req, res, next) => {
    try { const user = await actor(req);
    res.set("Cache-Control", "no-store").status(202).json(await withRequestCancellation(req, res, signal => tasks().createSimulations(req.body, user, signal))); }
    catch (error) { next(error); }
  });
  router.get('/monitoring/session-recoveries/tasks', async (req, res, next) => {
    try {
      const service = tasks();
      if (!service.listTasks) throw new SessionRecoveryError(503, 'recovery_not_ready', '自愈任务列表未配置');
      res.set('Cache-Control', 'no-store').json(await service.listTasks(req.query, await actor(req)));
    } catch (error) { next(error); }
  });
  router.get("/monitoring/session-recoveries/:taskId", async (req, res, next) => {
    try {
      const task = await tasks().detail(String(req.params.taskId), await actor(req));
      const diagnosis = req.query.includeDiagnosis === "true" && supplied?.diagnosisForRecovery
        ? await supplied.diagnosisForRecovery(task.request).catch(error => {
          if (error instanceof MonitoringError && error.code === "NOT_READY") return null;
          throw error;
        })
        : null;
      res.set("Cache-Control", "no-store").json(diagnosis ? { ...task, diagnosis } : task);
    }
    catch (error) { next(error); }
  });
  router.patch("/monitoring/session-recoveries/:taskId/share", json({ limit: "8kb", inflate: false }), async (req, res, next) => {
    try { res.set("Cache-Control", "no-store").json(await tasks().setTaskShared(String(req.params.taskId), req.body?.shared, await actor(req))); }
    catch (error) { next(error); }
  });
  router.post("/monitoring/session-recoveries/:taskId/effect-recheck", json({ limit: "8kb", inflate: false }), async (req, res, next) => {
    try {
      const result = await tasks().startEffectRecheck(String(req.params.taskId), req.body?.request_id, await actor(req));
      res.set("Cache-Control", "no-store").status(202).json(result);
    } catch (error) { next(error); }
  });
  router.post("/monitoring/session-recoveries/:taskId/terminate", json({ limit: "8kb", inflate: false }), async (req, res, next) => {
    try { res.set("Cache-Control", "no-store").json(await tasks().terminate(String(req.params.taskId), await actor(req), req.body?.reason)); }
    catch (error) { next(error); }
  });
  router.get("/monitoring/session-recoveries/:taskId/tool-calls/:toolCallId", async (req, res, next) => {
    try {
      const task = await tasks().detail(String(req.params.taskId), await actor(req));
      const call = await worker().toolGet(task, String(req.params.toolCallId));
      res.set("Cache-Control", "no-store").json({ toolCallId: call.callId, status: call.status, request: call.request, result: call.result });
    } catch (error) { next(error); }
  });
  const reconcileStoppedWrite = supplied?.reconcileStoppedWrite;
  if (reconcileStoppedWrite) router.post("/monitoring/session-recoveries/:taskId/reconcile-write", json({ limit: "8kb" }), async (req, res, next) => {
    try {
      res.set("Cache-Control", "no-store").json(await reconcileStoppedWrite(String(req.params.taskId), await actor(req), req.body));
    } catch (error) { next(error); }
  });
  router.post("/monitoring/session-recoveries/:taskId/decision", json({ limit: "64kb", inflate: false }), async (req, res, next) => {
    try {
      if (typeof req.body?.plan_digest !== "string" || typeof req.body?.approved !== "boolean") {
        throw new SessionRecoveryError(422, "invalid_session_recovery", "需要 plan_digest 和 approved");
      }
      await tasks().decide(String(req.params.taskId), req.body.plan_digest, req.body.approved, await actor(req), req.body.cooperation_done === true, req.body.feedback ?? "");
      res.json({ ok: true });
    } catch (error) { next(error); }
  });
  router.post("/monitoring/session-recoveries/:taskId/owner-requests/:requestId/confirm", json({ limit: "16kb", inflate: false }), async (req, res, next) => {
    try {
      await tasks().confirmOwner(String(req.params.taskId), String(req.params.requestId), await actor(req), req.body?.feedback ?? "");
      res.set("Cache-Control", "no-store").json({ ok: true });
    } catch (error) { next(error); }
  });
  router.post("/monitoring/session-recoveries/:taskId/annotations", json({ limit: "64kb", inflate: false }), async (req, res, next) => {
    try { await tasks().annotate(String(req.params.taskId), await actor(req), req.body); res.json({ ok: true }); }
    catch (error) { next(error); }
  });
  router.post("/internal/monitoring/session-recoveries/:taskId/continue", async (req, res, next) => {
    try {
      await tasks().resume(String(req.params.taskId)); res.status(202).json({ status: "accepted", task_id: String(req.params.taskId) });
    } catch (error) { next(error); }
  });
  const workerPath = "/internal/monitoring/session-recoveries/:taskId/executions/:executionId";
  const worker = () => { if (!supplied?.agent) throw new SessionRecoveryError(503, "recovery_not_ready", "自愈执行服务未配置"); return supplied.agent; };
  const verifyWorker = (req: Request, control = false, forBootstrap = false) => worker().verify(String(req.params.taskId), String(req.params.executionId), parseAgentExecutionTicket(req.header("authorization")), control, forBootstrap);
  // A source-wide cap bounds verification work even when the caller changes execution IDs.
  // A previously verified worker can finish behind a busy proxy. This only selects a quota:
  // every request still needs its own execution limit and current ticket verification.
  const recentWorkers = new Map<string, number>();
  const quota = {
    windowMs: 60_000,
    skipSuccessfulRequests: true,
    requestWasSuccessful: (_req: Request, res: Response) => ![401, 403, 404].includes(res.statusCode),
    standardHeaders: "draft-7" as const,
    legacyHeaders: false,
    handler: (_req: Request, res: Response) => {
      res.set("Cache-Control", "private, no-store");
      res.status(429).json({ error: "recovery_bootstrap_rate_limited", message: "自愈上下文请求过于频繁，请稍后重试" });
    },
  };
  const bootstrapPeerLimit = rateLimit({
    ...quota,
    limit: 600,
    keyGenerator: req => ipKeyGenerator(req.socket.remoteAddress ?? "unknown"),
    skip: (req, res) => {
      if (!req.headers.authorization) return false;
      const key = createHash("sha256").update(JSON.stringify([
        req.params.taskId, req.params.executionId, req.headers.authorization,
      ])).digest("hex");
      res.once("finish", () => {
        if (res.statusCode === 200) {
          recentWorkers.delete(key);
          if (recentWorkers.size >= 4096) recentWorkers.delete(recentWorkers.keys().next().value!);
          recentWorkers.set(key, Date.now() + 60 * 60_000);
        } else if ([401, 403, 404].includes(res.statusCode)) recentWorkers.delete(key);
      });
      return (recentWorkers.get(key) ?? 0) > Date.now();
    },
  });
  const bootstrapRateLimit = rateLimit({
    ...quota,
    limit: 120,
    keyGenerator: req => {
      const peer = ipKeyGenerator(req.socket.remoteAddress ?? "unknown");
      const executionId = String(req.params.executionId);
      return req.headers.authorization && /^exec-[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/.test(executionId)
        ? `${peer}:${executionId}` : peer;
    },
  });
  router.get(`${workerPath}/bootstrap`, bootstrapPeerLimit, bootstrapRateLimit, async (req, res, next) => {
    try { res.set("Cache-Control", "no-store").json(await worker().bootstrap(await verifyWorker(req, true, true), req.query.assessment_hint === "1")); } catch (error) { next(error); }
  });
  router.post(`${workerPath}/heartbeat`, json({ limit: "8kb", inflate: false }), async (req, res, next) => {
    try { res.json(await worker().heartbeat(String(req.params.taskId), String(req.params.executionId), parseAgentExecutionTicket(req.header("authorization")), req.body?.ccSessionId)); } catch (error) { next(error); }
  });
  const toolRoutes = {
    "/tools/session/read": "sessionRead", "/tools/session/trajectories": "trajectoryRead", "/tools/runtime/inspect": "inspect", "/tools/logs/search": "logs",
    "/tools/apply-action": "apply", "/tools/retry-message": "retryMessage", "/tools/record-conclusion": "conclusion", "/tools/reconcile-write": "reconcileWrite", "/report": "report",
  } as const;
  for (const [path, method] of Object.entries(toolRoutes)) router.post(`${workerPath}${path}`, json({ limit: "128kb", inflate: false }), async (req, res, next) => {
    try {
      if (!req.body || typeof req.body !== "object" || Array.isArray(req.body)) throw new SessionRecoveryError(422, "invalid_session_recovery", "需要 JSON 对象");
      res.json(await worker()[method as typeof toolRoutes[keyof typeof toolRoutes]](await verifyWorker(req), req.body));
    } catch (error) { next(error); }
  });
  router.get(`${workerPath}/tools/tool-calls/:toolCallId`, async (req, res, next) => {
    try { res.json(await worker().toolGet(await verifyWorker(req), String(req.params.toolCallId))); } catch (error) { next(error); }
  });
  router.use((error: unknown, req: Request, res: import("express").Response, next: import("express").NextFunction) => {
    if (!/^\/(?:internal\/)?monitoring\/(?:session-recoveries|repairs)(?:\/|$)/.test(req.path)) { next(error); return; }
    const parserType = (error as { type?: string })?.type;
    const failure = error instanceof SessionRecoveryError || error instanceof BotRuntimeError || error instanceof AgentToolError ? error
      : error instanceof AgentToolCallIdempotencyConflictError ? new SessionRecoveryError(409, "recovery_request_conflict", "同一工具请求标识不能用于不同内容")
      : error instanceof AgentToolCallWorkloadConflictError ? new SessionRecoveryError(409, "recovery_execution_conflict", "执行授权已变化，不能继续当前操作")
      : parserType === "entity.too.large" ? new SessionRecoveryError(413, "invalid_session_recovery", "请求过大")
      : parserType === "encoding.unsupported" || parserType === "charset.unsupported"
        ? new SessionRecoveryError(415, "invalid_session_recovery", "不支持的请求编码或字符集")
      : parserType === "entity.parse.failed" ? new SessionRecoveryError(422, "invalid_session_recovery", "JSON 格式无效")
      : new SessionRecoveryError(503, "recovery_unavailable", "自愈发送服务暂不可用；发送结果可能未知");
    if (failure.status >= 500) logRepairEvent("session-recovery", "session_recovery_request", "failed", {
      operation: `${req.method} ${redactPersistableText(req.path, 1024)}`, ...repairLogError(error),
    });
    res.status(failure.status).json({ error: failure.code, message: failure.message });
  });
  return router;
}
