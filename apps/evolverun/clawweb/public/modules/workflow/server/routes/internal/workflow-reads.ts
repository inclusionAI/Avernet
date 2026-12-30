/** Internal read-only workflow discovery for ClawMind. */
import { Router, type Request, type Response } from "express";
import { asyncHandler } from "@avernet/clawweb-shared/server/middleware/async-handler";
import type { BotWorkflowPermissionRepository } from "@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository";
import { captureApiError } from "../error-log-format.js";
import type { WorkflowSpecRepository, WorkflowSpecSummary } from "../../repositories/workflow-spec-repository.js";

const MAX_TEXT_FIELD_LENGTH = 255;

type ListInput = { botOwnerId: string; botId: string; search?: string };
type SpecInput = { botOwnerId: string; botId: string; workflowId: string };

function isConcreteId(value: unknown): value is string {
  return typeof value === "string" && value.length > 0 && value === value.trim() && value !== "*";
}

function readBody(req: Request, required: readonly string[], optional: readonly string[]):
  | { ok: true; body: Record<string, unknown> }
  | { ok: false; message: string } {
  const body = req.body;
  if (!body || typeof body !== "object" || Array.isArray(body)) {
    return { ok: false, message: "Request body must be a JSON object" };
  }
  for (const key of [...required, ...optional]) {
    if (key in body && body[key] !== undefined && typeof body[key] !== "string") {
      return { ok: false, message: `${key} must be a string` };
    }
  }
  for (const key of Object.keys(body)) {
    if (![...required, ...optional].includes(key)) {
      return { ok: false, message: `Unknown request field: ${key}` };
    }
  }
  const record = body as Record<string, unknown>;
  for (const key of required) {
    if (!isConcreteId(record[key])) return { ok: false, message: `${key} must be a non-empty concrete text value` };
  }
  for (const key of [...required, ...optional]) {
    const value = record[key];
    if (typeof value === "string" && value.trim().length > MAX_TEXT_FIELD_LENGTH) {
      return { ok: false, message: `${key} must be at most ${MAX_TEXT_FIELD_LENGTH} characters` };
    }
  }
  return { ok: true, body: record };
}

function parseListInput(req: Request): ListInput | { message: string } {
  const parsed = readBody(req, ["botOwnerId", "botId"], ["search"]);
  if (!("body" in parsed)) return { message: parsed.message };
  const search = parsed.body.search as string | undefined;
  if (search !== undefined && !search.trim()) return { message: "search must be a non-empty text value" };
  return {
    botOwnerId: parsed.body.botOwnerId as string,
    botId: parsed.body.botId as string,
    ...(search === undefined ? {} : { search }),
  };
}

function parseSpecInput(req: Request): SpecInput | { message: string } {
  const parsed = readBody(req, ["botOwnerId", "botId", "workflowId"], []);
  if (!("body" in parsed)) return { message: parsed.message };
  return {
    botOwnerId: parsed.body.botOwnerId as string,
    botId: parsed.body.botId as string,
    workflowId: parsed.body.workflowId as string,
  };
}

function unavailable(res: Response): void {
  res.status(503).json({ success: false, error: "Service Unavailable", message: "Database not configured" });
}

function badRequest(res: Response, message: string): void {
  res.status(400).json({ success: false, error: "Bad Request", message });
}

function internalError(res: Response): void {
  res.status(500).json({ success: false, error: "Internal Server Error", message: "Internal workflow read failed" });
}

/** The host must mount this router behind the existing internal engine signature adapter. */
export function createInternalWorkflowReadsRouter(
  workflowSpecRepo: WorkflowSpecRepository | null,
  botPermRepo: BotWorkflowPermissionRepository | null,
): Router {
  const router = Router();

  router.post("/workflows", asyncHandler(async (req: Request, res: Response) => {
    res.set("Cache-Control", "private, no-store");
    if (!workflowSpecRepo || !botPermRepo) { unavailable(res); return; }
    const input = parseListInput(req);
    if ("message" in input) { badRequest(res, input.message); return; }
    try {
      // Keep discovery and detail on one repository predicate. An absent grant
      // is fail-closed and must never be treated as unrestricted access.
      const viewableIds = await botPermRepo.getViewableWorkflowIdsForBot(input.botOwnerId, input.botId);
      if (viewableIds.size === 0) {
        res.json({ success: true, data: [] });
        return;
      }
      const rows = await workflowSpecRepo.listSummaries();
      const needle = input.search?.trim().toLowerCase();
      const data = rows
        .filter(row => viewableIds.has(row.workflow_id))
        .filter(row => {
          if (!needle) return true;
          return row.workflow_id.toLowerCase().includes(needle)
            || (row.title ?? row.workflow_id).toLowerCase().includes(needle);
        });
      res.json({ success: true, data });
    } catch (error) {
      captureApiError(res, error);
      internalError(res);
    }
  }));

  router.post("/workflow-spec", asyncHandler(async (req: Request, res: Response) => {
    res.set("Cache-Control", "private, no-store");
    if (!workflowSpecRepo || !botPermRepo) { unavailable(res); return; }
    const input = parseSpecInput(req);
    if ("message" in input) { badRequest(res, input.message); return; }
    try {
      const viewableIds = await botPermRepo.getViewableWorkflowIdsForBot(
        input.botOwnerId,
        input.botId,
        input.workflowId,
      );
      if (!viewableIds.has(input.workflowId)) {
        res.status(403).json({ success: false, error: "Forbidden", message: "No view permission for this workflow" });
        return;
      }
      const row = await workflowSpecRepo.findByWorkflowId(input.workflowId);
      if (!row || row.workflow_id !== input.workflowId) {
        res.status(404).json({ success: false, error: "Not Found", message: "Workflow not found" });
        return;
      }
      res.json({ success: true, data: row });
    } catch (error) {
      captureApiError(res, error);
      internalError(res);
    }
  }));

  return router;
}
