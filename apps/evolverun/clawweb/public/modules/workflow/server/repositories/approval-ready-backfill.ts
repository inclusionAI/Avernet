import type { IDatabase } from '@avernet/clawweb-shared/server/db'
import { readyComparisonSignature } from './approval-ready-comparisons.js'
import { verifyReadyCapture } from './approval-ready-capture.js'
import { approvalReadyCardSql, approvalReadyFlowSql } from './approval-ready-sql.js'

/**
 * Installation / trust boundary. Only the DBA and the backfill worker may write
 * this private migration-ledger slot. A negative PK cannot collide with generated
 * migration IDs, and version 0 cannot advance the migrator's MAX(version).
 * cm_app_config is editable via configuration APIs; it is NOT readiness proof.
 *
 * Commit invalidateReadyBackfill BEFORE touching the index, capture, or doing
 * out-of-band writes that bypass triggers (including TRUNCATE / bulk restore).
 * After installation, seed once with the same fresh nonce as all six triggers.
 * Never reuse a nonce. Missing seed means offline, NOT permission to initialize.
 */
const slot = -17001
const prefix = 'approval-ready/v1:'
export const READY_BACKFILL_SEED_SQL = `INSERT INTO schema_version (id, version, description) VALUES (${slot}, 0, ?)`
export function readyBackfillSeedDescription(generation: string): string {
  if (!/^[0-9a-f]{32}$/.test(generation)) throw new RangeError('Invalid ready capture generation')
  return `${prefix}${generation}:start`
}

const mysql = (tx: IDatabase) => tx.dialect.driver === 'mysql2'
const updateLock = (tx: IDatabase) => mysql(tx) ? ' FOR UPDATE' : ''
const keyParam = (tx: IDatabase) => mysql(tx) ? 'CAST(? AS SIGNED)' : 'CAST(? AS INTEGER)'
const text = (tx: IDatabase, column: string) => `CAST(${column} AS ${mysql(tx) ? 'CHAR' : 'TEXT'})`
const params = (keys: readonly unknown[], token: string) => keys.map(() => token).join(', ')
const signedKey = (s: string) => typeof s === 'string' && /^(?:0|-?[1-9][0-9]{0,18})$/.test(s)
  && BigInt(s) >= -(1n << 63n) && BigInt(s) < (1n << 63n)

type Marker = { generation: string; position: string; signature?: string; description: string }
async function marker(tx: IDatabase, exclusive: boolean): Promise<Marker | null> {
  if (tx.dbType === 'noop') throw new Error('Approval backfill requires a database')
  const lock = mysql(tx) ? exclusive ? ' FOR UPDATE' : ' LOCK IN SHARE MODE' : ''
  const rows = await tx.query<{ version: number; description: string }>(
    `SELECT version, description FROM schema_version WHERE id = ?${lock}`, [slot])
  if (!rows.length) return null
  // A conflicting private slot is an installation error. Never overwrite it.
  const [{ version, description }] = rows
  const [generation, position, signature, ...extra] = typeof description === 'string' && description.startsWith(prefix)
    ? description.slice(prefix.length).split(':') : []
  if (rows.length !== 1 || version !== 0 || !generation || !/^[0-9a-f]{32}$/.test(generation)
    || !position || extra.length || !(position === 'start' || position === 'done' || signedKey(position))
    || (signature !== undefined && (position === 'start' || signature.length !== 64 || !/^[0-9a-f]+$/.test(signature)))) {
    throw new Error('Incompatible approval backfill ledger slot')
  }
  return { generation, position, signature, description }
}

/** A nontransactional target, source or ledger cannot participate in the fence.
 * Managed drivers must expose the same verified engine, never assume it by name. */
async function captureMatches(tx: IDatabase, generation: string): Promise<boolean> {
  if (!await verifyReadyCapture(tx, generation)) return false
  if (!mysql(tx)) return true
  const engines = await tx.query<{ engine: string }>(`SELECT ENGINE AS engine FROM information_schema.TABLES
    WHERE TABLE_SCHEMA = DATABASE() AND BINARY TABLE_SCHEMA = BINARY DATABASE() AND TABLE_NAME IN ('schema_version','approval_cards','flow_runs','approval_ready_index')`)
  return engines.length === 4 && engines.every(row => row.engine?.toLowerCase() === 'innodb')
}

/** Must be the first read of the same snapshot transaction that consumes the index. */
export async function isReadyBackfilled(tx: IDatabase): Promise<boolean> {
  const m = await marker(tx, false)
  return m?.position === 'done' && !!m.signature && m.signature === await readyComparisonSignature(tx)
    && await captureMatches(tx, m.generation)
}

/** Operator action, called on the root DB; returning fences all prior workers / readers. */
export async function invalidateReadyBackfill(db: IDatabase): Promise<void> {
  await db.transaction(async tx => {
    if (!await marker(tx, true)) return
    const result = await tx.exec('DELETE FROM schema_version WHERE id = ? AND version = 0', [slot])
    if (result.affectedRows !== 1) throw new Error('Failed to invalidate approval backfill')
  })
}

type Key = { card_key: string }
type Payload = Key & { origin_bot_id: string | null; resolved_at: string | null }

/** Both PKs are needed: a ready row may outlive its card. Walk DOWN, so new high
 * IDs cannot keep the scan alive. The first page establishes the upper fence;
 * synchronous capture owns all writes after install, on either side of the cursor.
 * Only discover keys/hints here. A snapshot of payload/eligibility is not authority. */
async function windowKeys(tx: IDatabase, before: string | null, limit: number) {
  const bound = (field: string) => before === null ? '' : `WHERE ${field} < ${keyParam(tx)}`
  const args = before === null ? [limit + 1] : [before, limit + 1]
  // Validate historical SQLite storage as part of these same bounded PK
  // walks, even if a restored file claims STRICT in its schema. Future normal
  // writes are type-enforced; readiness checks never scan the history again.
  const storage = (key: string) => mysql(tx) ? '' : `, typeof(${key}) AS key_type, typeof(resolved_at) AS time_type`
  type StoredKey = Key & { key_type?: string; time_type?: string }
  const cards = await tx.query<StoredKey & { flow_id: string }>(`SELECT ${text(tx, 'id')} AS card_key, flow_id${storage('id')}
    FROM approval_cards ${bound('id')} ORDER BY id DESC LIMIT ?`, args)
  const ready = await tx.query<StoredKey>(`SELECT ${text(tx, 'card_id')} AS card_key${storage('card_id')}
    FROM approval_ready_index ${bound('card_id')} ORDER BY card_id DESC LIMIT ?`, args)
  const rows = [...cards, ...ready]
  if (!mysql(tx) && rows.some(r => r.key_type !== 'integer' || (r.time_type !== 'integer' && r.time_type !== 'null'))) {
    throw new Error('Approval backfill found nonintegral SQLite ordering data')
  }
  const all = [...new Set(rows.map(row => row.card_key))]
  if (!all.every(signedKey)) throw new Error('Nonintegral approval backfill key')
  all.sort((a, b) => BigInt(a) > BigInt(b) ? -1 : BigInt(a) < BigInt(b) ? 1 : 0)
  const ids = all.slice(0, limit)
  const selected = new Set(ids)
  return { ids, more: all.length > limit, flows: [...new Set(cards.filter(c => selected.has(c.card_key)).map(c => c.flow_id))] }
}

async function writeExact(tx: IDatabase, sql: string, args: unknown[], count: number) {
  const { affectedRows } = await tx.exec(sql, args)
  if (affectedRows !== count) throw new Error('Approval backfill write did not affect all expected keys')
}

async function reconcile(tx: IDatabase, ids: string[], flows: string[]): Promise<void> {
  if (!ids.length) return
  const k = keyParam(tx), keys = params(ids, k), lock = updateLock(tx)
  if (mysql(tx)) {
    // Match the normal parent -> card -> target order where possible. These
    // flow IDs are only hints; a reparent/deadlock cannot authorize stale DML.
    if (flows.length) await tx.query(`SELECT flow_id FROM flow_runs WHERE flow_id IN (${params(flows, '?')}) ORDER BY flow_id${lock}`, flows)
    await tx.query(`SELECT id FROM approval_cards WHERE id IN (${keys}) ORDER BY id${lock}`, ids)
  }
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
  if (stale.length) await writeExact(tx, `DELETE FROM approval_ready_index WHERE card_id IN (${params(stale, k)})`, stale, stale.length)
  const missing = facts.filter(row => !target.has(row.card_key))
  if (missing.length) await writeExact(tx, `INSERT INTO approval_ready_index (card_id, origin_bot_id, resolved_at)
    VALUES ${params(missing, `(${k}, ?, ${k})`)}`, missing.flatMap(r => [r.card_key, r.origin_bot_id, r.resolved_at]), missing.length)
  const changed = facts.filter(r => {
    const old = target.get(r.card_key)
    return old && (old.origin_bot_id !== r.origin_bot_id || old.resolved_at !== r.resolved_at)
  })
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
}

/** Operator-only; pass the root DB so each batch starts a fresh transaction / snapshot. */
export async function advanceReadyBackfill(db: IDatabase, batchSize = 50): Promise<{ caughtUp: boolean; examined: number }> {
  if (!Number.isSafeInteger(batchSize) || batchSize < 1 || batchSize > 200) throw new RangeError('Approval backfill batch must be 1..200')
  return db.transaction(async tx => {
    // SQLite uses BEGIN IMMEDIATE. InnoDB peers, invalidation and pollers all
    // share this same PK fence. Never carry an in-process cursor between calls.
    const m = await marker(tx, true)
    if (!m) throw new Error('Approval backfill is not seeded')
    // Older unsigned cursor/done records can be invalidated, but never
    // grandfathered. After a schema change require a fresh full backfill.
    const signature = await readyComparisonSignature(tx)
    if (!signature || (m.position !== 'start' && m.signature !== signature)) {
      throw new Error('Approval comparison semantics are not verified; invalidate and reseed after checking schema')
    }
    if (!await captureMatches(tx, m.generation)) throw new Error('Approval capture generation is not verified')
    if (m.position === 'done') return { caughtUp: true, examined: 0 }
    const page = await windowKeys(tx, m.position === 'start' ? null : m.position, batchSize)
    await reconcile(tx, page.ids, page.flows)
    const position = page.more ? page.ids[page.ids.length - 1] : 'done'
    const result = await tx.exec('UPDATE schema_version SET description = ? WHERE id = ? AND version = 0 AND description = ?',
      [`${prefix}${m.generation}:${position}:${signature}`, slot, m.description])
    if (result.affectedRows !== 1) throw new Error('Approval backfill progress lost its generation or cursor')
    return { caughtUp: !page.more, examined: page.ids.length }
  }, { isolation: 'repeatable-read' })
}
