import { withRequestCancellation } from './request-cancellation.js';
import { randomUUID } from "node:crypto";
import { json, Router, type ErrorRequestHandler, type NextFunction, type Request, type Response } from "express";
import type { InsightAgentAuthorizer } from '../services/insight/agent-auth.js';
import { MonitoringError } from "../services/monitoring/contracts.js";
import { createMonitoringRuntime, type MonitoringRuntime } from "../services/monitoring/monitoring-runtime.js";

const MAX_BYTES = 128 * 1024;
const scoped = (req: Request) => /^\/(?:internal\/monitoring|monitoring)(?:\/|$)/.test(req.path);
const statusCodes = { INVALID_EVENT: 400, INVALID_IDENTITY: 400, BOT_IDENTITY_UNAVAILABLE: 403, BOT_IDENTITY_AMBIGUOUS: 409, CHECK_CONFLICT: 409,
  TARGET_UNRESOLVED: 409, TARGET_AMBIGUOUS: 409, TARGET_BINDING_CONFLICT: 409,
  UNAUTHENTICATED: 401, FORBIDDEN: 403, NOT_ENROLLED: 409, ALREADY_ENROLLED: 409, ENROLLMENT_NOT_IMPLEMENTED: 501,
  INVALID_RESULT: 422, RESULT_TARGET_NOT_FOUND: 404, RESULT_CONFLICT: 409,
  RECOVERY_QUOTA_EXCEEDED: 429, RECOVERY_BUSY: 503,
  EVENT_CONFLICT: 409, PAYLOAD_TOO_LARGE: 413, NOT_READY: 503, BOT_NOT_FOUND: 404 } as const;
export const monitoringErrorResponse: ErrorRequestHandler = (error, req, res, next) => {
  if (!scoped(req)) { next(error); return; }
  const parser = error as { type?: string };
  const failure = error instanceof MonitoringError ? error : parser.type === "entity.too.large"
    ? new MonitoringError("PAYLOAD_TOO_LARGE", "上报内容超过 128 KiB。")
    : ["entity.parse.failed", "encoding.unsupported", "charset.unsupported", "request.size.invalid"].includes(parser.type ?? "")
      ? new MonitoringError("INVALID_EVENT", "JSON 格式或编码无效。")
      : new MonitoringError("NOT_READY", "监控服务暂不可用。");
  res.set("Cache-Control", "no-store");
  const reporting = req.path.startsWith("/internal/monitoring");
  const code = ["INVALID_IDENTITY", "BOT_IDENTITY_UNAVAILABLE", "BOT_IDENTITY_AMBIGUOUS"].includes(failure.code)
    ? failure.code : `MONITORING_${failure.code}`;
  res.status(statusCodes[failure.code]).json({ error: {
    code, ...(reporting ? {} : { message: failure.message }), requestId: randomUUID(),
  } });
};

/** Mounted inside the existing Insight router, before governance routes and error handling. */
export function createMonitoringRouter(runtime: MonitoringRuntime = createMonitoringRuntime(),
  agentAuthorizer?: InsightAgentAuthorizer | null): Router {
  const router = Router();
  router.use((req, res, next) => {
    if (!scoped(req)) { next("router"); return; }
    res.set("Cache-Control", "no-store");
    if (!runtime.service) { next(new MonitoringError("NOT_READY", "监控模块未装配。")); return; }
    next();
  });
  const parseJson = json({ limit: MAX_BYTES, inflate: false });
  router.use("/internal/monitoring", (req, res, next) => {
    try {
      // Reporting relies on deployment-side internal network access restrictions.
      // No application-level reporting token is required by draft.3.
      if (req.method !== "POST") { next(); return; }
      if (!req.is("application/json")) throw new MonitoringError("INVALID_EVENT", "仅接受 application/json。");
      const encoding = req.get("content-encoding");
      if (encoding && encoding.toLowerCase() !== "identity") throw new MonitoringError("INVALID_EVENT", "请上报未压缩的 JSON。");
      const length = req.get("content-length");
      if (length !== undefined && Number(length) > MAX_BYTES) throw new MonitoringError("PAYLOAD_TOO_LARGE", "上报内容超过 128 KiB。");
      if (req.body !== undefined) {
        // Existing internal Host parses JSON first. For identity Content-Length requests the original
        // byte count remains verifiable. Never pretend reserializing an already-parsed body measures it.
        if (!length || !/^\d+$/.test(length) || req.get("transfer-encoding")) {
          throw new MonitoringError("NOT_READY", "现有 Host 已消费请求体；请使用带 Content-Length 的非压缩 JSON 上报。");
        }
        next();
      } else parseJson(req, res, next);
    } catch (error) { next(error); }
  });
  router.get('/internal/monitoring/diagnosis-scope', async (req, res) => {
    if (!runtime.diagnosisScope) throw new MonitoringError('NOT_READY', 'Diagnosis scope unavailable');
    let scopes: readonly string[] | undefined;
    try { scopes = agentAuthorizer?.authenticateQuery(req); }
    catch { throw new MonitoringError('UNAUTHENTICATED', 'Invalid collector signature'); }
    if (!scopes) throw new MonitoringError('UNAUTHENTICATED', 'Collector signature required');
    const { shardId } = req.query;
    if (typeof shardId !== 'string' || !/^(0[1-9]|10)$/.test(shardId)) {
      throw new MonitoringError('INVALID_EVENT', 'Invalid shard');
    }
    if (!scopes.includes(`diagnosis.scope.read.${shardId}`)) throw new MonitoringError('FORBIDDEN', 'Shard access denied');
    res.json(await runtime.diagnosisScope(req.query));
  });
  router.post("/internal/monitoring/diagnosis-events", async (req, res) => {
    const ack = await withRequestCancellation(req, res, signal => runtime.service!.reportDiagnosis(req.body, req.get("Idempotency-Key"), signal));
    res.status(ack.duplicate ? 200 : 201).json(ack);
  });
  router.post("/internal/monitoring/session-recovery-results", async (req, res) => {
    res.json(await runtime.service!.reportRecoveryResult(req.body));
  });
  router.post("/internal/monitoring/bot-checks", async (req, res) => {
    res.json(await runtime.service!.reportCheck(req.body));
  });
  const requireClawInsightAdmin = async (req: Request, _res: Response, next: NextFunction): Promise<void> => {
    const user = await principal(req);
    if (!user.isAuthenticated || !user.staffId) throw new MonitoringError('UNAUTHENTICATED', '请先登录。');
    if (!user.isClawInsightAdmin) throw new MonitoringError('FORBIDDEN', '需要监控管理员权限。');
    next();
  };
  // New UI reads have their own host-verified identity path. Legacy reads remain admin-only.
  const principal = async (req: Request) => {
    if (!runtime.browser || !runtime.principal) throw new MonitoringError("NOT_READY", "监控认证和目录尚未装配。");
    return runtime.principal(req);
  };
  router.get('/monitoring/records', async (req, res) => {
    const user = await principal(req);
    if (!runtime.records) throw new MonitoringError('NOT_READY', '诊断自愈查询尚未就绪。');
    res.json(await runtime.records.list(user, req.query));
  });
  router.get('/monitoring/records/:recordId', async (req, res) => {
    const user = await principal(req);
    if (!runtime.records) throw new MonitoringError('NOT_READY', '诊断自愈查询尚未就绪。');
    res.json(await runtime.records.detail(user, String(req.params.recordId), req.query));
  });
  router.get("/monitoring/bot-options", async (req, res) => {
    const user = await principal(req);
    res.json(await runtime.browser!.options(user, req.query));
  });
  router.get("/monitoring/targets/:botRef/status", async (req, res) => {
    const user = await principal(req);
    res.json(await runtime.browser!.status(user, String(req.params.botRef), req.query));
  });
  router.get("/monitoring/targets/:botRef/diagnoses", async (req, res) => {
    const user = await principal(req);
    res.json(await runtime.browser!.diagnoses(user, String(req.params.botRef), req.query));
  });
  router.post("/monitoring/enrollments", json({ limit: '4kb', inflate: false }), async (req, res) => {
    const user = await principal(req);
    await runtime.browser!.enroll(user, req.body);
  });
  router.post('/monitoring/configurations', json({ limit: '4kb', inflate: false }), async (req, res) => {
    const user = await principal(req);
    if (!runtime.browser?.configure) throw new MonitoringError('NOT_READY', '诊断监控配置尚未就绪。');
    res.json(await runtime.browser.configure(user, req.body));
  });
  router.get('/monitoring/configurations/:botRef', async (req, res) => {
    const user = await principal(req);
    if (!runtime.browser?.readConfiguration) throw new MonitoringError('NOT_READY', '诊断监控配置尚未就绪。');
    res.json({ configuration: await runtime.browser.readConfiguration(user, String(req.params.botRef)) });
  });
  router.put('/monitoring/configurations/:botRef', json({ limit: '16kb', inflate: false }), async (req, res) => {
    const user = await principal(req);
    if (!runtime.browser?.replaceConfiguration) throw new MonitoringError('NOT_READY', '诊断监控配置尚未就绪。');
    res.json({ configuration: await runtime.browser.replaceConfiguration(user, String(req.params.botRef), req.body) });
  });
  router.use("/monitoring", requireClawInsightAdmin);
  router.get("/monitoring/bots", async (req, res) => {
    if (Object.keys(req.query).length) throw new MonitoringError("INVALID_EVENT", "不支持此查询参数。");
    res.json(await runtime.service!.bots());
  });
  router.get("/monitoring/bots/:botId/status", async (req, res) => {
    if (Object.keys(req.query).length) throw new MonitoringError("INVALID_EVENT", "不支持此查询参数。");
    res.json(await runtime.service!.status(String(req.params.botId)));
  });
  router.get("/monitoring/bots/:botId/diagnoses", async (req, res) => {
    res.json(await runtime.service!.diagnoses(String(req.params.botId), req.query));
  });
  router.use(monitoringErrorResponse);
  return router;
}
