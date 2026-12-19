import { captureApiError } from "./error-log-format.js";
/**
 * Facade Bindings API routes — CRUD for slash-command-to-workflow bindings.
 */
import { Router, type Request, type Response } from "express";
import { ipKeyGenerator, rateLimit } from "express-rate-limit";
import type { FacadeBindingRepository } from "../repositories/facade-binding-repository.js";
import type { BotWorkflowPermissionRepository } from "@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository";
import { asyncHandler } from "@avernet/clawweb-shared/server/middleware/async-handler";
import { ApiCache } from "../cache.js";
import { requireWorkflowAccess } from "@avernet/clawweb-shared/server/services/workflow-access";

// The host authenticates TeamClaw requests and enforces CSRF separately. This
// marker selects the scoped write contract; it does not grant permissions.
function isManagementWrite(req: Request): boolean {
  return req.header("X-Workflow-Management-CSRF") !== undefined;
}

function validScope(value: unknown): value is string {
  return typeof value === "string" && value.length > 0 && value === value.trim()
    && value !== "." && value !== ".." && !/[\x00-\x1f\x7f]/.test(value);
}

let externalCacheGeneration = 0;
/** A cascade outside this router removed bindings. Invalidate on next read. */
export function invalidateFacadesReadCache(): void { externalCacheGeneration++; }

export function createFacadesRouter(
  facadeRepo: FacadeBindingRepository | null,
  botPermRepo: BotWorkflowPermissionRepository | null = null,
  // Read identity already verified by the host; do not authenticate or query storage here.
  resolveVerifiedActorId?: (req: Request) => string | undefined,
): Router {
  const router = Router();
  const facadeWriteRateLimit = rateLimit({
    windowMs: 60_000,
    limit: 30,
    keyGenerator: req => {
      const actorId = resolveVerifiedActorId?.(req);
      // Workflow access accepts asserted identities; only a host-verified actor
      // gets a per-actor quota. Ignore forwarded IP headers in the fallback.
      return actorId ? `actor:${actorId}` : `ip:${ipKeyGenerator(req.socket.remoteAddress ?? "unknown")}`;
    },
    standardHeaders: "draft-7",
    legacyHeaders: false,
    handler: (_req, res) => {
      res.set("Cache-Control", "private, no-store");
      res.status(429).json({
        error: "Too Many Requests",
        message: "Facade write limit exceeded. Retry after the indicated delay.",
      });
    },
  });
  const facadesCache = new ApiCache<unknown[]>({ ttlMs: 5 * 60 * 1000, maxSize: 50, keyPrefix: "facades" });
  let facadesCacheGeneration = 0;
  let seenExternalGeneration = externalCacheGeneration;

  function invalidateFacadesCache(): void {
    facadesCacheGeneration++;
    facadesCache.invalidate();
  }

  function scopeConflict(res: Response): void {
    // A conflicting binding may have changed outside this router (e.g. a pack deploy).
    invalidateFacadesCache();
    res.status(409).json({ error: "Conflict", message: "Facade binding conflicts with the requested workflow scope; refresh and try again" });
  }

  /** GET /list — paginated list of facade bindings */
  router.get("/list", asyncHandler(async (req: Request, res: Response) => {
    if (!facadeRepo) {
      res.status(503).json({ error: "Service Unavailable", message: "Database not configured" });
      return;
    }

    const page = Math.max(1, Number(req.query.page) || 1);
    const pageSize = Math.min(100, Math.max(10, Number(req.query.pageSize) || 10));
    const search = typeof req.query.search === "string" && req.query.search.trim() ? req.query.search.trim() : undefined;

    try {
      const { rows, total } = await facadeRepo.findPage({ page, pageSize, search });
      const data = rows.map(rowToApi);
      res.json({
        data,
        pagination: {
          page,
          pageSize,
          total,
          totalPages: Math.ceil(total / pageSize),
        },
      });
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      console.error("[facades] request failed:", captureApiError(res, error));
      res.status(500).json({ error: "Internal Server Error", message: msg });
    }
  }));

  /** GET / — list all facade bindings */
  router.get("/", asyncHandler(async (_req: Request, res: Response) => {
    if (!facadeRepo) {
      res.status(503).json({ error: "Service Unavailable", message: "Database not configured" });
      return;
    }

    res.set("Cache-Control", "private, no-cache");

    if (seenExternalGeneration !== externalCacheGeneration) {
      invalidateFacadesCache();
      seenExternalGeneration = externalCacheGeneration;
    }
    const cached = facadesCache.get("all");
    if (cached) {
      res.json(cached);
      return;
    }

    try {
      const generation = facadesCacheGeneration;
      const rows = await facadeRepo.listAll();
      const data = rows.map(rowToApi);
      // A read started before a committed write must not repopulate the cache.
      if (generation === facadesCacheGeneration && seenExternalGeneration === externalCacheGeneration) facadesCache.set("all", data);
      res.json(data);
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      console.error("[facades] request failed:", captureApiError(res, error));
      res.status(500).json({ error: "Internal Server Error", message: msg });
    }
  }));

  /** POST / — management: create only; native ClawWeb: legacy upsert */
  router.post("/", facadeWriteRateLimit, asyncHandler(async (req: Request, res: Response) => {
    if (!facadeRepo) {
      res.status(503).json({ error: "Service Unavailable", message: "Database not configured" });
      return;
    }
    try {
      const { command, workflowId, packId, remark } = (req.body ?? {}) as {
        command?: string;
        workflowId?: string;
        packId?: string;
        remark?: string;
      };

      if (isManagementWrite(req)) {
        if (req.header("X-Workflow-Management-CSRF") !== "1"
          || !validScope(command) || !validScope(workflowId) || packId !== undefined
          || (remark !== undefined && typeof remark !== "string")) {
          res.status(400).json({ error: "Bad Request", message: "Expected command, workflowId and optional string remark" });
          return;
        }
        if (!await requireWorkflowAccess(req, res, botPermRepo, workflowId, "edit")) return;
        const row = await facadeRepo.createScoped({ command, workflowId, remark });
        if (!row) return scopeConflict(res);
        invalidateFacadesCache();
        res.status(201).json(rowToApi(row));
        return;
      }

      if (!command || !workflowId) {
        res.status(400).json({ error: "Bad Request", message: "Missing required fields: command, workflowId" });
        return;
      }
      if (!await requireWorkflowAccess(req, res, botPermRepo, workflowId, "edit")) return;

      const existing = await facadeRepo.findByCommand(command);
      if (existing && existing.workflow_id !== workflowId
        && !await requireWorkflowAccess(req, res, botPermRepo, existing.workflow_id, "edit")) return;
      const input = { command, workflowId, packId: packId ?? null, remark: remark ?? null };
      const row = existing ? await facadeRepo.updateAuthorized(input, existing) : await facadeRepo.createScoped(input);
      if (!row) return scopeConflict(res);
      invalidateFacadesCache();
      res.status(201).json(rowToApi(row));
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      console.error("[facades] request failed:", captureApiError(res, error));
      res.status(500).json({ error: "Internal Server Error", message: msg });
    }
  }));

  /** PUT /:command — management: edit remark in explicit scope; native: legacy update */
  router.put("/:command", facadeWriteRateLimit, asyncHandler(async (req: Request, res: Response) => {
    if (!facadeRepo) {
      res.status(503).json({ error: "Service Unavailable", message: "Database not configured" });
      return;
    }
    try {
      const command = String(req.params.command);
      if (isManagementWrite(req)) {
        const { workflowId, remark, packId } = req.body ?? {};
        if (req.header("X-Workflow-Management-CSRF") !== "1"
          || !validScope(command) || !validScope(workflowId)
          || typeof remark !== "string" || packId !== undefined) {
          res.status(400).json({ error: "Bad Request", message: "Expected workflowId and string remark" });
          return;
        }
        if (!await requireWorkflowAccess(req, res, botPermRepo, workflowId, "edit")) return;
        const row = await facadeRepo.updateScopedRemark(command, workflowId, remark);
        if (!row) return scopeConflict(res);
        invalidateFacadesCache();
        res.json(rowToApi(row));
        return;
      }
      const existing = await facadeRepo.findByCommand(command);
      if (!existing) {
        res.status(404).json({ error: "Not Found", message: `Facade binding "/${command}" not found` });
        return;
      }

      const { workflowId, packId, remark } = req.body as {
        workflowId?: string;
        packId?: string;
        remark?: string;
      };
      if (!await requireWorkflowAccess(req, res, botPermRepo, existing.workflow_id, "edit")) return;
      if (workflowId && workflowId !== existing.workflow_id
        && !await requireWorkflowAccess(req, res, botPermRepo, workflowId, "edit")) return;

      const row = await facadeRepo.updateAuthorized({
        command, workflowId: workflowId ?? existing.workflow_id, packId: packId ?? undefined, remark: remark ?? undefined,
      }, existing);
      if (!row) return scopeConflict(res);
      invalidateFacadesCache();
      res.json(rowToApi(row));
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      console.error("[facades] request failed:", captureApiError(res, error));
      res.status(500).json({ error: "Internal Server Error", message: msg });
    }
  }));

  /** DELETE /:command — management requires workflowId query scope; native: legacy delete */
  router.delete("/:command", facadeWriteRateLimit, asyncHandler(async (req: Request, res: Response) => {
    if (!facadeRepo) {
      res.status(503).json({ error: "Service Unavailable", message: "Database not configured" });
      return;
    }
    try {
      const command = String(req.params.command);
      if (isManagementWrite(req)) {
        const { workflowId } = req.query;
        if (req.header("X-Workflow-Management-CSRF") !== "1" || !validScope(command) || !validScope(workflowId)) {
          res.status(400).json({ error: "Bad Request", message: "Expected workflowId query scope" });
          return;
        }
        if (!await requireWorkflowAccess(req, res, botPermRepo, workflowId, "edit")) return;
        if (!await facadeRepo.deleteScoped(command, workflowId)) return scopeConflict(res);
        invalidateFacadesCache();
        res.json({ affected: true });
        return;
      }
      const existing = await facadeRepo.findByCommand(command);
      if (!existing) {
        res.status(404).json({ error: "Not Found", message: `Facade binding "/${command}" not found` });
        return;
      }
      if (!await requireWorkflowAccess(req, res, botPermRepo, existing.workflow_id, "edit")) return;
      const deleted = await facadeRepo.deleteScoped(command, existing.workflow_id);
      if (!deleted) {
        res.status(404).json({ error: "Not Found", message: `Facade binding "/${req.params.command}" not found` });
        return;
      }
      invalidateFacadesCache();
      res.json({ affected: true });
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      console.error("[facades] request failed:", captureApiError(res, error));
      res.status(500).json({ error: "Internal Server Error", message: msg });
    }
  }));

  return router;
}

/** Convert DB row (snake_case) to API response (camelCase) */
function rowToApi(row: {
  id: number;
  command: string;
  workflow_id: string;
  pack_id: string | null;
  remark: string | null;
  gmt_create: number;
  gmt_modified: number;
}) {
  return {
    id: row.id,
    command: row.command,
    workflowId: row.workflow_id,
    packId: row.pack_id,
    remark: row.remark,
    gmtCreate: row.gmt_create,
    gmtModified: row.gmt_modified,
  };
}
