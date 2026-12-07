import { captureApiError, errorStack } from "./error-log-format.js";
/** BaaS-backed run actions. Run reads and local control remain in their existing routers. */
import { Router, type Request, type Response } from "express";
import { randomUUID } from "node:crypto";
import type { FlowRunRepository, RunOriginScope } from "../repositories/flow-run-repository.js";
import type { FlowEventRepository } from "../repositories/event-repository.js";
import type { BotWorkflowPermissionRepository } from "@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository";
import { sendIntervention } from "@avernet/clawevolve/server/services/baas-intervention";
import { asyncHandler } from "@avernet/clawweb-shared/server/middleware/async-handler";
import { MAX_WEB_RETRY_EPOCH, validWebRetryRequestId, type WebRetryEnqueueInput, type WebRetryEnqueueOutcome, type WebRetryStatusInput, type WebRetryRequestStatus } from "../repositories/run-id-retry-mailbox.js";
import { allowsRetrySourceFromStoredState } from "../services/run-read-fields.js";
import { canReadRun } from "../services/run-subworkflows-service.js";
import { RECOVERY_SAFE_ID } from "../services/run-recovery-provenance.js";
import { buildInterventionMessage, type InterventionAction } from "../services/intervention-message-builder.js";
import {
  canOperateRunRecovery, RunRecoveryError,
  type RunRecoveryActions, type RunRecoveryInput, type RunRecoveryPrincipal,
} from "../services/run-recovery-action.js";

/** Flow statuses that allow human intervention */
const INTERVENABLE_STATUSES = new Set(["failed", "blocked", "waiting"]);

/** Valid intervention actions */
const VALID_ACTIONS = new Set<InterventionAction>(["retry", "skip", "revise", "confirm"]);

/**
 * Compute which intervention actions are available for a flow run
 * based on its status and the credentials/session info it carries.
 */
export function computeAvailableInterventions(run: {
  status: string;
  origin_bot_id: string | null;
  origin_session_key: string | null;
  credentials_json: string | null;
}): InterventionAction[] {
  if (!INTERVENABLE_STATUSES.has(run.status)) return [];
  // Must have BaaS routing info to send intervention messages
  if (!run.origin_bot_id || !run.origin_session_key) return [];

  const actions: InterventionAction[] = [];
  if (run.status === "failed" || run.status === "blocked") {
    actions.push("retry", "skip", "revise");
  }
  if (run.status === "waiting") {
    actions.push("confirm", "skip");
  }
  return actions;
}

type ReadWebRetryStatus = (input: Omit<WebRetryStatusInput, "environment">) => Promise<WebRetryRequestStatus | undefined>;

export type RunRecoveryHttpOptions = {
  actions: RunRecoveryActions;
  retryByRun?: {
    enqueue(input: Omit<WebRetryEnqueueInput, "environment">): Promise<WebRetryEnqueueOutcome>;
    supportsOwner?(originBotId: string): boolean;
  };
  readRetryStatus?: ReadWebRetryStatus;
  principal: (request: Request, response: Response) => Promise<RunRecoveryPrincipal | null>;
};

export function selectsRunIdRetry(recovery: RunRecoveryHttpOptions | null | undefined, originBotId: string | null): boolean {
  return !!recovery?.retryByRun && !!originBotId && recovery.retryByRun.supportsOwner?.(originBotId) !== false;
}

type RunRecoveryPermissions = Pick<BotWorkflowPermissionRepository, "hasExecutePermission">
  & Partial<Pick<BotWorkflowPermissionRepository, "resolveRunViewScope">>;

const RECOVERY_ERROR_STATUS = {
  bad_request: 400, not_found: 404, forbidden: 403, unavailable: 503, target_unavailable: 503,
  invalid_source: 422, not_eligible: 409, bot_run_unverified: 409, original_session_unavailable: 409, retry_protocol_unavailable: 503,
} as const;

export function createRunBaasRouter(
  flowRunRepo: FlowRunRepository | null,
  eventRepo: FlowEventRepository | null,
  recovery: RunRecoveryHttpOptions | null,
  permissions: RunRecoveryPermissions | null = null,
): Router {
  const router = Router();
  /** GET /:flowId/interventions — query available intervention actions for a flow */
  router.get("/:flowId/interventions", asyncHandler(async (req: Request, res: Response) => {
    if (!flowRunRepo) {
      res.status(503).json({ error: "Service Unavailable", message: "Database not configured" });
      return;
    }
    try {
      const flowId = String(req.params.flowId);
      const run = await flowRunRepo.findFullByFlowId(flowId);
      if (!run) {
        res.status(404).json({ error: "Not Found", message: `Flow ${flowId} not found` });
        return;
      }

      const availableInterventions = computeAvailableInterventions(run)
        .filter(action => !((recovery?.actions.retryInNewSession === true || selectsRunIdRetry(recovery, run.origin_bot_id)) && run.status === "failed" && action === "retry"));
      const canIntervene = availableInterventions.length > 0;

      res.json({
        flowId,
        status: run.status,
        canIntervene,
        availableInterventions,
        interventionReady: canIntervene && !!run.origin_bot_id && !!run.origin_session_key,
        originBotId: run.origin_bot_id,
        originSessionKey: run.origin_session_key,
        originSessionId: run.origin_session_id,
        hasCredentials: run.credentials_json != null && run.credentials_json !== "",
      });
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      console.error("[run-baas-routes] request failed:", captureApiError(res, error));
      res.status(500).json({ error: "Internal Server Error", message: msg });
    }
  }));

  /** PATCH /:flowId/session — update BaaS session info for a flow run */
  router.patch("/:flowId/session", asyncHandler(async (req: Request, res: Response) => {
    if (!flowRunRepo) {
      res.status(503).json({ error: "Service Unavailable", message: "Database not configured" });
      return;
    }
    // Only the internal host sets this local after authorization. Never accept it from the request.
    const expectedScope = res.locals.authorizedRunOrigin as RunOriginScope | undefined;
    const denyScope = () => res.status(403).json({ error: "Forbidden", message: "Run origin no longer matches authorized scope" });
    try {
      const flowId = String(req.params.flowId);
      const { originBotId, originSessionKey, originSessionId } = req.body as {
        originBotId?: string | null;
        originSessionKey?: string | null;
        originSessionId?: string | null;
      };

      // At least one field must be provided
      if (originBotId === undefined && originSessionKey === undefined && originSessionId === undefined) {
        res.status(400).json({
          error: "Bad Request",
          message: "至少需要提供 originBotId、originSessionKey 或 originSessionId 之一",
        });
        return;
      }

      const run = await flowRunRepo.findByFlowId(flowId, expectedScope);
      if (!run) {
        if (expectedScope) denyScope();
        else res.status(404).json({ error: "Not Found", message: `Flow ${flowId} not found` });
        return;
      }

      const updated = await flowRunRepo.updateSessionInfo(flowId, {
        originBotId,
        originSessionKey,
        originSessionId,
      }, expectedScope);

      if (!updated) {
        if (expectedScope) denyScope();
        else res.status(500).json({ error: "Internal Server Error", message: "Failed to update session info" });
        return;
      }

      if (expectedScope) {
        // A reread could observe a different owner. Use only the scoped snapshot and the applied patch.
        res.json({
          ok: true,
          flowId,
          originBotId: originBotId !== undefined ? originBotId : run.origin_bot_id,
          originSessionKey: originSessionKey !== undefined ? originSessionKey : run.origin_session_key,
          originSessionId: originSessionId !== undefined ? originSessionId : run.origin_session_id,
        });
        return;
      }

      // Return updated session info (never expose credentials_json)
      const refreshed = await flowRunRepo.findByFlowId(flowId);
      res.json({
        ok: true,
        flowId,
        originBotId: refreshed?.origin_bot_id ?? null,
        originSessionKey: refreshed?.origin_session_key ?? null,
        originSessionId: refreshed?.origin_session_id ?? null,
      });
    } catch (error) {
      const msg = expectedScope ? "Failed to update session info" : (error instanceof Error ? error.message : String(error));
      console.error("[run-baas-routes] request failed:", captureApiError(res, error));
      res.status(500).json({ error: "Internal Server Error", message: msg });
    }
  }));

  /** POST /:flowId/intervene — send human intervention message via BaaS */
  router.post("/:flowId/intervene", asyncHandler(async (req: Request, res: Response) => {
    if (!flowRunRepo) {
      res.status(503).json({ error: "Service Unavailable", message: "Database not configured" });
      return;
    }
    try {
      const flowId = String(req.params.flowId);
      const { action, nodeId, nodeTitle, reason } = req.body as {
        action?: string;
        nodeId?: string;
        nodeTitle?: string;
        reason?: string;
      };

      // Validate action
      if (!action || !VALID_ACTIONS.has(action as InterventionAction)) {
        res.status(400).json({
          error: "Bad Request",
          message: `Invalid action "${action}". Must be one of: ${[...VALID_ACTIONS].join(", ")}`,
        });
        return;
      }

      const typedAction = action as InterventionAction;

      // Load flow run
      const run = await flowRunRepo.findByFlowId(flowId);
      if (!run) {
        res.status(404).json({ error: "Not Found", message: `Flow ${flowId} not found` });
        return;
      }

      if ((recovery?.retryByRun || recovery?.actions.retryInNewSession === true) && typedAction === "retry" && run.status === "failed") {
        res.status(409).json({ error: "not_eligible", message: "请在运行详情提交重试失败节点。" });
        return;
      }

      // Check if flow is in an intervenable status
      if (!INTERVENABLE_STATUSES.has(run.status)) {
        res.status(409).json({
          error: "Conflict",
          message: `流程状态为 "${run.status}"，无法干预。仅支持状态: ${[...INTERVENABLE_STATUSES].join(", ")}`,
        });
        return;
      }

      // Check if BaaS routing info is available
      if (!run.origin_bot_id || !run.origin_session_key) {
        res.status(422).json({
          error: "Unprocessable Entity",
          message: "该流程实例缺少 BaaS 会话信息 (origin_bot_id / origin_session_key)，无法发送干预消息",
          hint: "流程可能不是从 BaaS 会话启动的，或版本过旧未记录会话信息",
        });
        return;
      }

      // Check if action is valid for this status
      const available = computeAvailableInterventions(run);
      if (!available.includes(typedAction)) {
        res.status(409).json({
          error: "Conflict",
          message: `操作 "${typedAction}" 在当前状态 "${run.status}" 下不可用。可用操作: ${available.join(", ") || "无"}`,
          availableInterventions: available,
        });
        return;
      }

      // Get operator identity from headers
      const operatorId = (req.headers["x-user-id"] as string | undefined)?.trim() || "unknown";
      const operatorName = (req.headers["x-user-name"] as string | undefined)?.trim() || operatorId;

      // Build intervention message
      const message = buildInterventionMessage({
        action: typedAction,
        flowId,
        workflowTitle: run.workflow_title ?? undefined,
        nodeId,
        nodeTitle,
        reason,
        operatorId,
        operatorName,
      });

      // Send via BaaS
      const result = await sendIntervention({
        botId: run.origin_bot_id,
        sessionKey: run.origin_session_key,
        sessionId: run.origin_session_id,
        message,
      });

      if (!result.ok) {
        const statusCode = result.tokenExpired ? 401 : 502;
        res.status(statusCode).json({
          error: result.tokenExpired ? "Unauthorized" : "Bad Gateway",
          message: result.error,
          tokenExpired: result.tokenExpired,
        });
        return;
      }

      // Persist BaaS session_id so subsequent interventions use the same session (multi-turn)
      if (result.sessionId && result.sessionId !== run.origin_session_id) {
        try {
          await flowRunRepo.updateSessionInfo(flowId, {
            originSessionId: result.sessionId,
          });
        } catch (updateErr) {
          console.warn("[runs] failed to persist session_id for %s:", flowId, errorStack(updateErr));
        }
      }

      // Record intervention event for audit trail
      if (eventRepo) {
        try {
          await eventRepo.insert({
            id: `intervention-${flowId}-${Date.now()}`,
            time: Math.floor(Date.now() / 1000),
            type: "human_intervention",
            flowId,
            workflowId: run.workflow_id,
            nodeId: nodeId ?? null,
            data: {
              action: typedAction,
              operatorId,
              operatorName,
              reason: reason ?? null,
              baasMessageId: result.messageId,
              baasSessionId: result.sessionId,
            },
          });
        } catch (eventErr) {
          // Audit logging is best-effort, don't fail the intervention
          console.warn("[runs] failed to record intervention event for %s:", flowId, errorStack(eventErr));
        }
      }

      res.json({
        ok: true,
        flowId,
        action: typedAction,
        messageId: result.messageId,
        sessionId: result.sessionId,
      });
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      console.error("[run-baas-routes] request failed:", captureApiError(res, error));
      res.status(500).json({ error: "Internal Server Error", message: msg });
    }
  }));

  async function authorizedRunSource(flowId: string, principal: RunRecoveryPrincipal) {
    if (!RECOVERY_SAFE_ID.test(flowId)) throw new RunRecoveryError("bad_request");
    if (!flowRunRepo) throw new RunRecoveryError("unavailable");
    const run = await flowRunRepo.findFullByFlowIdStrict(flowId, { includeRecoveryLaunchEvidence: false });
    if (run?.flow_id !== flowId) throw new RunRecoveryError("not_found");
    const source = { flowId, workflowId: run.workflow_id, originBotId: run.origin_bot_id };
    if (!await canOperateRunRecovery(principal, source, permissions)
      || (principal.isAdmin !== true && (!permissions?.resolveRunViewScope
        || !canReadRun(await permissions.resolveRunViewScope(source.workflowId, principal.actorId), run)))) {
      throw new RunRecoveryError("forbidden");
    }
    return { run, source };
  }

  router.get("/:flowId/retry/:requestId", asyncHandler(async (req: Request, res: Response) => {
    res.setHeader("Cache-Control", "private, no-store");
    try {
      if (res.locals.runRecoverySecured !== true) throw new RunRecoveryError("forbidden");
      if (!recovery?.readRetryStatus) throw new RunRecoveryError("unavailable");
      const principal = await recovery.principal(req, res);
      if (!principal?.actorId?.trim()) {
        res.status(401).json({ error: "unauthorized" });
        return;
      }
      const { flowId, requestId } = req.params;
      if (typeof flowId !== "string" || !RECOVERY_SAFE_ID.test(flowId) || !validWebRetryRequestId(requestId)) {
        throw new RunRecoveryError("bad_request");
      }
      const { source } = await authorizedRunSource(flowId, principal);
      const status = source.originBotId && await recovery.readRetryStatus({
        ...source, originBotId: source.originBotId, requestId, actorId: principal.actorId,
      });
      if (!status) throw new RunRecoveryError("not_found");
      res.json({ flowId, requestId, status });
    } catch (error) {
      if (error instanceof RunRecoveryError) res.status(RECOVERY_ERROR_STATUS[error.code]).json({ error: error.code });
      else {
        console.warn("[run-recovery] retry status unavailable");
        res.status(503).json({ error: "unavailable" });
      }
    }
  }));

  function recover(mode: RunRecoveryInput["mode"]) {
    return asyncHandler(async (req: Request, res: Response) => {
      if (!recovery) {
        res.status(503).json({ error: "unavailable" });
        return;
      }
      // Separate from display-only headers/admin flags and the legacy intervention routes.
      if (res.locals.runRecoverySecured !== true) {
        res.status(403).json({ error: "forbidden" });
        return;
      }
      try {
        const principal = await recovery.principal(req, res);
        if (!principal?.actorId?.trim()) {
          res.status(401).json({ error: "unauthorized" });
          return;
        }
        const flowId = String(req.params.flowId);
        let requestId = randomUUID();
        let input: RunRecoveryInput;
        if (mode === "retry") {
          const body = req.body;
          if (!body || typeof body !== "object" || Array.isArray(body)
            || !Object.hasOwn(body, "nodeId") || typeof body.nodeId !== "string" || !RECOVERY_SAFE_ID.test(body.nodeId)
            || !Object.hasOwn(body, "expectedEpoch") || !Number.isSafeInteger(body.expectedEpoch)
            || body.expectedEpoch < 0 || body.expectedEpoch >= Number.MAX_SAFE_INTEGER || !RECOVERY_SAFE_ID.test(flowId)) {
            throw new RunRecoveryError("bad_request");
          }
          const hasRequestId = Object.hasOwn(body, "requestId");
          const hasDelivery = Object.hasOwn(body, "retryDelivery");
          if (Object.keys(body).length !== 2 + Number(hasRequestId) + Number(hasDelivery)
            || (hasDelivery && (hasRequestId || body.retryDelivery !== "new-session-message"))
            || (hasRequestId && (!validWebRetryRequestId(body.requestId) || body.expectedEpoch >= MAX_WEB_RETRY_EPOCH))) {
            throw new RunRecoveryError("bad_request");
          }
          if (hasRequestId) {
            if (!recovery.retryByRun) throw new RunRecoveryError("retry_protocol_unavailable");
            requestId = body.requestId;
            const { run, source } = await authorizedRunSource(flowId, principal);
            if (!source.originBotId || !selectsRunIdRetry(recovery, source.originBotId)) throw new RunRecoveryError("retry_protocol_unavailable");
            if (!allowsRetrySourceFromStoredState(run)) throw new RunRecoveryError("not_eligible");
            const outcome = await recovery.retryByRun.enqueue({ flowId, nodeId: body.nodeId,
              expectedEpoch: body.expectedEpoch, requestId, workflowId: source.workflowId,
              originBotId: source.originBotId, actorId: principal.actorId });
            if (outcome === "conflict") throw new RunRecoveryError("not_eligible");
            res.status(202).json({ ok: true, outcome: "queued", flowId, nodeId: body.nodeId, requestId });
            return;
          }
          // A confirmation for one conversation policy must never be reinterpreted by a different host.
          if (hasDelivery !== (recovery.actions.retryInNewSession === true)) throw new RunRecoveryError("retry_protocol_unavailable");
          input = { mode, flowId, nodeId: body.nodeId, expectedEpoch: body.expectedEpoch, requestId };
        } else {
          input = { mode, flowId, requestId };
        }
        // Bot-scoped chat delivery requires the same verified view + execute authority as the mailbox.
        const fresh = recovery.actions.retryInNewSession === true;
        const source = fresh ? (await authorizedRunSource(flowId, principal)).source : await recovery.actions.getSource(flowId);
        if (!fresh && !await canOperateRunRecovery(principal, source, permissions)) throw new RunRecoveryError("forbidden");
        if (mode === "retry" && selectsRunIdRetry(recovery, source.originBotId)) throw new RunRecoveryError("retry_protocol_unavailable");
        const prepared = await recovery.actions.prepare(input, source);
        const result = await recovery.actions.dispatch(prepared);
        if (result.outcome === "failed" || result.outcome === "uncertain") {
          res.status(502).json({ error: result.code, requestId });
          return;
        }
        const { messageId, sessionId } = result;
        const delivery = result.outcome === "sent" ? { outcome: "sent" } : {};
        if (prepared.mode === "retry") {
          res.json({ ok: true, ...delivery, flowId, nodeId: prepared.nodeId, requestId, messageId, sessionId });
          return;
        }

        // Preserve the existing rerun audit event, but do not store launch text or credentials.
        if (eventRepo) {
          try {
            const inserted = await eventRepo.insert({
              id: `rerun-${requestId}`,
              time: Math.floor(Date.now() / 1000),
              type: "rerun_triggered",
              flowId,
              workflowId: prepared.workflowId,
              nodeId: null,
              data: {
                action: "rerun", operatorId: principal.actorId, operatorName: principal.actorId,
                originalFlowId: flowId, requestId, originBotId: prepared.botId,
                lifecycleStage: prepared.lifecycleStage ?? null, baasMessageId: messageId, baasSessionId: sessionId,
              },
            });
            if (!inserted) console.warn("[runs] rerun audit was not recorded");
          } catch { console.warn("[runs] rerun audit was not recorded"); }
        }
        // BaaS acknowledges message delivery, not creation of a TaskGuard flow.
        res.json({ ok: true, ...delivery, flowId, requestId, messageId, sessionId, newFlowId: null });
      } catch (error) {
        if (error instanceof RunRecoveryError) {
          res.status(RECOVERY_ERROR_STATUS[error.code]).json({ error: error.code });
          return;
        }
        console.error("[run-baas-routes] run recovery failed");
        res.status(500).json({ error: "internal_error" });
      }
    });
  }

  router.post("/:flowId/rerun", recover("rerun"));
  router.post("/:flowId/retry", recover("retry"));

  /** POST /:flowId/chat — send a free-text chat message via BaaS (multi-turn conversation) */
  router.post("/:flowId/chat", asyncHandler(async (req: Request, res: Response) => {
    if (!flowRunRepo) {
      res.status(503).json({ error: "Service Unavailable", message: "Database not configured" });
      return;
    }
    try {
      const flowId = String(req.params.flowId);
      const { message } = req.body as { message?: string };

      if (!message || !message.trim()) {
        res.status(400).json({ error: "Bad Request", message: "消息内容不能为空" });
        return;
      }

      // Load flow run
      const run = await flowRunRepo.findByFlowId(flowId);
      if (!run) {
        res.status(404).json({ error: "Not Found", message: `Flow ${flowId} not found` });
        return;
      }

      // Check BaaS routing info
      if (!run.origin_bot_id || !run.origin_session_key) {
        res.status(422).json({
          error: "Unprocessable Entity",
          message: "该流程实例缺少 BaaS 会话信息 (origin_bot_id / origin_session_key)，无法发送消息",
        });
        return;
      }

      // Get operator identity
      const operatorId = (req.headers["x-user-id"] as string | undefined)?.trim() || "unknown";

      // Send via BaaS — no action validation, just pass the message through
      const result = await sendIntervention({
        botId: run.origin_bot_id,
        sessionKey: run.origin_session_key,
        sessionId: run.origin_session_id,
        message: message.trim(),
      });

      if (!result.ok) {
        const statusCode = result.tokenExpired ? 401 : 502;
        res.status(statusCode).json({
          error: result.tokenExpired ? "Unauthorized" : "Bad Gateway",
          message: result.error,
          tokenExpired: result.tokenExpired,
        });
        return;
      }

      // Persist BaaS session_id so subsequent chat messages use the same session (multi-turn)
      // First call: origin_session_id is null → BaaS creates a new session and returns session_id.
      // Subsequent calls: origin_session_id is set → BaaS routes to the same session.
      if (result.sessionId && result.sessionId !== run.origin_session_id) {
        try {
          await flowRunRepo.updateSessionInfo(flowId, {
            originSessionId: result.sessionId,
          });
        } catch (updateErr) {
          console.warn("[runs] failed to persist session_id for %s:", flowId, errorStack(updateErr));
        }
      }

      // Record chat event for audit trail
      if (eventRepo) {
        try {
          await eventRepo.insert({
            id: `chat-${flowId}-${Date.now()}`,
            time: Math.floor(Date.now() / 1000),
            type: "human_intervention",
            flowId,
            workflowId: run.workflow_id,
            nodeId: null,
            data: {
              action: "chat",
              operatorId,
              message: message.trim().substring(0, 500),
              baasMessageId: result.messageId,
              baasSessionId: result.sessionId,
            },
          });
        } catch (eventErr) {
          console.warn("[runs] failed to record chat event for %s:", flowId, errorStack(eventErr));
        }
      }

      res.json({
        ok: true,
        flowId,
        messageId: result.messageId,
        sessionId: result.sessionId,
      });
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      console.error("[run-baas-routes] request failed:", captureApiError(res, error));
      res.status(500).json({ error: "Internal Server Error", message: msg });
    }
  }));

  return router;
}
