import { WorkflowLaunchError } from '../../contracts/workflow-launch.js';
import { requiresBoundRunEnvelope } from '../../services/bound-run-registration.js';
import { validateLaunchInput, type ResolveWorkflowLaunchHost } from './workflow-launch.js';
import { RetryCheckpointInvalid } from '../../repositories/flow-run-retry-checkpoint.js';
import { FlowRunLineageError, normalizeFlowRunLineage } from '../../services/flow-run-lineage.js';
import { redactLogText } from "@avernet/clawweb-shared/server/logging/redact-log-text";
import { apiErrorDiagnostic, captureApiError, errorStack } from "../error-log-format.js";
import { FlowRunMarkerError, normalizeFlowRunMarkers } from '../../services/flow-run-markers.js';
import { hasTrialFields, OrdinaryRequestError, type OrdinaryRequestAuth, type OrdinaryPrincipal } from '../../services/ordinary-run-request.js';
import { RepairBatchError } from '../../contracts/repair-batch.js';
import { parseParentRelation, ParentRelationError } from '../../services/parent-related-run-registration.js';
/**
 * Internal API routes for flow_runs — write and read operations for ClawMind.
 */
import { Router, type Request, type Response, type RequestHandler } from "express";
import { FlowRunRepository } from "../../repositories/flow-run-repository.js";
import { FanoutStorageError, type FanoutAdmissionConfig } from "../../repositories/fanout-state-repository.js";
import { createInternalRecoveryRetryRouter } from "./recovery-retry.js";
import { createInternalFanoutsRouter } from "./fanouts.js";
import { createAuditedRetryRouter, hasAuditedRetryEnvelope,
  type AuditedRetryDelivery, type RetryAuditDelivery, type AuditedRetryNodeDelivery, type AuditedRetryCloseoutDelivery } from "./audited-retry.js";
import { NodeExecutionRepository } from "../../repositories/node-execution-repository.js";
import { apiLog, apiLogBody, RUN_COMPLETION_LOG_PATH } from "../internal-logger.js";
import { asyncHandler } from "@avernet/clawweb-shared/server/middleware/async-handler";
import type { RunTerminalObserver } from "@avernet/clawevolve/server/services/evolve/run-analysis-starter";


// Only the durable fanout child slot is reserved. Items, params, and other
// workflow state are user data and may legitimately use the same field name.
function hasInitialDispatchClaim(state: Record<string, unknown>): boolean {
  const groups = state.subworkflowFanouts;
  if (!groups || typeof groups !== "object" || Array.isArray(groups)) return false;
  return Object.values(groups).some(group => {
    if (!group || typeof group !== "object" || Array.isArray(group)) return false;
    const children = (group as Record<string, unknown>).children;
    return Array.isArray(children) && children.some(child => child !== null && typeof child === "object"
      && !Array.isArray(child) && Object.hasOwn(child, "dispatchClaimToken"));
  });
}

function scheduleTerminalObserver(
  observer: RunTerminalObserver | undefined,
  input: { flowId: string; status: string },
  source: "completion" | "fail-if-running",
): void {
  if (!observer) return;
  setImmediate(() => {
    void Promise.resolve()
      .then(() => observer(input))
      .catch((error: unknown) => {
        if (source === "completion") {
          console.warn("[internal-runs] terminal observer failed");
          return;
        }
        const diagnostic = apiErrorDiagnostic(error);
        console.warn("[internal-runs] terminal observer failed for %s: %s", redactLogText(input.flowId, 1024),
          redactLogText(diagnostic.message, 2048), redactLogText(diagnostic.stack, 8192));
      });
  });
}

/** Optional only for legacy hosts. The signature middleware must not allow dev bypass. */
export type BoundRunRegistrationHost = {
  resolveHost: ResolveWorkflowLaunchHost;
  requireSignature: RequestHandler;
};

export function createInternalRunsRouter(
  flowRunRepo: FlowRunRepository | null,
  nodeExecRepo?: NodeExecutionRepository | null,
  flowControlConfig?: FanoutAdmissionConfig,
  observers: { onTerminal?: RunTerminalObserver } = {},
  ordinaryAuth?: OrdinaryRequestAuth,
  auditedRetry?: AuditedRetryDelivery,
  retryAudit?: RetryAuditDelivery,
  retryNodes?: AuditedRetryNodeDelivery,
  retryCloseout?: AuditedRetryCloseoutDelivery,
  workflowLaunch?: BoundRunRegistrationHost,
): Router {
  const router = Router();
  router.use(createInternalRecoveryRetryRouter(flowRunRepo));
  router.use(createAuditedRetryRouter(auditedRetry, retryAudit, retryNodes, retryCloseout));
  router.use(createInternalFanoutsRouter(flowRunRepo?.fanoutState?.withAdmissionConfig(flowControlConfig) ?? null, flowRunRepo?.runLogs ?? null));

  const ready = () => !!flowRunRepo && !!ordinaryAuth && typeof ordinaryAuth.authenticate === "function"
    && typeof ordinaryAuth.authorize === "function";
  const authenticate = async (req: Request): Promise<OrdinaryPrincipal | null> => {
    const principal = await ordinaryAuth!.authenticate(req);
    return principal && typeof principal.botId === "string" && principal.botId.trim()
      && typeof principal.ownerId === "string" && principal.ownerId.trim() ? principal : null;
  };
  const respondError = (res: Response, error: unknown) => {
    const status = error instanceof OrdinaryRequestError ? error.status : 503;
    console[status >= 500 ? "error" : "warn"]("[internal-runs] ordinary request failed:", status >= 500 ? captureApiError(res, error) : errorStack(error));
    res.status(status).json({ success: false, error: status === 400 ? "Bad Request" : status === 404 ? "Not Found"
      : status === 409 ? "Conflict" : "Service Unavailable" });
  };

  router.post("/request-association/lookup", asyncHandler(async (req: Request, res: Response) => {
    res.set("Cache-Control", "no-store");
    if (!ready()) { respondError(res, new Error("Unavailable")); return; }
    try {
      const principal = await authenticate(req);
      if (!principal) { res.status(401).json({ success: false, error: "Unauthorized" }); return; }
      const body = req.body;
      if (!body || typeof body !== "object" || Array.isArray(body) || Object.keys(body).length !== 2 || Object.keys(req.query).length !== 0
        || body.type !== "ordinary-run-request.lookup.v1" || !Object.hasOwn(body, "ordinary_request_key")) {
        throw new OrdinaryRequestError(400, "Invalid lookup");
      }
      const data = await flowRunRepo!.ordinaryRequests.lookup(body.ordinary_request_key, principal, ordinaryAuth!);
      res.json({ success: true, data });
    } catch (error) { respondError(res, error); }
  }));

  /** Dedicated ordinary registration is never routed through legacy POST /. */
  const postRun = (ordinary: boolean) => asyncHandler(async (req: Request, res: Response) => {
    const envelope = req.body;
    const nestedRun = envelope && typeof envelope === "object" && envelope.run
      && typeof envelope.run === "object" && !Array.isArray(envelope.run) ? envelope.run : null;
    const hasOrdinaryFields = (body: Record<string, unknown>) => Object.hasOwn(body, "ordinary_request_key")
      || Object.hasOwn(body, "ordinary_parent_flow_id") || body.type === "ordinary-run-request.register.v1";
    const bound = !!envelope && typeof envelope === 'object' && Object.hasOwn(envelope, 'workflowLaunch');
    if (nestedRun && Object.hasOwn(nestedRun, 'workflowLaunch') || bound && ordinary) {
      res.status(409).json({ success: false, error: 'LAUNCH_RUN_CONFLICT' }); return;
    }
    const ordinaryFields = !!envelope && typeof envelope === "object" && (hasOrdinaryFields(envelope)
      || !!nestedRun && hasOrdinaryFields(nestedRun));
    if (ordinary || ordinaryFields) {
      res.set("Cache-Control", "no-store");
      if (!ordinary) {
        if (envelope && typeof envelope === "object" && (hasTrialFields(envelope)
          || nestedRun && hasTrialFields(nestedRun))) {
          respondError(res, new OrdinaryRequestError(409, "Conflicting request identities")); return;
        }
        respondError(res, new Error("Unavailable")); return;
      }
      if (!ready()) { respondError(res, new Error("Unavailable")); return; }
    }
    // Ordinary requests may contain attacker-controlled objects; never put their
    // fields into logs before or after validation. Legacy logging is unchanged.
    if (ordinary) apiLog("WRITE", "/runs/request-association/register", {});
    else apiLog("WRITE", "/runs", { flowId: req.body?.flow_id, workflowId: req.body?.workflow_id, runStatus: req.body?.status,
      stateJsonBytes: typeof req.body?.state_json === 'string' ? Buffer.byteLength(req.body.state_json) : 0 });
    if (!flowRunRepo) {
      apiLog("WRITE", "/runs", { status: 503, error: "Database not configured" }, undefined, res);
      res.status(503).json({ success: false, error: "Service Unavailable", message: "Database not configured" });
      return;
    }
    // Logging-only cause retention for the readback error wrapped below; never a global first-write policy.
    let parentReadbackLogException: { error: unknown } | undefined;
    try {
      let principal: OrdinaryPrincipal | null = null;
      if (ordinary) {
        principal = await authenticate(req);
        if (!principal) { res.status(401).json({ success: false, error: "Unauthorized" }); return; }
        if (envelope && typeof envelope === "object" && (hasTrialFields(envelope)
          || envelope.run && typeof envelope.run === "object" && hasTrialFields(envelope.run))) {
          throw new OrdinaryRequestError(409, "Conflicting request identities");
        }
        if (!envelope || typeof envelope !== "object" || Array.isArray(envelope) || Object.keys(req.query).length !== 0
          || envelope.type !== "ordinary-run-request.register.v1" || Object.keys(envelope).length !== 4
          || !["type", "ordinary_request_key", "ordinary_parent_flow_id", "run"].every(key => Object.hasOwn(envelope, key))
          || !envelope.run || typeof envelope.run !== "object" || Array.isArray(envelope.run)
          || ["type", "ordinary_request_key", "ordinary_parent_flow_id"].some(key => Object.hasOwn(envelope.run, key))) {
          throw new OrdinaryRequestError(400, "Invalid registration");
        }
      }
      const requestBody = ordinary ? envelope.run : envelope;
      const normalizedBody = ordinary ? { ...requestBody, type: envelope.type, ordinary_request_key: envelope.ordinary_request_key,
        ordinary_parent_flow_id: envelope.ordinary_parent_flow_id } : requestBody;
      const { flow_id, workflow_id, workflow_title, status, state_json, triggered_by, params_json, input_json, node_count, identity_key, current_phase, started_at, credentials_json, origin_session_key, origin_session_id, origin_bot_id, user_id, plugin_version, engine, workflow_version, workflow_deploy_number, env, tag, parent_relation } = requestBody as {
        flow_id?: string;
        workflow_id?: string;
        workflow_title?: string;
        status?: string;
        state_json?: string | null;
        triggered_by?: string;
        params_json?: string;
        input_json?: string;
        node_count?: number;
        identity_key?: string;
        current_phase?: string | null;
        started_at?: number;
        credentials_json?: string;
        origin_session_key?: string;
        origin_session_id?: string;
        origin_bot_id?: string;
        user_id?: string;
        plugin_version?: string;
        engine?: string;
        workflow_version?: number | null;
        workflow_deploy_number?: number | null;
        env?: unknown;
        tag?: unknown;
        parent_relation?: unknown;
      };

      if (!flow_id || !workflow_id || !status) {
        if (!ordinary) apiLog("WRITE", "/runs", { httpStatus: 400, error: "Missing required fields", flow_id, workflow_id, runStatus: status });
        res.status(400).json({ success: false, error: "Bad Request", message: "Missing required fields: flow_id, workflow_id, status" });
        return;
      }

      if (current_phase != null && typeof current_phase !== "string") {
        res.status(400).json({ success: false, error: "Bad Request", message: "current_phase must be a string or null" });
        return;
      }

      if (state_json != null) {
        if (typeof state_json !== "string") {
          res.status(400).json({ success: false, error: "Bad Request", message: "state_json must be a JSON object string" });
          return;
        }
        try {
          const state = JSON.parse(state_json);
          if (state === null || typeof state !== "object" || Array.isArray(state)) throw new Error("not an object");
          if (!bound && requiresBoundRunEnvelope(state)) {
            res.status(409).json({ success: false, error: 'LAUNCH_REGISTRATION_REQUIRED' }); return;
          }
          if (hasInitialDispatchClaim(state)) {
            res.status(400).json({ success: false, error: "Bad Request", message: "Initial fanout children cannot contain dispatch claims" });
            return;
          }
        } catch {
          res.status(400).json({ success: false, error: "Bad Request", message: "state_json must be a JSON object string" });
          return;
        }
      }

      for (const [field, value] of Object.entries({ workflow_version, workflow_deploy_number })) {
        // A Git snapshot/draft run is not bound to a published release, even if
        // this workflow has releases. Keep ClawMind's sentinel without inventing a version.
        if (field === "workflow_version" && value === -1) continue;
        if (value != null && (!Number.isSafeInteger(value) || value < 1 || value > 2_147_483_647)) {
          res.status(400).json({ success: false, error: "Bad Request", message: `${field} must be ${field === "workflow_version" ? "-1, a positive integer or null" : "a positive integer or null"}` });
          return;
        }
      }

      const markers = normalizeFlowRunMarkers({ env, tag });
      const lineage = normalizeFlowRunLineage({ parentFlowId: requestBody.parent_flow_id, rootFlowId: requestBody.root_flow_id });
      const run = {
        ...markers,
        parentFlowId: lineage.parent_flow_id,
        rootFlowId: lineage.root_flow_id,
        flowId: flow_id,
        workflowId: workflow_id,
        workflowTitle: workflow_title ?? null,
        status,
        stateJson: state_json ?? null,
        triggeredBy: triggered_by ?? null,
        paramsJson: params_json ?? null,
        inputJson: input_json ?? null,
        nodeCount: node_count ?? 0,
        identityKey: identity_key ?? null,
        currentPhase: current_phase ?? null,
        startedAt: started_at ?? Math.floor(Date.now() / 1000),
        credentialsJson: credentials_json ?? null,
        originSessionKey: origin_session_key ?? null,
        originSessionId: origin_session_id ?? null,
        originBotId: origin_bot_id ?? null,
        userId: user_id ?? null,
        pluginVersion: plugin_version ?? null,
        engine: engine ?? null,
        workflowVersion: workflow_version ?? null,
        workflowDeployNumber: workflow_deploy_number ?? null,
      };
      const hasParentRelation = Object.hasOwn(requestBody, 'parent_relation');
      const relation = hasParentRelation ? parseParentRelation(parent_relation) : undefined;
      if (hasParentRelation && !relation) {
        res.status(400).json({ success: false, error: 'Bad Request', message: 'Invalid parent_relation' });
        return;
      }
      if (ordinary && relation) {
        res.status(400).json({ success: false, error: 'Bad Request', message: 'parent_relation is only supported on the trusted engine run route' });
        return;
      }
      if (relation && Object.keys(req.query).length !== 0) {
        res.status(400).json({ success: false, error: 'Bad Request', message: 'parent_relation requests do not accept query parameters' });
        return;
      }
      if (bound) {
        if (!workflowLaunch || typeof workflowLaunch.resolveHost !== 'function') throw new WorkflowLaunchError(503, 'LAUNCH_HOST_UNAVAILABLE');
        if (ordinaryFields || hasTrialFields(requestBody) || Object.keys(req.query).length !== 0) {
          throw new WorkflowLaunchError(409, 'LAUNCH_RUN_CONFLICT');
        }
        const input = validateLaunchInput(requestBody.workflowLaunch, 'admit');
        const host = await workflowLaunch.resolveHost(req);
        if (!host) throw new WorkflowLaunchError(403, 'LAUNCH_NOT_AUTHORIZED');
        const registered = await flowRunRepo.registerBoundRun(host, { ...input, candidateHash: input.candidateHash,
          packDigest: input.packDigest, workflowDigest: input.workflowDigest }, run, requestBody, relation);
        // Explicit gated acknowledgment: an older Run endpoint that ignored the
        // envelope cannot accidentally grant dispatch merely by returning 2xx.
        res.status(registered.created ? 201 : 200).json({ success: true, data: { ...registered.row,
          workflowLaunch: input, ...(registered.relation ? { parent_relation: registered.relation } : {}) } });
        return;
      }
      if (ordinary) {
        const data = await flowRunRepo.ordinaryRequests.create(normalizedBody, run, principal!, ordinaryAuth!);
        res.status(data.created ? 201 : 200).json({ success: true, data });
        return;
      }
      if (relation) {
        const registered = await flowRunRepo.registerParentRelatedRun(req.body as Record<string, unknown>, run, relation);
        let row;
        try {
          row = await flowRunRepo.findFullByFlowIdForResponse(flow_id);
        } catch (error) {
          parentReadbackLogException = { error };
          console.error("[internal-runs] registered run readback failed:", captureApiError(res, error));
          // Registration is transactional and idempotent; an uncertain readback
          // must be retried by the caller, never reported as a generic 500.
          throw new ParentRelationError(503, 'Registered flow run could not be read back');
        }
        if (!row) throw new ParentRelationError(503, 'Registered flow run could not be read back');
        apiLog("WRITE", "/runs", { status: registered.created ? 201 : 200, flow_id, workflow_id, status_field: status, parentRelation: true });
        res.status(registered.created ? 201 : 200).json({ success: true, data: { ...row, parent_relation: registered.relation } });
        return;
      }
      const registered = await flowRunRepo.insertForRequest(req.body, run);
      // Only the trusted engine's direct root registration can capture launch origin.
      // The repository derives it from the same routing fields as the insert.
      // Idempotence is owned by the raw INSERT: a replayed native run reconciles
      // the existing row on the immutable identity (workflow and lineage; origin
      // drift after a session rewrite is a diagnostic), a competing root identity
      // is rejected as a conflict.
      const launch = registered === 'created' || registered === 'existing'
        ? { status: registered }
        : await flowRunRepo.insertEngineLaunch(run);
      if (launch.status === 'failed') {
        apiLog("WRITE", "/runs", { status: 500, error: "Failed to insert flow run", flow_id, workflow_id }, undefined, res);
        res.status(500).json({ success: false, error: "Internal Server Error", message: "Failed to insert flow run" });
        return;
      }
      if (launch.status === 'conflict') {
        apiLog("WRITE", "/runs", { status: 409, error: "Flow run already registered with a different identity", flow_id, workflow_id }, undefined, res);
        res.status(409).json({ success: false, error: "Conflict", message: "Flow run already registered with a different identity" });
        return;
      }
      if (launch.status === 'readback-unavailable') {
        // The duplicate was the flow_runs primary key, so the row exists; the
        // read-back failing to observe it is uncertain, never a write failure.
        // The registration is idempotent: the caller retries.
        apiLog("WRITE", "/runs", { status: 503, error: "Registered flow run could not be read back", flow_id, workflow_id },
          new Error("Registered flow run could not be read back"), res);
        res.status(503).json({ success: false, error: "Service Unavailable", message: "Registered flow run could not be read back" });
        return;
      }
      let row = 'row' in launch ? launch.row : undefined;
      if (!row) {
        // First-time `created` paths carry no reconcile row from the repository;
        // read the registered row back, keeping storage failures distinct from
        // the missing-row case so diagnostics do not lose the cause.
        try {
          row = await flowRunRepo.findFullByFlowIdForResponse(flow_id);
        } catch (error) {
          console.error("[internal-runs] registered run readback failed:", captureApiError(res, error));
          apiLog("WRITE", "/runs", { status: 503, error: "Registered flow run could not be read back", flow_id, workflow_id }, error, res);
          res.status(503).json({ success: false, error: "Service Unavailable", message: "Registered flow run could not be read back" });
          return;
        }
        if (!row) {
          // The registration committed but the read-back is uncertain (transient
          // read failure or the row vanished mid-flight). The registration
          // transaction is idempotent, so the caller retries: never confirm with a
          // 200 that carries no data. Mirrors the parent-relation read-back rule.
          apiLog("WRITE", "/runs", { status: 503, error: "Registered flow run could not be read back", flow_id, workflow_id },
            new Error("Registered flow run missing in read-back"), res);
          res.status(503).json({ success: false, error: "Service Unavailable", message: "Registered flow run could not be read back" });
          return;
        }
      }
      apiLog("WRITE", "/runs", { status: launch.status === 'existing' ? 200 : 201, flow_id, workflow_id, status_field: status });
      res.status(launch.status === 'existing' ? 200 : 201).json({ success: true, data: row });
    } catch (error) {
      if (bound) {
        const failure = error instanceof WorkflowLaunchError ? error : error instanceof FlowRunMarkerError || error instanceof FlowRunLineageError
          ? new WorkflowLaunchError(400, 'INVALID_LAUNCH_INPUT') : new WorkflowLaunchError(503, 'LAUNCH_UNAVAILABLE');
        res.status(failure.status).json({ success: false, error: failure.code }); return;
      }
      if (error instanceof FlowRunMarkerError || error instanceof FlowRunLineageError) {
        res.status(400).json({ success: false, error: 'Bad Request', message: error.message }); return;
      }
      if (ordinary) { respondError(res, error); return; }
      if (error instanceof ParentRelationError) {
        const logException = parentReadbackLogException ? parentReadbackLogException.error : error;
        console[error.status >= 500 ? "error" : "warn"]("[internal-runs] parent registration failed:", error.status >= 500 ? captureApiError(res, logException) : errorStack(error));
        if (parentReadbackLogException) apiLog("WRITE", "/runs", { status: error.status, error: error.message }, logException, res);
        res.status(error.status).json({ success: false, error: error.status === 409 ? 'Conflict' : error.status === 400 ? 'Bad Request' : 'Service Unavailable' }); return;
      }
      if (error instanceof RepairBatchError) { res.status(409).json({ success: false, error: error.message, code: error.code }); return; }
      const msg = error instanceof Error ? error.message : String(error);
      apiLog("WRITE", "/runs", { status: 500, error: "Run insert rejected" }, error, res);
      res.status(500).json({ success: false, error: "Internal Server Error", message: msg });
    }
  });
  router.post("/request-association/register", postRun(true));
  router.post("/", (req, res, next) => {
    if (!req.body || typeof req.body !== 'object' || !Object.hasOwn(req.body, 'workflowLaunch')) { next(); return; }
    res.set('Cache-Control', 'private, no-store');
    if (!workflowLaunch || typeof workflowLaunch.requireSignature !== 'function' || typeof workflowLaunch.resolveHost !== 'function') {
      res.status(503).json({ success: false, error: 'LAUNCH_HOST_UNAVAILABLE' }); return;
    }
    workflowLaunch.requireSignature(req, res, next);
  }, postRun(false));

  /** PUT /:flowId/completion — update completion fields */
  router.put("/:flowId/completion", asyncHandler(async (req: Request, res: Response) => {
    const flowId = String(req.params.flowId);
    if (!flowRunRepo) {
      apiLog("PUT", RUN_COMPLETION_LOG_PATH, { status: 503 }, undefined, res);
      res.status(503).json({ success: false, error: "Service Unavailable", message: "Database not configured" });
      return;
    }
    try {
      const { status, result_json, input_json, total_duration_ms, total_token_usage, succeeded_count, failed_count, completed_at, retry_epoch, current_phase } = req.body as {
        status?: string;
        result_json?: string;
        input_json?: string;
        total_duration_ms?: number;
        total_token_usage?: number;
        succeeded_count?: number;
        failed_count?: number;
        completed_at?: number;
        retry_epoch?: number;
        current_phase?: string | null;
      };
      if (retry_epoch !== undefined && (!Number.isSafeInteger(retry_epoch) || retry_epoch < 0)) {
        apiLog("PUT", RUN_COMPLETION_LOG_PATH, { status: 400 });
        res.status(400).json({ success: false, error: "Bad Request", message: "retry_epoch must be a nonnegative safe integer" });
        return;
      }

      if (typeof status !== 'string' || !status || status !== status.trim().toLowerCase()) {
        apiLog("PUT", RUN_COMPLETION_LOG_PATH, { status: 400 });
        res.status(400).json({ success: false, error: "Bad Request", message: "status must be a nonempty lowercase string without surrounding whitespace" });
        return;
      }

      if (current_phase !== undefined && current_phase !== null && typeof current_phase !== 'string') {
        res.status(400).json({ success: false, error: 'Bad Request', message: 'current_phase must be a string or null' });
        return;
      }

      const completion: import("../../repositories/flow-run-repository.js").FlowRunCompletion = {
        status: status!,
        totalDurationMs: total_duration_ms ?? null,
        totalTokenUsage: total_token_usage ?? null,
        completedAt: completed_at ?? Math.floor(Date.now() / 1000),
        retryEpoch: retry_epoch,
        currentPhase: current_phase,
      };
      // result_json: only set when explicitly provided (undefined = preserve existing value)
      if (result_json !== undefined) {
        completion.resultJson = result_json;
      }
      if (input_json !== undefined) {
        completion.inputJson = input_json;
      }
      if (succeeded_count !== undefined) {
        completion.succeededCount = succeeded_count;
      }
      if (failed_count !== undefined) {
        completion.failedCount = failed_count;
      }
      const outcome = await flowRunRepo.updateCompletionOutcome(flowId, completion);
      if (outcome === 'rejected') {
        const exists = await flowRunRepo.findStatusByFlowId(flowId);
        apiLog("PUT", RUN_COMPLETION_LOG_PATH, { status: exists ? 409 : 404 });
        res.status(exists ? 409 : 404).json({ success: false, error: exists ? "Conflict" : "Not Found", message: exists ? `Flow run "${flowId}" has a conflicting snapshot, retry epoch or terminal status` : `Flow run "${flowId}" not found` });
        return;
      }
      apiLog("PUT", RUN_COMPLETION_LOG_PATH, { status: 200 });
      res.json({ success: true, data: true });
      if (outcome === "updated" && status === "failed") scheduleTerminalObserver(observers.onTerminal, { flowId, status }, "completion");
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      apiLog("PUT", RUN_COMPLETION_LOG_PATH, { status: 500 }, undefined, res);
      res.status(500).json({ success: false, error: "Internal Server Error", message: msg });
    }
  }));

  /** PUT /:flowId/fail-if-running — CAS claim for the engine timeout watchdog.
   *  Transitions the row to failed only when its exact status is running, so
   *  exactly one engine process sharing this DB wins the reap. Always 200
   *  when the SQL ran; `claimed` tells the caller whether it won. */
  router.put("/:flowId/fail-if-running", asyncHandler(async (req: Request, res: Response) => {
    const flowId = String(req.params.flowId);
    apiLogBody("PUT", `/runs/${flowId}/fail-if-running`, { fields: Object.keys(req.body ?? {}) }, { flowId });
    if (!flowRunRepo) {
      apiLog("PUT", `/runs/${flowId}/fail-if-running`, { flowId, status: 503, error: "Database not configured" }, undefined, res);
      res.status(503).json({ success: false, error: "Service Unavailable", message: "Database not configured" });
      return;
    }
    try {
      const { reason, current_phase, total_duration_ms, completed_at, retry_epoch } = req.body as {
        reason?: string;
        current_phase?: string | null;
        total_duration_ms?: number | null;
        completed_at?: number;
        retry_epoch?: number;
      };
      if (retry_epoch !== undefined && (!Number.isSafeInteger(retry_epoch) || retry_epoch < 0)) {
        res.status(400).json({ success: false, error: "Bad Request", message: "retry_epoch must be a nonnegative safe integer" });
        return;
      }
      if (!reason) {
        res.status(400).json({ success: false, error: "Bad Request", message: "reason is required" });
        return;
      }
      if (current_phase !== undefined && current_phase !== null && typeof current_phase !== 'string') {
        res.status(400).json({ success: false, error: "Bad Request", message: "current_phase must be a string or null" });
        return;
      }
      const claimed = await flowRunRepo.markFailedIfRunning(flowId, {
        reason,
        currentPhase: current_phase,
        totalDurationMs: total_duration_ms ?? null,
        completedAt: completed_at ?? Math.floor(Date.now() / 1000),
        retryEpoch: retry_epoch,
      });
      apiLog("PUT", `/runs/${flowId}/fail-if-running`, { flowId, status: 200, claimed });
      res.json({ success: true, data: { claimed } });
      if (claimed) scheduleTerminalObserver(observers.onTerminal, { flowId, status: "failed" }, "fail-if-running");
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      apiLog("PUT", `/runs/${flowId}/fail-if-running`, { flowId, status: 500, error: msg }, error, res);
      res.status(500).json({ success: false, error: "Internal Server Error", message: msg });
    }
  }));

  /** PUT /:flowId/increment-node — increment succeeded or failed count */
  router.put("/:flowId/increment-node", asyncHandler(async (req: Request, res: Response) => {
    const flowId = String(req.params.flowId);
    const { field } = req.body as { field?: string };
    apiLog("PUT", `/runs/${flowId}/increment-node`, { flowId, field });
    if (!flowRunRepo) {
      apiLog("PUT", `/runs/${flowId}/increment-node`, { flowId, status: 503, error: "Database not configured" }, undefined, res);
      res.status(503).json({ success: false, error: "Service Unavailable", message: "Database not configured" });
      return;
    }
    try {
      if (field !== "succeeded_count" && field !== "failed_count") {
        apiLog("PUT", `/runs/${flowId}/increment-node`, { flowId, status: 400, error: "Invalid field" });
        res.status(400).json({ success: false, error: "Bad Request", message: "field must be 'succeeded_count' or 'failed_count'" });
        return;
      }

      const row = await flowRunRepo.incrementNodeCount(flowId, field);
      if (!row) {
        apiLog("PUT", `/runs/${flowId}/increment-node`, { flowId, status: 404 });
        res.status(404).json({ success: false, error: "Not Found", message: `Flow run "${flowId}" not found` });
        return;
      }
      apiLog("PUT", `/runs/${flowId}/increment-node`, { flowId, status: 200, field });
      res.json({ success: true, data: row });
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      apiLog("PUT", `/runs/${flowId}/increment-node`, { flowId, status: 500, error: msg }, error, res);
      res.status(500).json({ success: false, error: "Internal Server Error", message: msg });
    }
  }));

  /** PUT /:flowId/status — update status */
  router.put("/:flowId/status", asyncHandler(async (req: Request, res: Response) => {
    const flowId = String(req.params.flowId);
    const { status, retry_epoch } = req.body as { status?: string; retry_epoch?: number };
    apiLog("PUT", `/runs/${flowId}/status`, { flowId, newStatus: status });
    if (!flowRunRepo) {
      apiLog("PUT", `/runs/${flowId}/status`, { flowId, status: 503, error: "Database not configured" }, undefined, res);
      res.status(503).json({ success: false, error: "Service Unavailable", message: "Database not configured" });
      return;
    }
    try {
      if (typeof status !== 'string' || !status || status !== status.trim().toLowerCase()) {
        apiLog("PUT", `/runs/${flowId}/status`, { flowId, status: 400, error: "Invalid status" });
        res.status(400).json({ success: false, error: "Bad Request", message: "status must be a nonempty lowercase string without surrounding whitespace" });
        return;
      }

      if (retry_epoch !== undefined && (!Number.isSafeInteger(retry_epoch) || retry_epoch < 0)) {
        res.status(400).json({ success: false, error: "Bad Request", message: "retry_epoch must be a nonnegative safe integer" });
        return;
      }

      const row = await flowRunRepo.updateStatus(flowId, status, retry_epoch);
      if (!row) {
        const existing = await flowRunRepo.findStatusByFlowId(flowId);
        const cancelled = existing && ['cancelled', 'canceled'].includes(existing.status);
        const conflict = existing !== null;
        apiLog("PUT", `/runs/${flowId}/status`, { flowId, status: conflict ? 409 : 404 });
        res.status(conflict ? 409 : 404).json({ success: false, error: conflict ? "Conflict" : "Not Found", message: conflict ? `Flow run "${flowId}" ${cancelled ? 'is cancelled' : 'cannot accept this status write'}` : `Flow run "${flowId}" not found` });
        return;
      }
      apiLog("PUT", `/runs/${flowId}/status`, { flowId, status: 200, newStatus: status });
      res.json({ success: true, data: row });
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      apiLog("PUT", `/runs/${flowId}/status`, { flowId, status: 500, error: msg }, error, res);
      res.status(500).json({ success: false, error: "Internal Server Error", message: msg });
    }
  }));

  /** PUT /:flowId/phase — update current phase */
  router.put("/:flowId/phase", asyncHandler(async (req: Request, res: Response) => {
    const flowId = String(req.params.flowId);
    const { phase, retry_epoch } = req.body as { phase?: string; retry_epoch?: number };
    apiLog("PUT", `/runs/${flowId}/phase`, { flowId, phase });
    if (!flowRunRepo) {
      apiLog("PUT", `/runs/${flowId}/phase`, { flowId, status: 503, error: "Database not configured" }, undefined, res);
      res.status(503).json({ success: false, error: "Service Unavailable", message: "Database not configured" });
      return;
    }
    try {
      if (typeof phase !== 'string' || !phase
        || (retry_epoch !== undefined && (!Number.isSafeInteger(retry_epoch) || retry_epoch < 0))) {
        apiLog("PUT", `/runs/${flowId}/phase`, { flowId, status: 400, error: "Missing phase" });
        res.status(400).json({ success: false, error: "Bad Request", message: "phase must be a nonempty string and retry_epoch must be a nonnegative safe integer" });
        return;
      }

      const row = await flowRunRepo.updateCurrentPhase(flowId, phase, retry_epoch);
      if (!row) {
        const exists = await flowRunRepo.findStatusByFlowId(flowId);
        const status = exists ? 409 : 404;
        apiLog("PUT", `/runs/${flowId}/phase`, { flowId, status });
        res.status(status).json({ success: false, error: exists ? 'Conflict' : 'Not Found', message: exists ? 'Phase mirror conflicts with the saved generation or settlement' : `Flow run "${flowId}" not found` });
        return;
      }
      apiLog("PUT", `/runs/${flowId}/phase`, { flowId, status: 200, phase });
      res.json({ success: true, data: row });
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      apiLog("PUT", `/runs/${flowId}/phase`, { flowId, status: 500, error: msg }, error, res);
      res.status(500).json({ success: false, error: "Internal Server Error", message: msg });
    }
  }));

  /** PUT /:flowId/started-at — deprecated read-only rejection; retry-resume preserves original start. */
  router.put("/:flowId/started-at", asyncHandler(async (req: Request, res: Response) => {
    const flowId = String(req.params.flowId);
    const { started_at } = req.body as { started_at?: number };
    apiLog("PUT", `/runs/${flowId}/started-at`, { flowId, started_at });
    if (!flowRunRepo) {
      apiLog("PUT", `/runs/${flowId}/started-at`, { flowId, status: 503, error: "Database not configured" }, undefined, res);
      res.status(503).json({ success: false, error: "Service Unavailable", message: "Database not configured" });
      return;
    }
    try {
      const startedAt = Number(started_at);
      if (!Number.isFinite(startedAt) || startedAt <= 0) {
        apiLog("PUT", `/runs/${flowId}/started-at`, { flowId, status: 400, error: "Invalid started_at" });
        res.status(400).json({ success: false, error: "Bad Request", message: "started_at must be a positive epoch-seconds number" });
        return;
      }

      const exists = await flowRunRepo.findStatusByFlowId(flowId);
      const status = exists ? 409 : 404;
      apiLog("PUT", `/runs/${flowId}/started-at`, { flowId, status });
      res.status(status).json({ success: false, error: exists ? 'Conflict' : 'Not Found', message: exists
        ? 'started-at is deprecated; coordinated retry-resume advances retry_epoch while preserving the original started_at. No run was changed.'
        : `Flow run "${flowId}" not found` });
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      apiLog("PUT", `/runs/${flowId}/started-at`, { flowId, status: 500, error: msg }, error, res);
      res.status(500).json({ success: false, error: "Internal Server Error", message: msg });
    }
  }));

  /** PUT /:flowId/node-count — update node count */
  router.put("/:flowId/node-count", asyncHandler(async (req: Request, res: Response) => {
    const flowId = String(req.params.flowId);
    const { node_count } = req.body as { node_count?: number };
    apiLog("PUT", `/runs/${flowId}/node-count`, { flowId, node_count });
    if (!flowRunRepo) {
      apiLog("PUT", `/runs/${flowId}/node-count`, { flowId, status: 503, error: "Database not configured" }, undefined, res);
      res.status(503).json({ success: false, error: "Service Unavailable", message: "Database not configured" });
      return;
    }
    try {
      if (node_count === undefined || node_count === null) {
        apiLog("PUT", `/runs/${flowId}/node-count`, { flowId, status: 400, error: "Missing node_count" });
        res.status(400).json({ success: false, error: "Bad Request", message: "Missing required field: node_count" });
        return;
      }

      const row = await flowRunRepo.updateNodeCount(flowId, node_count);
      if (!row) {
        apiLog("PUT", `/runs/${flowId}/node-count`, { flowId, status: 404 });
        res.status(404).json({ success: false, error: "Not Found", message: `Flow run "${flowId}" not found` });
        return;
      }
      apiLog("PUT", `/runs/${flowId}/node-count`, { flowId, status: 200, node_count });
      res.json({ success: true, data: row });
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      apiLog("PUT", `/runs/${flowId}/node-count`, { flowId, status: 500, error: msg }, error, res);
      res.status(500).json({ success: false, error: "Internal Server Error", message: msg });
    }
  }));

  /** PUT /:flowId/result-json — deprecated read-only rejection; completion owns final result. */
  router.put("/:flowId/result-json", asyncHandler(async (req: Request, res: Response) => {
    const flowId = String(req.params.flowId);
    apiLogBody("PUT", `/runs/${flowId}/result-json`, { fields: Object.keys(req.body ?? {}) }, { flowId });
    if (!flowRunRepo) {
      apiLog("PUT", `/runs/${flowId}/result-json`, { flowId, status: 503, error: "Database not configured" }, undefined, res);
      res.status(503).json({ success: false, error: "Service Unavailable", message: "Database not configured" });
      return;
    }
    try {
      const { result_json } = req.body as { result_json?: string };
      if (!result_json || typeof result_json !== "string") {
        apiLog("PUT", `/runs/${flowId}/result-json`, { flowId, status: 400, error: "Missing or invalid result_json" });
        res.status(400).json({ success: false, error: "Bad Request", message: "Missing required field: result_json (JSON string)" });
        return;
      }

      // Parse back to extract nodeId + result for the repo method
      let parsed: Record<string, unknown>;
      try {
        parsed = JSON.parse(result_json);
      } catch {
        apiLog("PUT", `/runs/${flowId}/result-json`, { flowId, status: 400, error: "Invalid result_json JSON" });
        res.status(400).json({ success: false, error: "Bad Request", message: "result_json must be valid JSON" });
        return;
      }

      const { nodeId } = parsed;
      if (!nodeId || typeof nodeId !== "string") {
        apiLog("PUT", `/runs/${flowId}/result-json`, { flowId, status: 400, error: "Missing nodeId in result_json" });
        res.status(400).json({ success: false, error: "Bad Request", message: "result_json must contain a nodeId field" });
        return;
      }

      const exists = await flowRunRepo.findStatusByFlowId(flowId);
      const status = exists ? 409 : 404;
      apiLog("PUT", `/runs/${flowId}/result-json`, { flowId, status });
      res.status(status).json({ success: false, error: exists ? 'Conflict' : 'Not Found', message: exists
        ? 'result-json is deprecated; use fenced completion for the final result. No run was changed.'
        : `Flow run "${flowId}" not found` });
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      apiLog("PUT", `/runs/${flowId}/result-json`, { flowId, status: 500, error: msg }, error, res);
      res.status(500).json({ success: false, error: "Internal Server Error", message: msg });
    }
  }));

  /** PUT /:flowId/retry-failed — deprecated, read-only rejection; retry-resume owns generation admission. */
  router.put("/:flowId/retry-failed", asyncHandler(async (req: Request, res: Response) => {
    const flowId = String(req.params.flowId);
    apiLog("PUT", `/runs/${flowId}/retry-failed`, { flowId });
    if (!flowRunRepo) {
      apiLog("PUT", `/runs/${flowId}/retry-failed`, { flowId, status: 503, error: "Database not configured" }, undefined, res);
      res.status(503).json({ success: false, error: "Service Unavailable", message: "Database not configured" });
      return;
    }
    try {
      const result = await flowRunRepo.resetFailedForRetry(flowId, tx =>
        nodeExecRepo ? nodeExecRepo.resetFailedByFlowId(flowId, tx) : Promise.resolve(0));
      if (result.status === 'not_found') {
        apiLog("PUT", `/runs/${flowId}/retry-failed`, { flowId, status: 404 });
        res.status(404).json({ success: false, error: "Not Found", message: `Flow run "${flowId}" not found` });
        return;
      }
      apiLog("PUT", `/runs/${flowId}/retry-failed`, { flowId, status: 409 });
      res.status(409).json({ success: false, error: "Conflict", message: "retry-failed is deprecated; use coordinated retry-resume with retry_epoch captured from the original attempt plus one. No run or node was changed." });
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      apiLog("PUT", `/runs/${flowId}/retry-failed`, { flowId, status: 500, error: msg }, error, res);
      res.status(500).json({ success: false, error: "Internal Server Error", message: msg });
    }
  }));

  /** PUT /:flowId/retry-resume — complete a locally journaled retry without changing node history or started_at. */
  router.put("/:flowId/retry-resume", asyncHandler(async (req: Request, res: Response) => {
    if (hasAuditedRetryEnvelope(req.body)) { res.status(400).json({ success: false, code: "invalid_request" }); return; }
    const flowId = String(req.params.flowId);
    if (!flowRunRepo) {
      res.status(503).json({ success: false, error: "Service Unavailable", message: "Database not configured" });
      return;
    }
    try {
      if (req.body != null && Object.hasOwn(req.body, 'recovery')) {
        res.status(400).json({ success: false, error: 'Bad Request', message: 'Recovery requires its dedicated admission endpoint' });
        return;
      }
      const retryEpoch = (req.body as { retry_epoch?: unknown })?.retry_epoch;
      if (!Number.isSafeInteger(retryEpoch) || (retryEpoch as number) < 1) {
        res.status(400).json({ success: false, error: "Bad Request", message: "retry_epoch must be a positive safe integer" });
        return;
      }
      const stateJson = (req.body as { state_json?: unknown })?.state_json;
      if (stateJson !== undefined && typeof stateJson !== 'string') {
        res.status(400).json({ success: false, error: 'Bad Request', message: 'state_json must be a checkpoint JSON object string' });
        return;
      }
      const outcome = typeof stateJson !== 'string'
        ? await flowRunRepo.resumeForRetry(flowId, retryEpoch as number)
        : await flowRunRepo.resumeForRetry(flowId, retryEpoch as number, stateJson);
      if (outcome === 'not_found') {
        res.status(404).json({ success: false, error: "Not Found", message: `Flow run "${flowId}" not found` });
        return;
      }
      if (outcome === 'conflict') {
        res.status(409).json({ success: false, error: "Conflict", message: `Flow run "${flowId}" is no longer retryable` });
        return;
      }
      res.json({ success: true });
    } catch (error) {
      if (error instanceof RetryCheckpointInvalid) {
        res.status(400).json({ success: false, error: 'Bad Request', message: error.message });
        return;
      }
      const message = error instanceof Error ? error.message : String(error);
      console.error("[internal/runs] request failed:", captureApiError(res, error));
      res.status(500).json({ success: false, error: "Internal Server Error", message });
    }
  }));

  /** PUT /:flowId/state — mirror the engine's TaskFlow stateJson (boundary writes) */
  router.put("/:flowId/state", asyncHandler(async (req: Request, res: Response) => {
    const flowId = String(req.params.flowId);
    apiLogBody("PUT", `/runs/${flowId}/state`, { fields: Object.keys(req.body ?? {}) }, { flowId });
    if (!flowRunRepo) {
      apiLog("PUT", `/runs/${flowId}/state`, { flowId, status: 503, error: "Database not configured" }, undefined, res);
      res.status(503).json({ success: false, error: "Service Unavailable", message: "Database not configured" });
      return;
    }
    try {
      const { state_json, retry_epoch } = req.body as { state_json?: string; retry_epoch?: number };
      if (!state_json || typeof state_json !== "string"
        || (retry_epoch !== undefined && (!Number.isSafeInteger(retry_epoch) || retry_epoch < 0))) {
        apiLog("PUT", `/runs/${flowId}/state`, { flowId, status: 400, error: "Missing or invalid state_json" });
        res.status(400).json({ success: false, error: "Bad Request", message: "state_json must be a JSON string and retry_epoch must be a nonnegative safe integer" });
        return;
      }
      try {
        JSON.parse(state_json);
      } catch {
        apiLog("PUT", `/runs/${flowId}/state`, { flowId, status: 400, error: "Invalid state_json JSON" });
        res.status(400).json({ success: false, error: "Bad Request", message: "state_json must be valid JSON" });
        return;
      }

      const ok = await flowRunRepo.updateStateJson(flowId, state_json, retry_epoch);
      if (!ok) {
        const exists = await flowRunRepo.findStatusByFlowId(flowId);
        const status = exists ? 409 : 404;
        apiLog("PUT", `/runs/${flowId}/state`, { flowId, status });
        res.status(status).json({ success: false, error: exists ? 'Conflict' : 'Not Found', message: exists ? 'State mirror conflicts with the saved generation or settlement' : `Flow run "${flowId}" not found` });
        return;
      }
      apiLog("PUT", `/runs/${flowId}/state`, { flowId, status: 200, bytes: state_json.length });
      res.json({ success: true });
    } catch (error) {
      if (error instanceof FanoutStorageError) {
        console[error.statusCode >= 500 ? "error" : "warn"]("[internal-runs] state persistence failed:", error.statusCode >= 500 ? captureApiError(res, error) : errorStack(error));
        res.status(error.statusCode).json({ success: false, error: "Conflict", message: error.message });
        return;
      }
      const msg = error instanceof Error ? error.message : String(error);
      apiLog("PUT", `/runs/${flowId}/state`, { flowId, status: 500, error: msg }, error, res);
      res.status(500).json({ success: false, error: "Internal Server Error", message: msg });
    }
  }));

  /** GET /:flowId/state — read back the mirrored TaskFlow stateJson (null when not mirrored yet) */
  router.get("/:flowId/state", asyncHandler(async (req: Request, res: Response) => {
    const flowId = String(req.params.flowId);
    apiLog("READ", `/runs/${flowId}/state`, { flowId });
    if (!flowRunRepo) {
      apiLog("READ", `/runs/${flowId}/state`, { flowId, status: 503, error: "Database not configured" }, undefined, res);
      res.status(503).json({ success: false, error: "Service Unavailable", message: "Database not configured" });
      return;
    }
    try {
      const run = await flowRunRepo.findByFlowId(flowId);
      if (!run) {
        apiLog("READ", `/runs/${flowId}/state`, { flowId, status: 404 });
        res.status(404).json({ success: false, error: "Not Found", message: `Flow run "${flowId}" not found` });
        return;
      }
      const stateJson = await flowRunRepo.getStateJson(flowId);
      apiLog("READ", `/runs/${flowId}/state`, { flowId, status: 200, hasState: stateJson !== null });
      res.json({ success: true, data: { state_json: stateJson } });
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      apiLog("READ", `/runs/${flowId}/state`, { flowId, status: 500, error: msg }, error, res);
      res.status(500).json({ success: false, error: "Internal Server Error", message: msg });
    }
  }));

  /** GET /:flowId — find by flow id */
  router.get("/:flowId", asyncHandler(async (req: Request, res: Response) => {
    const flowId = String(req.params.flowId);
    apiLog("READ", `/runs/${flowId}`, { flowId });
    if (!flowRunRepo) {
      apiLog("READ", `/runs/${flowId}`, { flowId, status: 503, error: "Database not configured" }, undefined, res);
      res.status(503).json({ success: false, error: "Service Unavailable", message: "Database not configured" });
      return;
    }
    try {
      const row = await flowRunRepo.findFullByFlowId(String(flowId));
      if (!row) {
        apiLog("READ", `/runs/${flowId}`, { flowId, status: 404 });
        res.status(404).json({ success: false, error: "Not Found", message: `Flow run "${flowId}" not found` });
        return;
      }
      apiLog("READ", `/runs/${flowId}`, { flowId, status: 200, workflowId: row.workflow_id, runStatus: row.status });
      res.json({ success: true, data: row });
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      apiLog("READ", `/runs/${flowId}`, { flowId, status: 500, error: msg }, error, res);
      res.status(500).json({ success: false, error: "Internal Server Error", message: msg });
    }
  }));

  /** GET / — list runs */
  router.get("/", asyncHandler(async (req: Request, res: Response) => {
    const status = req.query.status as string | undefined;
    const workflowId = req.query.workflowId as string | undefined;
    const limit = Math.min(parseInt(req.query.limit as string, 10) || 50, 200);
    const offset = parseInt(req.query.offset as string, 10) || 0;
    apiLog("READ", "/runs", { status, workflowId, limit, offset });

    // Retire global running discovery used by legacy timeout pollers. By-ID
    // reads and other list queries remain available; this is not an ownership gate.
    if (typeof status === "string" && status.trim().toLowerCase() === "running") {
      apiLog("READ", "/runs", { status: 200, shortcut: "legacy-running-list-disabled", count: 0 });
      res.json({ success: true, data: [], total: 0, limit, offset });
      return;
    }

    // When flow control is disabled, short-circuit flow-control-related queries:
    // - status=blocked: "blocked" is a pure flow-control status (set when flow is
    //   queued/blocked by the dispatcher), so it cannot exist when flow control is off.
    // - status=waiting with high limit (>5): flow-control dispatcher queries
    //   waiting flows with limit=50 (findOrphanedWaitingFlows), while L1 intent
    //   fallback uses limit=1 for user approval/rejection — that must keep working.
    if (flowControlConfig?.enabled === false) {
      if (status === "blocked") {
        apiLog("READ", "/runs", { status: 200, shortcut: "flow-control-disabled", filterStatus: "blocked", count: 0 });
        res.json({ success: true, data: [], total: 0, limit, offset });
        return;
      }
      if (status === "waiting" && limit > 5) {
        apiLog("READ", "/runs", { status: 200, shortcut: "flow-control-disabled", filterStatus: "waiting", limit });
        res.json({ success: true, data: [], total: 0, limit, offset });
        return;
      }
    }

    if (!flowRunRepo) {
      apiLog("READ", "/runs", { status: 503, error: "Database not configured" }, undefined, res);
      res.status(503).json({ success: false, error: "Service Unavailable", message: "Database not configured" });
      return;
    }
    try {
      const rows = await flowRunRepo.findRuns({ status, workflowId, limit, offset });
      apiLog("READ", "/runs", { status: 200, count: rows.length, filterStatus: status, filterWorkflowId: workflowId });
      res.json({ success: true, data: rows, total: rows.length, limit, offset });
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      apiLog("READ", "/runs", { status: 500, error: msg }, error, res);
      res.status(500).json({ success: false, error: "Internal Server Error", message: msg });
    }
  }));

  return router;
}
