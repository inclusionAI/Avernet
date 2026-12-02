import type { IApiClient } from "../db/api-client/types.js";
import { exactFlowIdSql, withLegacyFlowWrite } from "../db/repositories/flow-run-lifecycle.js";
import type { IDatabase } from "../db/types.js";
import { captureApprovalInputSnapshot } from "./approval-input-snapshot.js";

/** Creation data only. Launch-input snapshots are loaded from trusted storage,
 * never accepted from a caller or sent to the internal API. Notification
 * recipients describe visibility/delivery, not approval authority. */
export type ApprovalCardInsert = {
  flowId: string;
  nodeId: string;
  workflowId: string;
  workflowTitle?: string;
  approvalType?: string;
  message?: string;
  cardFields?: unknown;
  approverIds: string[];
  approverNames?: string[];
  notificationIds?: string[];
  notificationNames?: string[];
  approvalPolicy?: string;
  deliveryMode?: string;
};

type PersistenceTarget =
  | { mode: "direct"; db: IDatabase | null }
  | { mode: "api"; client: Pick<IApiClient, "post"> };

const AUDITED_CARD_WEB_MODE = "audited-retry-card-web";

function validId(id: unknown): id is number {
  return typeof id === "number" && Number.isSafeInteger(id) && id > 0;
}

type NotificationValues = { notification_ids: string | null; notification_names: string | null };

function notificationValues(card: ApprovalCardInsert): NotificationValues {
  if (card.notificationIds === undefined) {
    if (card.notificationNames !== undefined) throw new Error("notificationNames requires notificationIds");
    // Old writers did not report delivery targets. Unknown is never approvers.
    return { notification_ids: null, notification_names: null };
  }
  const ids = card.notificationIds;
  const names = card.notificationNames;
  if (!Array.isArray(ids) || ids.some(id => typeof id !== "string" || id.includes(",")) ||
    (names !== undefined && (!Array.isArray(names) || names.some(name => typeof name !== "string" || name.includes(","))))) {
    throw new Error("Recipient IDs and names must be string arrays without CSV delimiters");
  }
  // Pair first; filtering an empty ID must never shift another person's name.
  const recipients = ids.map((id, index) => ({
    id: id.trim(), name: names?.[index]?.trim() || id.trim(),
  })).filter(recipient => recipient.id);
  if ((card.deliveryMode ?? "card-web") === "card-web" && !recipients.length) {
    throw new Error("card-web requires nonempty notificationIds");
  }
  return {
    notification_ids: recipients.map(recipient => recipient.id).join(","),
    notification_names: recipients.map(recipient => recipient.name).join(","),
  };
}

function sameNotifications(stored: NotificationValues, reported: NotificationValues): boolean {
  if (stored.notification_ids === null || reported.notification_ids === null) {
    return stored.notification_ids === null && stored.notification_names === null
      && reported.notification_ids === null && reported.notification_names === null;
  }
  const key = (value: NotificationValues): string | null => {
    if (value.notification_names === null) return null; // incomplete historical pairing
    const ids = value.notification_ids!.split(",");
    const names = value.notification_names.split(",");
    if (ids.length !== names.length) return null;
    // Exact whole IDs AND their names; order alone does not change the list.
    // No substring or leading-zero identity guessing at the storage boundary.
    return JSON.stringify(ids.map((id, i) => [id, names[i]]).sort((a, b) =>
      JSON.stringify(a).localeCompare(JSON.stringify(b))));
  };
  const storedKey = key(stored);
  return storedKey !== null && storedKey === key(reported);
}

function creationValues(card: ApprovalCardInsert, notifications: NotificationValues) {
  return {
    flow_id: card.flowId,
    node_id: card.nodeId,
    workflow_id: card.workflowId,
    workflow_title: card.workflowTitle ?? null,
    approval_type: card.approvalType ?? null,
    message: card.message ?? null,
    card_fields_json: card.cardFields ? JSON.stringify(card.cardFields) : null,
    approver_ids: card.approverIds.join(","),
    approver_names: card.approverNames?.join(",") ?? null,
    approval_policy: card.approvalPolicy ?? "any",
    delivery_mode: card.deliveryMode ?? "card-web",
    ...notifications,
  };
}

/** A retry reuses the pending row unchanged. A new attempt keeps all terminal
 * history and freezes its own sanitized launch inputs and resolved recipients.
 * Failures reading/writing storage propagate; a missing source row is NOT a
 * database failure and is represented by three explicit NULLs. */
export async function insertApprovalCard(
  card: ApprovalCardInsert,
  target: PersistenceTarget,
): Promise<number> {
  const notifications = notificationValues(card);
  if (target.mode === "api") {
    // Explicit allowlist: even an untyped caller's snapshot fields cannot cross
    // the wire. ClawWeb loads the source row and owns API-mode idempotency.
    // The HTTP contract accepts strings or omission, not SQL NULL. Keep
    // explicit empty strings, but omit unavailable optional SQL fields.
    const payload = Object.fromEntries(Object.entries(creationValues(card, notifications)).filter(([, value]) => value !== null));
    const res = await target.client.post<{ id: number }>("/approval-cards", payload);
    if (!res.ok) {
      const conflict = res.status === 409 ? "HTTP 409 NOTIFICATION_RECIPIENTS_RECONCILE_REQUIRED: " : "";
      throw new Error(`API insertApprovalCard failed: ${conflict}${res.error ?? `HTTP ${res.status}`}`);
    }
    if (!validId(res.data?.id)) {
      throw new Error("API insertApprovalCard returned invalid response: expected a positive integer id");
    }
    return res.data.id;
  }

  if (!target.db) throw new Error("Database not available for approval card insertion");
  if (card.deliveryMode?.trim().toLowerCase() === AUDITED_CARD_WEB_MODE) {
    throw new Error("AUDITED_RETRY_CARD_MODE_RESERVED: direct approval creation cannot use the audited delivery mode");
  }
  const id = await withLegacyFlowWrite<number | undefined>(target.db, card.flowId, undefined, async (db, canonical) => {
    // Under the parent/mailbox locks, a wider card collation cannot adopt a third ID.
    const allowedIds = canonical === undefined || canonical === card.flowId ? [card.flowId] : [card.flowId, canonical];
    const pending = await db.query<{ id: number } & NotificationValues>(
      `SELECT id, notification_ids, notification_names FROM approval_cards
       WHERE flow_id = ? AND node_id = ? AND status = 'pending'
         AND (${allowedIds.map(() => exactFlowIdSql(db)).join(" OR ")})
         AND (delivery_mode IS NULL OR LOWER(TRIM(delivery_mode)) <> ?)
       ORDER BY id DESC LIMIT 1`,
      [card.flowId, card.nodeId, ...allowedIds, AUDITED_CARD_WEB_MODE],
    );
    if (pending.length > 0) {
      if (!validId(pending[0].id)) throw new Error("Database insertApprovalCard found an invalid pending id");
      if (!sameNotifications(pending[0], notifications)) {
        throw new Error("NOTIFICATION_RECIPIENTS_RECONCILE_REQUIRED: Pending approval notification recipients differ or are unknown; explicit reconciliation required before notification");
      }
      return pending[0].id;
    }

    const values = creationValues(card, notifications);
    const sourceFlowId = canonical ?? card.flowId;
    const [source] = await db.query<{ params_json: unknown; input_json: unknown }>(
      `SELECT params_json, input_json FROM flow_runs WHERE flow_id = ? AND ${exactFlowIdSql(db)} LIMIT 1`, [sourceFlowId, sourceFlowId]);
    const createdAt = Math.floor(Date.now() / 1000);
    const snapshot = captureApprovalInputSnapshot(source, createdAt);
    const result = await db.exec(
      `INSERT INTO approval_cards
        (flow_id, node_id, workflow_id, workflow_title, approval_type, message,
         card_fields_json, approver_ids, approver_names, approval_policy,
         delivery_mode, notification_ids, notification_names,
         params_json, input_json, input_snapshot_at,
         approved_by, rejected_by, status, created_at)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', 'pending', ?)`,
      [values.flow_id, values.node_id, values.workflow_id, values.workflow_title,
        values.approval_type, values.message, values.card_fields_json,
        values.approver_ids, values.approver_names, values.approval_policy,
        values.delivery_mode, values.notification_ids, values.notification_names,
        snapshot.params_json, snapshot.input_json, snapshot.input_snapshot_at, createdAt],
    );
    if (result?.affectedRows !== 1 || !validId(result?.insertId)) {
      throw new Error("Database insertApprovalCard did not return a valid insertId");
    }
    return result.insertId;
  });
  if (id === undefined) throw new Error("AUDITED_RETRY_OWNED: direct approval creation is not allowed for this run");
  return id;
}
