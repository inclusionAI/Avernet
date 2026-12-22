import type { IDatabase } from '@avernet/clawweb-shared/server/db'
import { approvalReadyCardSql, approvalReadyFlowSql, readyKeyParam as keyParam, readyKeyText as text, readyParams as params } from './approval-ready-sql.js'
import { isMissingLegacyTable } from './legacy-retry-write-fence.js'

const mysql = (tx: IDatabase) => tx.dialect.driver === 'mysql2'
const updateLock = (tx: IDatabase) => mysql(tx) ? ' FOR UPDATE' : ''

type Key = { card_key: string }
type Payload = Key & { origin_bot_id: string | null; resolved_at: string | null }

async function writeExact(tx: IDatabase, sql: string, args: unknown[], count: number) {
  const { affectedRows } = await tx.exec(sql, args)
  if (affectedRows !== count) throw new Error('Approval ready write did not affect all expected keys')
}

export type ReadyDifferences = { missing: number; stale: number; changed: number }

/** Caller owns the transaction and, for writes, the flow and card locks. Both
 * online decisions and offline repair derive membership from current DB values.
 * A read-only comparison uses the caller's single consistent snapshot instead. */
export async function reconcileReadyCards(tx: IDatabase, ids: string[], apply: boolean): Promise<ReadyDifferences> {
  if (!ids.length) return { missing: 0, stale: 0, changed: 0 }
  const k = keyParam(tx), keys = params(ids, k), lock = apply ? updateLock(tx) : ''
  // Lock existing targets BEFORE the definitive eligibility check. At READ
  // COMMITTED a missing parent/card is not gap-locked. Never delete a target
  // found absent here: a concurrent source insert may be creating it right now.
  const existing = await tx.query<Payload>(`SELECT ${text(tx, 'card_id')} AS card_key, origin_bot_id,
    ${text(tx, 'resolved_at')} AS resolved_at FROM approval_ready_index
    WHERE card_id IN (${keys}) ORDER BY card_id${lock}`, ids)
  // Actual current reads (including each parent subquery), not a stale RR
  // snapshot. Let the database compare flow IDs using their installed collation.
  const facts = await tx.query<Payload>(`SELECT ${text(tx, 'c.id')} AS card_key, ${text(tx, 'c.resolved_at')} AS resolved_at,
    (SELECT r.origin_bot_id FROM flow_runs r WHERE r.flow_id = c.flow_id${lock}) AS origin_bot_id
    FROM approval_cards c WHERE c.id IN (${keys}) AND ${approvalReadyCardSql('c')}
      AND EXISTS (SELECT 1 FROM flow_runs r WHERE r.flow_id = c.flow_id AND ${approvalReadyFlowSql('r')}${lock})
    ORDER BY c.id${lock}`, ids)
  const target = new Map(existing.map(row => [row.card_key, row]))
  const wanted = new Set(facts.map(row => row.card_key))
  const stale = existing.filter(row => !wanted.has(row.card_key)).map(row => row.card_key)
  const missing = facts.filter(row => !target.has(row.card_key))
  const changed = facts.filter(r => {
    const old = target.get(r.card_key)
    return old && (old.origin_bot_id !== r.origin_bot_id || old.resolved_at !== r.resolved_at)
  })
  const differences = { missing: missing.length, stale: stale.length, changed: changed.length }
  if (!apply) return differences
  if (stale.length) await writeExact(tx, `DELETE FROM approval_ready_index WHERE card_id IN (${params(stale, k)})`, stale, stale.length)
  if (missing.length) await writeExact(tx, `INSERT INTO approval_ready_index (card_id, origin_bot_id, resolved_at)
    VALUES ${params(missing, `(${k}, ?, ${k})`)}`, missing.flatMap(r => [r.card_key, r.origin_bot_id, r.resolved_at]), missing.length)
  // Preserve gmt_create and don't touch identical rows. Use targeted UPDATE, not
  // a duplicate-key upsert (a secondary unique collision must fail the batch).
  for (let i = 0; i < changed.length; i += 100) {
    const rows = changed.slice(i, i + 100)
    const cases = (value: string) => rows.map(() => `WHEN ${k} THEN ${value}`).join(' ')
    await writeExact(tx, `UPDATE approval_ready_index SET origin_bot_id = CASE card_id ${cases('?')} END,
      resolved_at = CASE card_id ${cases(k)} END
      WHERE card_id IN (${params(rows, k)})`, [...rows.flatMap(r => [r.card_key, r.origin_bot_id]),
      ...rows.flatMap(r => [r.card_key, r.resolved_at]), ...rows.map(r => r.card_key)], rows.length)
  }
  return differences
}

/** The card UPDATE already owns its lock. No parent lookup: durable ACKs
 * remain valid after a run has been closed or removed. */
export async function removeReadyCard(tx: IDatabase, cardId: number | string) {
  await tx.exec(`DELETE FROM approval_ready_index WHERE card_id = ${keyParam(tx)}`, [cardId])
}

/** Called on the same connection as the successful parent mutation, regardless
 * of read policy. Probe the flow_id index, never the global approval history. */
export async function syncReadyForFlow(tx: IDatabase, flowId: string): Promise<void> {
  let cards: Key[]
  try {
    cards = await tx.query<Key>(`SELECT ${text(tx, 'c.id')} AS card_key FROM approval_cards c
      WHERE c.flow_id = ? AND ${approvalReadyCardSql('c')} ORDER BY c.id${updateLock(tx)}`, [flowId])
  } catch (error) {
    // A flow-only installation has no cards to project. Never mask a missing
    // index, bad column, or permission/connection failure on an approval host.
    if (isMissingLegacyTable(tx, error, 'approval_cards')) return
    throw error
  }
  for (let i = 0; i < cards.length; i += 200) {
    await reconcileReadyCards(tx, cards.slice(i, i + 200).map(card => card.card_key), true)
  }
}
