/**
 * Internal API routes for bot_workflow_permissions — permission check for ClawMind.
 */
import { Router, type Request, type Response } from "express";
import type { BotWorkflowPermissionRepository } from "@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository";
import { apiLog } from "@avernet/workflow/server/routes/internal-logger";
import type { WorkflowLaunchProtocol } from "../../contracts/workflow-launch.js";
import { asyncHandler } from "@avernet/clawweb-shared/server/middleware/async-handler";

function isConcreteId(id: unknown): id is string {
  return typeof id === "string" && id.length > 0 && id === id.trim() && id !== "*";
}

export function createInternalBotWorkflowPermissionsRouter(botPermRepo: BotWorkflowPermissionRepository | null,
  launchProtocol?: WorkflowLaunchProtocol): Router {
  const router = Router();

  /** POST /check — check if a bot has a specific permission on a workflow */
  router.post("/check", asyncHandler(async (req: Request, res: Response) => {
    const { botId, botOwnerId, workflowId, permission, includeLaunchPolicy } = (req.body ?? {}) as {
      botId?: string;
      botOwnerId?: string;
      workflowId?: string;
      permission?: string;
      includeLaunchPolicy?: boolean;
    };
    apiLog("READ", "/bot-workflow-permissions/check", { botId, botOwnerId, workflowId, permission });

    if (permission === "execute") {
      // Legacy ClawMind treats both HTTP errors and hasRecords=false as a
      // signal to try allowedBots. Only a confirmed empty policy permits that.
      try {
        if (!botPermRepo || !isConcreteId(botId) || !isConcreteId(botOwnerId) || !isConcreteId(workflowId)) {
          throw new Error("Execute permission cannot be established");
        }
        const requested = includeLaunchPolicy === true;
        const { allowed, hasRecords, launchPolicy } = requested
          ? await botPermRepo.checkExecutePermission(botId, botOwnerId, workflowId, true)
          : await botPermRepo.checkExecutePermission(botId, botOwnerId, workflowId);
        if (typeof allowed !== "boolean" || typeof hasRecords !== "boolean" || (allowed && !hasRecords)
          || (requested && ((launchPolicy !== "legacy" && launchPolicy !== "managed") || (launchPolicy === "managed" && !hasRecords)))) {
          throw new Error("Invalid execute decision");
        }
        // Composition readiness is independent of the per-request process proof.
        // A denied/unavailable authority must not cause protocol downgrade.
        const protocol = requested && launchPolicy === 'managed' && (launchProtocol === 'registration' || launchProtocol === 'admission')
          ? launchProtocol : undefined;
        apiLog("READ", "/bot-workflow-permissions/check", { botId, botOwnerId, workflowId, permission, status: 200, allowed, hasRecords });
        res.json({ allowed, hasRecords, ...(requested ? { launchPolicy } : {}), ...(protocol ? { launchProtocol: protocol } : {}) });
      } catch {
        // Keep the dependency failure observable without exposing SQL or
        // letting legacy engines mistake a non-2xx response for no policy.
        const code = "EXECUTE_PERMISSION_UNAVAILABLE";
        apiLog("READ", "/bot-workflow-permissions/check", { botId, botOwnerId, workflowId, permission, status: 500, error: code }, undefined, res);
        res.json({ allowed: false, hasRecords: true, code });
      }
      return;
    }

    if (!botPermRepo) {
      apiLog("READ", "/bot-workflow-permissions/check", { botId, botOwnerId, workflowId, permission, status: 503, error: "Database not configured" }, undefined, res);
      res.status(503).json({ success: false, error: "Service Unavailable", message: "Database not configured" });
      return;
    }

    try {
      if (!botId || !botOwnerId || !workflowId || !permission) {
        apiLog("READ", "/bot-workflow-permissions/check", { botId, botOwnerId, workflowId, permission, status: 400, error: "Missing required fields" });
        res.status(400).json({ success: false, error: "Bad Request", message: "Missing required fields: botId, botOwnerId, workflowId, permission" });
        return;
      }

      if (permission !== "view" && permission !== "edit") {
        apiLog("READ", "/bot-workflow-permissions/check", { botId, botOwnerId, workflowId, permission, status: 400, error: "Invalid permission value" });
        res.status(400).json({ success: false, error: "Bad Request", message: "permission must be one of: view, execute, edit" });
        return;
      }

      const allowed = await botPermRepo.checkPermission(botId, botOwnerId, workflowId, permission);
      // Check if any permission records exist for this workflow (used by engine for fallback logic)
      const hasRecords = await botPermRepo.hasRecordsForWorkflow(workflowId);
      apiLog("READ", "/bot-workflow-permissions/check", { botId, botOwnerId, workflowId, permission, status: 200, allowed, hasRecords });
      res.json({ allowed, hasRecords });
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      apiLog("READ", "/bot-workflow-permissions/check", { botId, botOwnerId, workflowId, permission, status: 500, error: msg }, error, res);
      res.status(500).json({ success: false, error: "Internal Server Error", message: msg });
    }
  }));

  return router;
}
