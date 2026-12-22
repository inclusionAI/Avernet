import { Router, type Request, type Response } from "express";
import {
  InvalidWorkflowVersionConfiguration,
  BotPermissionAlreadyExists,
  WorkflowVersionConfigurationConflict,
  WorkflowBindingAccessDenied,
  type WorkflowBindingAccess,
  type BotWorkflowPermissionRepository,
  type BotWorkflowPermissionVersionRow,
} from "@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository";
import { asyncHandler } from "@avernet/clawweb-shared/server/middleware/async-handler";
import { workflowsCache } from "./workflows-list.js";
import { parseWorkflowBotRef } from "../contracts/executable-workflows.js";
import type { WorkflowDeployHistoryRepository } from "../repositories/workflow-deploy-history-repository.js";

export type WorkflowPermissionPrincipalResolver = (
  request: Request,
) => Promise<{ actorId: string; isAdmin: boolean } | null>;

// Match the legacy release-list timestamp contract (UTC database strings,
// Date objects, Unix seconds or milliseconds). No dependency on the legacy router.
function toEpochSec(value: Date | string | number | null | undefined): number {
  if (value == null) return 0;
  if (typeof value === "number") return Math.floor(value > 1e12 ? value / 1000 : value);
  const str = typeof value === "string" ? value.trim() : "";
  const ms = value instanceof Date ? value.getTime() : Date.parse(str.includes("T") ? str : str.replace(" ", "T") + "Z");
  return Number.isFinite(ms) ? Math.floor(ms / 1000) : 0;
}

function toBotPermissionDto(row: BotWorkflowPermissionVersionRow) {
  return {
    id: row.id,
    botId: row.bot_id,
    botOwnerId: row.bot_owner_id,
    env: row.env,
    canView: row.can_view,
    canExecute: row.can_execute,
    canEdit: row.can_edit,
    bindingEnabled: row.binding_enabled,
    versionMode: row.version_mode,
    primaryReleaseId: row.primary_release_id,
    bindingRevision: row.binding_revision,
    ...(row.pending_release_id !== undefined ? { pendingReleaseId: row.pending_release_id } : {}),
  };
}

function permissionIdFrom(req: Request): number | null {
  const value = String(req.params.permissionId);
  const id = Number(value);
  return /^[1-9]\d*$/.test(value) && Number.isSafeInteger(id) ? id : null;
}

function isFlag(value: unknown): value is 0 | 1 {
  return value === 0 || value === 1;
}

export function createWorkflowBindingManagementRouter(
  permissions: BotWorkflowPermissionRepository | null,
  history: WorkflowDeployHistoryRepository | null,
  principal: WorkflowPermissionPrincipalResolver | null,
): Router {
  const router = Router();
  const management = "/:workflowId/binding-management";
  const collection = `${management}/permissions`;
  const base = `${collection}/:permissionId`;

  // Bot-scoped reads never return the workflow's full ACL. ACL administration
  // remains a separate operation; Bot management cannot confer editor rights.
  const verified = (operation: 'acl' | 'read' | 'bind', handle: (req: Request, res: Response, workflowId: string,
    repo: BotWorkflowPermissionRepository, access?: WorkflowBindingAccess) => Promise<void>) =>
    asyncHandler(async (req, res) => {
      res.set("Cache-Control", "no-store");
      const actor = await principal?.(req);
      if (!actor?.actorId?.trim() || actor.actorId === "*") {
        res.status(401).json({ error: "Unauthorized", message: "需要经过验证的 ClawWeb 登录身份" });
        return;
      }
      if (!permissions) {
        res.status(503).json({ error: "Service Unavailable" });
        return;
      }
      const workflowId = String(req.params.workflowId);
      const scoped = Object.hasOwn(req.query, 'botRef');
      if (operation !== 'acl' && (scoped || (operation === 'bind' && permissions.bindingTargets))) {
        const target = scoped ? parseWorkflowBotRef(req.query.botRef) : undefined;
        const permissionId = operation === 'bind' ? permissionIdFrom(req) : undefined;
        if (target === null || permissionId === null) {
          res.status(400).json({ error: 'Bad Request', message: 'Bot 标识或绑定记录无效' });
          return;
        }
        if (!permissions.bindingTargets) {
          res.status(503).json({ error: 'Bot directory unavailable' });
          return;
        }
        const access = await permissions.bindingAccess(workflowId, actor.actorId, target, permissionId);
        if (!access || (operation === 'bind' && !access.canManage)) {
          res.status(403).json({ error: 'Forbidden', message: '没有此 Bot 工作流绑定的操作权限' });
          return;
        }
        await handle(req, res, workflowId, permissions, access);
        return;
      }
      if (actor.isAdmin !== true && !await permissions.hasBindingManagementEditPermission(workflowId, actor.actorId)) {
        res.status(403).json({ error: "Forbidden", message: "没有此工作流的编辑权限" });
        return;
      }
      await handle(req, res, workflowId, permissions);
    });

  router.get(collection, verified('read', async (_req, res, workflowId, repo, access) => {
    const rows = access ? [access.grant] : await repo.listVersionConfigurations(workflowId);
    // A rename can move the grant but leave its release behind. Check each
    // distinct pin by immutable ID, not against the bounded candidate page.
    const pins = rows.flatMap(row => row.version_mode === "lock" && row.primary_release_id !== null ? [row.primary_release_id] : []);
    if (pins.length && !history) {
      res.status(503).json({ error: "Service Unavailable", message: "Workflow history database not configured" });
      return;
    }
    const published = pins.length && history ? await history.findPublishedReleaseIds(workflowId, pins) : new Set<string>();
    res.json(rows.map(row => ({
      ...toBotPermissionDto(row),
      ...(access ? { canManageBinding: access.canManage, botType: access.botType } : {}),
      ...(row.version_mode === "lock" && (row.primary_release_id === null || !published.has(row.primary_release_id))
        ? { lockUnavailable: true } : {}),
    })));
  }));

  router.post(collection, verified('acl', async (req, res, workflowId, repo) => {
    const { botId = null, botOwnerId, canView, canExecute, canEdit } = req.body ?? {};
    if (typeof botOwnerId !== "string" || !botOwnerId.trim() || (botId !== null && (typeof botId !== "string" || !botId.trim())) ||
        !isFlag(canView) || !isFlag(canExecute) || !isFlag(canEdit)) {
      res.status(400).json({ error: "Bad Request", message: "Expected an owner, a Bot ID or null and three 0/1 access flags" });
      return;
    }
    try {
      const permissionId = await repo.createManagedPermission({
        bot_id: botId, bot_owner_id: botOwnerId, workflow_id: workflowId,
        can_view: canView, can_execute: canExecute, can_edit: canEdit,
      });
      if (permissionId === null) {
        res.status(404).json({ error: "Not Found", message: "Workflow not found" });
        return;
      }
      workflowsCache.invalidate();
      res.status(201).json({ ok: true, permissionId });
    } catch (error) {
      if (!(error instanceof BotPermissionAlreadyExists)) throw error;
      res.status(409).json({ error: "Conflict", message: "Permission record already exists" });
    }
  }));

  router.delete(base, verified('acl', async (req, res, workflowId, repo) => {
    const permissionId = permissionIdFrom(req);
    if (permissionId === null) {
      res.status(400).json({ error: "Bad Request", message: "Expected a positive permission ID" });
      return;
    }
    if (!await repo.deleteManagedPermission(permissionId, workflowId)) {
      res.status(404).json({ error: "Not Found", message: "Permission record not found" });
      return;
    }
    workflowsCache.invalidate();
    res.json({ ok: true });
  }));

  router.get(`${management}/releases`, verified('read', async (req, res, workflowId) => {
    if (!history) {
      res.status(503).json({ error: "Service Unavailable" });
      return;
    }
    const rawLimit = req.query.limit ?? "50";
    if (typeof rawLimit !== "string" || !/^\d{1,3}$/.test(rawLimit) || Number(rawLimit) < 1 || Number(rawLimit) > 100) {
      res.status(400).json({ error: "Bad Request", message: "limit must be an integer from 1 to 100" });
      return;
    }
    const [rows, active] = await Promise.all([
      history.listPublishedVersions(workflowId, Number(rawLimit)),
      history.findActiveVersionSummary(workflowId),
    ]);
    res.json({
      workflowId,
      versions: rows.map(row => ({
        version: row.version, deployNumber: row.deploy_number, tagName: row.tag_name,
        releaseId: row.release_id, isActive: !!row.is_active, gmtCreate: toEpochSec(row.gmt_create),
      })),
      active: active ? { version: active.version, deployNumber: active.deploy_number, tagName: active.tag_name } : null,
    });
  }));

  // An edit targets the displayed row. Do not use the legacy upsert here:
  // that endpoint writes to the current env, which can be a different row.
  router.put(`${base}/access`, verified('acl', async (req, res, workflowId, repo) => {
    const permissionId = permissionIdFrom(req);
    const { canView, canExecute, canEdit } = req.body ?? {};
    if (permissionId === null || !isFlag(canView) || !isFlag(canExecute) || !isFlag(canEdit)) {
      res.status(400).json({ error: "Bad Request", message: "Expected a permission ID and three 0/1 access flags" });
      return;
    }
    const saved = await repo.updateAccessById(permissionId, workflowId, {
      can_view: canView, can_execute: canExecute, can_edit: canEdit,
    });
    if (!saved) {
      res.status(404).json({ error: "Not Found", message: "Permission record not found" });
      return;
    }
    workflowsCache.invalidate();
    res.json({ ok: true });
  }));

  router.put(`${base}/version-config`, verified('bind', async (req, res, workflowId, repo, access) => {
    const permissionId = permissionIdFrom(req);
    const { bindingEnabled, versionMode, primaryReleaseId = null, expectedRevision } = req.body ?? {};
    const revisionValid = expectedRevision === null || (typeof expectedRevision === "string" && /^[1-9]\d{0,18}$/.test(expectedRevision));
    if (permissionId === null || !revisionValid || !isFlag(bindingEnabled) || (versionMode !== "follow" && versionMode !== "lock") ||
        (versionMode === "follow" ? primaryReleaseId !== null : typeof primaryReleaseId !== "string" || !/^[1-9]\d{0,18}$/.test(primaryReleaseId))) {
      res.status(400).json({ error: "Bad Request", message: "Expected 0/1 enabled, follow with null release or lock with decimal release ID, and expectedRevision" });
      return;
    }
    if (versionMode === "lock" && !history) {
      res.status(503).json({ error: "Service Unavailable", message: "Workflow history database not configured" });
      return;
    }
    try {
      const saved = await repo.updateVersionConfiguration(permissionId, workflowId, {
        binding_enabled: bindingEnabled,
        version_mode: versionMode,
        primary_release_id: primaryReleaseId,
        expected_revision: expectedRevision,
      }, (id, releaseId) => history?.isPublishedRelease(id, releaseId) ?? Promise.resolve(false), access);
      if (!saved) {
        res.status(404).json({ error: "Not Found", message: "Permission record not found" });
        return;
      }
      res.json({ ok: true, permissionId: saved.id, ...toBotPermissionDto(saved) });
    } catch (error) {
      if (error instanceof WorkflowBindingAccessDenied) {
        res.status(403).json({ error: 'Forbidden', message: 'Bot 权限已变更，请刷新后重试' });
        return;
      }
      if (error instanceof WorkflowVersionConfigurationConflict) {
        res.status(409).json({ error: "Conflict", code: "BINDING_CHANGED", message: "版本配置已更新，请刷新后重试" });
        return;
      }
      if (!(error instanceof InvalidWorkflowVersionConfiguration)) throw error;
      res.status(400).json({ error: "Bad Request", message: error.message });
    }
  }));
  return router;
}
