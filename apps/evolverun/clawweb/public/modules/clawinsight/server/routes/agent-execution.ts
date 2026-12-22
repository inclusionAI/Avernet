import { parseAgentExecutionTicket } from "../services/repair/common/agent-execution.js";
import { createHash } from "node:crypto";
import { ipKeyGenerator, rateLimit } from "express-rate-limit";
import { json, type Router, type Request, type Response } from "express";
import { RuntimeTaskError } from "../services/repair/common/runtime-error.js";

const toolRoutes = {
  "/tools/session/read": "sessionRead", "/tools/session/trajectories": "trajectoryRead", "/tools/runtime/inspect": "inspect", "/tools/logs/search": "logs",
  "/tools/apply-action": "apply", "/tools/retry-message": "retryMessage", "/tools/record-conclusion": "conclusion", "/tools/reconcile-write": "reconcileWrite", "/report": "report",
} as const;

type ExecutionApi<T> = {
  verify(taskId: string, executionId: string, ticket: string, control?: boolean, forBootstrap?: boolean): Promise<T>;
  bootstrap(task: T, hint?: boolean, teOutputLimit?: boolean): Promise<unknown>;
  heartbeat(taskId: string, executionId: string, ticket: string, sessionId?: string): Promise<unknown>;
  toolGet(task: T, id: string): Promise<unknown>;
} & Record<typeof toolRoutes[keyof typeof toolRoutes], (task: T, body: Record<string, unknown>) => Promise<unknown>>;

/** Each business mounts its own worker, verification cache and request quotas. */
export function mountAgentExecutions<T>(router: Router, base: string, worker: () => ExecutionApi<T>, options: {
  invalidCode: string;
  rateLimitCode: string;
  label: string;
  bootstrap?: (agent: ExecutionApi<T>, task: T, req: Request) => Promise<unknown>;
}) {
  const workerPath = base + "/:taskId/executions/:executionId";
  const verifyWorker = (req: Request, control = false, forBootstrap = false) => worker().verify(String(req.params.taskId), String(req.params.executionId), parseAgentExecutionTicket(req.header("authorization")), control, forBootstrap);
  const bootstrap = async (req: Request) => {
    const task = await verifyWorker(req, true, true);
    return options.bootstrap ? options.bootstrap(worker(), task, req) : worker().bootstrap(task);
  };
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
      res.status(429).json({ error: options.rateLimitCode, message: options.label + "上下文请求过于频繁，请稍后重试" });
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
    try { res.set("Cache-Control", "no-store").json(await bootstrap(req)); } catch (error) { next(error); }
  });
  router.post(`${workerPath}/heartbeat`, json({ limit: "8kb", inflate: false }), async (req: Request, res, next) => {
    try { res.json(await worker().heartbeat(String(req.params.taskId), String(req.params.executionId), parseAgentExecutionTicket(req.header("authorization")), req.body?.ccSessionId)); } catch (error) { next(error); }
  });
  for (const [path, method] of Object.entries(toolRoutes)) router.post(`${workerPath}${path}`, json({ limit: "128kb", inflate: false }), async (req, res, next) => {
    try {
      if (!req.body || typeof req.body !== "object" || Array.isArray(req.body)) throw new RuntimeTaskError(422, options.invalidCode, "需要 JSON 对象");
      res.json(await worker()[method](await verifyWorker(req), req.body));
    } catch (error) { next(error); }
  });
  router.get(`${workerPath}/tools/tool-calls/:toolCallId`, async (req, res, next) => {
    try { res.json(await worker().toolGet(await verifyWorker(req), String(req.params.toolCallId))); } catch (error) { next(error); }
  });
}
