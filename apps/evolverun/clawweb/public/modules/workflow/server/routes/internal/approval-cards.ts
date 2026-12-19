/**
 * Internal API routes for approval_cards — write operations for workflow runtime.
 *
 * Endpoints:
 *   POST /             — insert a new approval card
 *   GET  /resolved     — find resolved card-web cards for workflow runtime to process
 *   POST  /:id/processed — mark a card as processed
 */
import { Router, type Request, type Response } from "express";
import { AUDITED_CARD_WEB_MODE, AuditedApprovalWriteConflict, ApprovalCardRepository } from "../../repositories/approval-card-repository.js";
import { offReadyPollPolicy, type ReadyPollPolicy } from "../../config/approval-ready-polling.js";
import { batchReadyPolls } from "../../services/approval-ready-batch.js";
import { ApprovalPollUnavailable, type ReaderService } from "../../services/approval-ready-polling.js";
import { apiLog } from "../internal-logger.js";
import { asyncHandler } from "@avernet/clawweb-shared/server/middleware/async-handler";

// ── Resolved-cards cache ───────────────────────────────────────────────
// workflow runtime's card-web-poller hits GET /resolved at high frequency.
// Decisions, acknowledgments, and run status changes affect the result set.
// A short TTL cache dramatically reduces DB load without meaningful
// latency impact — the poller already runs on 60s+ intervals.

const RESOLVED_CACHE_TTL_MS = 30_000; // 30 seconds
const MAX_RESOLVED_LIMIT = 200;

function parseReadyResolvedLimit(req: Request): number | null {
  // Read wire keys: simple parsers leave limit[] literal; others may collapse duplicates.
  const entries = [...new URL(req.originalUrl, "http://localhost").searchParams]
    .filter(([key]) => key === "limit" || key.startsWith("limit["));
  if (!entries.length) return 50;
  if (entries.length !== 1 || entries[0][0] !== "limit" || !/^\d+$/.test(entries[0][1])) return null;
  const limit = Number(entries[0][1]);
  return Number.isSafeInteger(limit) && limit >= 1 && limit <= MAX_RESOLVED_LIMIT ? limit : null;
}

/** ClawMind's API writer rejects success responses that omit this handshake. */
const APPROVAL_INPUT_SNAPSHOT_CAPABILITY = "approval-input-snapshot-v45";

/** New-card and pending-retry responses expose the same immutable snapshot protocol. */
function approvalCardCreationData(id: number): { id: number; snapshot_capability: string } {
  return { id, snapshot_capability: APPROVAL_INPUT_SNAPSHOT_CAPABILITY };
}

type CachedResult = { data: unknown; timestamp: number };

let resolvedCacheGeneration = 0;

/** All mounted readers observe invalidation, but never share payloads across stores. */
export function invalidateResolvedCache(): void { resolvedCacheGeneration++; }

/** Match the engine's immutable storage pairs, not role/permission normalization. */
function sameNotificationPairs(
  stored: { notification_ids?: string | null; notification_names?: string | null },
  reported: Array<{ id: string; name: string }> | undefined,
): boolean {
  if (stored.notification_ids == null || reported === undefined) {
    return stored.notification_ids == null && stored.notification_names == null && reported === undefined;
  }
  // Incomplete historical pairings cannot be guessed from current names or IDs.
  if (stored.notification_names == null) return false;
  // Non-card-web writers may explicitly report a known empty list.
  if (stored.notification_ids === "" && stored.notification_names === "") return reported.length === 0;
  const ids = stored.notification_ids.split(","), names = stored.notification_names.split(",");
  if (ids.length !== names.length) return false;
  // Order is immaterial; exact ID/name pairs and duplicate multiplicity are not.
  // Leading-zero normalization belongs to authority checks, not immutable metadata.
  const key = (pairs: string[][]) => JSON.stringify(pairs.map(pair => JSON.stringify(pair)).sort());
  return key(ids.map((id, index) => [id, names[index]])) === key(reported.map(person => [person.id, person.name]));
}

const legacyOnly = offReadyPollPolicy();

/** The host supplies a stable in-memory snapshot per policy epoch. Unwired hosts stay on legacy. */
export function createInternalApprovalCardsRouter(approvalCardRepo: ApprovalCardRepository | null,
  currentPolicy: () => ReadyPollPolicy = () => legacyOnly): Router {
  const router = Router();
  let ready: ReaderService;
  let localPolicy = currentPolicy();
  const cache = new Map<string, CachedResult>();
  const inFlight = new Map<string, Promise<unknown>>();
  let localGeneration = resolvedCacheGeneration;

  /** POST / — insert a new approval card */
  router.post("/", asyncHandler(async (req: Request, res: Response) => {
    if (!approvalCardRepo) {
      apiLog("WRITE", "/approval-cards", { status: 503, error: "Database not configured" }, undefined, res);
      res.status(503).json({ success: false, error: "Service Unavailable", message: "Database not configured" });
      return;
    }

    // Legacy engines send SQL NULL for absent optional display fields.
    // Normalize only those legacy fields; explicit NULL notification lists remain invalid.
    const body = { ...(req.body ?? {}) } as Record<string, unknown>;
    for (const field of ["workflow_title", "approval_type", "message", "card_fields_json",
      "approver_names", "approval_policy", "delivery_mode"]) {
      if (body[field] === null) delete body[field];
    }
    const {
        flow_id,
        node_id,
        workflow_id,
        workflow_title,
        approval_type,
        message,
        card_fields_json,
        approver_ids,
        approver_names,
        notification_ids,
        notification_names,
        approval_policy,
        delivery_mode,
      } = body as {
        flow_id?: string;
        node_id?: string;
        workflow_id?: string;
        workflow_title?: string;
        approval_type?: string;
        message?: string;
        card_fields_json?: string;
        approver_ids?: string;
        approver_names?: string;
        notification_ids?: string;
        notification_names?: string;
        approval_policy?: string;
        delivery_mode?: string;
        [key: string]: unknown;
      };

    try {
      const badRequest = (message: string) => {
        apiLog("WRITE", "/approval-cards", { httpStatus: 400 });
        res.status(400).json({ success: false, error: "Bad Request", message });
      };
      if (![flow_id, node_id, workflow_id, approver_ids].every(value => typeof value === "string" && value.trim())) {
        badRequest("Missing required fields: flow_id, node_id, workflow_id, approver_ids");
        return;
      }
      if ([workflow_title, approval_type, message, card_fields_json, approver_names,
        notification_ids, notification_names, approval_policy, delivery_mode]
        .some(value => value !== undefined && typeof value !== "string")) {
        badRequest("Optional card fields and recipient lists must be strings");
        return;
      }
      if (delivery_mode === AUDITED_CARD_WEB_MODE) {
        badRequest("Reserved approval delivery mode");
        return;
      }
      if (notification_names !== undefined && notification_ids === undefined) {
        badRequest("notification_names requires notification_ids");
        return;
      }
      // Pair names with ORIGINAL CSV slots before filtering blank IDs.
      const people = (ids: string, csvNames?: string) => {
        const names = csvNames?.split(",").map(name => name.trim());
        return ids.split(",").map((id, index) => ({
          id: id.trim(), name: names?.[index] || id.trim(),
        })).filter(person => person.id);
      };
      const approvers = people(approver_ids, approver_names);
      const recipients = notification_ids === undefined ? undefined : people(notification_ids, notification_names);
      if (!approvers.length || ((delivery_mode ?? "card-web") === "card-web" && recipients?.length === 0)) {
        badRequest("card-web requires nonempty approver_ids and notification_ids when supplied");
        return;
      }
      let cardFields: unknown;
      try { cardFields = card_fields_json ? JSON.parse(card_fields_json) : undefined; }
      catch {
        badRequest("card_fields_json must be valid JSON");
        return;
      }
      // Counts only: no body previews, input, display content, names or raw DB errors.
      apiLog("WRITE", "/approval-cards", {
        approverCount: approvers.length, notificationCount: recipients?.length ?? null,
      });

      // Idempotency: if a pending card already exists for this (flow, node),
      // reuse it instead of inserting a duplicate. A second lookup inside the
      // repository transaction closes the write/write race that can race past this read.
      const existing = await approvalCardRepo.findPendingForCreation(flow_id, node_id);
      if (existing) {
        if (!sameNotificationPairs(existing, recipients)) {
          apiLog("WRITE", "/approval-cards", { httpStatus: 409, id: existing.id });
          res.status(409).json({ success: false, error: "Conflict", code: "NOTIFICATION_RECIPIENTS_RECONCILE_REQUIRED",
            message: "Pending approval notification recipient IDs/names differ or are unknown; explicit reconciliation required before notification" });
          return;
        }
        apiLog("WRITE", "/approval-cards", { httpStatus: 200, id: existing.id, note: "existing pending card" });
        res.status(200).json({ success: true, data: approvalCardCreationData(existing.id) });
        return;
      }

      // Pending reconciliation and insertion run in one repository transaction.
      // A racing worker either waits for this owner's flow-row lock or reuses
      // the row it committed; it can never leave a second pending card.
      const creation = await approvalCardRepo.createWithReconciliation({
        flowId: flow_id,
        nodeId: node_id,
        workflowId: workflow_id,
        workflowTitle: workflow_title,
        approvalType: approval_type,
        message,
        cardFields,
        approverIds: approvers.map((approver) => approver.id),
        approverNames: approvers.map((approver) => approver.name),
        notificationIds: recipients?.map(person => person.id),
        notificationNames: recipients?.map(person => person.name),
        approvalPolicy: approval_policy ?? "any",
        deliveryMode: delivery_mode ?? "card-web",
      });
      if (!creation.inserted) {
        const existing = creation.existing!;
        if (!sameNotificationPairs(existing, recipients)) {
          apiLog("WRITE", "/approval-cards", { httpStatus: 409, id: existing.id });
          res.status(409).json({ success: false, error: "Conflict", code: "NOTIFICATION_RECIPIENTS_RECONCILE_REQUIRED",
            message: "Pending approval notification recipient IDs/names differ or are unknown; explicit reconciliation required before notification" });
          return;
        }
        apiLog("WRITE", "/approval-cards", { httpStatus: 200, id: existing.id, note: "existing pending card" });
        res.status(200).json({ success: true, data: approvalCardCreationData(existing.id) });
        return;
      }
      const id = creation.id; // A newly inserted pending card cannot enter the resolved set.
      res.status(201).json({ success: true, data: approvalCardCreationData(id) });
    } catch (error) {
      if (error instanceof AuditedApprovalWriteConflict) {
        res.status(409).json({ success: false, error: "Conflict", code: "AUDITED_RETRY_OWNER", message: "Approval is owned by an audited retry" });
        return;
      }
      // Driver diagnostics may include interpolated launch input; neither logs nor
      // responses should reflect them. The repository still rejects DB failures.
      // The shared logger synthesizes stacks for 500s; keep this failure operation-only.
      console.error("[approval-cards] insert failed");
      res.status(500).json({ success: false, error: "Internal Server Error", message: "Approval card creation failed" });
    }
  }));

  /** GET /resolved — find resolved card-web cards for workflow runtime polling */
  router.get("/resolved", asyncHandler(async (req: Request, res: Response) => {
    try {
      const policy = currentPolicy();
      if (policy.mode === 'unknown') throw new ApprovalPollUnavailable('Approval polling policy unavailable');
      const readyLimit = policy.mode === 'ready' ? parseReadyResolvedLimit(req) : undefined;
      if (readyLimit === null) {
        res.status(400).json({ success: false, error: "Bad Request", message: `limit must be a decimal integer from 1 to ${MAX_RESOLVED_LIMIT}` });
        return;
      }
      if (!approvalCardRepo) {
        res.status(503).json({ success: false, error: "Service Unavailable", message: "Database not configured" });
        return;
      }

      // OFF preserves HEAD's permissive query coercion and has no new upper bound.
      const limit = readyLimit ?? (parseInt(req.query.limit as string, 10) || 50);
      const botId = typeof req.query.botId === "string" && req.query.botId.trim()
        ? req.query.botId.trim()
        : undefined;
      const generation = resolvedCacheGeneration;
      if (localGeneration !== generation || localPolicy !== policy) {
        cache.clear(); inFlight.clear(); localGeneration = generation; localPolicy = policy;
      }
      // Shadow comparisons are offline diagnostics, not an HTTP polling mode.
      if (policy.mode === 'ready') {
        ready ??= batchReadyPolls(approvalCardRepo.createReadyPoller('ready'));
        res.json({ success: true, data: await ready(limit, botId) });
        return;
      }
      // Same mount (and therefore DB/auth boundary), scope, limit and generation only.
      const key = JSON.stringify([botId ?? null, limit]);
      const cached = cache.get(key);
      if (cached && Date.now() - cached.timestamp <= RESOLVED_CACHE_TTL_MS) { res.json(cached.data); return; }
      cache.delete(key);
      let pending = inFlight.get(key);
      if (!pending) {
        const query = approvalCardRepo.findResolvedCardWeb(limit, botId).then(data => {
          const body = { success: true, data };
          if (generation === resolvedCacheGeneration && policy === currentPolicy()) {
            if (cache.size >= 512) cache.delete(cache.keys().next().value);
            cache.set(key, { data: body, timestamp: Date.now() });
          }
          return body;
        }).finally(() => { if (inFlight.get(key) === query) inFlight.delete(key); });
        inFlight.set(key, query); pending = query;
      }
      res.json(await pending);
    } catch (error) {
      if (error instanceof ApprovalPollUnavailable) {
        res.set('Retry-After', '2').status(503).json({ success: false, error: 'Service Unavailable', message: 'Approval poll temporarily unavailable' });
        return;
      }
      res.status(500).json({ success: false, error: "Internal Server Error", message: "Approval card operation failed" });
    }
  }));

  /** POST /:id/processed — mark a card as processed */
  router.post("/:id/processed", asyncHandler(async (req: Request, res: Response) => {
    if (!approvalCardRepo) {
      res.status(503).json({ success: false, error: "Service Unavailable", message: "Database not configured" });
      return;
    }

    try {
      const rawId = String(req.params.id);
      const id = Number(rawId);
      if (!/^\d+$/.test(rawId) || !Number.isSafeInteger(id) || id <= 0) {
        res.status(400).json({ success: false, error: "Bad Request", message: "Invalid id" });
        return;
      }
      const body: unknown = req.body === undefined ? {} : req.body;
      if (body === null || typeof body !== "object" || Object.getPrototypeOf(body) !== Object.prototype) {
        res.status(400).json({ success: false, error: "Bad Request", message: "Expected a plain JSON object" });
        return;
      }
      const hasConsumed = Object.hasOwn(body, "consumed");
      const consumed = hasConsumed && (body as Record<string, unknown>).consumed === true;
      if (hasConsumed && !consumed) {
        res.status(400).json({ success: false, error: "Bad Request", message: "consumed must be true when supplied" });
        return;
      }

      const processed = await approvalCardRepo.markProcessed(id, consumed);
      if (!processed) {
        res.status(409).json({ success: false, error: "Conflict", message: "Card not found or not a resolved card-web approval" });
        return;
      }
      // Old pollers ACK even failed callbacks; only explicit consumption changes delivery.
      if (consumed) invalidateResolvedCache();
      res.json({ success: true });
    } catch {
      res.status(500).json({ success: false, error: "Internal Server Error", message: "Approval card operation failed" });
    }
  }));

  return router;
}
