import { Router, type Request, type Response } from "express";
import { asyncHandler } from "@avernet/clawweb-shared/server/middleware/async-handler";
import { isContextCompressionSchemaMissing, type ContextCompressionBenchRepository } from "../repositories/context-compression-bench-repository.js";

function requireBenchViewer(req: Request, res: Response): boolean {
  if (req.isAdmin || req.isBenchAdmin) return true;
  res.status(403).json({ error: "Forbidden", message: "上下文压缩实验仅对平台或评测管理员开放" });
  return false;
}

function numberQuery(value: unknown): number | undefined {
  if (value == null || Array.isArray(value)) return undefined;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : undefined;
}

function timeQuery(value: unknown): number | undefined {
  const parsed = numberQuery(value);
  if (parsed === undefined) return undefined;
  return parsed < 1e12 ? parsed * 1000 : parsed;
}

function textQuery(value: unknown, max = 191): string | undefined {
  if (typeof value !== "string") return undefined;
  const text = value.trim();
  return text && text.length <= max ? text : undefined;
}

async function readWithSchemaFallback<T>(res: Response, operation: () => Promise<T>): Promise<T | undefined> {
  try {
    return await operation();
  } catch (error) {
    if (!isContextCompressionSchemaMissing(error)) throw error;
    res.status(503).json({ error: "Service Unavailable", message: "上下文压缩实验表尚未部署" });
    return undefined;
  }
}

export function createContextCompressionBenchRouter(repository: ContextCompressionBenchRepository | null): Router {
  const router = Router();
  router.use("/compression", (_req, res, next) => {
    res.set("Cache-Control", "private, no-store");
    next();
  });

  router.get("/compression/runs", asyncHandler(async (req: Request, res: Response) => {
    if (!requireBenchViewer(req, res)) return;
    if (!repository) { res.status(503).json({ error: "Service Unavailable", message: "Database not configured" }); return; }
    const result = await readWithSchemaFallback(res, () => repository.listRuns({
      status: textQuery(req.query.status, 32),
      datasetName: textQuery(req.query.datasetName),
      model: textQuery(req.query.model),
      workflowId: textQuery(req.query.workflowId),
      startedFrom: timeQuery(req.query.from),
      startedTo: timeQuery(req.query.to),
      limit: numberQuery(req.query.limit),
      offset: numberQuery(req.query.offset),
    }));
    if (result) res.json(result);
  }));

  router.get("/compression/runs/:benchRunId", asyncHandler(async (req: Request, res: Response) => {
    if (!requireBenchViewer(req, res)) return;
    if (!repository) { res.status(503).json({ error: "Service Unavailable", message: "Database not configured" }); return; }
    const benchRunId = textQuery(req.params.benchRunId, 96);
    if (!benchRunId) { res.status(400).json({ error: "Bad Request", message: "benchRunId is required" }); return; }
    const detail = await readWithSchemaFallback(res, () => repository.getDetail(benchRunId));
    if (!detail) {
      if (res.headersSent) return;
      res.status(404).json({ error: "Not Found", message: "压缩实验不存在" });
      return;
    }
    res.json(detail);
  }));

  router.get("/compression/runs/:benchRunId/cases", asyncHandler(async (req: Request, res: Response) => {
    if (!requireBenchViewer(req, res)) return;
    if (!repository) { res.status(503).json({ error: "Service Unavailable", message: "Database not configured" }); return; }
    const benchRunId = textQuery(req.params.benchRunId, 96);
    if (!benchRunId) { res.status(400).json({ error: "Bad Request", message: "benchRunId is required" }); return; }
    const result = await readWithSchemaFallback(res, () => repository.listCases(benchRunId, {
      algorithmId: textQuery(req.query.algorithmId, 96),
      splitName: textQuery(req.query.splitName, 32),
      limit: numberQuery(req.query.limit),
      offset: numberQuery(req.query.offset),
    }));
    if (result) res.json(result);
  }));

  router.get("/compression/runs/:benchRunId/metrics", asyncHandler(async (req: Request, res: Response) => {
    if (!requireBenchViewer(req, res)) return;
    if (!repository) { res.status(503).json({ error: "Service Unavailable", message: "Database not configured" }); return; }
    const benchRunId = textQuery(req.params.benchRunId, 96);
    if (!benchRunId) { res.status(400).json({ error: "Bad Request", message: "benchRunId is required" }); return; }
    const result = await readWithSchemaFallback(res, () => repository.listMetrics(benchRunId, {
      algorithmId: textQuery(req.query.algorithmId, 96),
      metricName: textQuery(req.query.metricName, 96),
      limit: numberQuery(req.query.limit),
      offset: numberQuery(req.query.offset),
    }));
    if (result) res.json(result);
  }));

  return router;
}
