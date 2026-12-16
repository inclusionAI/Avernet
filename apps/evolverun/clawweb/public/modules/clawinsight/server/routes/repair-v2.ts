import { Router, json, type Request } from "express";
import { BotRuntimeError } from "@avernet/clawweb-shared/server/services/bot-runtime";
import { SessionRecoveryError } from "../services/repair/session-recovery/errors.js";
import { parseRepair, repairTaskId } from "../services/repair/repair-v2/intake.js";
import { ticketView } from "../services/repair/repair-v2/ticket.js";
import type { RecoveryStoredTask } from "../services/repair/session-recovery/task-contracts.js";
import type { SessionRecoveryRuntime } from "../services/repair/session-recovery/contracts.js";
import { withRequestCancellation } from "./request-cancellation.js";

export function createRepairRouter(options: NonNullable<SessionRecoveryRuntime["repair"]>,
  detail: (id: string, req: Request) => Promise<RecoveryStoredTask>) {
  const router = Router();
  router.use((_req, res, next) => {
    res.set("Cache-Control", "no-store");
    next();
  });
  router.post("/", json({ limit: "32kb", inflate: false }), async (req, res) => {
    try {
      const input = parseRepair(req.body, options.plane);
      const id = repairTaskId(input.key);
      const existing = await options.find(id);
      if (existing && existing.request.ticket?.inputDigest !== input.inputDigest)
        throw new SessionRecoveryError(409, "repair_event_conflict", "同一事件的请求内容不一致");
      const task = existing ? { task_id: id } : await withRequestCancellation(req, res, signal => options.submit(input, signal));
      res.status(202).json({ task_id: task.task_id, status: "accepted" });
    } catch (error) {
      if (res.headersSent || res.destroyed) return;
      if (error instanceof SessionRecoveryError || error instanceof BotRuntimeError)
        res.status(error.status).json({ error: error.code, message: error.message });
      else res.status(503).json({ error: "repair_unavailable" });
    }
  });
  router.get("/:taskId", async (req, res) => {
    const task = /^SR-[a-f0-9]{48}$/.test(req.params.taskId) ? await detail(req.params.taskId, req) : null;
    if (!task?.request.ticket?.inputDigest || task.controlPlaneEnvironment !== options.plane) {
      res.status(404).json({ error: "repair_not_found" });
      return;
    }
    const { ticketId, taskId, ...result } = ticketView(task, options.publicBaseUrl);
    res.json({ event_id: ticketId, task_id: taskId, ...result });
  });
  return router;
}
