import { Router, type Request, type Response } from "express";
import type { BotWorkflowPermissionRepository } from "@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository";
import { asyncHandler } from "@avernet/clawweb-shared/server/middleware/async-handler";
import { requireWorkflowAccess, resolveWorkflowActorId } from "@avernet/clawweb-shared/server/services/workflow-access";
import {
  boundedCompressionLimit,
  CompressionRepository,
} from "../repositories/compression-repository.js";

type CompressionRouterOptions = {
  permissionRepo?: BotWorkflowPermissionRepository | null;
  resolveWorkflowId?: (flowId: string) => Promise<string | null>;
};

function parseOffset(value: unknown): number {
  const parsed = Number(value);
  if (!Number.isFinite(parsed) || parsed < 0) return 0;
  return Math.min(Math.floor(parsed), 100_000);
}

function parseTimeMs(value: unknown): number | undefined {
  if (value == null || value === "") return undefined;
  if (Array.isArray(value)) return undefined;
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return undefined;
  return parsed < 1e12 ? parsed * 1000 : parsed;
}

function hasTimeValue(value: unknown): boolean {
  return value != null && value !== "";
}

function invalidTimeRange(res: Response): void {
  res.status(400).json({
    error: "Bad Request",
    message: "from/to 必须是 Unix 秒或毫秒时间戳，且 to 不能早于 from",
  });
}

async function resolveAllowedBotOrigins(
  req: Request,
  workflowId: string,
  permissionRepo: NonNullable<CompressionRouterOptions["permissionRepo"]>,
): Promise<string[] | "deny" | undefined> {
  if (req.isAdmin) return undefined;
  const actor = resolveWorkflowActorId(req);
  if (!actor) return "deny";
  const scope = await permissionRepo.resolveRunViewScope(workflowId, actor);
  if (scope === "all") return undefined;
  if (scope === "deny") return "deny";
  return scope.bots
    .map(({ botId, ownerId }) => `${botId}:${ownerId}`)
    .filter(Boolean);
}

function unavailable(res: Response): void {
  res.status(503).json({ error: "Service Unavailable", message: "Database not configured" });
}

function forbiddenGlobalOverview(res: Response): void {
  res.status(403).json({
    error: "Forbidden",
    code: "FORBIDDEN",
    message: "只有管理员可以查看全局上下文压缩指标；请指定有权限的 workflowId",
  });
}

export function createCompressionRouter(
  repository: CompressionRepository | null,
  options: CompressionRouterOptions = {},
): Router {
  const router = Router();

  router.get(
    "/runs/:flowId/compression",
    asyncHandler(async (req: Request, res: Response) => {
      if (!repository) {
        unavailable(res);
        return;
      }
      const flowId = String(req.params.flowId ?? "").trim();
      if (!flowId) {
        res.status(400).json({ error: "Bad Request", message: "flowId is required" });
        return;
      }

      if (!req.isAdmin && options.permissionRepo) {
        if (!options.resolveWorkflowId) {
          res.status(503).json({ error: "Service Unavailable", message: "Workflow access scope is not configured" });
          return;
        }
        const workflowId = await options.resolveWorkflowId(flowId);
        if (!workflowId) {
          res.status(404).json({ error: "Not Found", message: "Flow not found" });
          return;
        }
        if (!await requireWorkflowAccess(req, res, options.permissionRepo, workflowId, "view")) return;
        const allowedBotOrigins = await resolveAllowedBotOrigins(req, workflowId, options.permissionRepo);
        if (allowedBotOrigins === "deny") {
          res.status(403).json({ error: "Forbidden", code: "FORBIDDEN", message: "No bot run view permission for this workflow" });
          return;
        }
        const result = await repository.listByFlowId(flowId, {
          limit: boundedCompressionLimit(req.query.limit),
          offset: parseOffset(req.query.offset),
          allowedBotOrigins,
        });
        res.json({ flowId, ...result });
        return;
      }

      const result = await repository.listByFlowId(flowId, {
        limit: boundedCompressionLimit(req.query.limit),
        offset: parseOffset(req.query.offset),
      });
      res.json({ flowId, ...result });
    }),
  );

  const overviewHandler = asyncHandler(async (req: Request, res: Response) => {
    const workflowId = typeof req.query.workflowId === "string" ? req.query.workflowId.trim() : "";
    if (!req.isAdmin && !workflowId) {
      forbiddenGlobalOverview(res);
      return;
    }
    if (!repository) {
      unavailable(res);
      return;
    }
    const fromMs = parseTimeMs(req.query.from);
    const toMs = parseTimeMs(req.query.to);
    if ((hasTimeValue(req.query.from) && fromMs === undefined)
      || (hasTimeValue(req.query.to) && toMs === undefined)
      || (fromMs !== undefined && toMs !== undefined && toMs < fromMs)) {
      invalidTimeRange(res);
      return;
    }

    let allowedBotOrigins: string[] | undefined;
    if (!req.isAdmin && workflowId && options.permissionRepo) {
      if (!await requireWorkflowAccess(req, res, options.permissionRepo, workflowId, "view")) return;
      const scope = await resolveAllowedBotOrigins(req, workflowId, options.permissionRepo);
      if (scope === "deny") {
        res.status(403).json({ error: "Forbidden", code: "FORBIDDEN", message: "No bot run view permission for this workflow" });
        return;
      }
      allowedBotOrigins = scope;
    }

    const result = await repository.listOverview({
      limit: boundedCompressionLimit(req.query.limit),
      offset: parseOffset(req.query.offset),
      workflowId: workflowId || undefined,
      fromMs,
      toMs,
      allowedBotOrigins,
    });
    res.json(result);
  });

  router.get("/compression/overview", overviewHandler);
  // Compatibility alias used by the existing dashboard client.
  router.get("/compression/experiments", overviewHandler);

  return router;
}
