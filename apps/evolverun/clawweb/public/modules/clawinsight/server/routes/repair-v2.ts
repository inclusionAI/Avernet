import { Router, json, type Request, type Response } from "express";
import { BotRuntimeError } from "@avernet/clawweb-shared/server/services/bot-runtime";
import { SessionRecoveryError } from "../services/repair/session-recovery/errors.js";
import { parseTicket, ticketView, type RepairTicketApi } from "../services/repair/repair-v2/ticket.js";
import { withRequestCancellation } from "./request-cancellation.js";

export function createRepairTicketRouter(options: {
  api?: RepairTicketApi;
  publicBaseUrl: string;
  // Only a verified host identity is allowed to select a registration.
  caller(req: Request): string | undefined;
}) {
  const router = Router();
  function endpoint(run: (api: RepairTicketApi, caller: string, req: Request, res: Response) => Promise<void>) {
    return async (req: Request, res: Response) => {
      res.set("Cache-Control", "no-store");
      try {
        const caller = options.caller(req);
        if (!caller) throw new SessionRecoveryError(403, "forbidden", "未授权的派单应用");
        if (!options.api) throw new SessionRecoveryError(503, "repair_not_ready", "修复服务未就绪");
        await run(options.api, caller, req, res);
      } catch (error) {
        if (res.headersSent || res.destroyed) return;
        if (error instanceof SessionRecoveryError || error instanceof BotRuntimeError) {
          res.status(error.status).json({ error: error.code, message: error.message });
        } else {
          res.status(503).json({ error: "repair_unavailable" });
        }
      }
    };
  }
  router.post("/tickets", json({ limit: "32kb", inflate: false }), endpoint(async (api, caller, req, res) => {
    const request = parseTicket(req.body, caller);
    const ack = await withRequestCancellation(req, res, signal => api.submit(request, signal));
    res.status(202).json({ ticketId: request.ticket.ticketId, taskId: ack.task_id, status: "accepted" });
  }));
  router.get("/tickets/:taskId", endpoint(async (api, caller, req, res) => {
    const taskId = String(req.params.taskId);
    const task = /^SR-[a-f0-9]{48}$/.test(taskId) ? await api.find(taskId) : null;
    if (!task || task.request.ticket?.caller !== caller) {
      res.status(404).json({ error: "ticket_not_found" });
      return;
    }
    res.json(ticketView(task, options.publicBaseUrl));
  }));
  return router;
}
