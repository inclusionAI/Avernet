/**
 * Internal API routes for flow_retry_requests — the cross-engine retry mailbox.
 * Requesters post a row; every engine instance polls/claims via CAS; the
 * instance holding the flow's TaskFlow state executes and completes it.
 */
import { Router, type Request, type Response } from "express";
import { FlowRetryRequestRepository, RetryRequestCancelledError, RetryRequestManagedElsewhereError } from "../../repositories/flow-retry-request-repository.js";
import { RetryCheckpointInvalid } from "../../repositories/flow-run-retry-checkpoint.js";
import { hasWebRetryPrefix, MAX_WEB_RETRY_EPOCH, validWebClaimFlows, validWebRetryRequestId, validWebRetryWorker } from "../../repositories/run-id-retry-mailbox.js";
import { validRecoveryRunToken } from "../../repositories/run-recovery-retry-admission.js";
import { apiLog, apiLogBody } from "../internal-logger.js";
import { asyncHandler } from "@avernet/clawweb-shared/server/middleware/async-handler";

function exactBody(value: unknown, ...keys: string[]): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    && Object.keys(value).length === keys.length && keys.every(key => Object.hasOwn(value, key));
}

function webRetryError(res: Response, status: number, message: string): void {
  // Never echo engine-controlled checkpoint or raw persistence errors on this API.
  res.status(status).json({ success: false, message });
}

function webRetryPersistenceError(res: Response, operation: string): void {
  console.error(`[internal/retry-requests/web-v1] ${operation}: persistence error`);
  webRetryError(res, 500, "Failed to persist Web retry operation");
}

export function createInternalRetryRequestsRouter(retryRequestRepo: FlowRetryRequestRepository | null): Router {
  const router = Router();
  router.get("/capabilities", (_req, res) => res.json({ success: true, data: { executionOptionsVersion: 1 } }));

  // Host middleware must set a scoped identity from a dedicated installation proof.
  // The generic internal signature and self-declared claims have no Web retry authority.
  router.use("/web-v1", (_req, res, next) => {
    res.setHeader("Cache-Control", "no-store");
    if (!validWebRetryWorker(res.locals.runIdRetryWorker)) return webRetryError(res, 403, "Web retry worker not authorized");
    next();
  });
  router.get("/web-v1/capabilities", (_req, res) => {
    if (!retryRequestRepo) return webRetryError(res, 503, "Database not configured");
    res.json({ success: true, data: { webRunIdRetryVersion: 1 } });
  });

  // Dedicated versioned endpoints: a rolling-deploy server that does not know
  // Web admission must reject it, not fall back to legacy /runs/:id/retry-resume.
  router.post("/web-v1/claim", asyncHandler(async (req: Request, res: Response) => {
    if (!retryRequestRepo) return webRetryError(res, 503, "Database not configured");
    const body: unknown = req.body;
    if (!exactBody(body, "flow_ids", "claim_engine") || !validWebClaimFlows(body.flow_ids) || !validRecoveryRunToken(body.claim_engine)) {
      return webRetryError(res, 400, "Expected a batch of 1–100 distinct exact flow_ids and a claim_engine");
    }
    try {
      const worker = res.locals.runIdRetryWorker;
      if (!validWebRetryWorker(worker) || worker.claimEngine !== body.claim_engine) return webRetryError(res, 403, "Web retry worker not authorized");
      const claimed = await retryRequestRepo.webMailbox.claim(body.flow_ids, worker);
      res.json({ success: true, data: { claimed } });
    } catch { webRetryPersistenceError(res, "claim"); }
  }));

  router.put("/web-v1/:requestId/admit", asyncHandler(async (req: Request, res: Response) => {
    if (!retryRequestRepo) return webRetryError(res, 503, "Database not configured");
    const requestId = req.params.requestId;
    const body: unknown = req.body;
    if (!validWebRetryRequestId(requestId) || !exactBody(body, "request_id", "flow_id", "retry_epoch", "state_json", "claim_engine")
      || body.request_id !== requestId
      || !validRecoveryRunToken(body.flow_id) || !validRecoveryRunToken(body.claim_engine)
      || typeof body.retry_epoch !== "number" || !Number.isSafeInteger(body.retry_epoch) || body.retry_epoch < 1 || body.retry_epoch > MAX_WEB_RETRY_EPOCH
      || typeof body.state_json !== "string") {
      return webRetryError(res, 400, "Invalid Web retry admission");
    }
    try {
      const worker = res.locals.runIdRetryWorker;
      if (!validWebRetryWorker(worker) || worker.claimEngine !== body.claim_engine) return webRetryError(res, 403, "Web retry worker not authorized");
      const outcome = await retryRequestRepo.admitWebRetry(body.flow_id, body.retry_epoch, body.state_json, { ...worker, requestId });
      if (outcome === "not_found") return webRetryError(res, 404, "Flow run not found");
      if (outcome === "web_retry_conflict") {
        res.status(409).json({ success: false, code: "web_retry_conflict", message: "Web retry was not admitted" });
        return;
      }
      if (outcome === "conflict") return webRetryError(res, 409, "Web retry is no longer admissible");
      res.json({ success: true });
    } catch (error) {
      if (error instanceof RetryCheckpointInvalid) return webRetryError(res, 400, error.message);
      webRetryPersistenceError(res, "admit");
    }
  }));

  router.post("/web-v1/:requestId/complete", asyncHandler(async (req: Request, res: Response) => {
    if (!retryRequestRepo) return webRetryError(res, 503, "Database not configured");
    const requestId = req.params.requestId;
    const body: unknown = req.body;
    if (!validWebRetryRequestId(requestId) || !exactBody(body, "request_id", "claim_engine", "ok") || body.request_id !== requestId
      || !validRecoveryRunToken(body.claim_engine) || typeof body.ok !== "boolean") {
      return webRetryError(res, 400, "Invalid Web retry completion");
    }
    try {
      const worker = res.locals.runIdRetryWorker;
      if (!validWebRetryWorker(worker) || worker.claimEngine !== body.claim_engine) return webRetryError(res, 403, "Web retry worker not authorized");
      const settled = await retryRequestRepo.webMailbox.complete(requestId, worker, body.ok);
      if (!settled) return webRetryError(res, 409, "Web retry cannot be settled by this claim");
      res.json({ success: true });
    } catch { webRetryPersistenceError(res, "complete"); }
  }));

  /** POST / — post a retry request (dedupes on an open request for the same flow) */
  router.post("/", asyncHandler(async (req: Request, res: Response) => {
    apiLogBody("WRITE", "/retry-requests", req.body, {});
    if (!retryRequestRepo) {
      apiLog("WRITE", "/retry-requests", { status: 503, error: "Database not configured" }, undefined, res);
      res.status(503).json({ success: false, error: "Service Unavailable", message: "Database not configured" });
      return;
    }
    try {
      const { request_id, flow_id, node_id, reason, requester, options } = req.body as {
        request_id?: string; flow_id?: string; node_id?: string; reason?: string; requester?: string; options?: import("../../repositories/flow-retry-request-repository.js").RetryExecutionOptions;
      };
      if (typeof request_id !== "string" || !request_id || typeof flow_id !== "string" || !flow_id) {
        apiLog("WRITE", "/retry-requests", { status: 400, error: "Missing request_id or flow_id" });
        res.status(400).json({ success: false, error: "Bad Request", message: "Missing required fields: request_id, flow_id" });
        return;
      }
      if (hasWebRetryPrefix(request_id)) {
        res.status(400).json({ success: false, message: "Reserved retry request ID" });
        return;
      }
      if (options !== undefined && (!options || typeof options !== "object" || Array.isArray(options)
        || Object.keys(options).some(k => !["useCurrentDef", "debug", "inputOverrides"].includes(k))
        || (options.useCurrentDef !== undefined && typeof options.useCurrentDef !== "boolean")
        || (options.debug !== undefined && typeof options.debug !== "boolean")
        || (options.inputOverrides !== undefined && (!options.inputOverrides || typeof options.inputOverrides !== "object" || Array.isArray(options.inputOverrides) || Object.values(options.inputOverrides).some(v => typeof v !== "string")))
        || JSON.stringify(options).length > 64000)) {
        res.status(400).json({ success: false, message: "Invalid retry execution options" }); return;
      }
      const row = await retryRequestRepo.create({ requestId: request_id, flowId: flow_id, nodeId: node_id ?? null, reason: reason ?? null, requester: requester ?? null, options });
      if (!row) {
        apiLog("WRITE", "/retry-requests", { status: 500, error: "create returned null" }, undefined, res);
        res.status(500).json({ success: false, error: "Internal Server Error", message: "Failed to create retry request" });
        return;
      }
      apiLog("WRITE", "/retry-requests", { status: 200, requestId: row.request_id, flowId: row.flow_id, deduped: row.request_id !== request_id });
      res.json({ success: true, data: row });
    } catch (error) {
      if (error instanceof RetryRequestCancelledError || error instanceof RetryRequestManagedElsewhereError) {
        apiLog("WRITE", "/retry-requests", { status: 409, error: error.message });
        res.status(409).json({ success: false, error: "Conflict", message: error.message });
        return;
      }
      const msg = error instanceof Error ? error.message : String(error);
      apiLog("WRITE", "/retry-requests", { status: 500, error: msg }, error, res);
      res.status(500).json({ success: false, error: "Internal Server Error", message: msg });
    }
  }));

  /** POST /claim — CAS-claim open requests; only winners are returned */
  router.post("/claim", asyncHandler(async (req: Request, res: Response) => {
    apiLogBody("WRITE", "/retry-requests/claim", req.body, {});
    if (!retryRequestRepo) {
      apiLog("WRITE", "/retry-requests/claim", { status: 503, error: "Database not configured" }, undefined, res);
      res.status(503).json({ success: false, error: "Service Unavailable", message: "Database not configured" });
      return;
    }
    try {
      const { limit, lease_secs, claim_engine, flow_ids, options_version } = req.body as { limit?: number; lease_secs?: number; claim_engine?: string; flow_ids?: string[]; options_version?: number };
      if (!claim_engine) {
        apiLog("WRITE", "/retry-requests/claim", { status: 400, error: "Missing claim_engine" });
        res.status(400).json({ success: false, error: "Bad Request", message: "Missing required field: claim_engine" });
        return;
      }
      const safeLimit = Math.min(Math.max(Number(limit) || 10, 1), 50);
      const safeLease = Math.max(Number(lease_secs) || 600, 60);
      const safeFlowIds = Array.isArray(flow_ids)
        ? flow_ids.filter((id): id is string => typeof id === "string" && id.length > 0)
        : undefined;
      const claimed = await retryRequestRepo.claimPending(safeLimit, safeLease, claim_engine, Math.floor(Date.now() / 1000), safeFlowIds, options_version === 1);
      apiLog("WRITE", "/retry-requests/claim", { status: 200, claimEngine: claim_engine, claimed: claimed.length });
      res.json({ success: true, data: { claimed } });
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      apiLog("WRITE", "/retry-requests/claim", { status: 500, error: msg }, error, res);
      res.status(500).json({ success: false, error: "Internal Server Error", message: msg });
    }
  }));

  /** POST /:requestId/complete — mark a claimed request finished */
  router.post("/:requestId/complete", asyncHandler(async (req: Request, res: Response) => {
    const requestId = String(req.params.requestId);
    apiLogBody("WRITE", `/retry-requests/${requestId}/complete`, req.body, { requestId });
    if (!retryRequestRepo) {
      apiLog("WRITE", `/retry-requests/${requestId}/complete`, { requestId, status: 503, error: "Database not configured" }, undefined, res);
      res.status(503).json({ success: false, error: "Service Unavailable", message: "Database not configured" });
      return;
    }
    try {
      const { ok, message } = req.body as { ok?: boolean; message?: string };
      if (typeof ok !== "boolean") {
        apiLog("WRITE", `/retry-requests/${requestId}/complete`, { requestId, status: 400, error: "Missing or invalid ok" });
        res.status(400).json({ success: false, error: "Bad Request", message: "Missing required field: ok (boolean)" });
        return;
      }
      const done = await retryRequestRepo.complete(requestId, ok, message ?? "");
      if (!done) {
        apiLog("WRITE", `/retry-requests/${requestId}/complete`, { requestId, status: 404 });
        res.status(404).json({ success: false, error: "Not Found", message: `Retry request "${requestId}" not found` });
        return;
      }
      apiLog("WRITE", `/retry-requests/${requestId}/complete`, { requestId, status: 200, ok });
      res.json({ success: true });
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      apiLog("WRITE", `/retry-requests/${requestId}/complete`, { requestId, status: 500, error: msg }, error, res);
      res.status(500).json({ success: false, error: "Internal Server Error", message: msg });
    }
  }));

  /** POST /:requestId/release — hand a claimed request back to the pool */
  router.post("/:requestId/release", asyncHandler(async (req: Request, res: Response) => {
    const requestId = String(req.params.requestId);
    apiLog("WRITE", `/retry-requests/${requestId}/release`, { requestId });
    if (!retryRequestRepo) {
      apiLog("WRITE", `/retry-requests/${requestId}/release`, { requestId, status: 503, error: "Database not configured" }, undefined, res);
      res.status(503).json({ success: false, error: "Service Unavailable", message: "Database not configured" });
      return;
    }
    try {
      const done = await retryRequestRepo.release(requestId);
      if (!done) {
        apiLog("WRITE", `/retry-requests/${requestId}/release`, { requestId, status: 404 });
        res.status(404).json({ success: false, error: "Not Found", message: `Retry request "${requestId}" not found` });
        return;
      }
      apiLog("WRITE", `/retry-requests/${requestId}/release`, { requestId, status: 200 });
      res.json({ success: true });
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      apiLog("WRITE", `/retry-requests/${requestId}/release`, { requestId, status: 500, error: msg }, error, res);
      res.status(500).json({ success: false, error: "Internal Server Error", message: msg });
    }
  }));

  return router;
}
