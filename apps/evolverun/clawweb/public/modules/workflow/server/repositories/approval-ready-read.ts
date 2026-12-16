import type { IDatabase } from '@avernet/clawweb-shared/server/db'
import type { ApprovalCardRow } from './approval-card-repository.js'
import { approvalCardLegacyProjection, approvalReadyBotScope, approvalReadyCardSql, approvalReadyFlowSql } from './approval-ready-sql.js'

export function readApprovalBaseline(tx: IDatabase, limit: number, botId?: string): Promise<ApprovalCardRow[]> {
  const scope = approvalReadyBotScope('fr', botId)
  return tx.query<ApprovalCardRow>(
    `SELECT ${approvalCardLegacyProjection('ac')} FROM approval_cards ac
     WHERE ${approvalReadyCardSql('ac')} AND EXISTS (
       SELECT 1 FROM flow_runs fr WHERE fr.flow_id = ac.flow_id AND ${approvalReadyFlowSql('fr')}${scope.sql}
     ) ORDER BY ac.resolved_at DESC, ac.id DESC LIMIT ?`,
    [...scope.params, limit],
  )
}

const PAGE_SIZE = 64
const MAX_CANDIDATES = 1024

// Driver numbers can round adjacent BIGINTs to the same value. Keep exact
// decimal strings for all internal keys, casting parameters, not indexed columns.
const numberParam = (tx: IDatabase) => tx.dialect.driver === 'mysql2' ? 'CAST(? AS SIGNED)' : 'CAST(? AS INTEGER)'
const numberText = (tx: IDatabase, column: string) => `CAST(${column} AS ${tx.dialect.driver === 'mysql2' ? 'CHAR' : 'TEXT'})`
const idParams = (tx: IDatabase, ids: string[]) => ids.map(() => numberParam(tx)).join(', ')

type Candidate = { cardKey: string; timeKey: string | null }
type CardDetail = ApprovalCardRow & Candidate

async function readPage(tx: IDatabase, limit: number, cursor: Candidate | undefined, nullTail: boolean, botId?: string) {
  const scope = approvalReadyBotScope('i', botId)
  const clauses = []
  const params: unknown[] = []
  if (nullTail) {
    clauses.push('i.resolved_at IS NULL')
    if (cursor?.timeKey === null) {
      clauses.push(`i.card_id < ${numberParam(tx)}`)
      params.push(cursor.cardKey)
    }
  } else if (cursor) {
    // Seek only within non-NULL timestamps. Once exhausted, the caller switches
    // to a separate NULL range; tuple comparison against NULL would miss it.
    const n = numberParam(tx)
    clauses.push(`i.resolved_at <= ${n} AND (i.resolved_at < ${n} OR i.card_id < ${n})`)
    params.push(cursor.timeKey, cursor.timeKey, cursor.cardKey)
  }
  return tx.query<Candidate>(`SELECT ${numberText(tx, 'i.card_id')} AS cardKey, ${numberText(tx, 'i.resolved_at')} AS timeKey
    FROM approval_ready_index i WHERE ${clauses.join(' AND ') || '1 = 1'}${scope.sql}
    ORDER BY i.resolved_at DESC, i.card_id DESC LIMIT ?`, [...params, ...scope.params, limit])
}

async function loadDetails(tx: IDatabase, page: Candidate[]) {
  const ids = [...new Set(page.map(row => row.cardKey))]
  return tx.query<CardDetail>(`SELECT ${approvalCardLegacyProjection('ac')},
    ${numberText(tx, 'ac.id')} AS cardKey, ${numberText(tx, 'ac.resolved_at')} AS timeKey
    FROM approval_cards ac WHERE ac.id IN (${idParams(tx, ids)}) AND ${approvalReadyCardSql('ac')}`, ids)
}

/** Return each *requested* spelling, not the canonical spelling stored in the
 * parent. A JS map of `WHERE flow_id IN (...)` results would incorrectly drop
 * collation-equivalent keys. At most one bounded parent statement per page;
 * each branch probes the unique parent key once per uncached raw flow ID.
 */
async function loadParents(tx: IDatabase, cards: CardDetail[], cache: Map<string, boolean>, botId?: string) {
  const keys = [...new Set(cards.map(card => card.flow_id))].filter(key => !cache.has(key))
  if (!keys.length) return
  const scope = approvalReadyBotScope('fr', botId)
  const probe = `SELECT ? AS flow_id FROM flow_runs fr WHERE fr.flow_id = ? AND ${approvalReadyFlowSql('fr')}${scope.sql}`
  const matches = await tx.query<{ flow_id: string }>(keys.map(() => probe).join(' UNION ALL '),
    keys.flatMap(key => [key, key, ...scope.params]))
  for (const key of keys) cache.set(key, false)
  for (const { flow_id } of matches) cache.set(flow_id, true)
}

/** Caller owns the consistent read snapshot and the proof that the index is
 * complete for that snapshot (including matching origin_bot_id collation on
 * index and source). No repairs here. An untrustworthy ordering key
 * or exhausted scan budget rejects the *whole* result instead of returning partial delivery.
 */
export async function readApprovalReady(tx: IDatabase, limit: number, botId?: string): Promise<ApprovalCardRow[]> {
  if (!Number.isSafeInteger(limit) || limit < 0) throw new RangeError('Invalid approval ready limit')
  if (limit === 0) return []
  const result: ApprovalCardRow[] = []
  const emitted = new Set<string>()
  const parents = new Map<string, boolean>()
  let cursor: Candidate | undefined
  let nullTail = false
  let remaining = MAX_CANDIDATES
  for (;;) {
    const size = Math.min(PAGE_SIZE, remaining)
    const window = await readPage(tx, size + 1, cursor, nullTail, botId)
    const page = window.slice(0, size)
    if (page.length) {
      const details = await loadDetails(tx, page)
      await loadParents(tx, details, parents, botId)
      const byId = new Map(details.map(row => [row.cardKey, row]))
      for (const candidate of page) {
        const detail = byId.get(candidate.cardKey)
        if (!detail || !parents.get(detail.flow_id) || emitted.has(candidate.cardKey)) continue
        const { cardKey, timeKey, ...wire } = detail
        if (timeKey !== candidate.timeKey) throw new Error('Stale approval ready ordering key')
        result.push(wire)
        emitted.add(cardKey)
        if (result.length === limit) return result
      }
      remaining -= page.length
    }
    if (window.length > size) {
      if (!remaining) throw new Error('Approval ready candidate budget exceeded')
      cursor = page[page.length - 1]
      nullTail = window[size].timeKey === null
    } else if (cursor && !nullTail) {
      // Only a continuation in the non-NULL range has an unvisited NULL tail.
      nullTail = true
      cursor = undefined
    } else return result
  }
}
