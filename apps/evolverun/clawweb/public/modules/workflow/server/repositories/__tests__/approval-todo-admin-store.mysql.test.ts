// @vitest-environment node
import { randomUUID } from 'node:crypto'
import mysql, { type Connection, type Pool, type RowDataPacket } from 'mysql2/promise'
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { MysqlDatabase } from '@avernet/clawweb-shared/server/db/mysql-database'
import { TodoIndexUnavailable } from '../../../shared/approval-todo-admin.js'
import { createApprovalTodoAdminStore } from '../approval-todo-admin-store.js'

// Explicit disposable local socket only. Never use deployment config, a TCP host,
// or an existing database. Both mysql2 adapter modes run against this MySQL server.
const socketPath = process.env.CLAWWEB_TODO_TEST_MYSQL_SOCKET
const schema = 'cw_todo_test_' + randomUUID().replaceAll('-', '')
describe.runIf(socketPath)('approval maintenance on a disposable MySQL socket', () => {
  let admin: Connection, pool: Pool
  beforeAll(async () => {
    admin = await mysql.createConnection({socketPath, user: 'root'})
    await admin.query(`CREATE DATABASE ${schema} CHARACTER SET utf8mb4`)
    await admin.query(`USE ${schema}`)
    pool = mysql.createPool({socketPath, user: 'root', database: schema, connectionLimit: 1})
  })
  beforeEach(async () => {
    await admin.query('DROP TABLE IF EXISTS approval_ready_index, approval_cards, flow_runs')
    await admin.query(`CREATE TABLE approval_cards (id BIGINT PRIMARY KEY, flow_id VARCHAR(80) NOT NULL,
      workflow_id VARCHAR(80) DEFAULT 'wf', workflow_title VARCHAR(80), status VARCHAR(32) DEFAULT 'approved',
      delivery_mode VARCHAR(32) DEFAULT 'card-web', resolved_at BIGINT, processed_at BIGINT) ENGINE=InnoDB`)
    await admin.query(`CREATE TABLE flow_runs (id BIGINT AUTO_INCREMENT PRIMARY KEY, flow_id VARCHAR(80) NOT NULL UNIQUE,
      status VARCHAR(32), origin_bot_id VARCHAR(80), completed_at BIGINT) ENGINE=InnoDB`)
    await admin.query(`CREATE TABLE approval_ready_index (card_id BIGINT PRIMARY KEY, origin_bot_id VARCHAR(80),
      resolved_at BIGINT, gmt_create BIGINT NOT NULL DEFAULT 100, gmt_modify BIGINT NOT NULL DEFAULT 101) ENGINE=InnoDB`)
    await admin.query("INSERT INTO approval_cards (id, flow_id) VALUES (1,'parent'), (2,'absent')")
    await admin.query("INSERT INTO flow_runs (flow_id, status, origin_bot_id) VALUES ('parent', NULL, NULL)")
  })
  afterAll(async () => {
    await pool?.end()
    if (admin) { try { await admin.query(`DROP DATABASE IF EXISTS ${schema}`) } finally { await admin.end() } }
  })

  it.each(['mysql', 'zdas'] as const)('%s uses mysql2 locking SQL and the conditional insert', async dialect => {
    const db = new MysqlDatabase(pool, dialect), store = createApprovalTodoAdminStore(db)
    expect(db.dialect.driver).toBe('mysql2')
    const page = await store.search({mode: 'compensate', q: '1'})
    expect(page.items).toMatchObject([{cardId: 1, originBotId: null, resolvedAt: null}])
    expect(await store.preview('compensate', [1, 2])).toEqual(page.items)
    expect(await store.apply('compensate', [1, 2])).toMatchObject([{outcome: 'applied'}, {outcome: 'skipped'}])
    expect(await store.apply('compensate', [1])).toMatchObject([{outcome: 'skipped'}])
    expect(await db.query('SELECT gmt_create, gmt_modify FROM approval_ready_index WHERE card_id = 1'))
      .toEqual([{gmt_create: 100, gmt_modify: 101}])
    expect(await store.apply('orphan', [1, 2])).toMatchObject([{outcome: 'skipped'}, {outcome: 'applied'}])
    await admin.query('DROP TABLE approval_ready_index')
    await expect(store.search({mode: 'compensate'})).rejects.toBeInstanceOf(TodoIndexUnavailable)
  })

  it('checks normalized terminal states and completion timestamps at search, preview and commit', async () => {
    const store = createApprovalTodoAdminStore(new MysqlDatabase(pool))
    const states = ['\u00a0\rSucCEEded\u3000', '\tFAILED\n', '\u2028Cancelled\u2029', '\fCanceled\v', '\ufeffCoMPleted\u2003', null, 'waiting', '\tFuture-Phase\n', null, '\u2003future-phase-b\u2029']
    for (const [index, status] of states.entries()) {
      await admin.query('INSERT INTO approval_cards (id, flow_id) VALUES (?, ?)', [index + 3, `flow-${index}`])
      await admin.query('INSERT INTO flow_runs (flow_id, status, completed_at) VALUES (?, ?, ?)',
        [`flow-${index}`, status, index === 5 || index === 6 ? 0 : null])
    }
    const all = Array.from({length: states.length + 2}, (_, i) => i + 1)
    const eligible = (await store.search({mode: 'compensate'})).items
    expect(eligible.map(x => x.cardId)).toEqual([12, 11, 10, 1]); expect(eligible[0]).not.toHaveProperty('parentStatus')
    expect(await store.preview('compensate', all)).toEqual(eligible)
    await admin.query("UPDATE flow_runs SET completed_at=0 WHERE flow_id='flow-8'")
    await admin.query("UPDATE flow_runs SET status=? WHERE flow_id='flow-7'", ['\u2002\tFaILeD\n\ufeff'])
    const changes = await store.apply('compensate', all)
    expect(changes.filter(x => x.outcome === 'applied').map(x => x.cardId)).toEqual([1, 12])
    expect((await store.preview('orphan', all)).map(x => x.cardId)).toEqual([2])
  })

  it.each(['orphan', 'compensate'] as const)('%s preserves neighboring BIGINT keys across preview, mutation and retry', async mode => {
    const store = createApprovalTodoAdminStore(new MysqlDatabase(pool))
    const first = '9007199254740992', next = '9007199254740993', penultimate = '9223372036854775806', max = '9223372036854775807'
    const ids = [Number.MAX_SAFE_INTEGER, first, next, penultimate, max]
    const flow = mode === 'orphan' ? 'absent' : 'parent'
    await admin.query('INSERT INTO approval_cards (id, flow_id) VALUES ?', [ids.map(id => [id, flow])])
    for (const id of ids) expect((await store.search({mode, q: String(id)})).items.map(x => x.cardId)).toEqual([id])
    expect((await store.preview(mode, [first, max])).map(x => x.cardId)).toEqual([max, first])
    const write = () => store.apply(mode, [first, max])
    expect((await write()).map(x => [x.cardId, x.outcome])).toEqual([[first, 'applied'], [max, 'applied']])
    expect((await write()).map(x => x.outcome)).toEqual(['skipped', 'skipped'])
    expect((await store.preview(mode, ids)).map(x => x.cardId)).toEqual([penultimate, next, Number.MAX_SAFE_INTEGER])
    const [ready] = await admin.query<RowDataPacket[]>('SELECT CAST(card_id AS CHAR) AS id FROM approval_ready_index ORDER BY card_id')
    expect(ready.map(x => x.id)).toEqual(mode === 'compensate' ? [first, max] : [])
    const [rows] = await admin.query<RowDataPacket[]>(`SELECT CAST(id AS CHAR) AS exactId FROM approval_cards
      WHERE id > 2 ORDER BY approval_cards.id`)
    expect(rows.map(x => x.exactId)).toEqual((mode === 'compensate' ? ids : [Number.MAX_SAFE_INTEGER, next, penultimate]).map(String))
  })

  it('keeps the 50-card candidate read and conditional insert on keyed probes in a populated fixture', async () => {
    const max = 9223372036854775807n
    const history = Array.from({length: 2048}, (_, i) => [String(max - BigInt(i)), `flow-${i}`])
    await admin.query('INSERT INTO approval_cards (id, flow_id) VALUES ?', [history])
    await admin.query('INSERT INTO flow_runs (flow_id) SELECT flow_id FROM approval_cards WHERE id >= 3')
    await admin.query('INSERT INTO approval_ready_index (card_id) SELECT id FROM approval_cards WHERE id >= 3 AND id < CAST(? AS SIGNED)', [String(max)])
    await admin.query('ANALYZE TABLE approval_cards, flow_runs, approval_ready_index')
    const db = new MysqlDatabase(pool), store = createApprovalTodoAdminStore(db)
    const reads = vi.spyOn(db, 'query')
    const beforeId = String(max - 1980n)
    const page = await store.search({mode: 'compensate', beforeId, q: 'bot'})
    expect(page.nextBeforeId).toBe(String(BigInt(beforeId) - 50n))
    const [window, bounds] = reads.mock.calls.find(([sql]) => sql.includes('WHERE id <'))!
    const [keyset] = await db.query<RowDataPacket[]>(`EXPLAIN ${window}`, bounds)
    expect(keyset.type).toBe('range'); expect(keyset.key).toBeTruthy(); expect(keyset.Extra).not.toMatch(/filesort/i)
    expect((await store.search({mode: 'compensate', beforeId: page.nextBeforeId!})).nextBeforeId).toBeNull()
    const [candidate, params] = reads.mock.calls.find(([sql]) => sql.includes(' AS flowId'))!
    const plans = [await db.query<RowDataPacket[]>(`EXPLAIN ${candidate}`, params)]
    const transaction = db.transaction.bind(db)
    vi.spyOn(db, 'transaction').mockImplementation(fn => transaction(async tx => {
      const exec = tx.exec.bind(tx)
      vi.spyOn(tx, 'exec').mockImplementation(async (sql, values) => {
        plans.push(await tx.query<RowDataPacket[]>(`EXPLAIN ${sql}`, values))
        return exec(sql, values)
      })
      return fn(tx)
    }))
    expect(await store.apply('compensate', [String(max)])).toMatchObject([{cardId: String(max), outcome: 'applied'}])
    expect(plans).toHaveLength(2)
    for (const [index, plan] of plans.entries()) {
      // The EXPLAIN INSERT target row is not a read. For an absent exact PK,
      // MySQL 5.7 can fold the ready probe into "no matching row in const table".
      const steps = plan.filter(row => row.select_type !== 'INSERT')
      expect(steps[0].table).toBe('approval_cards')
      expect(Number(steps[0].rows)).toBeLessThanOrEqual(index === 0 ? 50 : 1)
      expect(steps.some(row => row.table === 'r')).toBe(true)
      expect(steps.some(row => row.table === 'i' || (index === 1 && row.Extra === 'no matching row in const table'))).toBe(true)
      for (const step of steps) {
        if (index === 1 && step.table === null && step.Extra === 'no matching row in const table') continue
        expect(['range', 'const', 'ref', 'eq_ref']).toContain(step.type)
        expect(step.key).toBeTruthy() // Physical index names belong to the deployed schema.
        if (step.table !== 'approval_cards') expect(Number(step.rows)).toBeLessThanOrEqual(1)
      }
    }
  })

  async function waitForLock(id: number) {
    // Confirm overlap at the engine, not by guessing how long a query takes.
    await vi.waitFor(async () => {
      const [waits] = await admin.query<RowDataPacket[]>(`SELECT trx_state FROM information_schema.innodb_trx
        WHERE trx_mysql_thread_id = ? AND trx_state = 'LOCK WAIT'`, [id])
      expect(waits).toHaveLength(1)
    }, {timeout: 4000, interval: 100})
  }

  it('waits for the parent writer and rejects the terminal status it commits after preview', async () => {
    const db = new MysqlDatabase(pool)
    await pool.query('SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ')
    await db.transaction(async tx => {
      const store = createApprovalTodoAdminStore(tx)
      // Deliberately establish an eligible, older consistent-read snapshot.
      expect(await store.preview('compensate', [1])).toMatchObject([{cardId: 1}])
      const [{id}] = await tx.query<{id: number}>('SELECT CONNECTION_ID() AS id')
      await admin.beginTransaction()
      await admin.query("UPDATE flow_runs SET status=? WHERE flow_id='parent'", ['\tFAILED\n'])
      const result = store.apply('compensate', [1])
      try { await waitForLock(id); await admin.commit() }
      finally { await admin.rollback() }
      await expect(result).resolves.toMatchObject([{cardId: 1, outcome: 'skipped'}])
    })
    expect(await db.query('SELECT card_id FROM approval_ready_index')).toEqual([])
  })

  it('does not delete a card while a concurrent flow registration is committing', async () => {
    const db = new MysqlDatabase(pool), store = createApprovalTodoAdminStore(db)
    expect(await store.preview('orphan', [2])).toMatchObject([{cardId: 2}])
    const [{id}] = await db.query<{id: number}>('SELECT CONNECTION_ID() AS id')
    await admin.beginTransaction()
    await admin.query("INSERT INTO flow_runs (flow_id, status, origin_bot_id) VALUES ('absent', NULL, NULL)")
    const result = store.apply('orphan', [2])
    try { await waitForLock(id); await admin.commit() }
    finally { await admin.rollback() }
    await expect(result).resolves.toMatchObject([{cardId: 2, outcome: 'skipped'}])
    expect(await db.query('SELECT id FROM approval_cards WHERE id = 2')).toEqual([{id: 2}])
  })

  it.each(['READ COMMITTED', 'REPEATABLE READ'])('preserves a non-cooperating producer that wins the PK (%s)', async isolation => {
    const db = new MysqlDatabase(pool), store = createApprovalTodoAdminStore(db)
    // Pin the store's session with its single-connection pool. The producer
    // holds only the ready PK; it takes neither the parent nor the card lock.
    await pool.query(`SET SESSION TRANSACTION ISOLATION LEVEL ${isolation}`)
    const [{id}] = await db.query<{id: number}>('SELECT CONNECTION_ID() AS id')
    await admin.beginTransaction()
    await admin.query("INSERT INTO approval_ready_index VALUES (1, 'winner', 123, 88, 99)")
    const result = store.apply('compensate', [1])
    try { await waitForLock(id); await admin.commit() }
    finally { await admin.rollback() }
    await expect(result).resolves.toMatchObject([{cardId: 1, outcome: 'skipped'}])
    expect(await db.query('SELECT * FROM approval_ready_index')).toEqual([
      {card_id: 1, origin_bot_id: 'winner', resolved_at: 123, gmt_create: 88, gmt_modify: 99},
    ])
  })

  it('propagates an unrelated unique-key violation instead of claiming the requested card is already present', async () => {
    const db = new MysqlDatabase(pool), store = createApprovalTodoAdminStore(db)
    await admin.query('ALTER TABLE approval_ready_index ADD UNIQUE (origin_bot_id)')
    await admin.query("UPDATE flow_runs SET origin_bot_id = 'shared'")
    await admin.query("INSERT INTO approval_ready_index VALUES (99, 'shared', 123, 6, 7)")
    await expect(store.apply('compensate', [1])).rejects.toMatchObject({code: 'ER_DUP_ENTRY'})
    expect(await db.query('SELECT card_id FROM approval_ready_index')).toEqual([{card_id: 99}])
  })
})
