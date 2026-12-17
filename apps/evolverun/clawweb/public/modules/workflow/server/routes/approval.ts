import { INVALID_AUDITED_APPROVAL_OUTPUT } from '../contracts/audited-retry-approval.js';
import { publicApprovalDeliveryMode } from '../repositories/approval-card-repository.js';
/**
 * Approval API routes — card-web delivery endpoints.
 *
 * Shared approval endpoints; the host supplies platform-specific identity exchange.
 *   GET  /api/approval/:id             — get approval details
 *   GET  /api/approval/by-flow/:flowId  — list approval details for a run
 *   POST /api/approval/:id/resolve     — execute an authorized approval action
 *   GET  /api/approval/:id/status      — poll approval status
 *
 * All data is read from/written to the approval_cards database table.
 * workflow runtime creates the row when sending the approval; clawweb serves the UI
 * and records the action; workflow runtime polls the DB to detect resolution.
 */

import { Router, type Request, type Response, type ErrorRequestHandler } from "express";
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import { ApprovalCardRepository, type ApprovalCardRow } from "../repositories/approval-card-repository.js";
import { asyncHandler } from "@avernet/clawweb-shared/server/middleware/async-handler";
import { parseApprovalCardContent } from "../../shared/approval-display.js";
import { approvalOrigins, isTrustedApprovalRead, type ApprovalOriginOptions } from "./approval-read-origin.js";
import { invalidateResolvedCache } from "./internal/approval-cards.js";
import { normalizeApprovalEmployee } from "../services/approval-workbench.js";

export type ApprovalIdentityResult =
  | { ok: true; userId: string }
  | { ok: false; error: string };

export type ApprovalRouterOptions = ApprovalOriginOptions & {
  dingTalk?: {
    clientId: string;
    corpId: string;
    exchangeAuthCode: (authCode: string) => Promise<ApprovalIdentityResult>;
  };
  resolveSessionIdentity?: (request: Request) => Promise<ApprovalIdentityResult>;
};

// ── Route factory ──────────────────────────────────────────────────────

export function createApprovalRouter(db: IDatabase, options: ApprovalRouterOptions = {}): Router {
  const router = Router();
  const repo = new ApprovalCardRepository(db);
  const trustedOrigins = approvalOrigins(options);
  const useDirectOrigin = options.publicBaseUrl === undefined && options.trustedOrigins === undefined;

  async function resolveRecipientViewer(req: Request): Promise<string> {
    // As with the existing session CSRF check, only Express's explicitly
    // trusted protocol may be used in the direct-host fallback. Never read raw forwarding headers.
    const host = useDirectOrigin ? req.get("host") : undefined;
    const directOrigin = host ? `${req.protocol}://${host}` : undefined;
    if (!isTrustedApprovalRead(req, trustedOrigins, directOrigin)) return "";
    try {
      const identity = await options.resolveSessionIdentity?.(req);
      return identity?.ok ? identity.userId.trim() : "";
    } catch {
      // Failure to verify disables the optional projection, not the existing card view.
      return "";
    }
  }

  function visibleNotificationRecipients(card: ApprovalCardRow, viewer: string) {
    if (!viewer) return {};
    const ids = card.notification_ids == null ? null : card.notification_ids.split(",").map(id => id.trim());
    const notificationIds = ids?.filter(Boolean) ?? null;
    if (!repo.isApprover(card, viewer) && !notificationIds?.some(id =>
      normalizeApprovalEmployee(id) === normalizeApprovalEmployee(viewer))) return {};

    const names = card.notification_names?.split(",");
    return {
      notificationIds,
      // Drop an empty ID and its name together, and retain blank names for UI ID fallback.
      notificationNames: names && ids ? ids.flatMap((id, index) => id ? [names[index]?.trim() ?? ""] : []) : null,
    };
  }

  type ResolveBody = {
    action: "approve" | "reject";
    comment?: string;
    detail?: Record<string, unknown>;
  };

  function parseResolveRequest(req: Request, res: Response): { id: number; body: ResolveBody } | null {
    const rawId = String(req.params.id);
    const id = Number(rawId);
    if (!/^\d+$/.test(rawId) || !Number.isSafeInteger(id) || id <= 0) {
      res.status(400).json({ error: "Bad Request", message: "无效的审批 ID" });
      return null;
    }
    const { action, comment, detail } = req.body as Partial<ResolveBody>;
    if (!action || (action !== "approve" && action !== "reject")) {
      res.status(400).json({ error: "Bad Request", message: "action 必须是 'approve' 或 'reject'" });
      return null;
    }
    return { id, body: { action, comment, detail } };
  }

  async function recordVerifiedAction(
    id: number,
    empId: string,
    body: ResolveBody,
    res: Response,
  ): Promise<void> {
    const { action, comment, detail } = body;
    const commentToStore = (detail && typeof detail === "object" && Object.keys(detail).length > 0)
      ? JSON.stringify({ note: comment ?? "", detail })
      : (comment ?? undefined);

    const result = await repo.recordAction(id, empId, action, commentToStore);
    invalidateResolvedCache();

    if (!result.ok && result.error) {
      if (result.code === INVALID_AUDITED_APPROVAL_OUTPUT) {
        res.status(400).json({ error: 'Bad Request', code: result.code, message: result.error });
        return;
      }
      if (result.error === "审批记录未找到") {
        res.status(404).json({ error: "Not Found", message: result.error });
        return;
      }
      if (result.error === "您不是此审批的授权审批人") {
        res.status(403).json({ error: "Forbidden", message: result.error });
        return;
      }
      if (result.error === "审批已处理" || result.error === "审批状态已变更，请刷新后重试"
        || result.error === "您已处理此审批，请刷新工作台" || result.error === "该审批已过期或未绑定当前重试") {
        res.status(409).json({
          error: "Conflict",
          message: result.error,
          status: result.status,
          approvedBy: result.approvedBy,
          rejectedBy: result.rejectedBy,
        });
        return;
      }
      res.status(500).json({ error: "Internal Error", message: result.error });
      return;
    }

    res.json({
      ok: true,
      action,
      status: result.status,
      approvedBy: result.approvedBy,
      rejectedBy: result.rejectedBy,
      comment: comment ?? null,
    });
  }

  router.get("/auth/dingtalk/config", (_req: Request, res: Response) => {
    const config = options.dingTalk;
    if (!config?.clientId || !config.corpId) {
      res.status(503).json({ error: "Service Unavailable", message: "钉钉免登未配置" });
      return;
    }
    res.json({ clientId: config.clientId, corpId: config.corpId });
  });

  /**
   * GET /api/approval/by-flow/:flowId — list approval cards for a run
   *
   * Returns all approval cards associated with the given flow_id (run ID),
   * newest first. Each card has the same shape as GET /api/approval/:id.
   */
  router.get("/by-flow/:flowId", asyncHandler(async (req: Request, res: Response) => {
    const flowId = String(req.params.flowId);
    if (!flowId) {
      res.status(400).json({ error: "Bad Request", message: "缺少 flowId" });
      return;
    }

    res.setHeader("Cache-Control", "no-store");
    const viewer = await resolveRecipientViewer(req);
    const cards = await repo.findByFlowId(flowId, { includeNotificationRecipients: Boolean(viewer) });
    const empId = String(req.query.empId ?? "");

    const items = cards.map((card) => {
      const isApprover = empId ? repo.isApprover(card, empId) : false;
      const approvedBy = repo.parseList(card.approved_by);
      const rejectedBy = repo.parseList(card.rejected_by);
      const approverIds = repo.parseList(card.approver_ids);
      const approverNames = card.approver_names
        ? card.approver_names.split(",").map((s) => s.trim())
        : approverIds;
      const { fields: cardFields, sections, display } = parseApprovalCardContent(card.card_fields_json);

      const item: Record<string, unknown> = {
        id: card.id,
        flowId: card.flow_id,
        nodeId: card.node_id,
        workflowId: card.workflow_id,
        workflowTitle: card.workflow_title,
        approvalType: card.approval_type,
        message: card.message,
        cardFields,
        ...(display ? { display } : {}),
        approverIds,
        approverNames,
        ...visibleNotificationRecipients(card, viewer),
        approvalPolicy: card.approval_policy,
        approvedBy,
        rejectedBy,
        status: card.status,
        deliveryMode: publicApprovalDeliveryMode(card.delivery_mode),
        createdAt: card.created_at,
        resolvedAt: card.resolved_at,
        isApprover,
      };
      if (sections) item.sections = sections;
      return item;
    });

    res.json({ items });
  }));

  /**
   * GET /api/approval/:id — get approval details
   *
   * Query param: empId (optional) — retained only as an untrusted display hint for old clients
   *
   * Returns the approval card data including card fields, approvers, and status.
   * empId is not required to view the card and never authorizes an action.
   *
   * card_fields_json supports two shapes:
   *   - Legacy: Array<{label, value}> → rendered as traditional card
   *   - Section mode: {fields: [...], sections: [...]} → rendered as interactive section card
   */
  router.get("/:id", asyncHandler(async (req: Request, res: Response) => {
    const id = parseInt(String(req.params.id), 10);
    if (Number.isNaN(id)) {
      res.status(400).json({ error: "Bad Request", message: "无效的审批 ID" });
      return;
    }

    res.setHeader("Cache-Control", "no-store");
    const viewer = await resolveRecipientViewer(req);
    const card = await repo.findById(id, { includeNotificationRecipients: Boolean(viewer) });
    if (!card) {
      res.status(404).json({ error: "Not Found", message: "审批记录未找到" });
      return;
    }

    const empId = String(req.query.empId ?? "");
    const isApprover = empId ? repo.isApprover(card, empId) : false;

    const approvedBy = repo.parseList(card.approved_by);
    const rejectedBy = repo.parseList(card.rejected_by);
    const approverIds = repo.parseList(card.approver_ids);
    const approverNames = card.approver_names
      ? card.approver_names.split(",").map((s) => s.trim())
      : approverIds;

    const { fields: cardFields, sections, display } = parseApprovalCardContent(card.card_fields_json);

    // Parse structured comment (detail + note) for resolved cards
    let comment: string | undefined = card.comment ?? undefined;
    let note: string | undefined;
    let detail: unknown | undefined;
    if (comment && comment.trim().startsWith("{")) {
      try {
        const parsed = JSON.parse(comment);
        if (parsed && typeof parsed === "object" && parsed.detail) {
          note = parsed.note ?? undefined;
          detail = parsed.detail;
        }
      } catch {
        // Not structured, keep raw comment
      }
    }

    const response: Record<string, unknown> = {
      id: card.id,
      flowId: card.flow_id,
      nodeId: card.node_id,
      workflowId: card.workflow_id,
      workflowTitle: card.workflow_title,
      approvalType: card.approval_type,
      message: card.message,
      cardFields,
      ...(display ? { display } : {}),
      approverIds,
      approverNames,
      ...visibleNotificationRecipients(card, viewer),
      approvalPolicy: card.approval_policy,
      approvedBy,
      rejectedBy,
      status: card.status,
      deliveryMode: publicApprovalDeliveryMode(card.delivery_mode),
      createdAt: card.created_at,
      resolvedAt: card.resolved_at,
      isApprover,
      empId: empId || undefined,
    };
    if (sections) response.sections = sections;
    if (comment) response.comment = comment;
    if (note) response.note = note;
    if (detail) response.detail = detail;

    res.json(response);
  }));

  /**
   * POST /api/approval/:id/resolve — execute approval action
   *
   * Body: { authCode: string, action: "approve" | "reject", comment?: string }
   *
   * 1. Exchange the short-lived authCode and verify the authenticated user is an approver
   * 2. Record the action in the DB
   * 3. Evaluate approval policy
   * 4. Update status if policy is met
   * No external callback — workflow runtime polls the DB.
   */
  router.post("/:id/resolve", asyncHandler(async (req: Request, res: Response) => {
    const parsed = parseResolveRequest(req, res);
    if (!parsed) return;
    const { authCode } = req.body as {
      authCode?: string;
    };

    if (!authCode) {
      res.status(401).json({ error: "Unauthorized", message: "无法验证钉钉身份" });
      return;
    }

    if (!options.dingTalk) {
      res.status(503).json({ error: "Service Unavailable", message: "钉钉免登未配置" });
      return;
    }

    const identity = await options.dingTalk.exchangeAuthCode(authCode);
    if (identity.ok === false) {
      res.status(401).json({ error: "Unauthorized", message: identity.error });
      return;
    }
    await recordVerifiedAction(parsed.id, identity.userId, parsed.body, res);
  }));

  /** POST /api/approval/:id/resolve/session — resolve from a server-verified ClawWeb session. */
  router.post("/:id/resolve/session", asyncHandler(async (req: Request, res: Response) => {
    // Session cookies are ambient credentials: the actual UI's legacy endpoint
    // needs its own CSRF boundary. Never trust arbitrary forwarded-host headers.
    // Behind ingress the host must preserve Host and supply the correct protocol
    // through Express's explicitly trusted proxy setup, otherwise fail closed.
    const host = req.get("host"), fetchSite = req.get("sec-fetch-site");
    const expectedOrigin = host ? `${req.protocol}://${host}` : "";
    if (!expectedOrigin || req.get("origin") !== expectedOrigin || (fetchSite && fetchSite !== "same-origin")) {
      res.setHeader("Cache-Control", "no-store");
      res.status(403).json({ error: "Forbidden", message: "审批请求来源不可信" });
      return;
    }
    const parsed = parseResolveRequest(req, res);
    if (!parsed) return;
    if (!options.resolveSessionIdentity) {
      res.status(503).json({ error: "Service Unavailable", message: "ClawWeb 登录认证未配置" });
      return;
    }
    const identity = await options.resolveSessionIdentity(req);
    if (identity.ok === false) {
      res.status(401).json({ error: "Unauthorized", message: identity.error });
      return;
    }
    await recordVerifiedAction(parsed.id, identity.userId, parsed.body, res);
  }));

  /**
   * GET /api/approval/:id/status — poll approval status
   *
   * Lightweight endpoint for status polling (no card data, just status).
   */
  router.get("/:id/status", asyncHandler(async (req: Request, res: Response) => {
    const id = parseInt(String(req.params.id), 10);
    if (Number.isNaN(id)) {
      res.status(400).json({ error: "Bad Request", message: "无效的审批 ID" });
      return;
    }

    const card = await repo.findById(id);
    if (!card) {
      res.status(404).json({ error: "Not Found", message: "审批记录未找到" });
      return;
    }

    res.json({
      id: card.id,
      flowId: card.flow_id,
      nodeId: card.node_id,
      status: card.status,
      approvalPolicy: card.approval_policy,
      approvedBy: repo.parseList(card.approved_by),
      rejectedBy: repo.parseList(card.rejected_by),
      resolvedAt: card.resolved_at,
    });
  }));

  // Do not forward raw driver errors to a host error logger or Express's default
  // development handler: either may serialize SQL, parameters and error stacks.
  const handleApprovalError: ErrorRequestHandler = (_error, _req, res, next) => {
    console.error("[approval] operation failed");
    if (res.headersSent) { next(new Error("Approval operation failed")); return; }
    res.setHeader("Cache-Control", "no-store");
    res.status(503).json({ error: "Service Unavailable", message: "Approval operation failed" });
  };
  router.use(handleApprovalError);
  return router;
}
