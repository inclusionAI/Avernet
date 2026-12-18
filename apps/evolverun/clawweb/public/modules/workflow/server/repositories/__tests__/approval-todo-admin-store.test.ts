// @vitest-environment node
import Database from 'better-sqlite3'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db/sqlite-database'
import { migrationsV37To74 } from '@avernet/clawweb-shared/server/schema-v37-74'
import { TODO_BATCH_LIMIT, TodoIndexUnavailable, type TodoId } from '../../../shared/approval-todo-admin.js'
import { createApprovalTodoAdminStore } from '../approval-todo-admin-store.js'

let raw: Database.Database, db: SqliteDatabase, store: ReturnType<typeof createApprovalTodoAdminStore>
beforeEach(() => {
  raw = new Database(':memory:')
  raw.exec(`CREATE TABLE approval_cards (id INTEGER PRIMARY KEY, flow_id TEXT NOT NULL,
      workflow_id TEXT NOT NULL DEFAULT 'workflow-a', workflow_title TEXT, status TEXT NOT NULL DEFAULT 'approved',
      delivery_mode TEXT NOT NULL DEFAULT 'card-web', resolved_at INTEGER DEFAULT 60, processed_at INTEGER);
    CREATE TABLE flow_runs (flow_id TEXT PRIMARY KEY, status TEXT, origin_bot_id TEXT, completed_at INTEGER);
    CREATE TABLE approval_ready_index (card_id INTEGER PRIMARY KEY, origin_bot_id TEXT, resolved_at INTEGER,
      gmt_create INTEGER NOT NULL DEFAULT 100, gmt_modify INTEGER NOT NULL DEFAULT 111);`)
  db = new SqliteDatabase(raw)
  store = createApprovalTodoAdminStore(db)
})
afterEach(async () => { vi.restoreAllMocks(); await db.close() })

function card(id: number, status = 'approved', mode = 'card-web', processed: number | null = null) {
  raw.prepare(`INSERT INTO approval_cards (id, flow_id, status, delivery_mode, processed_at) VALUES (?, ?, ?, ?, ?)`)
    .run(id, `run-${id}`, status, mode, processed)
}
function flow(id: number, status: string | null = 'running', owner: string | null = 'bot') {
  raw.prepare('INSERT INTO flow_runs (flow_id, status, origin_bot_id) VALUES (?, ?, ?)').run(`run-${id}`, status, owner)
}
const cardIds = (rows: {cardId: TodoId}[]) => rows.map(row => row.cardId)
const selected = (n: number) => Array.from({length: n}, (_, i) => i + 1)

describe('approval todo admin repository', () => {
  it('reports the persisted policy even before the next runtime refresh, independently of index readiness', async () => {
    await expect(store.readPollEnabled()).rejects.toThrow() // missing config table, not a confirmed OFF
    for (const sql of migrationsV37To74.find(entry => entry.version === 71)!.sql) raw.exec(sql)
    raw.exec('DROP TABLE approval_ready_index')
    expect(await store.readPollEnabled()).toBe(false) // missing row in a readable table
    raw.exec("INSERT INTO cm_app_config(config_key,config_yaml,enabled) VALUES('approvalReadyPolling','true',1)")
    expect(await store.readPollEnabled()).toBe(true)
    raw.exec('UPDATE cm_app_config SET enabled=0')
    expect(await store.readPollEnabled()).toBe(false)
    raw.exec("UPDATE cm_app_config SET enabled=1, config_yaml='mode: ready'")
    expect(await store.readPollEnabled()).toBe(false)
  })
  it('uses the same precise eligibility for search, explicit preview and conditional compensation', async () => {
    card(1); flow(1, null, null)
    card(2, 'rejected'); flow(2, 'waiting', '')
    raw.exec('UPDATE approval_cards SET resolved_at=NULL WHERE id=1')
    card(3); flow(3)
    raw.exec("INSERT INTO approval_ready_index VALUES (3, 'original', 40, 4, 5)")
    card(4) // no flow; never a compensation source
    card(5, 'pending'); flow(5)
    card(6, 'approved', 'audited-retry-card-web'); flow(6)
    card(7, 'rejected', 'card-web', 0); flow(7)
    for (const [n, state] of ['succeeded', 'failed', 'cancelled', 'canceled', 'completed'].entries()) {
      card(8 + n); flow(8 + n, `  ${state.toUpperCase()} `)
    }
    card(13); flow(13, null); card(14); flow(14, ' Running ')
    raw.exec("UPDATE flow_runs SET completed_at=0 WHERE flow_id IN ('run-13','run-14')")
    const ids = selected(15)
    const { items } = await store.search({mode: 'compensate'})
    expect(cardIds(items)).toEqual([2, 1])
    expect(items[1]).toEqual({cardId: 1, workflowId: 'workflow-a', workflowTitle: '', flowId: 'run-1',
      status: 'approved', resolvedAt: null, originBotId: null})
    expect(await store.preview('compensate', ids)).toEqual(items)
    expect(cardIds(await store.preview('orphan', ids))).toEqual([4])
    const result = await store.apply('compensate', ids)
    expect(cardIds(result)).toEqual(ids)
    expect(cardIds(result.filter(row => row.outcome === 'applied'))).toEqual([1, 2])
    expect(await store.preview('compensate', ids)).toEqual([])
    expect(raw.prepare('SELECT * FROM approval_ready_index ORDER BY card_id').all()).toEqual([
      {card_id: 1, origin_bot_id: null, resolved_at: null, gmt_create: 100, gmt_modify: 111},
      {card_id: 2, origin_bot_id: '', resolved_at: 60, gmt_create: 100, gmt_modify: 111},
      {card_id: 3, origin_bot_id: 'original', resolved_at: 40, gmt_create: 4, gmt_modify: 5},
    ])
  })

  it('normalizes JS whitespace identically at search, preview and apply without exposing parent status', async () => {
    const states = ['\tFAILED\n', '\u00a0\rSuCcEeDeD\u3000', '\fCANCELED\v', '\u2028cancelled\u2029', '\ufeffcompleted\u2003',
      '\tFuture-Phase\n', 'fail ed', null, 'waiting']
    for (const [i, status] of states.entries()) { card(i + 1); flow(i + 1, status) }
    const items = (await store.search({mode: 'compensate'})).items
    expect(cardIds(items)).toEqual([9, 8, 7, 6]); expect(items[0]).not.toHaveProperty('parentStatus')
    const ids = selected(states.length)
    expect(await store.preview('compensate', ids)).toEqual(items)
    raw.prepare("UPDATE flow_runs SET status=? WHERE flow_id='run-9'").run('\u2002\tFaILeD\n\ufeff')
    const result = await store.apply('compensate', ids)
    expect(cardIds(result.filter(row => row.outcome === 'applied'))).toEqual([6, 7, 8])
    expect(raw.prepare('SELECT card_id FROM approval_ready_index ORDER BY card_id').all()).toEqual([{card_id: 6}, {card_id: 7}, {card_id: 8}])
  })

  it('rechecks after preview, retaining newly restored parents and removing only the deleted card from the index', async () => {
    card(1, 'pending'); card(2); card(3); flow(3, null, null)
    raw.exec("INSERT INTO approval_ready_index VALUES (2, 'old', 2, 88, 99), (3, 'live', 3, 77, 98)")
    expect(cardIds(await store.preview('orphan', [1, 2, 3]))).toEqual([2, 1])
    flow(1, null, null)
    const results = await Promise.all([store.apply('orphan', [1, 2]), store.apply('orphan', [2, 3])])
    expect(cardIds(results.flat().filter(r => r.outcome === 'applied'))).toEqual([2])
    expect(raw.prepare('SELECT id FROM approval_cards ORDER BY id').all()).toEqual([{id: 1}, {id: 3}])
    expect(raw.prepare('SELECT * FROM approval_ready_index').all()).toEqual([{card_id: 3, origin_bot_id: 'live', resolved_at: 3, gmt_create: 77, gmt_modify: 98}])
  })

  it('rechecks card, parent and ready status after preview and never updates or replaces an existing entry', async () => {
    for (const id of selected(5)) { card(id); flow(id) }
    expect(cardIds(await store.preview('compensate', selected(5)))).toEqual([5, 4, 3, 2, 1])
    raw.exec(`UPDATE approval_cards SET processed_at=7 WHERE id=1;
      UPDATE flow_runs SET completed_at=0 WHERE flow_id='run-2';
      DELETE FROM flow_runs WHERE flow_id='run-3';
      INSERT INTO approval_ready_index VALUES (4, 'preserve', 123, 8, 9);
      CREATE TRIGGER forbid_ready_update BEFORE UPDATE ON approval_ready_index BEGIN SELECT RAISE(ABORT, 'unexpected update'); END;`)
    const concurrent = await Promise.all([store.apply('compensate', selected(5)), store.apply('compensate', [5])])
    expect(cardIds(concurrent.flat().filter(r => r.outcome === 'applied'))).toEqual([5])
    expect(await store.apply('compensate', [5])).toEqual([{cardId: 5, outcome: 'skipped', reason: expect.any(String)}])
    expect(raw.prepare('SELECT * FROM approval_ready_index ORDER BY card_id').all()).toEqual([
      {card_id: 4, origin_bot_id: 'preserve', resolved_at: 123, gmt_create: 8, gmt_modify: 9},
      {card_id: 5, origin_bot_id: 'bot', resolved_at: 60, gmt_create: 100, gmt_modify: 111},
    ])
  })

  it('advances the source PK cursor even over empty filtered pages, and ignores concurrent newer cards', async () => {
    for (const id of selected(TODO_BATCH_LIMIT * 2 + 1)) { card(id); if (id !== 1) flow(id) }
    const input = {mode: 'orphan', q: 'workflow-a'} as const
    const first = await store.search(input)
    expect(first).toEqual({items: [], nextBeforeId: TODO_BATCH_LIMIT + 2})
    card(TODO_BATCH_LIMIT * 2 + 2)
    const second = await store.search({...input, beforeId: first.nextBeforeId!})
    expect(second).toEqual({items: [], nextBeforeId: 2})
    const last = await store.search({...input, beforeId: second.nextBeforeId!})
    expect(cardIds(last.items)).toEqual([1]); expect(last.nextBeforeId).toBeNull()
  })

  it('looks up a numeric keyword by exact PK even outside the historical window', async () => {
    for (const id of selected(TODO_BATCH_LIMIT + 3)) card(id)
    raw.exec("UPDATE approval_cards SET workflow_title = '1' WHERE id > 1")
    const reads = vi.spyOn(db, 'query')
    const result = await store.search({mode: 'orphan', q: '1'})
    expect(cardIds(result.items)).toEqual([1]); expect(result.nextBeforeId).toBeNull()
    expect(reads).toHaveBeenCalledExactlyOnceWith(expect.stringContaining('approval_cards.id IN (CAST(? AS INTEGER))'), [1])
    expect((await store.search({mode: 'orphan', q: '001'})).items).toEqual([])
    expect((await store.search({mode: 'orphan', q: '1', status: 'pending'})).items).toEqual([])
    expect(await store.search({mode: 'orphan', q: '1', beforeId: 1})).toEqual({items: [], nextBeforeId: null})
    expect(await store.search({mode: 'orphan', q: '999999999999999999999'})).toEqual({items: [], nextBeforeId: null})
  })

  it.each(['orphan', 'compensate'] as const)('%s acts only on the exact signed BIGINTs, not adjacent cards of the same flow', async mode => {
    const first = '9007199254740992', next = '9007199254740993', penultimate = '9223372036854775806', max = '9223372036854775807'
    const ids = [Number.MAX_SAFE_INTEGER, first, next, penultimate, max]
    for (const id of ids) raw.prepare("INSERT INTO approval_cards (id,flow_id) VALUES (?, 'shared')").run(id)
    if (mode === 'compensate') raw.exec("INSERT INTO flow_runs (flow_id) VALUES ('shared')")
    expect(cardIds((await store.search({mode})).items)).toEqual([...ids].reverse())
    for (const id of ids) expect(cardIds((await store.search({mode, q: String(id)})).items)).toEqual([id])
    expect(cardIds((await store.search({mode, q: next, beforeId: '10000000000000000'})).items)).toEqual([next])
    expect((await store.search({mode, q: next, beforeId: first})).items).toEqual([])
    expect(cardIds(await store.preview(mode, [first, max]))).toEqual([max, first])
    expect((await store.apply(mode, [first, max])).map(r => [r.cardId, r.outcome])).toEqual([[first, 'applied'], [max, 'applied']])
    expect((await store.apply(mode, [first, max])).map(r => r.outcome)).toEqual(['skipped', 'skipped'])
    expect(cardIds(await store.preview(mode, ids))).toEqual([penultimate, next, Number.MAX_SAFE_INTEGER])
    const ready = raw.prepare('SELECT CAST(card_id AS TEXT) AS id FROM approval_ready_index ORDER BY card_id').all()
    expect(ready).toEqual(mode === 'compensate' ? [{id: first}, {id: max}] : [])
    for (const bad of [Number(first), '01', '9223372036854775808']) {
      await expect(store.apply(mode, [bad])).rejects.toThrow('Invalid approval card ID')
      await expect(store.search({mode, beforeId: bad})).rejects.toThrow('Invalid approval card ID')
    }
  })

  it('uses numeric key order and indexed bounds for a decimal-string continuation', async () => {
    const max = 9223372036854775807n
    const tail = Array.from({length: TODO_BATCH_LIMIT + 1}, (_, i) => String(max - BigInt(i)))
    for (const id of tail) raw.prepare("INSERT INTO approval_cards (id,flow_id) VALUES (?, 'absent')").run(id)
    card(9); card(10)
    const first = await store.search({mode: 'orphan'})
    expect(cardIds(first.items)).toEqual(tail.slice(0, -1)); expect(first.nextBeforeId).toBe(tail.at(-2))
    const reads = vi.spyOn(db, 'query')
    const last = await store.search({mode: 'orphan', beforeId: first.nextBeforeId!})
    expect(cardIds(last.items)).toEqual([tail.at(-1), 10, 9]); expect(last.nextBeforeId).toBeNull()
    for (const [sql, params] of reads.mock.calls) {
      const plan = raw.prepare(`EXPLAIN QUERY PLAN ${sql}`).all(...(params ?? [])) as {detail: string}[]
      expect(plan.some(step => step.detail.includes('SEARCH approval_cards USING INTEGER PRIMARY KEY'))).toBe(true)
      expect(plan.some(step => step.detail.includes('TEMP B-TREE'))).toBe(false)
    }
  })

  it('rejects a noop database in every mode and operation before touching storage', async () => {
    Object.defineProperty(db, 'dbType', {value: 'noop'})
    const reads = vi.spyOn(db, 'query')
    for (const mode of ['orphan', 'compensate'] as const) {
      await expect(store.search({mode})).rejects.toThrow('requires a database')
      await expect(store.preview(mode, [1])).rejects.toThrow('requires a database')
      await expect(store.apply(mode, [1])).rejects.toThrow('requires a database')
    }
    expect(reads).not.toHaveBeenCalled()
  })

  it('binds literal keywords and [from, to) resolution times alongside card status', async () => {
    for (const id of selected(4)) card(id, id === 4 ? 'approved' : 'rejected')
    raw.exec(`UPDATE approval_cards SET workflow_title = 'A%_X', resolved_at = id + 19`)
    const input = {mode: 'orphan', q: '%_x', status: 'rejected', from: 21, to: 22} as const
    expect(cardIds((await store.search(input)).items)).toEqual([2])
    expect((await store.search({...input, q: "x' OR 1=1 --"})).items).toEqual([])
    expect(cardIds((await store.search({mode: 'orphan', q: '3'})).items)).toEqual([3])
  })

  it.each(['absent', 'incompatible'])('fails only compensation closed when its target is %s, even on an empty page', async shape => {
    raw.exec('DROP TABLE approval_ready_index')
    if (shape === 'incompatible') raw.exec('CREATE TABLE approval_ready_index (card_id INTEGER PRIMARY KEY)')
    await expect(store.search({mode: 'compensate'})).rejects.toBeInstanceOf(TodoIndexUnavailable)
    card(1)
    await expect(store.preview('compensate', [1])).rejects.toBeInstanceOf(TodoIndexUnavailable)
    await expect(store.apply('compensate', [1])).rejects.toBeInstanceOf(TodoIndexUnavailable)
    expect(cardIds((await store.search({mode: 'orphan'})).items)).toEqual([1])
    expect(cardIds(await store.preview('orphan', [1]))).toEqual([1])
    expect((await store.apply('orphan', [1]))[0].outcome).toBe('applied')
  })

  it('propagates failed parent lookups in every path; failures neither delete cards nor masquerade as a missing index', async () => {
    card(1); flow(1); raw.exec('DROP TABLE flow_runs')
    for (const mode of ['orphan', 'compensate'] as const) {
      for (const op of [() => store.search({mode}), () => store.preview(mode, [1]), () => store.apply(mode, [1])]) {
        await expect(op()).rejects.toThrow('no such table: flow_runs')
      }
    }
    expect(raw.prepare('SELECT id FROM approval_cards').all()).toEqual([{id: 1}])
    expect(raw.prepare('SELECT card_id FROM approval_ready_index').all()).toEqual([])
  })

  it('propagates a target permission failure instead of classifying it as missing', async () => {
    const denial = Object.assign(new Error('SELECT command denied for table approval_ready_index'), {code: 'ER_TABLEACCESS_DENIED_ERROR'})
    vi.spyOn(db, 'query').mockRejectedValueOnce(denial)
    await expect(store.apply('compensate', [1])).rejects.toBe(denial)
  })

  it('rolls back the whole batch if a later write fails', async () => {
    card(1); card(2)
    raw.exec(`CREATE TRIGGER refuse_second BEFORE DELETE ON approval_cards WHEN OLD.id=2
      BEGIN SELECT RAISE(ABORT, 'write failed'); END;`)
    await expect(store.apply('orphan', [1, 2])).rejects.toThrow('write failed')
    expect(cardIds(await store.preview('orphan', [1, 2]))).toEqual([2, 1])
  })
})
