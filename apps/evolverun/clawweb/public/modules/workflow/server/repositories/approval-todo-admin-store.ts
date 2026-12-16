import type { IDatabase } from '@avernet/clawweb-shared/server/db'
import { normalizeTodoId, TODO_BATCH_LIMIT, TodoIndexUnavailable } from '../../shared/approval-todo-admin.js'
import type { TodoId, TodoMode, TodoSearch, TodoItem, TodoPage, TodoChange, TodoStore } from '../../shared/approval-todo-admin.js'
import { APPROVAL_READY_POLLING_KEY, resolveReadyPollPolicy } from '../config/approval-ready-polling.js'
import { isMissingLegacyTable } from './legacy-retry-write-fence.js'
import { removeReadyCard } from './approval-ready-write.js'
import { AppConfigRepository } from './app-config-repository.js'

// Only cast the parameter (never the indexed key). Drivers otherwise round BIGINT
// result numbers and MySQL can compare BIGINT to a decimal string as DOUBLE.
const idParam = (db: IDatabase) => db.dialect.driver === 'mysql2' ? 'CAST(? AS SIGNED)' : 'CAST(? AS INTEGER)'
const idText = (db: IDatabase, column: string) => `CAST(${column} AS ${db.dialect.driver === 'mysql2' ? 'CHAR' : 'TEXT'})`
const placeholders = (values: readonly unknown[], param = '?') => values.map(() => param).join(', ')
function requireId(value: unknown): TodoId {
  const id = normalizeTodoId(value)
  if (id === null) throw new RangeError('Invalid approval card ID')
  return id
}

const missingFlow = `NOT EXISTS (SELECT 1 FROM flow_runs r WHERE r.flow_id = approval_cards.flow_id)`
// Keep the bounded card IDs as the only outer source. Each scalar subquery
// probes one existing unique key; no optimizer hints or physical index names.
const flowKey = 'r.flow_id = approval_cards.flow_id'
const originBot = `(SELECT r.origin_bot_id FROM flow_runs r WHERE ${flowKey} LIMIT 1)`
// NULL from the scalar means no incomplete parent; COALESCE preserves eligibility
// for an extant parent of unknown status. This projection never leaves the store.
const parentStatus = (lock = '') => `(SELECT COALESCE(r.status, '') FROM flow_runs r
  WHERE ${flowKey} AND r.completed_at IS NULL LIMIT 1${lock})`
const terminal = new Set(['succeeded', 'failed', 'cancelled', 'canceled', 'completed'])
const canCompensate = (status: string | null) => status !== null && !terminal.has(status.trim().toLowerCase())
const missingReady = `approval_cards.delivery_mode = 'card-web'
  AND approval_cards.status IN ('approved', 'rejected') AND approval_cards.processed_at IS NULL
  AND (SELECT i.card_id FROM approval_ready_index i WHERE i.card_id = approval_cards.id LIMIT 1) IS NULL`

function checkedIds(ids: TodoId[]) {
  if (ids.length > TODO_BATCH_LIMIT) {
    throw new RangeError('Invalid approval card selection')
  }
  return [...new Set(ids.map(requireId))]
}

// Only exact driver diagnostics for the optional target are a capability failure.
// In particular a missing flow table, permission error or lost connection is NOT one.
function indexError(error: unknown, targetOnly = false): never {
  if (error instanceof Error) {
    const { message } = error
    const code = (error as {code?: string}).code
    if ((targetOnly && (code === 'ER_NO_SUCH_TABLE' || code === 'ER_BAD_FIELD_ERROR'))
      || /^no such table: (?:main\.)?approval_ready_index$/i.test(message)
      || /^Table '(?:[^']+\.)?approval_ready_index' doesn't exist$/i.test(message)
      || /^table approval_ready_index has no column named (?:card_id|origin_bot_id|resolved_at)$/i.test(message)
      || (targetOnly && /^(?:no such column: (?:card_id|origin_bot_id|resolved_at)|Unknown column '(?:card_id|origin_bot_id|resolved_at)' in 'field list')$/i.test(message))) {
      throw new TodoIndexUnavailable('待办索引表不存在或缺少必要列')
    }
  }
  throw error
}

async function withTarget<T>(db: IDatabase, mode: TodoMode, fn: () => Promise<T>): Promise<T> {
  if (db.dbType === 'noop') throw new Error('Approval maintenance requires a database')
  if (mode === 'orphan') return fn()
  if (mode !== 'compensate') throw new RangeError('Unknown approval maintenance mode')
  // Even an empty search must distinguish an unavailable target from an empty page.
  await db.query('SELECT card_id, origin_bot_id, resolved_at FROM approval_ready_index LIMIT 0')
    .catch(error => indexError(error, true))
  return fn().catch(error => indexError(error))
}

async function readItems(db: IDatabase, mode: TodoMode, ids: TodoId[], filter?: TodoSearch): Promise<TodoItem[]> {
  if (!ids.length) return []
  const clauses = [`approval_cards.id IN (${placeholders(ids, idParam(db))})`, mode === 'orphan' ? missingFlow : missingReady]
  const params: unknown[] = [...ids]
  if (filter?.status) { clauses.push('approval_cards.status = ?'); params.push(filter.status) }
  if (filter?.from !== undefined) { clauses.push('approval_cards.resolved_at >= ?'); params.push(filter.from) }
  if (filter?.to !== undefined) { clauses.push('approval_cards.resolved_at < ?'); params.push(filter.to) }
  if (filter?.q) {
    const fields = ['approval_cards.flow_id', 'approval_cards.workflow_id', 'approval_cards.workflow_title']
    if (mode === 'compensate') fields.push(originBot)
    const matches = fields.map(field => `INSTR(LOWER(${field}), LOWER(?)) > 0`)
    params.push(...fields.map(() => filter.q))
    clauses.push(`(${matches.join(' OR ')})`)
  }
  const rows = await db.query<Omit<TodoItem, 'cardId'> & {cardId: string; parentStatus: string | null}>(`SELECT ${idText(db, 'approval_cards.id')} AS cardId, approval_cards.flow_id AS flowId,
    approval_cards.workflow_id AS workflowId, COALESCE(approval_cards.workflow_title, '') AS workflowTitle,
    approval_cards.status, approval_cards.resolved_at AS resolvedAt,
    ${mode === 'orphan' ? 'NULL' : originBot} AS originBotId,
    ${mode === 'compensate' ? parentStatus() : 'NULL'} AS parentStatus
    FROM approval_cards
    WHERE ${clauses.join(' AND ')} ORDER BY approval_cards.id DESC`, params)
  return rows.flatMap(({parentStatus: status, ...row}) => mode === 'compensate' && !canCompensate(status) ? [] : [{
    ...row, cardId: requireId(row.cardId), resolvedAt: row.resolvedAt === null ? null : Number(row.resolvedAt),
  }])
}

async function search(db: IDatabase, input: TodoSearch): Promise<TodoPage> {
  const before = input.beforeId === undefined ? undefined : requireId(input.beforeId)
  // A numeric-only keyword is an exact card id, never a text match or history scan.
  if (input.q !== undefined && /^\d+$/.test(input.q)) {
    const id = normalizeTodoId(input.q)
    if (id === null || (before !== undefined && BigInt(id) >= BigInt(before))) return {items: [], nextBeforeId: null}
    return {items: await readItems(db, input.mode, [id], {...input, q: undefined}), nextBeforeId: null}
  }
  // Page the *source*, not just the matches. A sparse filter can return an empty
  // page with a continuation, without ever scanning all historical cards in one request.
  const window = await db.query<{ cardId: string }>(`SELECT ${idText(db, 'id')} AS cardId FROM approval_cards
    ${before === undefined ? '' : `WHERE id < ${idParam(db)}`} ORDER BY approval_cards.id DESC LIMIT ?`,
    [...(before === undefined ? [] : [before]), TODO_BATCH_LIMIT + 1])
  const ids = window.slice(0, TODO_BATCH_LIMIT).map(row => requireId(row.cardId))
  return { items: await readItems(db, input.mode, ids, input), nextBeforeId: window.length > ids.length ? ids[ids.length - 1] : null }
}

async function insertMissing(tx: IDatabase, cardId: TodoId, flowId: string) {
  try {
    return await tx.exec(`INSERT INTO approval_ready_index (card_id, origin_bot_id, resolved_at)
      SELECT approval_cards.id, ${originBot}, approval_cards.resolved_at FROM approval_cards
      WHERE approval_cards.id = ${idParam(tx)} AND approval_cards.flow_id = ? AND ${missingReady}`, [cardId, flowId])
  } catch (error) {
    // A producer need not take our source locks. At READ COMMITTED it may win
    // the target PK after our anti-join. Never use INSERT IGNORE or an upsert:
    // confirm that exact duplicate via a current read, and preserve its payload.
    if (tx.dialect.driver !== 'mysql2' || (error as {code?: string} | null)?.code !== 'ER_DUP_ENTRY') throw error
    const winner = await tx.query(`SELECT 1 FROM approval_ready_index WHERE card_id = ${idParam(tx)} FOR UPDATE`, [cardId])
    if (!winner.length) throw error
    return {affectedRows: 0}
  }
}

async function apply(db: IDatabase, mode: TodoMode, ids: TodoId[]): Promise<TodoChange[]> {
  if (!ids.length) return []
  // Pre-read only locates the run locks. Tying the DML to both id and flow_id
  // means a concurrent re-parent between this read and the transaction is skipped.
  const locations = await db.query<{ cardId: string; flow_id: string }>(
    `SELECT ${idText(db, 'id')} AS cardId, flow_id FROM approval_cards WHERE id IN (${placeholders(ids, idParam(db))}) ORDER BY approval_cards.id`, ids)
  return db.transaction(async tx => {
    const lock = tx.dialect.driver === 'mysql2' ? ' FOR UPDATE' : ''
    if (locations.length && lock) {
      // Same lock order as approval writers: parents, then cards. Serialize two
      // compensators even at READ COMMITTED; SQLite already holds BEGIN IMMEDIATE.
      const flows = [...new Set(locations.map(row => row.flow_id))]
      await tx.query(`SELECT flow_id FROM flow_runs WHERE flow_id IN (${placeholders(flows)}) ORDER BY flow_id FOR UPDATE`, flows)
      if (mode === 'orphan') await tx.query(`SELECT 1 FROM approval_cards WHERE id IN (${placeholders(ids, idParam(tx))}) ORDER BY id FOR UPDATE`, ids)
    }
    const eligible = new Set<TodoId>()
    if (locations.length && mode === 'compensate') {
      // Current reads on BOTH card and parent; neither a stale preview nor an
      // earlier REPEATABLE READ snapshot may authorize this transaction's insert.
      const cards = await tx.query<{cardId: string; parentStatus: string | null}>(
        `SELECT ${idText(tx, 'id')} AS cardId, ${parentStatus(lock)} AS parentStatus FROM approval_cards
         WHERE id IN (${placeholders(ids, idParam(tx))}) ORDER BY approval_cards.id${lock}`, ids)
      for (const card of cards) if (canCompensate(card.parentStatus)) eligible.add(requireId(card.cardId))
    }
    const applied = new Set<TodoId>()
    for (const row of locations) {
      const cardId = requireId(row.cardId)
      if (mode === 'compensate' && !eligible.has(cardId)) continue
      const changed = mode === 'orphan'
        ? await tx.exec(`DELETE FROM approval_cards WHERE id = ${idParam(tx)} AND flow_id = ? AND ${missingFlow}`, [cardId, row.flow_id])
        : await insertMissing(tx, cardId, row.flow_id)
      if (changed.affectedRows === 1) {
        if (mode === 'orphan') {
          try { await removeReadyCard(tx, cardId) }
          catch (error) {
            // Orphan cleanup also supports older installations with no ready table.
            if (!isMissingLegacyTable(tx, error, 'approval_ready_index')) throw error
          }
        }
        applied.add(cardId)
      }
      else if (changed.affectedRows !== 0) throw new Error('Unexpected approval maintenance write count')
    }
    return ids.map(cardId => applied.has(cardId)
      ? { cardId, outcome: 'applied', reason: mode === 'orphan' ? 'orphan_deleted' : 'index_inserted' }
      : { cardId, outcome: 'skipped', reason: 'not_eligible' })
  })
}

export function createApprovalTodoAdminStore(db: IDatabase): TodoStore {
  const config = new AppConfigRepository(db)
  return {
    async readPollEnabled() {
      if (db.dbType === 'noop') throw new Error('Approval polling policy requires a database')
      const row = await config.findByKey(APPROVAL_READY_POLLING_KEY)
      return resolveReadyPollPolicy(row).mode === 'ready'
    },
    search: input => withTarget(db, input.mode, () => search(db, input)),
    preview: (mode, ids) => withTarget(db, mode, () => readItems(db, mode, checkedIds(ids))),
    apply: (mode, ids) => withTarget(db, mode, () => apply(db, mode, checkedIds(ids))),
  }
}
