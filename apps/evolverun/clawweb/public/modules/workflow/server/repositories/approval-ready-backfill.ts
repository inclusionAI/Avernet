import type { IDatabase } from '@avernet/clawweb-shared/server/db'
import { readyKeyParam as keyParam, readyKeyText as text, readyParams as params } from './approval-ready-sql.js'
import { assertReadyComparisons } from './approval-ready-comparisons.js'
import { reconcileReadyCards, type ReadyDifferences } from './approval-ready-write.js'

const mysql = (tx: IDatabase) => tx.dialect.driver === 'mysql2'
const signedKey = (s: string) => typeof s === 'string' && /^(?:0|-?[1-9][0-9]{0,18})$/.test(s)
  && BigInt(s) >= -(1n << 63n) && BigInt(s) < (1n << 63n)

type Key = { card_key: string }

/** Both PKs are needed: a ready row may outlive its card. Walk downwards so
 * fresh higher IDs cannot keep this job alive. Use the window only as hints. */
async function windowKeys(tx: IDatabase, before: string | null, limit: number) {
  const bound = (field: string) => before === null ? '' : `WHERE ${field} < ${keyParam(tx)}`
  const args = before === null ? [limit + 1] : [before, limit + 1]
  // Validate historical SQLite storage as part of these same bounded PK
  // walks. No validation or repair scans run in the polling path.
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

type Batch = { before: string | null; batchSize: number; apply: boolean }

/** Offline only. A restart simply starts at the top. No shared cursor, ledger
 * or flag: each batch commits independently and correct rows are left alone. */
export async function reconcileReadyBatch(db: IDatabase, { before, batchSize, apply }: Batch):
  Promise<ReadyDifferences & { nextBefore: string | null; examined: number }> {
  if (!Number.isSafeInteger(batchSize) || batchSize < 1 || batchSize > 200) throw new RangeError('Approval backfill batch must be 1..200')
  if (before !== null && !signedKey(before)) throw new RangeError('Invalid approval backfill cursor')
  if (typeof apply !== 'boolean' || db.dbType === 'noop') throw new Error('Expected a live database and an explicit repair policy')
  return db.transaction(async tx => {
    if (before === null) await assertReadyComparisons(tx)
    const { ids, flows, more } = await windowKeys(tx, before, batchSize)
    if (apply && ids.length && mysql(tx)) {
      // Preserve the online flow -> cards -> index lock order. The definitive
      // eligibility read must use current rows, not the earlier window snapshot.
      if (flows.length) await tx.query(`SELECT flow_id FROM flow_runs WHERE flow_id IN (${params(flows, '?')}) ORDER BY flow_id FOR UPDATE`, flows)
      await tx.query(`SELECT id FROM approval_cards WHERE id IN (${params(ids, keyParam(tx))}) ORDER BY id FOR UPDATE`, ids)
    }
    const differences = await reconcileReadyCards(tx, ids, apply)
    return { nextBefore: more ? ids[ids.length - 1] : null, examined: ids.length, ...differences }
  }, { isolation: 'repeatable-read' })
}
