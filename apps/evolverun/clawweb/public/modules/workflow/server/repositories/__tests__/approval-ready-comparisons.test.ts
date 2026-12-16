// @vitest-environment node
import { randomUUID } from 'node:crypto'
import Database from 'better-sqlite3'
import mysql, { type Connection } from 'mysql2/promise'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { IDatabase } from '@avernet/clawweb-shared/server/db'
import { MysqlDatabase } from '@avernet/clawweb-shared/server/db/mysql-database'
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db/sqlite-database'
import { generateReadyCaptureDDL, verifyReadyCapture } from '../approval-ready-capture.js'
import { advanceReadyBackfill, isReadyBackfilled, READY_BACKFILL_SEED_SQL, readyBackfillSeedDescription } from '../approval-ready-backfill.js'
import { readyComparisonSignature } from '../approval-ready-comparisons.js'
import { readApprovalBaseline, readApprovalReady } from '../approval-ready-read.js'
import { APPROVAL_CARD_LEGACY_COLUMNS, approvalReadyBotScope } from '../approval-ready-sql.js'
import { ApprovalPollUnavailable, createReadyPoller } from '../../services/approval-ready-polling.js'

const generation = 'f'.repeat(32), bot = 'Bot!_%'
const socketPath = process.env.CLAWWEB_TODO_TEST_MYSQL_SOCKET
let db: IDatabase, admin: Connection, schema: string
function ownerType(folding: boolean) {
  return db.dbType === 'sqlite' ? `TEXT COLLATE ${folding ? 'NOCASE' : 'BINARY'}`
    : `VARCHAR(80) CHARACTER SET utf8mb4 COLLATE utf8mb4_${folding ? 'general_ci' : 'bin'}`
}
async function fixture(source: boolean, target: boolean, parent = true, child = true, parentKey = 'PRIMARY KEY') {
  const sqlite = db.dbType === 'sqlite', int = sqlite ? 'INTEGER' : 'BIGINT', str = sqlite ? 'TEXT' : 'VARCHAR(32)'
  const fields: Record<string, string> = { id: `${int} PRIMARY KEY`, flow_id: ownerType(child), status: `${str} DEFAULT 'approved'`,
    delivery_mode: `${str} DEFAULT 'card-web'`, processed_at: int, resolved_at: int }
  await db.exec('CREATE TABLE schema_version(id INTEGER PRIMARY KEY, version INTEGER, description TEXT)')
  await db.exec(`CREATE TABLE flow_runs(flow_id ${ownerType(parent)} ${parentKey}, origin_bot_id ${ownerType(source)}, status VARCHAR(32), completed_at BIGINT)`)
  await db.exec(`CREATE TABLE approval_cards(${APPROVAL_CARD_LEGACY_COLUMNS.map(k => `${k} ${fields[k] ?? 'TEXT'}`).join(',')})${sqlite ? ' STRICT' : ''}`)
  await db.exec(`CREATE TABLE approval_ready_index(card_id ${int} PRIMARY KEY, origin_bot_id ${ownerType(target)}, resolved_at ${int})${sqlite ? ' STRICT' : ''}`)
  await db.exec('CREATE INDEX by_owner ON approval_ready_index(origin_bot_id,resolved_at,card_id)')
  for (const ddl of generateReadyCaptureDDL(db.dbType === 'sqlite' ? 'sqlite' : 'mysql2', generation)) await db.exec(ddl)
  await db.exec(READY_BACKFILL_SEED_SQL, [readyBackfillSeedDescription(generation)])
}
async function samples() {
  const owners = [bot.toUpperCase(), bot.toUpperCase() + ':owner', '', null, 'Bot!xyz:owner', bot, 'unrelated']
  for (const [i, owner] of owners.entries()) {
    await db.exec('INSERT INTO flow_runs(flow_id,origin_bot_id) VALUES (?,?)', [String(i), owner])
    await db.exec('INSERT INTO approval_cards(id,flow_id,resolved_at) VALUES (?,?,?)', [i + 1, String(i), i])
  }
}
async function alterTarget(folding: boolean, time = db.dbType === 'sqlite' ? 'INTEGER' : 'BIGINT',
  key = db.dbType === 'sqlite' ? 'INTEGER' : 'BIGINT', strict = true) {
  if (db.dbType !== 'sqlite') return db.exec(`ALTER TABLE approval_ready_index MODIFY origin_bot_id ${ownerType(folding)}, MODIFY resolved_at ${time}, MODIFY card_id ${key} NOT NULL`)
  // Rebuild only the target declaration and preserve the trigger-produced payloads.
  await db.transaction(async tx => {
    await tx.exec('CREATE TABLE saved AS SELECT * FROM approval_ready_index'); await tx.exec('DROP TABLE approval_ready_index')
    await tx.exec(`CREATE TABLE approval_ready_index(card_id ${key} PRIMARY KEY, origin_bot_id ${ownerType(folding)}, resolved_at ${time})${strict ? ' STRICT' : ''}`)
    await tx.exec('INSERT INTO approval_ready_index SELECT * FROM saved'); await tx.exec('DROP TABLE saved')
  })
}
const signature = () => db.transaction(readyComparisonSignature)
const gated = () => db.transaction(isReadyBackfilled)
const ids = (rows: {id: number}[]) => rows.map(r => r.id)
function comparisons() {
  it.each([true, false])('same owner rules (case folding: %s) admit the actual ordered baseline in both directions', async folding => {
    await fixture(folding, folding); await samples()
    expect(await advanceReadyBackfill(db)).toEqual({ caughtUp: true, examined: 7 })
    expect(await gated()).toBe(true)
    const events: string[] = [], poll = createReadyPoller(db, 'ready', undefined, e => events.push(e))
    for (const scope of [bot, bot.toUpperCase(), 'unrelated', undefined]) {
      const baseline = await readApprovalBaseline(db, 10, scope)
      if (scope === bot) expect(ids(baseline)).toEqual([6, 4, 3, ...(folding || db.dbType === 'sqlite' ? [2] : []), ...(folding ? [1] : [])])
      expect(await poll(10, scope)).toEqual(baseline)
    }
    expect(events).toEqual(Array(4).fill('indexed'))
  })

  it.each([true, false])('rejects heterogeneous rules in either direction (source folds: %s), even on empty tables', async source => {
    await fixture(source, !source)
    expect(await signature()).toBeNull()
    await expect(advanceReadyBackfill(db)).rejects.toThrow('comparison')
    await samples()
    // Exercise the actual candidate predicate, not just the final reader (which
    // can remove extra candidates but cannot recover missing ones).
    const scope = approvalReadyBotScope('i', bot)
    const candidates = await db.query<{id: number}>(`SELECT card_id AS id FROM approval_ready_index i WHERE 1=1${scope.sql}`, scope.params)
    const baseline = await readApprovalBaseline(db, 10, bot)
    expect(ids(baseline).includes(1)).toBe(source)
    expect(ids(candidates).includes(1)).toBe(!source)
    if (source) expect(ids(await db.transaction(tx => readApprovalReady(tx, 10, bot)))).not.toContain(1)
    expect(await gated()).toBe(false)
    const events: string[] = []
    await expect(createReadyPoller(db, 'ready', undefined, e => events.push(e))(10, bot)).rejects.toBeInstanceOf(ApprovalPollUnavailable)
    expect(events).toEqual(['notReady'])
  })

  it.each([false, true])('TEXT order 9 > 100 cannot produce a wrong top-1 (previously certified: %s)', async certified => {
    await fixture(true, true)
    await db.exec("INSERT INTO flow_runs(flow_id) VALUES ('f')")
    await db.exec("INSERT INTO approval_cards(id,flow_id,resolved_at) VALUES (1,'f',9),(2,'f',100)")
    if (certified) { await advanceReadyBackfill(db); expect(await gated()).toBe(true) }
    await alterTarget(true, db.dbType === 'sqlite' ? 'TEXT' : 'VARCHAR(30)')
    expect(await db.transaction(tx => verifyReadyCapture(tx, generation))).toBe(true)
    expect(ids(await db.transaction(tx => readApprovalReady(tx, 1, bot)))).toEqual([1]) // real ungated defect
    expect(ids(await readApprovalBaseline(db, 1, bot))).toEqual([2])
    expect(await gated()).toBe(false); await expect(advanceReadyBackfill(db)).rejects.toThrow('comparison')
    const events: string[] = []
    await expect(createReadyPoller(db, 'ready', undefined, e => events.push(e))(1, bot)).rejects.toBeInstanceOf(ApprovalPollUnavailable)
    expect(events).toEqual(['notReady'])
  })
  it('rejects text card IDs: tied timestamps must use numeric 100 > 9 too', async () => {
    await fixture(true, true); await db.exec("INSERT INTO flow_runs(flow_id) VALUES ('f')")
    await db.exec("INSERT INTO approval_cards(id,flow_id,resolved_at) VALUES (9,'f',100),(100,'f',100)")
    const sqlite = db.dbType === 'sqlite'
    await alterTarget(true, sqlite ? 'INTEGER' : 'BIGINT', sqlite ? 'TEXT' : 'VARCHAR(30)')
    expect(ids(await db.transaction(tx => readApprovalReady(tx, 1, bot)))).toEqual([9]); expect(await signature()).toBeNull()
    expect(ids(await readApprovalBaseline(db, 1, bot))).toEqual([100])
    await expect(createReadyPoller(db, 'ready')(1, bot)).rejects.toBeInstanceOf(ApprovalPollUnavailable)
  })
  it.each([1, 20])('refuses drift after a partial or done checkpoint (batch %i) without advancing it', async budget => {
    await fixture(true, true); await samples()
    expect((await advanceReadyBackfill(db, budget)).caughtUp).toBe(budget === 20)
    const ledger = () => db.query('SELECT description FROM schema_version')
    const before = await ledger(); await alterTarget(false)
    expect(await db.transaction(tx => verifyReadyCapture(tx, generation))).toBe(true)
    expect(await gated()).toBe(false)
    await expect(advanceReadyBackfill(db)).rejects.toThrow('comparison')
    expect(await ledger()).toEqual(before)
    const baseline = await readApprovalBaseline(db, 10, bot)
    expect(ids(baseline)).toContain(1)
    await expect(createReadyPoller(db, 'ready')(10, bot)).rejects.toBeInstanceOf(ApprovalPollUnavailable)
  })
}

describe('comparison proof on real SQLite', () => {
  beforeEach(() => { db = new SqliteDatabase(new Database(':memory:')) })
  afterEach(() => db.close())
  comparisons()
  it('an index-level override does not change the owner column comparison', async () => {
    await fixture(true, false)
    await db.exec('DROP INDEX by_owner'); await db.exec('CREATE INDEX by_owner ON approval_ready_index(origin_bot_id COLLATE NOCASE)')
    expect(await signature()).toBeNull()
  })
  it('does not mistake a binary/partial/composite unique index for a unique NOCASE parent', async () => {
    await fixture(true, true, true, true, '')
    await db.exec('CREATE UNIQUE INDEX by_spelling ON flow_runs(flow_id COLLATE BINARY)')
    await db.exec("CREATE UNIQUE INDEX partial_parent ON flow_runs(flow_id) WHERE origin_bot_id IS NULL")
    await db.exec('CREATE UNIQUE INDEX by_pair ON flow_runs(flow_id,origin_bot_id)')
    await db.exec("INSERT INTO flow_runs(flow_id,origin_bot_id) VALUES ('Run','a'),('RUN','b')")
    await db.exec("INSERT INTO approval_cards(id,flow_id) VALUES (12,'run')")
    expect(await signature()).toBeNull(); await expect(advanceReadyBackfill(db)).rejects.toThrow('comparison')
    for (const owner of ['a', 'b']) {
      expect(ids(await readApprovalBaseline(db, 10, owner))).toEqual([12])
      await expect(createReadyPoller(db, 'ready')(10, owner)).rejects.toBeInstanceOf(ApprovalPollUnavailable)
    }
    expect(await db.query('SELECT origin_bot_id FROM approval_ready_index')).toHaveLength(1)
  })
  it('checks affinity and rejects an unknown compiler shape, not a default BINARY assumption', async () => {
    await fixture(true, true)
    await db.exec('DROP TABLE approval_ready_index'); await db.exec('CREATE TABLE approval_ready_index(origin_bot_id INTEGER COLLATE NOCASE)')
    expect(await signature()).toBeNull()
    vi.spyOn(db, 'query').mockResolvedValueOnce([{ opcode: 'Unknown' }])
    expect(await readyComparisonSignature(db)).toBeNull()
  })
  it('refuses loose SQLite INTEGER storage even if empty or currently clean; STRICT rejects later invalid writes', async () => {
    await fixture(true, true); await advanceReadyBackfill(db); expect(await gated()).toBe(true)
    for (const bad of ['9223372036854775808', 'not a time', 9.75]) {
      await expect(db.exec('INSERT INTO approval_cards(id,resolved_at) VALUES (1,?)',[bad])).rejects.toThrow()
      await expect(db.exec('INSERT INTO approval_ready_index(card_id,resolved_at) VALUES (1,?)',[bad])).rejects.toThrow()
    }
    expect(await gated()).toBe(true); await alterTarget(true, 'INTEGER', 'INTEGER', false)
    expect(await signature()).toBeNull() // no sample or scan could prove future writes
    await db.exec("INSERT INTO approval_ready_index(card_id,resolved_at) VALUES (1,9.75),(2,'abc'),(3,'9223372036854775808')")
    expect(await db.query('SELECT typeof(resolved_at) AS t FROM approval_ready_index ORDER BY card_id')).toEqual([{t:'real'},{t:'text'},{t:'real'}])
    expect(await gated()).toBe(false); await expect(advanceReadyBackfill(db)).rejects.toThrow('comparison')
  })
  it('different child collation is safe for TEXT keys: both predicates use the left parent collation', async () => {
    await fixture(true, true, true, false)
    await db.exec("INSERT INTO flow_runs(flow_id) VALUES ('Run')"); await db.exec("INSERT INTO approval_cards(id,flow_id) VALUES (12,'RUN')")
    await advanceReadyBackfill(db); expect(await gated()).toBe(true)
    expect(ids(await createReadyPoller(db, 'ready')(10, bot))).toEqual([12])
    expect(ids(await readApprovalBaseline(db, 10, bot))).toEqual([12])
  })
})

describe.runIf(socketPath)('comparison proof on a disposable local MySQL schema', () => {
  beforeEach(async () => {
    schema = 'cw_comparison_' + randomUUID().replaceAll('-', '')
    admin = await mysql.createConnection({ socketPath, user: 'root' }); await admin.query(`CREATE DATABASE ${schema} CHARACTER SET utf8mb4`)
    await admin.query(`USE ${schema}`); db = new MysqlDatabase(mysql.createPool({ socketPath, user: 'root', database: schema }))
  })
  afterEach(async () => { try { await db?.close() } finally { if (admin) try { await admin.query(`DROP DATABASE ${schema}`) } finally { await admin.end() } } })
  comparisons()
  it('refuses unlike flow keys: column/column can select binary even when column/parameter folds', async () => {
    await fixture(true, true, true, false)
    await db.exec("INSERT INTO flow_runs(flow_id) VALUES ('RUN')"); await db.exec("INSERT INTO approval_cards(id,flow_id) VALUES (12,'run')")
    expect(await db.query('SELECT flow_id FROM flow_runs WHERE flow_id = ?', ['run'])).toHaveLength(1)
    expect(await readApprovalBaseline(db, 10, bot)).toEqual([]); expect(await signature()).toBeNull()
  })
  it('does not infer unique parents from a composite MySQL index', async () => {
    await fixture(true, true, true, true, '')
    await db.exec('CREATE UNIQUE INDEX by_pair ON flow_runs(flow_id,origin_bot_id)')
    expect(await signature()).toBeNull(); await db.exec('CREATE UNIQUE INDEX by_flow ON flow_runs(flow_id)')
    expect(await signature()).toBeTruthy()
  })
  it('requires signed BIGINT on source and target, not merely matching numeric-looking data', async () => {
    await fixture(true, true)
    for (const [table,col,type] of [['approval_cards','id','BIGINT UNSIGNED NOT NULL'],['approval_cards','resolved_at','DECIMAL(20,0)'],
      ['approval_ready_index','card_id','BIGINT UNSIGNED NOT NULL'],['approval_ready_index','resolved_at','BIGINT UNSIGNED']]) {
      await db.exec(`ALTER TABLE ${table} MODIFY ${col} ${type}`); expect(await signature()).toBeNull()
      await db.exec(`ALTER TABLE ${table} MODIFY ${col} BIGINT ${col === 'resolved_at' ? 'NULL' : 'NOT NULL'}`)
      expect(await signature()).toBeTruthy()
    }
  })
  it('refuses unknown, non-text, or lossy metadata rather than treating two unknowns as equivalent', async () => {
    await fixture(true, true)
    await admin.query('ALTER TABLE approval_ready_index MODIFY origin_bot_id VARCHAR(12)'); expect(await signature()).toBeNull()
    await admin.query('ALTER TABLE approval_ready_index MODIFY origin_bot_id VARBINARY(80)')
    await admin.query('ALTER TABLE flow_runs MODIFY origin_bot_id VARBINARY(80)'); expect(await signature()).toBeNull()
    await admin.query('ALTER TABLE approval_ready_index DROP COLUMN origin_bot_id'); expect(await signature()).toBeNull()
  })
  it('a coordinated flow-key change can make formerly absent cards eligible: never reuse its signed history', async () => {
    await fixture(true, true, false, false)
    await db.exec("INSERT INTO flow_runs(flow_id) VALUES ('RUN')"); await db.exec("INSERT INTO approval_cards(id,flow_id) VALUES (12,'run')")
    await advanceReadyBackfill(db); expect(await gated()).toBe(true); expect(await readApprovalBaseline(db, 10, bot)).toEqual([])
    await admin.query(`ALTER TABLE approval_cards MODIFY flow_id ${ownerType(true)}`)
    await admin.query(`ALTER TABLE flow_runs MODIFY flow_id ${ownerType(true)} NOT NULL`)
    expect(await signature()).toBeTruthy(); expect(await gated()).toBe(false)
    expect(await db.query('SELECT card_id FROM approval_ready_index')).toEqual([])
    expect(ids(await readApprovalBaseline(db, 10, bot))).toEqual([12])
    await expect(createReadyPoller(db, 'ready')(10, bot)).rejects.toBeInstanceOf(ApprovalPollUnavailable)
  })
  it('pins all three definitions against DDL through commit; even matching new collations cannot reuse done', async () => {
    await fixture(true, true); await advanceReadyBackfill(db)
    await admin.query('SET SESSION lock_wait_timeout=1')
    await db.transaction(async tx => {
      expect(await readyComparisonSignature(tx)).toBeTruthy()
      for (const table of ['flow_runs','approval_cards','approval_ready_index']) {
        await expect(admin.query(`ALTER TABLE ${table} ADD COLUMN mdl_probe INT`)).rejects.toMatchObject({code:'ER_LOCK_WAIT_TIMEOUT'})
      }
    })
    await alterTarget(false); await admin.query(`ALTER TABLE flow_runs MODIFY origin_bot_id ${ownerType(false)}`)
    expect(await signature()).toBeTruthy(); expect(await gated()).toBe(false)
    await expect(advanceReadyBackfill(db)).rejects.toThrow('comparison')
  })
})
