/**
 * Workflow node stats API routes.
 *
 * GET /api/workflows/:workflowId/node-stats — per-node statistics
 * GET /api/workflows/:workflowId/health   — workflow health score
 */
import { Router, type Request, type Response } from "express";
import type { NodeStatsRepository } from "../repositories/node-stats-repository.js";
import type { HealthSnapshotRepository } from "../repositories/health-snapshot-repository.js";
import { asyncHandler } from "@avernet/clawweb-shared/server/middleware/async-handler";

import type { BotWorkflowPermissionRepository } from "@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository";
import { requireWorkflowAccess } from "@avernet/clawweb-shared/server/services/workflow-access";
import type { WorkflowVersionComparisonService } from "../services/workflow-version-comparison-service.js";

/** The standalone host has no trusted browser identity unless its embedding server supplies one. */
type OverviewPrincipal = { actorId: string; isAdmin?: boolean };
export type WorkflowOverviewPrincipalResolver = (request: Request) => Promise<OverviewPrincipal | null>;

function isValidPrincipal(principal: OverviewPrincipal | null): principal is OverviewPrincipal {
  const actor = principal?.actorId;
  return typeof actor === "string" && actor.length > 0 && actor === actor.trim()
    && !/^(?:\*|unknown|anonymous)$/i.test(actor) && !/[\x00-\x1f\x7f]/.test(actor)
    && (principal?.isAdmin === undefined || typeof principal.isAdmin === "boolean");
}

type VerifiedOverviewReads = {
  repository: NodeStatsRepository;
  permissions: Pick<BotWorkflowPermissionRepository, "resolveRunViewScope">;
  resolveVerifiedPrincipal: WorkflowOverviewPrincipalResolver;
};
type OverviewRead = (repo: NodeStatsRepository, workflowId: string, days: number, req: Request, res: Response) => Promise<void>;

function overviewDays(raw: unknown): number | null {
  if (raw === undefined) return 7;
  if (typeof raw !== "string" || !/^\d+$/.test(raw)) return null;
  const days = Number(raw);
  return days > 0 && Number.isSafeInteger(days * 86400) ? days : null;
}

export function createWorkflowNodeStatsRouter(
  // A repository on its own is for hosts that already enforce run access before dispatch.
  nodeStatsRepo: NodeStatsRepository | VerifiedOverviewReads | null,
  healthSnapshotRepo: HealthSnapshotRepository | null,
  versionComparison?: WorkflowVersionComparisonService,
  botPermRepo: BotWorkflowPermissionRepository | null = null,
): Router {
  const router = Router();

  router.get("/:workflowId/version-comparison", asyncHandler(async (req: Request, res: Response) => {
    if (!await requireWorkflowAccess(req, res, botPermRepo, String(req.params.workflowId), 'view')) return;
    if (!versionComparison) { res.status(503).json({ error: "Service Unavailable" }); return; }
    const parse = (name: string) => req.query[name] === undefined ? undefined : /^\d+$/.test(String(req.query[name])) ? Number(req.query[name]) : NaN;
    try {
      res.json({ data: await versionComparison.compare(String(req.params.workflowId), { baseline: parse('baseline'), current: parse('current'), days: parse('days') }) });
    } catch (error) {
      if (error instanceof Error && error.message.startsWith('INVALID_COMPARISON:')) { res.status(400).json({ error: error.message }); return; }
      throw error;
    }
  }));

  // Only the four live aggregates support Bot/Owner scoping. Snapshots and
  // version comparisons are separate contracts and never use this resolver.
  const overview = (read: OverviewRead) => asyncHandler(async (req, res) => {
    const workflowId = String(req.params.workflowId);
    res.set("Cache-Control", "no-store");
    const readAuthorized = (bindRepository: () => NodeStatsRepository) => {
      if (req.method !== "GET") { res.set("Allow", "GET").sendStatus(405); return; }
      const days = overviewDays(req.query.days);
      if (days === null) { res.status(400).json({ error: "days must be a positive whole number" }); return; }
      return read(bindRepository(), workflowId, days, req, res);
    };
    if (!nodeStatsRepo) {
      res.status(503).json({ error: "Service Unavailable", message: "Node stats repository not configured" });
      return;
    }
    if (!("repository" in nodeStatsRepo)) {
      await readAuthorized(() => nodeStatsRepo.forAuthorizedOverview(workflowId));
      return;
    }
    let stage = "principal verification";
    try {
      const principal = await nodeStatsRepo.resolveVerifiedPrincipal(req);
      if (!isValidPrincipal(principal)) {
        res.status(401).json({ error: "Authentication required" });
        return;
      }
      stage = "grant lookup";
      const scope = principal.isAdmin === true ? "all"
        : await nodeStatsRepo.permissions.resolveRunViewScope(workflowId, principal.actorId);
      if (scope === "deny" || (scope !== "all" && scope.bots.length === 0)) {
        res.status(403).json({ error: "Workflow analytics access denied" });
        return;
      }
      stage = "statistics query";
      await readAuthorized(() => nodeStatsRepo.repository.forRunScope(workflowId, scope));
    } catch {
      console.error(`[workflow-overview] ${stage} failed`);
      res.status(503).json({ error: "Workflow read unavailable" });
    }
  });

  router.get("/:workflowId/node-stats", overview(async (repo, id, days, _req, res) => {
    res.json({ data: await repo.getNodeStats(id, days) });
  }));
  router.get("/:workflowId/health", overview(async (repo, id, days, _req, res) => {
    res.json({ data: await repo.getWorkflowHealth(id, days) });
  }));
  router.get("/:workflowId/node-stats/error-breakdown", overview(async (repo, id, days, req, res) => {
    const nodeId = String(req.query.nodeId ?? "");
    if (!nodeId) {
      res.status(400).json({ error: "Bad Request", message: "Missing required parameter: nodeId" });
      return;
    }
    res.json({ data: await repo.getErrorBreakdown(id, nodeId, days) });
  }));
  router.get("/:workflowId/success-trend", overview(async (repo, id, days, _req, res) => {
    res.json({ data: await repo.getSuccessTrend(id, days) });
  }));

  // GET /:workflowId/health-trend?days=7 — historical health score trend
  router.get("/:workflowId/health-trend", asyncHandler(async (req: Request, res: Response) => {
    const days = req.query.days ? parseInt(String(req.query.days), 10) : 7;
    if (!healthSnapshotRepo) {
      res.json({ data: [] });
      return;
    }
    const snapshots = await healthSnapshotRepo.findByWorkflowAndDays(String(req.params.workflowId), days);
    res.json({ data: snapshots });
  }));

  return router;
}