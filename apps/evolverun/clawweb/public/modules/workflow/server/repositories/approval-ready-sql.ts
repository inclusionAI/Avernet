import type { IDatabase } from '@avernet/clawweb-shared/server/db'

/** Explicit legacy wire shape; adding storage columns must not widen public/poller reads. */
export const APPROVAL_CARD_LEGACY_COLUMNS = [
  "id", "flow_id", "node_id", "workflow_id", "workflow_title", "approval_type",
  "message", "card_fields_json", "approver_ids", "approver_names", "approval_policy",
  "approved_by", "rejected_by", "status", "delivery_mode", "created_at", "resolved_at",
  "comment", "gmt_create", "gmt_modified", "processed_at",
] as const;

export function approvalCardLegacyProjection(alias?: string): string {
  return APPROVAL_CARD_LEGACY_COLUMNS.map(column => alias ? `${alias}.${column}` : column).join(", ");
}

/** Shared eligibility for the baseline, reader, application writes and repair.
 * Only pass trusted table aliases, never request values.
 * The flow predicate must match an *existing* parent, not a NULL-extended row.
 */
export function approvalReadyCardSql(alias: string): string {
  return `(${alias}.delivery_mode = 'card-web' AND ${alias}.status IN ('approved', 'rejected') AND ${alias}.processed_at IS NULL)`;
}

export function approvalReadyFlowSql(alias: string): string {
  return `(${alias}.completed_at IS NULL AND (${alias}.status IS NULL OR LOWER(TRIM(${alias}.status)) NOT IN ('succeeded', 'failed', 'cancelled', 'canceled', 'completed')))`;
}

/** Keep bot matching in SQL: exact and literal colon-prefix use the storage
 * engine's equality/LIKE semantics. Historical NULL and empty owners are shared.
 */
export function approvalReadyBotScope(alias: string, botId?: string): { sql: string; params: string[] } {
  const bot = botId?.trim();
  if (!bot) return { sql: "", params: [] };
  const owner = `${alias}.origin_bot_id`;
  return {
    sql: ` AND (${owner} = ? OR ${owner} LIKE ? ESCAPE '!' OR ${owner} IS NULL OR ${owner} = '')`,
    params: [bot, `${bot.replace(/[!%_]/g, "!$&")}:%`],
  };
}

// Preserve signed BIGINT precision across drivers; never cast an indexed key in a filter.
export const readyKeyParam = (tx: IDatabase) => tx.dialect.driver === 'mysql2' ? 'CAST(? AS SIGNED)' : 'CAST(? AS INTEGER)'
export const readyKeyText = (tx: IDatabase, column: string) => `CAST(${column} AS ${tx.dialect.driver === 'mysql2' ? 'CHAR' : 'TEXT'})`
export const readyParams = (keys: readonly unknown[], token: string) => keys.map(() => token).join(', ')
