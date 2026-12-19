import { isDeepStrictEqual } from "node:util";
import { captureApiError } from "../error-log-format.js";
/**
 * Internal API routes for scheduled_triggers — full CRUD for ClawMind.
 */
import { Router, type Request, type Response } from "express";
import type { ScheduledTriggerRepository, UpdateScheduledTriggerInput } from "../../repositories/scheduled-trigger-repository.js";

type RouterDeps = { scheduledTriggerRepo: ScheduledTriggerRepository | null };
import { asyncHandler } from "@avernet/clawweb-shared/server/middleware/async-handler";

/**
 * Normalize and validate `params_json` coming from a request body.
 *
 * Accepts:
 *  - null/undefined/""  → null (no params)
 *  - string             → must parse as valid JSON; returned as-is (canonical)
 *  - object/array/number/boolean → JSON-stringified
 *
 * Returns { ok: true, value: string | null } on success, or
 * { ok: false, error: string } when a string is provided that is not valid JSON.
 *
 * This guard converts malformed params payloads (the root cause of the
 * "定时任务编辑更新提交参数格式错误导致 500" defect) into a clean 400 instead
 * of letting an opaque serialization error surface as a 500 deep in the
 * SQL driver.
 */
export function normalizeParamsJson(
  raw: unknown,
): { ok: true; value: string | null } | { ok: false; error: string } {
  if (raw === undefined || raw === null || raw === "") {
    return { ok: true, value: null };
  }
  // Object/array/primitive → serialize to a JSON string.
  if (typeof raw === "object" || typeof raw === "number" || typeof raw === "boolean") {
    try {
      return { ok: true, value: JSON.stringify(raw) };
    } catch {
      return { ok: false, error: "params_json object could not be serialized to JSON" };
    }
  }
  if (typeof raw !== "string") {
    return { ok: false, error: `params_json must be a string, object, or null; got ${typeof raw}` };
  }
  // String: must be valid JSON. Empty-ish strings → null.
  const trimmed = raw.trim();
  if (trimmed === "") return { ok: true, value: null };
  try {
    JSON.parse(trimmed);
    return { ok: true, value: trimmed };
  } catch (e) {
    const msg = e instanceof Error ? e.message : String(e);
    return { ok: false, error: `params_json is not valid JSON: ${msg}` };
  }
}

class InvalidTrigger extends Error {}

function field(body: Record<string, unknown>, camel: string, snake: string): unknown {
  if (!Object.hasOwn(body, camel)) return body[snake];
  if (Object.hasOwn(body, snake) && !isDeepStrictEqual(body[camel], body[snake])) {
    throw new InvalidTrigger(`Conflicting values for ${snake}`);
  }
  return body[camel];
}

function text(value: unknown, name: string): string {
  if (typeof value !== "string" || !value.trim() || value.length > 255) throw new InvalidTrigger(`Invalid ${name}`);
  return value;
}

function time(value: unknown): number | null {
  if (value === null) return null;
  if (typeof value === "number" && Number.isSafeInteger(value) && value >= 0) return value;
  throw new InvalidTrigger("Invalid fire times");
}

function changes(body: Record<string, unknown>): UpdateScheduledTriggerInput {
  const updates: UpdateScheduledTriggerInput = {};
  const cron = field(body, "cronExpression", "cron_expression");
  if (cron !== undefined) updates.cronExpression = text(cron, "cron_expression");
  if (body.timezone !== undefined) updates.timezone = text(body.timezone, "timezone");
  const params = field(body, "paramsJson", "params_json");
  if (params !== undefined) {
    const normalized = normalizeParamsJson(params);
    if ("error" in normalized) throw new InvalidTrigger(normalized.error);
    updates.paramsJson = normalized.value;
  }
  const max = field(body, "maxConcurrent", "max_concurrent");
  if (max !== undefined) {
    if (typeof max !== "number" || !Number.isSafeInteger(max) || max < 0) throw new InvalidTrigger("Invalid max_concurrent");
    updates.maxConcurrent = max;
  }
  if (body.enabled !== undefined) {
    if (typeof body.enabled !== "boolean" && body.enabled !== 0 && body.enabled !== 1) throw new InvalidTrigger("Invalid enabled flag");
    updates.enabled = Boolean(body.enabled);
  }
  const last = field(body, "lastFireTime", "last_fire_time");
  const next = field(body, "nextFireTime", "next_fire_time");
  if (last !== undefined) updates.lastFireTime = time(last);
  if (next !== undefined) updates.nextFireTime = time(next);
  return updates;
}

export function createInternalScheduledTriggersRouter(repos: RouterDeps): Router {
  const router = Router();
  const route = (handler: (repo: ScheduledTriggerRepository, req: Request, res: Response) => Promise<void>) =>
    asyncHandler(async (req, res) => {
      res.set("Cache-Control", "private, no-store");
      if (!repos.scheduledTriggerRepo) {
        res.status(503).json({ success: false, error: "Service Unavailable", message: "Database not configured" });
        return;
      }
      try {
        await handler(repos.scheduledTriggerRepo, req, res);
      } catch (error) {
        if (error instanceof InvalidTrigger) {
          res.status(400).json({ success: false, error: "Bad Request", message: error.message });
          return;
        }
        captureApiError(res, error);
        res.status(500).json({ success: false, error: "Internal Server Error", message: "Scheduled trigger operation failed" });
      }
    });
  const reply = (res: Response, triggerId: string, data: unknown) => {
    if (!data) res.status(404).json({ success: false, error: "Not Found", message: `Scheduled trigger "${triggerId}" not found` });
    else res.json({ success: true, data });
  };

  router.post("/", route(async (repo, req, res) => {
    const body = req.body ?? {};
    const input = changes(body);
    if (input.lastFireTime != null) throw new InvalidTrigger("New triggers have no previous occurrence");
    const row = await repo.create({ ...input,
      triggerId: text(field(body, "triggerId", "trigger_id"), "trigger_id"),
      workflowId: text(field(body, "workflowId", "workflow_id"), "workflow_id"),
      packId: text(field(body, "packId", "pack_id"), "pack_id"),
      cronExpression: text(input.cronExpression, "cron_expression"),
    });
    res.status(201).json({ success: true, data: row });
  }));

  router.get("/", route(async (repo, req, res) => {
    const workflow = field(req.query, "workflowId", "workflow_id");
    const { enabled } = req.query;
    if (enabled !== undefined && (typeof enabled !== "string" || !["0", "1", "true", "false"].includes(enabled))) throw new InvalidTrigger("Invalid enabled filter");
    const flag = enabled === undefined ? undefined : Number(enabled === "1" || enabled === "true");
    // Startup recovery must see the entire enabled set, not just the first CRUD page.
    if (workflow !== undefined || enabled === "true") {
      const rows = workflow === undefined ? await repo.listEnabled() : await repo.findByWorkflowId(text(workflow, "workflow_id"));
      const data = flag === undefined ? rows : rows.filter(row => row.enabled === flag);
      res.json({ success: true, data, total: data.length });
      return;
    }
    const limit = Math.min(parseInt(req.query.limit as string, 10) || 100, 500);
    const offset = parseInt(req.query.offset as string, 10) || 0;
    const data = await repo.listAll({ enabled: flag, limit, offset });
    res.json({ success: true, data, total: data.length, limit, offset });
  }));

  router.get("/due", route(async (repo, req, res) => {
    const raw = req.query.now;
    const now = raw === undefined ? Date.now() : typeof raw === "string" && /^\d+$/.test(raw) ? Number(raw) : NaN;
    if (!Number.isSafeInteger(now)) throw new InvalidTrigger("Invalid scheduler cutoff");
    res.json({ success: true, data: await repo.findDueTriggers(now) });
  }));
  router.get("/workflow/:workflowId/running-count", route(async (repo, req, res) => {
    const count = await repo.countRunningFlows(String(req.params.workflowId));
    res.json({ success: true, data: { count } });
  }));
  router.get("/workflow/:workflowId", route(async (repo, req, res) => {
    res.json({ success: true, data: await repo.findByWorkflowId(String(req.params.workflowId)) });
  }));
  router.get("/:triggerId", route(async (repo, req, res) => {
    const id = String(req.params.triggerId);
    reply(res, id, await repo.findByTriggerId(id));
  }));
  router.put("/:triggerId/fire-times", route(async (repo, req, res) => {
    const id = String(req.params.triggerId);
    const body = req.body ?? {};
    const last = time(field(body, "lastFireTime", "last_fire_time"));
    const next = time(field(body, "nextFireTime", "next_fire_time"));
    const affected = await repo.updateFireTimes(id, last, next);
    reply(res, id, affected && { affected });
  }));
  for (const action of ["enable", "disable"]) {
    router.put(`/:triggerId/${action}`, route(async (repo, req, res) => {
      const id = String(req.params.triggerId);
      const next = field(req.body ?? {}, "nextFireTime", "next_fire_time");
      reply(res, id, await repo.update(id, { enabled: action === "enable", nextFireTime: next === undefined ? undefined : time(next) }));
    }));
  }
  router.put("/:triggerId", route(async (repo, req, res) => {
    const id = String(req.params.triggerId);
    if (!req.body || typeof req.body !== "object" || Array.isArray(req.body)) throw new InvalidTrigger("Invalid trigger update");
    // One UPDATE: a failed slot write must not leave a changed cron or an enabled stale slot.
    reply(res, id, await repo.update(id, changes(req.body)));
  }));
  router.delete("/:triggerId", route(async (repo, req, res) => {
    const id = String(req.params.triggerId);
    const affected = await repo.delete(id);
    reply(res, id, affected && { affected });
  }));
  return router;
}
