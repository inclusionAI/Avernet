import { Router, type Request, type Response, type RequestHandler } from "express";
import { resolveSignatureConfig, type IDatabase } from "@avernet/clawweb-shared/server/db";
import { asyncHandler } from "@avernet/clawweb-shared/server/middleware/async-handler";
import { createRequiredInternalEngineSignature } from "@avernet/clawweb-shared/server/middleware/internal-engine-signature";
import type { BotWorkflowPermissionRepository } from "@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository";
import { requireWorkflowAccess } from "@avernet/clawweb-shared/server/services/workflow-access";
import { captureApiError } from "./error-log-format.js";
import {
  GuardianRepairEpisodeConflictError,
  GuardianRsiRepository,
} from "../repositories/guardian-rsi-repository.js";
import type { GuardianRepairEpisodeListItem } from "../contracts/guardian-rsi.js";

export type { GuardianRepairEpisodeListItem };
import type {
  GuardianRepairEpisode,
  GuardianRepairEpisodeEvidence,
  GuardianRepairEpisodePhase,
  GuardianRepairEpisodeResolution,
  GuardianRepairEpisodeScope,
  GuardianRepairEpisodeExperimentArm,
} from "../contracts/guardian-rsi.js";
import {
  GUARDIAN_RSI_DIGEST_LENGTH,
  GUARDIAN_RSI_ERROR_CLASS_MAX_LENGTH,
  GUARDIAN_RSI_FAILURE_REASON_MAX_LENGTH,
  isValidGuardianRepairEpisode,
  GUARDIAN_RSI_EVIDENCE_IDENTIFIER_MAX_LENGTH,
  GUARDIAN_RSI_IDENTIFIER_MAX_LENGTH,
  GUARDIAN_RSI_EVIDENCE_IDENTIFIER_PATTERN,
  GUARDIAN_RSI_DIGEST_PATTERN,
} from "../contracts/guardian-rsi.js";

const phases = new Set<GuardianRepairEpisodePhase>(["proposed", "settled"]);
const resolutions = new Set<GuardianRepairEpisodeResolution>(["rescued", "failed", "not-applied", "analysis-degraded"]);
const scopes = new Set<GuardianRepairEpisodeScope>(["attempt", "run", "workflow"]);
const failureModes = new Set(["timeout", "tool-not-found", "output-contract", "param-type-mismatch", "prompt-ambiguity", "other"]);
const actions = new Set([
  "patch-prompt", "adjust-params", "adjust-timeout", "skip-retry", "retry-as-is", "retry",
  "retry_with_backoff", "switch_preapproved_tool", "skip_optional_node", "replan_remaining_graph",
]);
const analysisStatuses = new Set(["succeeded", "failed", "timed-out", "cancelled", "invalid-response"]);
const experimentArms = new Set<GuardianRepairEpisodeExperimentArm>(["baseline", "candidate", "holdout"]);
const MAX_EVIDENCE_REF_LENGTH = 512;
const MAX_EVIDENCE_REFS = 16;
const INTERNAL_ERROR_MESSAGE = "Internal error";

function sendInternalError(res: Response, operation: string, error: unknown): void {
  console.error(`[guardian-rsi] ${operation} failed:`, captureApiError(res, error));
  res.status(500).json({ error: "Internal Server Error", message: INTERNAL_ERROR_MESSAGE });
}

function textOrNull(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  return trimmed ? trimmed : null;
}

function positiveInt(value: unknown, fallback: number, max: number): number {
  const n = Number(value);
  if (!Number.isFinite(n) || n <= 0) return fallback;
  return Math.min(Math.floor(n), max);
}

function parseNonNegativeInteger(value: unknown): number | undefined | null {
  if (value === undefined) return undefined;
  const parsed = Number(value);
  return Number.isSafeInteger(parsed) && parsed >= 0 ? parsed : null;
}

function repairPayloadValue(body: Record<string, unknown>, camel: string, snake: string): unknown {
  return body[camel] ?? body[snake];
}

export function parseGuardianRepairEpisodePayload(value: unknown): { episode?: GuardianRepairEpisode; error?: string } {
  if (!value || typeof value !== "object" || Array.isArray(value)) return { error: "request body must be an object" };
  const body = value as Record<string, unknown>;
  const requiredText = (camel: string, snake: string, max: number): string | null => {
    const text = textOrNull(repairPayloadValue(body, camel, snake));
    return text && text.length <= max ? text : null;
  };
  const optionalText = (camel: string, snake: string, max: number): string | null | undefined => {
    const raw = repairPayloadValue(body, camel, snake);
    if (raw === undefined || raw === null || raw === "") return null;
    return typeof raw === "string" && raw.trim() && raw.trim().length <= max ? raw.trim() : undefined;
  };

  const phase = requiredText("phase", "phase", 16) as GuardianRepairEpisodePhase | null;
  const resolution = requiredText("resolution", "resolution", 32) as GuardianRepairEpisodeResolution | null;
  const scope = requiredText("scope", "scope", 16) as GuardianRepairEpisodeScope | null;
  if (!phase || !phases.has(phase)) return { error: "invalid phase" };
  if (!resolution || !resolutions.has(resolution)) return { error: "invalid resolution" };
  if (!scope || !scopes.has(scope)) return { error: "invalid scope" };

  const stringFields: Array<[string, string, number, string]> = [
    ["episodeId", "episode_id", 64, "episodeId"],
    ["flowId", "flow_id", 255, "flowId"],
    ["workflowId", "workflow_id", GUARDIAN_RSI_IDENTIFIER_MAX_LENGTH, "workflowId"],
    ["nodeId", "node_id", GUARDIAN_RSI_IDENTIFIER_MAX_LENGTH, "nodeId"],
    ["executorType", "executor_type", 128, "executorType"],
    ["failureSignature", "failure_signature", 512, "failureSignature"],
    ["observedFailureMode", "observed_failure_mode", 255, "observedFailureMode"],
    ["action", "action", 128, "action"],
  ];
  const fields: Record<string, string> = {};
  for (const [camel, snake, max, output] of stringFields) {
    const text = requiredText(camel, snake, max);
    if (!text) return { error: `${output} is required` };
    fields[output] = text;
  }
  if (!/^[^\s\u0000-\u001f]{1,64}$/.test(fields.episodeId)) return { error: "invalid episodeId" };
  if (!failureModes.has(fields.observedFailureMode)) return { error: "invalid observedFailureMode" };
  if (!actions.has(fields.action)) return { error: "invalid action" };
  if (body.source !== "clawmind-guardian") return { error: "source must be clawmind-guardian" };

  const optionalFields: Array<[string, string, number, string]> = [
    ["runId", "run_id", 255, "runId"],
    ["proposedFailureReason", "proposed_failure_reason", GUARDIAN_RSI_FAILURE_REASON_MAX_LENGTH, "proposedFailureReason"],
    ["lessonIdHit", "lesson_id_hit", 64, "lessonIdHit"],
    ["analysisStatus", "analysis_status", 128, "analysisStatus"],
  ];
  const optional: Record<string, string | null> = {};
  for (const [camel, snake, max, output] of optionalFields) {
    const raw = repairPayloadValue(body, camel, snake);
    const text = optionalText(camel, snake, max);
    if (raw !== undefined && raw !== null && text === undefined) return { error: `invalid ${output}` };
    optional[output] = text ?? null;
  }
  if (optional.analysisStatus !== null && !analysisStatuses.has(optional.analysisStatus)) {
    return { error: "invalid analysisStatus" };
  }

  const integerField = (camel: string, snake: string, min: number): number | null => {
    const raw = repairPayloadValue(body, camel, snake);
    return typeof raw === "number" && Number.isSafeInteger(raw) && raw >= min ? raw : null;
  };
  const attempt = integerField("attempt", "attempt", 1);
  const maxAttempts = integerField("maxAttempts", "max_attempts", 1);
  const createdAt = integerField("createdAt", "created_at", 1);
  const latencyRaw = repairPayloadValue(body, "analysisLatencyMs", "analysis_latency_ms");
  const analysisLatencyMs = latencyRaw === undefined || latencyRaw === null
    ? null
    : typeof latencyRaw === "number" && Number.isSafeInteger(latencyRaw) && latencyRaw >= 0 ? latencyRaw : undefined;
  if (attempt === null || maxAttempts === null || createdAt === null || analysisLatencyMs === undefined || maxAttempts < attempt) {
    return { error: "invalid attempt, maxAttempts, createdAt, or analysisLatencyMs" };
  }

  const applied = repairPayloadValue(body, "applied", "applied");
  const succeeded = repairPayloadValue(body, "succeeded", "succeeded");
  if (typeof applied !== "boolean" || typeof succeeded !== "boolean") return { error: "applied and succeeded must be booleans" };
  if (succeeded && !applied) return { error: "succeeded requires applied" };
  if (phase === "proposed" && (applied || succeeded || !["not-applied", "analysis-degraded"].includes(resolution))) {
    return { error: "proposed episode has invalid state" };
  }
  if (phase === "settled") {
    const validSettledState = resolution === "rescued" ? applied && succeeded
      : resolution === "failed" ? applied && !succeeded
        : !applied && !succeeded;
    if (!validSettledState) return { error: "settled episode has invalid state" };
  }

  let evidence: GuardianRepairEpisodeEvidence | null = null;
  const evidenceRaw = body.evidence;
  if (evidenceRaw !== undefined && evidenceRaw !== null) {
    if (typeof evidenceRaw !== "object" || Array.isArray(evidenceRaw)) return { error: "invalid evidence" };
    const raw = evidenceRaw as Record<string, unknown>;
    if (raw.errorClass !== undefined && typeof raw.errorClass !== "string") return { error: "invalid evidence.errorClass" };
    if (raw.failureReason !== undefined && typeof raw.failureReason !== "string") return { error: "invalid evidence.failureReason" };
    if (raw.rescueAttempt !== undefined && typeof raw.rescueAttempt !== "boolean") return { error: "invalid evidence.rescueAttempt" };
    if (raw.experimentArm !== undefined && (typeof raw.experimentArm !== "string" || !experimentArms.has(raw.experimentArm as GuardianRepairEpisodeExperimentArm))) {
      return { error: "invalid evidence.experimentArm" };
    }
    const parseEvidenceIdentifier = (field: "experimentId" | "mechanismRevisionId"): string | undefined | null => {
      const value = raw[field];
      if (value === undefined) return undefined;
      return typeof value === "string"
        && value.length <= GUARDIAN_RSI_EVIDENCE_IDENTIFIER_MAX_LENGTH
        && GUARDIAN_RSI_EVIDENCE_IDENTIFIER_PATTERN.test(value)
        ? value
        : null;
    };
    const parseEvidenceDigest = (field: "manifestDigest"): string | undefined | null => {
      const value = raw[field];
      if (value === undefined) return undefined;
      return typeof value === "string"
        && value.length === GUARDIAN_RSI_DIGEST_LENGTH
        && GUARDIAN_RSI_DIGEST_PATTERN.test(value)
        ? value
        : null;
    };
    const experimentId = parseEvidenceIdentifier("experimentId");
    const manifestDigest = parseEvidenceDigest("manifestDigest");
    const mechanismRevisionId = parseEvidenceIdentifier("mechanismRevisionId");
    const rawBotId = raw.botId ?? raw.bot_id;
    const botId = rawBotId === undefined
      ? undefined
      : typeof rawBotId === "string" && rawBotId.length <= GUARDIAN_RSI_EVIDENCE_IDENTIFIER_MAX_LENGTH
        && GUARDIAN_RSI_EVIDENCE_IDENTIFIER_PATTERN.test(rawBotId)
        ? rawBotId
        : null;
    if (experimentId === null) return { error: "invalid evidence.experimentId" };
    if (manifestDigest === null) return { error: "invalid evidence.manifestDigest" };
    if (mechanismRevisionId === null) return { error: "invalid evidence.mechanismRevisionId" };
    if (botId === null) return { error: "invalid evidence.botId" };
    const parseRefs = (field: "artifactRefs" | "traceRefs"): string[] | null => {
      const value = raw[field];
      if (value === undefined) return [];
      if (!Array.isArray(value) || value.length > MAX_EVIDENCE_REFS) return null;
      const refs = value.map(item => {
        if (typeof item !== "string") return null;
        const trimmed = item.trim();
        return trimmed && trimmed.length <= MAX_EVIDENCE_REF_LENGTH && !/[\u0000-\u001f\u007f]/.test(trimmed) ? trimmed : null;
      });
      if (refs.some(ref => ref === null)) return null;
      return [...new Set(refs as string[])];
    };
    const artifactRefs = parseRefs("artifactRefs");
    const traceRefs = parseRefs("traceRefs");
    const pairKey = raw.pairKey === undefined
      ? undefined
      : typeof raw.pairKey === "string" && raw.pairKey.trim() && raw.pairKey.trim().length <= MAX_EVIDENCE_REF_LENGTH && !/[\u0000-\u001f\u007f]/.test(raw.pairKey)
        ? raw.pairKey.trim()
        : null;
    if (artifactRefs === null) return { error: "invalid evidence.artifactRefs" };
    if (traceRefs === null) return { error: "invalid evidence.traceRefs" };
    if (pairKey === null) return { error: "invalid evidence.pairKey" };
    evidence = {
      ...(typeof raw.errorClass === "string" ? { errorClass: raw.errorClass.slice(0, GUARDIAN_RSI_ERROR_CLASS_MAX_LENGTH) } : {}),
      ...(typeof raw.failureReason === "string" ? { failureReason: raw.failureReason.slice(0, GUARDIAN_RSI_FAILURE_REASON_MAX_LENGTH) } : {}),
      ...(typeof raw.rescueAttempt === "boolean" ? { rescueAttempt: raw.rescueAttempt } : {}),
      ...(experimentArms.has(raw.experimentArm as GuardianRepairEpisodeExperimentArm) ? { experimentArm: raw.experimentArm as GuardianRepairEpisodeExperimentArm } : {}),
      ...(experimentId !== undefined ? { experimentId } : {}),
      ...(manifestDigest !== undefined ? { manifestDigest } : {}),
      ...(mechanismRevisionId !== undefined ? { mechanismRevisionId } : {}),
      ...(botId !== undefined ? { botId } : {}),
      ...(pairKey ? { pairKey } : {}),
      ...(artifactRefs.length > 0 ? { artifactRefs } : {}),
      ...(traceRefs.length > 0 ? { traceRefs } : {}),
    };
  }

  const episode: GuardianRepairEpisode = {
    episodeId: fields.episodeId,
    phase,
    resolution,
    flowId: fields.flowId,
    workflowId: fields.workflowId,
    runId: optional.runId,
    nodeId: fields.nodeId,
    executorType: fields.executorType,
    attempt,
    maxAttempts,
    failureSignature: fields.failureSignature,
    observedFailureMode: fields.observedFailureMode,
    proposedFailureReason: optional.proposedFailureReason,
    action: fields.action,
    lessonIdHit: optional.lessonIdHit,
    analysisStatus: optional.analysisStatus,
    applied,
    succeeded,
    analysisLatencyMs,
    createdAt,
    source: "clawmind-guardian",
    scope,
    evidence,
  };
  return isValidGuardianRepairEpisode(episode) ? { episode } : { error: "invalid repair episode" };
}

async function recordEpisode(repo: GuardianRsiRepository | null, req: Request, res: Response): Promise<void> {
  if (!repo) {
    res.status(503).json({ error: "Service Unavailable", message: "Guardian RSI repository not configured" });
    return;
  }
  const parsed = parseGuardianRepairEpisodePayload(req.body);
  if (!parsed.episode) {
    res.status(400).json({ error: "Bad Request", message: parsed.error ?? "invalid repair episode" });
    return;
  }
  try {
    const result = await repo.recordRepairEpisode(parsed.episode);
    res.status(result.duplicate ? 200 : 201).json(result);
  } catch (error) {
    if (error instanceof GuardianRepairEpisodeConflictError || (error instanceof Error && error.name === "GuardianRepairEpisodeConflictError")) {
      res.status(409).json({ error: "Conflict", message: "Guardian repair episode conflicts with an existing record" });
      return;
    }
    sendInternalError(res, "record episode", error);
  }
}

export function createGuardianRsiInternalRouter(
  repo: GuardianRsiRepository | null,
  options: { auth?: RequestHandler } = {},
): Router {
  const router = Router();
  router.post(
    "/repair-episodes",
    options.auth ?? createRequiredInternalEngineSignature(resolveSignatureConfig().publicKeyB64),
    asyncHandler(async (req, res) => {
      await recordEpisode(repo, req, res);
    }),
  );
  return router;
}

function parseTimeRange(req: Request, res: Response): { fromMs?: number; toMs?: number } | null {
  const fromMs = parseNonNegativeInteger(req.query.fromMs);
  const toMs = parseNonNegativeInteger(req.query.toMs);
  if (fromMs === null || toMs === null) {
    res.status(400).json({ error: "Bad Request", message: "fromMs and toMs must be non-negative integers" });
    return null;
  }
  return { ...(fromMs === undefined ? {} : { fromMs }), ...(toMs === undefined ? {} : { toMs }) };
}

async function requireReadAccess(
  req: Request,
  res: Response,
  botPermRepo: BotWorkflowPermissionRepository | null,
  workflowId: string | null,
): Promise<boolean> {
  const scope = textOrNull(req.query.scope);
  if (scope && scope !== "all") {
    res.status(400).json({ error: "Bad Request", message: "scope must be all" });
    return false;
  }
  if (workflowId) return requireWorkflowAccess(req, res, botPermRepo, workflowId, "view");
  if (scope !== "all") {
    res.status(400).json({ error: "Bad Request", message: "scope=all is required when workflowId is omitted" });
    return false;
  }
  if (req.isAdmin !== true) {
    res.status(403).json({ error: "Forbidden", message: "管理员权限不足" });
    return false;
  }
  return true;
}

async function listEpisodes(
  repo: GuardianRsiRepository | null,
  req: Request,
  res: Response,
  workflowId: string | null,
  botPermRepo: BotWorkflowPermissionRepository | null,
): Promise<void> {
  if (!repo) {
    res.status(503).json({ error: "Service Unavailable", message: "Guardian RSI repository not configured" });
    return;
  }
  try {
    if (!await requireReadAccess(req, res, botPermRepo, workflowId)) return;
    const range = parseTimeRange(req, res);
    if (!range) return;
    const flowId = textOrNull(req.query.flowId);
    const limit = positiveInt(req.query.limit, 50, 200);
    const offset = Math.max(Number(req.query.offset ?? 0) || 0, 0);
    const result = await repo.listRepairEpisodeListItems({ workflowId, flowId, ...range, limit, offset });
    res.json({ episodes: result.rows, total: result.total, limit, offset });
  } catch (error) {
    sendInternalError(res, "list episodes", error);
  }
}

async function stats(
  repo: GuardianRsiRepository | null,
  req: Request,
  res: Response,
  workflowId: string | null,
  botPermRepo: BotWorkflowPermissionRepository | null,
): Promise<void> {
  if (!repo) {
    res.status(503).json({ error: "Service Unavailable", message: "Guardian RSI repository not configured" });
    return;
  }
  const range = parseTimeRange(req, res);
  if (!range) return;
  try {
    if (!await requireReadAccess(req, res, botPermRepo, workflowId)) return;
    const flowId = textOrNull(req.query.flowId);
    const result = await repo.getRepairEpisodeStats({ workflowId, flowId, ...range });
    res.json({ stats: result, semantics: {
      received: "accepted episodes",
      applied: "repair action reported applied",
      succeeded: "repair action reported succeeded",
      unverified: "applied episode whose phase is not settled",
      rescueRate: "rescued settled episodes / (rescued settled episodes + failed settled episodes)",
      failureSignatureRecurrence: "rescued settled episodes whose exact workflowId + failureSignature appears again at a strictly later createdAt / rescued settled episodes; matching stays within the selected data range",
      lessonPrecision: "succeeded settled episodes with lessonIdHit / settled episodes with lessonIdHit; analysis-degraded and unverified episodes are excluded from the denominator",
      timeToRecovery: "mean createdAt delta between a matched proposed episode and rescued settled episode for the same workflow, flow, node and failure signature",
      timeToRecoveryP50Ms: "linear-interpolated P50 of matched proposal → rescue deltas; null when no pair exists",
      timeToRecoveryP95Ms: "linear-interpolated P95 of matched proposal → rescue deltas; null when no pair exists",
      learningGain: "candidate settled rescue rate minus baseline settled rescue rate; null when either arm has no eligible samples",
      blastRadius: "distinct workflowId, evidence.botId/bot_id, and runId values in the selected episodes; missing identifiers contribute zero",
      fallbackRate: "analysis-degraded episodes / received episodes",
      costPerRescue: "mean analysisLatencyMs for rescued settled episodes with latency; a compute-cost proxy until token billing is available",
    } });
  } catch (error) {
    sendInternalError(res, "stats", error);
  }
}

async function mechanisms(
  repo: GuardianRsiRepository | null,
  req: Request,
  res: Response,
  workflowId: string | null,
  botPermRepo: BotWorkflowPermissionRepository | null,
): Promise<void> {
  if (!repo) {
    res.status(503).json({ error: "Service Unavailable", message: "Guardian RSI repository not configured" });
    return;
  }
  try {
    if (!await requireReadAccess(req, res, botPermRepo, workflowId)) return;
    const rows = await repo.listMechanisms({ workflowId });
    res.json({ mechanisms: rows, semantics: {
      workflowScope: "global mechanisms plus mechanisms explicitly registered for this workflow",
      promotion: "read-only view; promotion remains manual and is not performed by ClawWeb",
    } });
  } catch (error) {
    sendInternalError(res, "mechanisms", error);
  }
}

async function detail(
  repo: GuardianRsiRepository | null,
  req: Request,
  res: Response,
  workflowId: string | null,
  botPermRepo: BotWorkflowPermissionRepository | null,
): Promise<void> {
  if (!repo) {
    res.status(503).json({ error: "Service Unavailable", message: "Guardian RSI repository not configured" });
    return;
  }
  try {
    if (!await requireReadAccess(req, res, botPermRepo, workflowId)) return;
    const episode = await repo.findRepairEpisode(String(req.params.episodeId));
    if (!episode || (workflowId && episode.workflowId !== workflowId)) {
      res.status(404).json({ error: "Not Found", message: "Guardian repair episode not found" });
      return;
    }
    res.json({ episode: {
      episodeId: episode.episodeId,
      workflowId: episode.workflowId,
      nodeId: episode.nodeId,
      resolution: episode.resolution,
      analysisLatencyMs: episode.analysisLatencyMs,
      failureSignature: episode.failureSignature,
    } });
  } catch (error) {
    sendInternalError(res, "detail", error);
  }
}

export function createGuardianRsiRouter(
  repo: GuardianRsiRepository | null,
  botPermRepo: BotWorkflowPermissionRepository | null = null,
): Router {
  const router = Router();
  router.get("/guardian-rsi/mechanisms", asyncHandler(async (req, res) => {
    await mechanisms(repo, req, res, null, botPermRepo);
  }));
  router.get("/guardian-rsi/stats", asyncHandler(async (req, res) => {
    await stats(repo, req, res, null, botPermRepo);
  }));
  router.get("/guardian-rsi/episodes/:episodeId", asyncHandler(async (req, res) => {
    await detail(repo, req, res, null, botPermRepo);
  }));
  router.get("/guardian-rsi/episodes", asyncHandler(async (req, res) => {
    await listEpisodes(repo, req, res, null, botPermRepo);
  }));
  router.get("/:workflowId/guardian-rsi/mechanisms", asyncHandler(async (req, res) => {
    await mechanisms(repo, req, res, String(req.params.workflowId), botPermRepo);
  }));
  router.get("/:workflowId/guardian-rsi/stats", asyncHandler(async (req, res) => {
    await stats(repo, req, res, String(req.params.workflowId), botPermRepo);
  }));
  router.get("/:workflowId/guardian-rsi/episodes/:episodeId", asyncHandler(async (req, res) => {
    await detail(repo, req, res, String(req.params.workflowId), botPermRepo);
  }));
  router.get("/:workflowId/guardian-rsi/episodes", asyncHandler(async (req, res) => {
    await listEpisodes(repo, req, res, String(req.params.workflowId), botPermRepo);
  }));
  return router;
}

export type GuardianRsiDatabase = IDatabase;
