import { createHash } from "node:crypto";
import { Router, json, type Request } from "express";
import { BotRuntimeError } from "@avernet/clawweb-shared/server/services/bot-runtime";
import { SessionRecoveryError } from "../services/repair/session-recovery/errors.js";
import { parseRepair, repairTaskId } from "../services/repair/repair-v2/intake.js";
import { ticketView } from "../services/repair/repair-v2/ticket.js";
import type { RecoveryStoredTask } from "../services/repair/session-recovery/task-contracts.js";
import { withRequestCancellation } from "./request-cancellation.js";

export function createRepairRouter(options: {
  principal(req: Request): string | undefined;
  plane: string;
  publicBaseUrl: string;
  submit(input: ReturnType<typeof parseRepair>, signal: AbortSignal): Promise<{ task_id: string }>;
  find(id: string): Promise<RecoveryStoredTask | null>;
}) {
  const router = Router();
  router.use((req, res, next) => {
    res.set("Cache-Control", "no-store");
    const subject = options.principal(req);
    if (!subject) { res.status(403).json({ error: "forbidden" }); return; }
    res.locals.repairSubject = createHash("sha256").update(subject).digest("hex");
    next();
  });
  router.post("/", json({ limit: "32kb", inflate: false }), async (req, res) => {
    try {
      const input = parseRepair(req.body, options.plane, res.locals.repairSubject);
      const id = repairTaskId(input.key);
      const existing = await options.find(id);
      if (existing && (existing.request.ticket?.caller !== input.caller || existing.request.ticket.inputDigest !== input.inputDigest))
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
    const task = /^SR-[a-f0-9]{48}$/.test(req.params.taskId) ? await options.find(req.params.taskId) : null;
    if (!task?.request.ticket?.inputDigest || task.request.ticket.caller !== res.locals.repairSubject || task.controlPlaneEnvironment !== options.plane) {
      res.status(404).json({ error: "repair_not_found" });
      return;
    }
    const { ticketId, taskId, ...result } = ticketView(task, options.publicBaseUrl);
    res.json({ event_id: ticketId, task_id: taskId, ...result });
  });
  return router;
}
