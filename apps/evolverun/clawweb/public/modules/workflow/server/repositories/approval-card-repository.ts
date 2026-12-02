/**
 * Approval card repository — DB-backed CRUD for card-web approval cards.
 *
 * Table: approval_cards
 *   - id: auto-increment primary key (used in URLs: /approval/:id)
 *   - flow_id, node_id, workflow_id: link back to workflow runtime workflow
 *   - card_fields_json: JSON array of {label, value} for display
 *   - approver_ids: comma-separated empIds
 *   - approved_by / rejected_by: comma-separated empIds (appended on action)
 *   - status: pending | approved | rejected
 *   - processed_at: nullable unix-seconds acknowledgment by the workflow runtime
 */

import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import { captureApprovalInputSnapshot } from "@avernet/clawweb-shared/server/approval-input-snapshot";

function logDbError(context: "create" | "recordAction"): void {
  // Driver errors can contain interpolated SQL with launch inputs or credentials.
  // Preserve the rejection for callers, but never log raw driver diagnostics here.
  console.error(`[approval-card] ${context} failed`);
}

// ── Types ──────────────────────────────────────────────────────────────

export type ApprovalCardRow = {
  id: number;
  flow_id: string;
  node_id: string;
  workflow_id: string;
  workflow_title: string | null;
  approval_type: string | null;
  message: string | null;
  card_fields_json: string | null;
  approver_ids: string;
  approver_names: string | null;
  approval_policy: string;
  approved_by: string;
  rejected_by: string;
  status: string;
  delivery_mode: string;
  created_at: number;
  resolved_at: number | null;
  /** Durable consumption timestamp in unix seconds; absent in legacy response shapes. */
  processed_at?: number | null;
  /** Structured or plain-text comment from the approver. */
  comment: string | null;
  gmt_create?: number | string;
  gmt_modified?: number | string;
  /** Stored delivery targets, excluded from the default reader and poller projections. */
  notification_ids?: string | null;
  notification_names?: string | null;
};

export type ApprovalCardCreate = {
  flowId: string;
  nodeId: string;
  workflowId: string;
  workflowTitle?: string;
  approvalType?: string;
  message?: string;
  /** Legacy shape: Array<{label, value}> or unified shape: {fields, sections}. */
  cardFields?: unknown;
  approverIds: string[];
  approverNames?: string[];
  /** Omitted: unknown, persisted as NULL. Explicit empty is invalid for card-web. */
  notificationIds?: string[];
  notificationNames?: string[];
  approvalPolicy?: string;
  deliveryMode?: string;
};

export type ApprovalActionResult = {
  ok: boolean;
  status: "pending" | "approved" | "rejected";
  approvedBy: string[];
  rejectedBy: string[];
  error?: string;
};

/** Explicit legacy wire shape; adding storage columns must not widen public/poller reads. */
export const APPROVAL_CARD_LEGACY_COLUMNS = [
  "id", "flow_id", "node_id", "workflow_id", "workflow_title", "approval_type",
  "message", "card_fields_json", "approver_ids", "approver_names", "approval_policy",
  "approved_by", "rejected_by", "status", "delivery_mode", "created_at", "resolved_at",
  "comment", "gmt_create", "gmt_modified", "processed_at",
] as const;

/** Opt-in only: workbench stores must use this projection behind their own authorization. */
export const APPROVAL_CARD_WORKBENCH_COLUMNS = [
  ...APPROVAL_CARD_LEGACY_COLUMNS,
  "params_json", "input_json", "input_snapshot_at", "notification_ids", "notification_names",
] as const;

export function approvalCardLegacyProjection(alias?: string): string {
  return APPROVAL_CARD_LEGACY_COLUMNS.map(column => alias ? `${alias}.${column}` : column).join(", ");
}

export function approvalCardWorkbenchProjection(alias?: string): string {
  return APPROVAL_CARD_WORKBENCH_COLUMNS.map(column => alias ? `${alias}.${column}` : column).join(", ");
}

/** Pair names before filtering empty IDs, identically for API and direct writers. */
export function normalizeApprovalPeople(ids: string[], names?: string[]): Array<{id: string; name: string}> {
  if (!Array.isArray(ids) || ids.some(id => typeof id !== "string" || id.includes(",")) ||
      (names !== undefined && (!Array.isArray(names) || names.some(name => typeof name !== "string" || name.includes(","))))) {
    throw new Error("Recipient IDs and names must be string arrays without CSV delimiters");
  }
  return ids.map((id, index) => ({id: id.trim(), name: names?.[index]?.trim() || id.trim()})).filter(person => person.id);
}

// ── Repository ─────────────────────────────────────────────────────────

export type ApprovalCardCreationResult = {
  id: number;
  inserted: boolean;
  existing: ApprovalCardRow | null;
};

export class ApprovalCardRepository {
  constructor(private db: IDatabase) {}

  /** Create a new approval card. Returns the inserted row ID. */
  async create(card: ApprovalCardCreate): Promise<number> {
    try {
      // Writers report resolved notification targets; omission is UNKNOWN, not approvers.
      const now = Math.floor(Date.now() / 1000);
      const approvers = normalizeApprovalPeople(card.approverIds, card.approverNames);
      if (!approvers.length) throw new Error("nonempty approverIds required");
      if (card.notificationNames !== undefined && card.notificationIds === undefined) {
        throw new Error("notificationNames requires notificationIds");
      }
      const recipients = card.notificationIds === undefined
        ? null : normalizeApprovalPeople(card.notificationIds, card.notificationNames);
      if ((card.deliveryMode ?? "card-web") === "card-web" && recipients?.length === 0) {
        throw new Error("card-web requires nonempty notificationIds");
      }
      // A missing source is legitimate history; a failed read must abort the write.
      const source = await this.db.query<{ params_json: string | null; input_json: string | null }>(
        "SELECT params_json, input_json FROM flow_runs WHERE flow_id = ? LIMIT 1", [card.flowId],
      );
      const snapshot = captureApprovalInputSnapshot(source[0], now);
      const sql = `
        INSERT INTO approval_cards
          (flow_id, node_id, workflow_id, workflow_title, approval_type, message,
           card_fields_json, approver_ids, approver_names, approval_policy,
           approved_by, rejected_by, status, delivery_mode, created_at,
           params_json, input_json, input_snapshot_at, notification_ids, notification_names)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', 'pending', ?, ?, ?, ?, ?, ?, ?)
      `;
      const result = await this.db.exec(sql, [
        card.flowId,
        card.nodeId,
        card.workflowId,
        card.workflowTitle ?? null,
        card.approvalType ?? null,
        card.message ?? null,
        card.cardFields ? JSON.stringify(card.cardFields) : null,
        approvers.map(person => person.id).join(","),
        card.approverNames === undefined ? null : approvers.map(person => person.name).join(","),
        card.approvalPolicy ?? "any",
        card.deliveryMode ?? "card-web",
        now,
        snapshot.params_json,
        snapshot.input_json,
        snapshot.input_snapshot_at,
        recipients?.map(recipient => recipient.id).join(",") ?? null,
        recipients?.map(recipient => recipient.name).join(",") ?? null,
      ]);
      const { insertId } = result;
      if (result.affectedRows !== 1 || typeof insertId !== "number" || !Number.isSafeInteger(insertId) || insertId <= 0) {
        throw new Error("Approval card insert did not produce a row");
      }
      return insertId;
    } catch (err) {
      logDbError("create");
      throw err;
    }
  }

  /** Reuse any current pending card for the same flow/node, or insert one under a write lock. */
  async createWithReconciliation(card: ApprovalCardCreate): Promise<ApprovalCardCreationResult> {
    try {
      // SQLite's BEGIN IMMEDIATE serializes the retry. On MySQL-compatible engines,
      // lock the owning flow row before the pending lookup and keep it until insert
      // commit so two workers cannot both see no pending row.
      const inserted = await this.db.transaction(async tx => {
        if (tx.dbType === "mysql" || tx.dbType === "zdas") {
          await tx.exec("UPDATE flow_runs SET gmt_modified = gmt_modified WHERE flow_id = ?", [card.flowId]);
        }
        const existing = await tx.query<ApprovalCardRow>(
          `SELECT id, notification_ids, notification_names FROM approval_cards
           WHERE flow_id = ? AND node_id = ? AND status = 'pending' ORDER BY id DESC LIMIT 1`,
          [card.flowId, card.nodeId],
        );
        if (existing[0]) return { id: existing[0].id, inserted: false, existing: existing[0] };
        // Writers report resolved notification targets; omission is UNKNOWN, not approvers.
        const now = Math.floor(Date.now() / 1000);
        const approvers = normalizeApprovalPeople(card.approverIds, card.approverNames);
        if (!approvers.length) throw new Error("nonempty approverIds required");
        if (card.notificationNames !== undefined && card.notificationIds === undefined) {
          throw new Error("notificationNames requires notificationIds");
        }
        const recipients = card.notificationIds === undefined
          ? null : normalizeApprovalPeople(card.notificationIds, card.notificationNames);
        if ((card.deliveryMode ?? "card-web") === "card-web" && recipients?.length === 0) {
          throw new Error("card-web requires nonempty notificationIds");
        }
        // A missing source is legitimate history; a failed read must abort the write.
        const source = await tx.query<{ params_json: string | null; input_json: string | null }>(
          "SELECT params_json, input_json FROM flow_runs WHERE flow_id = ? LIMIT 1", [card.flowId],
        );
        const snapshot = captureApprovalInputSnapshot(source[0], now);
        const sql = `
          INSERT INTO approval_cards
            (flow_id, node_id, workflow_id, workflow_title, approval_type, message,
             card_fields_json, approver_ids, approver_names, approval_policy,
             approved_by, rejected_by, status, delivery_mode, created_at,
             params_json, input_json, input_snapshot_at, notification_ids, notification_names)
          VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', 'pending', ?, ?, ?, ?, ?, ?, ?)
        `;
        const result = await tx.exec(sql, [
          card.flowId,
          card.nodeId,
          card.workflowId,
          card.workflowTitle ?? null,
          card.approvalType ?? null,
          card.message ?? null,
          card.cardFields ? JSON.stringify(card.cardFields) : null,
          approvers.map(person => person.id).join(","),
          card.approverNames === undefined ? null : approvers.map(person => person.name).join(","),
          card.approvalPolicy ?? "any",
          card.deliveryMode ?? "card-web",
          now,
          snapshot.params_json,
          snapshot.input_json,
          snapshot.input_snapshot_at,
          recipients?.map(recipient => recipient.id).join(",") ?? null,
          recipients?.map(recipient => recipient.name).join(",") ?? null,
        ]);
        const { insertId } = result;
        if (result.affectedRows !== 1 || typeof insertId !== "number" || !Number.isSafeInteger(insertId) || insertId <= 0) {
          throw new Error("Approval card insert did not produce a row");
        }
        return { id: insertId, inserted: true, existing: null };
      });
      return inserted;
    } catch (err) {
      logDbError("create");
      throw err;
    }
  }

  /** Opt-in for verified browser reads only; never select launch-input snapshots here. */
  private async readCards(where: string, params: unknown[], includeNotificationRecipients: boolean): Promise<ApprovalCardRow[]> {
    const optionalColumns = includeNotificationRecipients ? ["notification_ids", "notification_names"] : [];
    while (true) {
      try {
        const columns = [...APPROVAL_CARD_LEGACY_COLUMNS, ...optionalColumns].join(", ");
        return await this.db.query<ApprovalCardRow>(
          `SELECT ${columns} FROM approval_cards ${where}`, params,
        );
      } catch (error) {
        const message = error instanceof Error ? error.message : "";
        const missing = /^(?:ER_BAD_FIELD_ERROR:\s*)?(?:no such column|unknown column):?\s+['"`]?(notification_(?:ids|names))['"`]?(?: in 'field list')?$/i.exec(message);
        const index = missing ? optionalColumns.indexOf(missing[1].toLowerCase()) : -1;
        if (index < 0) throw error;
        // On partially migrated databases, keep reading the other optional column.
        optionalColumns.splice(index, 1);
      }
    }
  }

  /** Find an approval card by its ID. */
  async findById(id: number, { includeNotificationRecipients = false } = {}): Promise<ApprovalCardRow | null> {
    const rows = await this.readCards("WHERE id = ?", [id], includeNotificationRecipients);
    return rows[0] ?? null;
  }

  /** Find approval cards by flowId + nodeId. */
  async findByFlowNode(flowId: string, nodeId: string): Promise<ApprovalCardRow[]> {
    return this.db.query<ApprovalCardRow>(
      `SELECT ${approvalCardLegacyProjection()} FROM approval_cards WHERE flow_id = ? AND node_id = ? ORDER BY created_at DESC`,
      [flowId, nodeId],
    );
  }

  /** Find the newest pending approval card by flowId + nodeId. */
  async findPendingByFlowNode(flowId: string, nodeId: string): Promise<ApprovalCardRow | null> {
    const rows = await this.db.query<ApprovalCardRow>(
      `SELECT ${approvalCardLegacyProjection()} FROM approval_cards WHERE flow_id = ? AND node_id = ? AND status = 'pending' ORDER BY created_at DESC LIMIT 1`,
      [flowId, nodeId],
    );
    return rows[0] ?? null;
  }

  /** Internal creation reconciliation only; never used by the legacy poller/public routes. */
  async findPendingForCreation(flowId: string, nodeId: string): Promise<ApprovalCardRow | null> {
    const rows = await this.db.query<ApprovalCardRow>(
      `SELECT ${approvalCardLegacyProjection()}, notification_ids, notification_names FROM approval_cards WHERE flow_id = ? AND node_id = ? AND status = 'pending' ORDER BY id DESC LIMIT 1`,
      [flowId, nodeId],
    );
    return rows[0] ?? null;
  }

  /** Find all approval cards for a given flow (run), newest first. */
  async findByFlowId(flowId: string, { includeNotificationRecipients = false } = {}): Promise<ApprovalCardRow[]> {
    return this.readCards(
      "WHERE flow_id = ? ORDER BY created_at DESC",
      [flowId],
      includeNotificationRecipients,
    );
  }

  /** Check if an empId is in the approver list for a card.
   *  Strip leading zeros from both sides to handle cases where one side
   *  stores/passes empIds as numeric strings (e.g. "47907" vs "047907").
   */
  isApprover(card: ApprovalCardRow, empId: string): boolean {
    const normalize = (s: string) => s.trim().replace(/^0+/, "") || "0";
    const ids = this.parseList(card.approver_ids).map(normalize);
    return Boolean(empId.trim()) && ids.includes(normalize(empId));
  }

  /** Parse approved_by / rejected_by comma-separated strings into arrays. */
  parseList(csv: string | null): string[] {
    if (!csv) return [];
    return csv.split(",").map((s) => s.trim()).filter(Boolean);
  }

  /**
   * Record an approval/rejection action by an approver.
   *
   * - Validates the approver is authorized
   * - Idempotent: no-op if the user already performed this action
   * - Evaluates approval policy after the action
   * - Updates status to "approved" or "rejected" if policy is met
   *
   * Returns the result including the updated status.
   */
  async recordAction(
    cardId: number,
    empId: string,
    action: "approve" | "reject",
    comment?: string,
    retryAttempt = 0,
  ): Promise<ApprovalActionResult> {
    const card = await this.findById(cardId);
    if (!card) {
      return { ok: false, status: "pending", approvedBy: [], rejectedBy: [], error: "审批记录未找到" };
    }

    if (!this.isApprover(card, empId)) {
      return { ok: false, status: "pending" as const, approvedBy: [], rejectedBy: [], error: "您不是此审批的授权审批人" };
    }

    if (card.status !== "pending") {
      const approvedBy = this.parseList(card.approved_by);
      const rejectedBy = this.parseList(card.rejected_by);
      return { ok: false, status: card.status as "approved" | "rejected", approvedBy, rejectedBy, error: "审批已处理" };
    }

    const normalize = (s: string) => s.trim().replace(/^0+/, "") || "0";
    const rawApprovedBy = this.parseList(card.approved_by);
    const rawRejectedBy = this.parseList(card.rejected_by);
    const approverIds = this.parseList(card.approver_ids).map(normalize);
    const normalizedEmpId = normalize(empId);

    // Find the canonical empId from the configured approver list.
    // We compare ignoring leading zeros, but store using the DB's original format.
    const rawApproverIds = this.parseList(card.approver_ids);
    const canonicalEmpId = rawApproverIds.find((id) => normalize(id) === normalizedEmpId) ?? empId;

    // Idempotent: already performed this exact action
    if (action === "approve" && rawApprovedBy.some((id) => normalize(id) === normalizedEmpId)) {
      return this.evaluatePolicy(approverIds, rawApprovedBy, rawRejectedBy, card.approval_policy);
    }
    if (action === "reject" && rawRejectedBy.some((id) => normalize(id) === normalizedEmpId)) {
      return this.evaluatePolicy(approverIds, rawApprovedBy, rawRejectedBy, card.approval_policy);
    }

    // Apply action using the canonical empId (preserves leading zeros from DB config).
    const approvedBy = [...rawApprovedBy];
    const rejectedBy = [...rawRejectedBy];
    if (action === "approve") {
      approvedBy.push(canonicalEmpId);
      // Remove from rejectedBy if switching
      const idx = rejectedBy.findIndex((id) => normalize(id) === normalizedEmpId);
      if (idx >= 0) rejectedBy.splice(idx, 1);
    } else {
      rejectedBy.push(canonicalEmpId);
      // Remove from approvedBy if switching
      const idx = approvedBy.findIndex((id) => normalize(id) === normalizedEmpId);
      if (idx >= 0) approvedBy.splice(idx, 1);
    }

    // Evaluate policy
    const policyResult = this.evaluatePolicy(approverIds, approvedBy, rejectedBy, card.approval_policy);

    // Update database
    const newStatus = policyResult.status;
    // resolved_at is BIGINT (unix timestamp) in MySQL / INTEGER in SQLite — always use integer.
    const resolvedAt = newStatus !== "pending" ? Math.floor(Date.now() / 1000) : null;

    const update = await this.db.exec(
      `UPDATE approval_cards
       SET approved_by = ?, rejected_by = ?, status = ?, resolved_at = COALESCE(?, resolved_at),
           comment = COALESCE(?, comment)
       WHERE id = ? AND status = ? AND approved_by = ? AND rejected_by = ?`,
      [
        approvedBy.join(","),
        rejectedBy.join(","),
        newStatus,
        resolvedAt,
        comment ?? null,
        cardId,
        card.status,
        card.approved_by,
        card.rejected_by,
      ],
    ).catch((err) => {
      logDbError("recordAction");
      throw err;
    });

    if (update.affectedRows === 0) {
      if (retryAttempt < 3) return this.recordAction(cardId, empId, action, comment, retryAttempt + 1);
      return { ok: false, status: "pending", approvedBy: [], rejectedBy: [], error: "审批状态已变更，请刷新后重试" };
    }
    return policyResult;
  }

  /**
   * Evaluate the approval policy given the current state.
   */
  evaluatePolicy(
    approverIds: string[],
    approvedBy: string[],
    rejectedBy: string[],
    policy: string,
  ): ApprovalActionResult {
    const total = approverIds.length;

    switch (policy) {
      case "any": {
        // First action wins
        if (approvedBy.length > 0) {
          return { ok: true, status: "approved", approvedBy, rejectedBy };
        }
        if (rejectedBy.length > 0) {
          return { ok: true, status: "rejected", approvedBy, rejectedBy };
        }
        return { ok: true, status: "pending", approvedBy, rejectedBy };
      }

      case "all": {
        // Any rejection → rejected; all approve → approved
        if (rejectedBy.length > 0) {
          return { ok: true, status: "rejected", approvedBy, rejectedBy };
        }
        if (approvedBy.length >= total) {
          return { ok: true, status: "approved", approvedBy, rejectedBy };
        }
        return { ok: true, status: "pending", approvedBy, rejectedBy };
      }

      case "majority": {
        // >50% approve → approved; any rejection when can't reach majority → rejected
        const threshold = Math.floor(total / 2) + 1;
        if (approvedBy.length >= threshold) {
          return { ok: true, status: "approved", approvedBy, rejectedBy };
        }
        if (rejectedBy.length > 0) {
          return { ok: true, status: "rejected", approvedBy, rejectedBy };
        }
        return { ok: true, status: "pending", approvedBy, rejectedBy };
      }

      default:
        return { ok: true, status: "pending", approvedBy, rejectedBy };
    }
  }

  /**
   * Find unconsumed approved/rejected card-web cards that runtime should process.
   * Confirmed terminal flows are filtered without changing approval history, so
   * unconsumed cards become eligible again if their flow is reopened.
   *
   * New runtimes send their botId so they do not scan other bots' cards.
   * Rows without origin metadata remain visible for historical workflows, and
   * omitting botId preserves the legacy cross-bot contract for old runtimes.
   */
  async findResolvedCardWeb(limit = 50, botId?: string): Promise<ApprovalCardRow[]> {
    const normalizedBotId = botId?.trim();
    const botFilter = normalizedBotId
      ? `AND (fr.origin_bot_id = ?
              OR fr.origin_bot_id LIKE ? ESCAPE '!'
              OR fr.origin_bot_id IS NULL
              OR fr.origin_bot_id = '')`
      : "";
    const escapedBotId = normalizedBotId?.replace(/[!%_]/g, "!$&");
    const params = normalizedBotId ? [normalizedBotId, `${escapedBotId}:%`, limit] : [limit];
    return this.db.query<ApprovalCardRow>(
      `SELECT ${approvalCardLegacyProjection("ac")} FROM approval_cards ac
       LEFT JOIN flow_runs fr ON fr.flow_id = ac.flow_id
       WHERE ac.status IN ('approved', 'rejected')
         AND ac.delivery_mode = 'card-web'
         AND ac.processed_at IS NULL
         AND (fr.status IS NULL OR fr.status NOT IN ('succeeded', 'failed', 'cancelled', 'canceled', 'completed'))
         ${botFilter}
       ORDER BY ac.resolved_at DESC LIMIT ?`,
      params,
    );
  }

  /**
   * Validate legacy ACKs without writes. Only explicit consumption persists the
   * first durable timestamp; receiving an ACK alone does not prove consumption.
   */
  async markProcessed(cardId: number, consumed = false): Promise<boolean> {
    if (!Number.isSafeInteger(cardId) || cardId <= 0) return false;
    if (consumed !== true) {
      const rows = await this.db.query<{ id: number }>(
        `SELECT id FROM approval_cards
         WHERE id = ? AND status IN ('approved', 'rejected') AND delivery_mode = 'card-web'`,
        [cardId],
      );
      return rows.length > 0;
    }
    const result = await this.db.exec(
      `UPDATE approval_cards SET processed_at = COALESCE(processed_at, ?)
       WHERE id = ? AND status IN ('approved', 'rejected') AND delivery_mode = 'card-web'`,
      [Math.floor(Date.now() / 1000), cardId],
    );
    if (result.affectedRows > 0) return true;

    // MySQL can report zero changed rows for an already acknowledged card.
    // Verify persisted eligibility rather than mistaking any no-op for success.
    const rows = await this.db.query<{ id: number }>(
      `SELECT id FROM approval_cards
       WHERE id = ? AND status IN ('approved', 'rejected') AND delivery_mode = 'card-web'
         AND processed_at IS NOT NULL`,
      [cardId],
    );
    return rows.length > 0;
  }
}
