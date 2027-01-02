import { Router, type Request, type Response } from "express";
import { captureApiError } from "./error-log-format.js";
import { asyncHandler } from "@avernet/clawweb-shared/server/middleware/async-handler";
import type { BotWorkflowPermissionRepository } from "@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository";
import { requireWorkflowAccess } from "@avernet/clawweb-shared/server/services/workflow-access";
import {
  guardianRsiEpisodeCollectionHash,
  GuardianRsiRepository,
} from "../repositories/guardian-rsi-repository.js";
import { buildGuardianRsiExperimentView } from "../services/guardian-rsi-experiment-view.js";
import {
  buildGuardianRsiEvidencePackage,
  renderGuardianRsiEvidenceCsv,
} from "../services/guardian-rsi-evidence-export.js";
import type { GuardianExperimentExportFormat } from "../contracts/guardian-rsi-experiment.js";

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

const MAX_EXPERIMENT_EPISODES = 200;

type ExperimentLoad = {
  view: ReturnType<typeof buildGuardianRsiExperimentView>;
  episodes: Awaited<ReturnType<GuardianRsiRepository["listRepairEpisodes"]>>["rows"];
};

async function loadExperiment(
  repo: GuardianRsiRepository | null,
  req: Request,
  res: Response,
  workflowId: string | null,
  botPermRepo: BotWorkflowPermissionRepository | null,
): Promise<ExperimentLoad | null> {
  if (!repo) {
    res.status(503).json({ error: "Service Unavailable", message: "Guardian RSI repository not configured" });
    return null;
  }
  if (!await requireReadAccess(req, res, botPermRepo, workflowId)) return null;
  const fromMs = parseNonNegativeInteger(req.query.fromMs);
  const toMs = parseNonNegativeInteger(req.query.toMs);
  if (fromMs === null || toMs === null) {
    res.status(400).json({ error: "Bad Request", message: "fromMs and toMs must be non-negative integers" });
    return null;
  }
  try {
    const query = { workflowId, ...(fromMs === undefined ? {} : { fromMs }), ...(toMs === undefined ? {} : { toMs }) };
    const snapshot = await repo.getRepairEpisodeExperimentSnapshot({ ...query, limit: MAX_EXPERIMENT_EPISODES, offset: 0 });
    if (snapshot.invalidRows > 0) {
      console.error("[guardian-rsi-experiment] malformed evidence rows:", { invalidRows: snapshot.invalidRows, scope: workflowId });
      res.status(409).json({
        error: "Conflict",
        message: "Guardian RSI evidence contains malformed historical rows; repair the evidence scope and retry",
      });
      return null;
    }
    if (snapshot.total > MAX_EXPERIMENT_EPISODES) {
      res.status(413).json({
        error: "Payload Too Large",
        message: `Guardian RSI evidence scope contains more than ${MAX_EXPERIMENT_EPISODES} episodes; narrow the time range to at most ${MAX_EXPERIMENT_EPISODES} episodes`,
      });
      return null;
    }
    const expectedVersion = `guardian-rsi-episode-snapshot/v1:${snapshot.collectionHash}`;
    const rowsHash = guardianRsiEpisodeCollectionHash(snapshot.rows);
    if (snapshot.total !== snapshot.rows.length
      || snapshot.stats.total !== snapshot.total
      || rowsHash !== snapshot.collectionHash
      || snapshot.snapshotVersion !== expectedVersion) {
      res.status(409).json({
        error: "Conflict",
        message: "Guardian RSI evidence changed while the bounded snapshot was being read; retry the request",
      });
      return null;
    }
    const view = buildGuardianRsiExperimentView({
      stats: snapshot.stats,
      episodes: snapshot.rows,
      workflowId,
      fromMs,
      toMs,
      detailPath: episode => detailPath(workflowId, episode.episodeId),
      truncated: false,
    });
    return { view, episodes: snapshot.rows };
  } catch (error) {
    console.error("[guardian-rsi-experiment] load failed:", captureApiError(res, error));
    res.status(500).json({ error: "Internal Server Error", message: "Internal error" });
    return null;
  }
}

async function experiment(
  repo: GuardianRsiRepository | null,
  req: Request,
  res: Response,
  workflowId: string | null,
  botPermRepo: BotWorkflowPermissionRepository | null,
): Promise<void> {
  const loaded = await loadExperiment(repo, req, res, workflowId, botPermRepo);
  if (loaded) res.json({ experiment: loaded.view });
}

function exportFormat(value: unknown): GuardianExperimentExportFormat | null {
  return value === undefined || value === "json" ? "json"
    : value === "csv" || value === "manifest" || value === "config" ? value
      : null;
}

async function exportExperiment(
  repo: GuardianRsiRepository | null,
  req: Request,
  res: Response,
  workflowId: string | null,
  botPermRepo: BotWorkflowPermissionRepository | null,
): Promise<void> {
  const format = exportFormat(req.query.format);
  if (!format) {
    res.status(400).json({ error: "Bad Request", message: "format must be json, csv, manifest, or config" });
    return;
  }
  const loaded = await loadExperiment(repo, req, res, workflowId, botPermRepo);
  if (!loaded) return;
  const pkg = buildGuardianRsiEvidencePackage({
    view: loaded.view,
    episodes: loaded.episodes,
    detailPath: episode => detailPath(workflowId, episode.episodeId),
  });
  if (format === "csv") {
    res.setHeader("Content-Type", "text/csv; charset=utf-8");
    res.setHeader("Content-Disposition", 'attachment; filename="guardian-rsi-experiment.csv"');
    res.send(renderGuardianRsiEvidenceCsv(pkg));
    return;
  }
  const body = format === "manifest" ? pkg.artifactManifest : format === "config" ? pkg.experimentConfig : pkg;
  res.setHeader("Content-Type", "application/json; charset=utf-8");
  res.setHeader("Content-Disposition", `attachment; filename="guardian-rsi-experiment-${format}.json"`);
  res.send(JSON.stringify(body));
}

export function createGuardianRsiExperimentRouter(
  repo: GuardianRsiRepository | null,
  botPermRepo: BotWorkflowPermissionRepository | null = null,
): Router {
  const router = Router();
  router.get("/guardian-rsi/experiments/export", asyncHandler(async (req, res) => {
    await exportExperiment(repo, req, res, null, botPermRepo);
  }));
  router.get("/guardian-rsi/experiments", asyncHandler(async (req, res) => {
    await experiment(repo, req, res, null, botPermRepo);
  }));
  router.get("/:workflowId/guardian-rsi/experiments/export", asyncHandler(async (req, res) => {
    await exportExperiment(repo, req, res, String(req.params.workflowId), botPermRepo);
  }));
  router.get("/:workflowId/guardian-rsi/experiments", asyncHandler(async (req, res) => {
    await experiment(repo, req, res, String(req.params.workflowId), botPermRepo);
  }));
  return router;
}
