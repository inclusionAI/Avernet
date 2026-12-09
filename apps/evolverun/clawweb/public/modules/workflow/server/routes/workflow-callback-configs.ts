import type { Request, Response, Router } from "express";
import type { BotWorkflowPermissionRepository } from "@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository";
import { asyncHandler } from "@avernet/clawweb-shared/server/middleware/async-handler";
import { requireWorkflowAccess } from "@avernet/clawweb-shared/server/services/workflow-access";
import type { HttpCallbackConfigRepository, HttpCallbackConfigRow } from "../repositories/http-callback-config-repository.js";
import { validateCallbackConfig } from "../validators/http-callback-config-validator.js";
import { workflowsCache } from "./workflows-list.js";

function callbackOrigin(value: string): string {
  try {
    const url = new URL(value);
    if (url.protocol === "https:" || url.protocol === "http:") return url.origin;
  } catch { /* Legacy rows may contain invalid or non-HTTP URLs. */ }
  return "";
}

/** The host validates the marker for TeamClaw writes. Here it only selects a stricter DTO. */
function managementProjection(req: Request): boolean {
  return req.query.projection === "management" || req.header("X-Workflow-Management-CSRF") === "1";
}

type ToEpochSec = (value: Date | string | number) => number;

/** Map callback rows without exposing their stored signing secrets. */
function mapCallbackRow(row: HttpCallbackConfigRow, management: boolean, toEpochSec: ToEpochSec) {
  let notifyOn: string[];
  try {
    const parsed = row.notify_on != null ? JSON.parse(row.notify_on) : [];
    notifyOn = Array.isArray(parsed) ? parsed : [];
  } catch {
    notifyOn = [];
  }
  const secret = row.secret ?? "";
  return {
    id: row.id,
    configId: row.config_id,
    workflowId: row.workflow_id,
    name: row.name,
    ...(management
      ? { url: callbackOrigin(row.url), hasSecret: Boolean(secret) }
      : { url: row.url, secret: secret.length > 4 ? `****${secret.slice(-4)}` : secret ? "****" : "" }),
    enabled: row.enabled === 1,
    notifyOn,
    timeoutMs: row.timeout_ms,
    maxRetries: row.max_retries,
    retryDelayMs: row.retry_delay_ms,
    includeNodeOutput: row.include_node_output === 1,
    gmtCreate: management ? toEpochSec(row.gmt_create) : row.gmt_create,
    gmtModified: management ? toEpochSec(row.gmt_modified) : row.gmt_modified,
  };
}

export function registerWorkflowCallbackConfigRoutes(
  router: Router,
  botPermRepo: BotWorkflowPermissionRepository | null,
  httpCallbackConfigRepo: HttpCallbackConfigRepository | null,
  toEpochSec: ToEpochSec,
): void {
  /** GET /:workflowId/callback-configs — list all HTTP callback configs for a workflow */
  router.get("/:workflowId/callback-configs", asyncHandler(async (req: Request, res: Response) => {
    const workflowId = String(req.params.workflowId);
    try {
      if (!await requireWorkflowAccess(req, res, botPermRepo, workflowId, "edit")) return;
      if (!httpCallbackConfigRepo) {
        res.status(503).json({ error: "Service Unavailable", message: "Database not configured" });
        return;
      }
      const rows = await httpCallbackConfigRepo.findByWorkflowId(workflowId);
      const management = managementProjection(req);
      res.set("Cache-Control", "no-store");
      res.json(rows.map(row => mapCallbackRow(row, management, toEpochSec)));
    } catch {
      console.error("[workflows] GET callback-configs failed:", "CALLBACK_CONFIG_REQUEST_FAILED");
      res.status(500).json({ error: "Internal Server Error", message: "Internal error" });
    }
  }));

  /** POST /:workflowId/callback-configs — create a new HTTP callback config */
  router.post("/:workflowId/callback-configs", asyncHandler(async (req: Request, res: Response) => {
    const workflowId = String(req.params.workflowId);
    try {
      if (!await requireWorkflowAccess(req, res, botPermRepo, workflowId, "edit")) return;
      if (!httpCallbackConfigRepo) {
        res.status(503).json({ error: "Service Unavailable", message: "Database not configured" });
        return;
      }
      const validated = validateCallbackConfig(req.body, true);
      if (validated.error !== undefined) {
        res.status(400).json({ error: "Bad Request", message: validated.error });
        return;
      }
      const configId = `cfg:${workflowId}:${Date.now().toString(36)}`;
      const row = await httpCallbackConfigRepo.insert({ ...validated.data, configId, workflowId });
      workflowsCache.invalidate();
      res.status(201).json(mapCallbackRow(row, managementProjection(req), toEpochSec));
    } catch {
      console.error("[workflows] POST callback-configs failed:", "CALLBACK_CONFIG_REQUEST_FAILED");
      res.status(500).json({ error: "Internal Server Error", message: "Internal error" });
    }
  }));

  /** PUT /:workflowId/callback-configs/:configId — update an HTTP callback config */
  router.put("/:workflowId/callback-configs/:configId", asyncHandler(async (req: Request, res: Response) => {
    const workflowId = String(req.params.workflowId);
    try {
      if (!await requireWorkflowAccess(req, res, botPermRepo, workflowId, "edit")) return;
      if (!httpCallbackConfigRepo) {
        res.status(503).json({ error: "Service Unavailable", message: "Database not configured" });
        return;
      }
      const configId = String(req.params.configId);
      const validated = validateCallbackConfig(req.body, false);
      if (validated.error !== undefined) {
        res.status(400).json({ error: "Bad Request", message: validated.error });
        return;
      }
      const updated = await httpCallbackConfigRepo.update(configId, workflowId, validated.data);
      if (!updated) {
        res.status(404).json({ error: "Not Found", message: "Callback config not found" });
        return;
      }
      workflowsCache.invalidate();
      res.json(mapCallbackRow(updated, managementProjection(req), toEpochSec));
    } catch {
      console.error("[workflows] PUT callback-configs failed:", "CALLBACK_CONFIG_REQUEST_FAILED");
      res.status(500).json({ error: "Internal Server Error", message: "Internal error" });
    }
  }));

  /** DELETE /:workflowId/callback-configs/:configId — delete an HTTP callback config */
  router.delete("/:workflowId/callback-configs/:configId", asyncHandler(async (req: Request, res: Response) => {
    const workflowId = String(req.params.workflowId);
    try {
      if (!await requireWorkflowAccess(req, res, botPermRepo, workflowId, "edit")) return;
      if (!httpCallbackConfigRepo) {
        res.status(503).json({ error: "Service Unavailable", message: "Database not configured" });
        return;
      }
      const configId = String(req.params.configId);
      const deleted = await httpCallbackConfigRepo.deleteByConfigId(configId, workflowId);
      if (!deleted) {
        res.status(404).json({ error: "Not Found", message: "Callback config not found" });
        return;
      }
      workflowsCache.invalidate();
      res.json({ ok: true, workflowId, configId });
    } catch {
      console.error("[workflows] DELETE callback-configs failed:", "CALLBACK_CONFIG_REQUEST_FAILED");
      res.status(500).json({ error: "Internal Server Error", message: "Internal error" });
    }
  }));
}
