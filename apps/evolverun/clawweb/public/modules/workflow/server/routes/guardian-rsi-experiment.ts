import { Router, type Request, type Response } from "express";
import { asyncHandler } from "@avernet/clawweb-shared/server/middleware/async-handler";
import type { BotWorkflowPermissionRepository } from "@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository";
import { requireWorkflowAccess } from "@avernet/clawweb-shared/server/services/workflow-access";
import { GuardianRsiRepository } from "../repositories/guardian-rsi-repository.js";
import { buildGuardianRsiExperimentView } from "../services/guardian-rsi-experiment-view.js";

function textOrNull(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  return trimmed ? trimmed : null;
}

function parseNonNegativeInteger(value: unknown): number | undefined | null {
  if (value === undefined) return undefined;
  const parsed = Number(value);
  return Number.isSafeInteger(parsed) && parsed >= 0 ? parsed : null;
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

function detailPath(workflowId: string | null, episodeId: string): string {
  const encodedEpisodeId = encodeURIComponent(episodeId);
  return workflowId
    ? `/api/workflows/${encodeURIComponent(workflowId)}/guardian-rsi/episodes/${encodedEpisodeId}`
    : `/api/workflows/guardian-rsi/episodes/${encodedEpisodeId}?scope=all`;
}

async function experiment(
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
  if (!await requireReadAccess(req, res, botPermRepo, workflowId)) return;
  const fromMs = parseNonNegativeInteger(req.query.fromMs);
  const toMs = parseNonNegativeInteger(req.query.toMs);
  if (fromMs === null || toMs === null) {
    res.status(400).json({ error: "Bad Request", message: "fromMs and toMs must be non-negative integers" });
    return;
  }
  try {
    const query = { workflowId, ...(fromMs === undefined ? {} : { fromMs }), ...(toMs === undefined ? {} : { toMs }) };
    const [stats, listed] = await Promise.all([
      repo.getRepairEpisodeStats(query),
      repo.listRepairEpisodes({ ...query, limit: 200, offset: 0 }),
    ]);
    const view = buildGuardianRsiExperimentView({
      stats,
      episodes: listed.rows,
      workflowId,
      fromMs,
      toMs,
      detailPath: episode => detailPath(workflowId, episode.episodeId),
      truncated: listed.total > listed.rows.length,
    });
    res.json({ experiment: view });
  } catch (error) {
    res.status(500).json({ error: "Internal Server Error", message: error instanceof Error ? error.message : String(error) });
  }
}

export function createGuardianRsiExperimentRouter(
  repo: GuardianRsiRepository | null,
  botPermRepo: BotWorkflowPermissionRepository | null = null,
): Router {
  const router = Router();
  router.get("/guardian-rsi/experiments", asyncHandler(async (req, res) => {
    await experiment(repo, req, res, null, botPermRepo);
  }));
  router.get("/:workflowId/guardian-rsi/experiments", asyncHandler(async (req, res) => {
    await experiment(repo, req, res, String(req.params.workflowId), botPermRepo);
  }));
  return router;
}
