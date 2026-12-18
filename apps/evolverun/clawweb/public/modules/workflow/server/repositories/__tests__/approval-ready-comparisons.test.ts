// @vitest-environment node
import { randomUUID } from 'node:crypto'
import Database from 'better-sqlite3'
import mysql, { type Connection } from 'mysql2/promise'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { IDatabase } from '@avernet/clawweb-shared/server/db'
import { MysqlDatabase } from '@avernet/clawweb-shared/server/db/mysql-database'
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db/sqlite-database'
import { reconcileReadyBatch } from '../approval-ready-backfill.js'
import { assertReadyComparisons } from '../approval-ready-comparisons.js'
import { readApprovalBaseline, readApprovalReady } from '../approval-ready-read.js'
import { APPROVAL_CARD_LEGACY_COLUMNS, approvalReadyBotScope } from '../approval-ready-sql.js'
import { createReadyPoller } from '../../services/approval-ready-polling.js'

const bot = 'Bot!_%'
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
  await db.exec(`CREATE TABLE flow_runs(flow_id ${ownerType(parent)} ${parentKey}, origin_bot_id ${ownerType(source)}, status VARCHAR(32), completed_at BIGINT)`)
  await db.exec(`CREATE TABLE approval_cards(${APPROVAL_CARD_LEGACY_COLUMNS.map(k => `${k} ${fields[k] ?? 'TEXT'}`).join(',')})${sqlite ? ' STRICT' : ''}`)
  await db.exec(`CREATE TABLE approval_ready_index(card_id ${int} PRIMARY KEY, origin_bot_id ${ownerType(target)}, resolved_at ${int})${sqlite ? ' STRICT' : ''}`)
  await db.exec('CREATE INDEX by_owner ON approval_ready_index(origin_bot_id,resolved_at,card_id)')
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
  // Rebuild only the target declaration and preserve the previous payloads.
  await db.transaction(async tx => {
    await tx.exec('CREATE TABLE saved AS SELECT * FROM approval_ready_index'); await tx.exec('DROP TABLE approval_ready_index')
    await tx.exec(`CREATE TABLE approval_ready_index(card_id ${key} PRIMARY KEY, origin_bot_id ${ownerType(folding)}, resolved_at ${time})${strict ? ' STRICT' : ''}`)
    await tx.exec('INSERT INTO approval_ready_index SELECT * FROM saved'); await tx.exec('DROP TABLE saved')
  })
}
const preflight = () => db.transaction(assertReadyComparisons)
const batch = (apply = true) => reconcileReadyBatch(db, {before: null, batchSize: 50, apply})
const ids = (rows: {id: number}[]) => rows.map(r => r.id)
function comparisons() {
  it.each([true, false])('same owner rules (case folding: %s) admit the actual ordered baseline in both directions', async folding => {
    await fixture(folding, folding); await samples()
    expect(await batch()).toMatchObject({ nextBefore: null, examined: 7, missing: 7 })
    await preflight()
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
    await expect(preflight()).rejects.toThrow('comparison')
    await expect(batch()).rejects.toThrow('comparison')
    await samples()
    await db.exec(`INSERT INTO approval_ready_index(card_id,origin_bot_id,resolved_at) SELECT c.id,
      (SELECT r.origin_bot_id FROM flow_runs r WHERE r.flow_id=c.flow_id), c.resolved_at FROM approval_cards c`)
    // Exercise the actual candidate predicate, not just the final reader (which
    // can remove extra candidates but cannot recover missing ones).
    const scope = approvalReadyBotScope('i', bot)
    const candidates = await db.query<{id: number}>(`SELECT card_id AS id FROM approval_ready_index i WHERE 1=1${scope.sql}`, scope.params)
    const baseline = await readApprovalBaseline(db, 10, bot)
    expect(ids(baseline).includes(1)).toBe(source)
    expect(ids(candidates).includes(1)).toBe(!source)
    if (source) expect(ids(await db.transaction(tx => readApprovalReady(tx, 10, bot)))).not.toContain(1)
  })

  it.each(['card_id','resolved_at'])('blocks lexical ordering of %s at offline check, before applying repairs', async column => {
    await fixture(true, true)
    await db.exec("INSERT INTO flow_runs(flow_id) VALUES ('f')")
    await db.exec("INSERT INTO approval_cards(id,flow_id,resolved_at) VALUES (9,'f',9),(100,'f',100)")
    await batch()
    const text = db.dbType === 'sqlite' ? 'TEXT' : 'VARCHAR(30)'
    if (column === 'card_id') {
      await db.exec('UPDATE approval_cards SET resolved_at=100'); await batch()
      await alterTarget(true, db.dbType === 'sqlite' ? 'INTEGER' : 'BIGINT', text)
    } else await alterTarget(true, text)
    expect(ids(await db.transaction(tx => readApprovalReady(tx, 1, bot)))).toEqual([9])
    expect(ids(await readApprovalBaseline(db, 1, bot))).toEqual([100])
    await expect(batch(false)).rejects.toThrow('comparison')
    await expect(batch()).rejects.toThrow('comparison')
  })
}

describe('comparison proof on real SQLite', () => {
  beforeEach(() => { db = new SqliteDatabase(new Database(':memory:')) })
  afterEach(() => db.close())
  comparisons()
  it('an index-level override does not change the owner column comparison', async () => {
    await fixture(true, false)
    await db.exec('DROP INDEX by_owner'); await db.exec('CREATE INDEX by_owner ON approval_ready_index(origin_bot_id COLLATE NOCASE)')
    await expect(preflight()).rejects.toThrow('comparison')
  })
  it('does not mistake a binary/partial/composite unique index for a unique NOCASE parent', async () => {
    await fixture(true, true, true, true, '')
    await db.exec('CREATE UNIQUE INDEX by_spelling ON flow_runs(flow_id COLLATE BINARY)')
    await db.exec("CREATE UNIQUE INDEX partial_parent ON flow_runs(flow_id) WHERE origin_bot_id IS NULL")
    await db.exec('CREATE UNIQUE INDEX by_pair ON flow_runs(flow_id,origin_bot_id)')
    await db.exec("INSERT INTO flow_runs(flow_id,origin_bot_id) VALUES ('Run','a'),('RUN','b')")
    await db.exec("INSERT INTO approval_cards(id,flow_id) VALUES (12,'run')")
    await expect(preflight()).rejects.toThrow('comparison'); await expect(batch()).rejects.toThrow('comparison')
    for (const owner of ['a', 'b']) {
      expect(ids(await readApprovalBaseline(db, 10, owner))).toEqual([12])
    }
    expect(await db.query('SELECT origin_bot_id FROM approval_ready_index')).toHaveLength(0)
  })
  it('checks affinity and rejects an unknown compiler shape, not a default BINARY assumption', async () => {
    await fixture(true, true)
    await db.exec('DROP TABLE approval_ready_index'); await db.exec('CREATE TABLE approval_ready_index(origin_bot_id INTEGER COLLATE NOCASE)')
    await expect(preflight()).rejects.toThrow('comparison')
    vi.spyOn(db, 'query').mockResolvedValueOnce([{ opcode: 'Unknown' }])
    await expect(assertReadyComparisons(db)).rejects.toThrow('comparison')
  })
  it('validates stored values on the ordinary non-STRICT SQLite schema', async () => {
    await fixture(true, true); await alterTarget(true, 'INTEGER', 'INTEGER', false)
    await batch()
    await db.exec("INSERT INTO approval_ready_index(card_id,resolved_at) VALUES (1,9.75),(2,'abc'),(3,'9223372036854775808')")
    await expect(batch()).rejects.toThrow('nonintegral SQLite ordering data')
  })
  it('rejects a non-nullable target owner before the first unowned card is resolved', async () => {
    await fixture(false, false)
    await db.exec('DROP TABLE approval_ready_index')
    await db.exec(`CREATE TABLE approval_ready_index(card_id INTEGER PRIMARY KEY, origin_bot_id TEXT NOT NULL DEFAULT '', resolved_at INTEGER)`)
    await db.exec("INSERT INTO flow_runs(flow_id) VALUES ('unowned')")
    await db.exec("INSERT INTO approval_cards(id,flow_id,status) VALUES (1,'unowned','pending')")
    await expect(batch(false)).rejects.toThrow('comparison')
    await expect(batch()).rejects.toThrow('comparison')
  })
  it('requires matching flow lookup rules for flow-scoped maintenance', async () => {
    await fixture(true, true, true, false)
    await expect(batch()).rejects.toThrow('comparison')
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
    expect(await readApprovalBaseline(db, 10, bot)).toEqual([]); await expect(preflight()).rejects.toThrow('comparison')
  })
  it('does not infer unique parents from a composite MySQL index', async () => {
    await fixture(true, true, true, true, '')
    await db.exec('CREATE UNIQUE INDEX by_pair ON flow_runs(flow_id,origin_bot_id)')
    await expect(preflight()).rejects.toThrow('comparison'); await db.exec('CREATE UNIQUE INDEX by_flow ON flow_runs(flow_id)')
    await preflight()
  })
  it('requires signed BIGINT on source and target, not merely matching numeric-looking data', async () => {
    await fixture(true, true)
    for (const [table,col,type] of [['approval_cards','id','BIGINT UNSIGNED NOT NULL'],['approval_cards','resolved_at','DECIMAL(20,0)'],
      ['approval_ready_index','card_id','BIGINT UNSIGNED NOT NULL'],['approval_ready_index','resolved_at','BIGINT UNSIGNED']]) {
      await db.exec(`ALTER TABLE ${table} MODIFY ${col} ${type}`); await expect(preflight()).rejects.toThrow('comparison')
      await db.exec(`ALTER TABLE ${table} MODIFY ${col} BIGINT ${col === 'resolved_at' ? 'NULL' : 'NOT NULL'}`)
      await preflight()
    }
  })
  it('refuses unknown, non-text, or lossy metadata rather than treating two unknowns as equivalent', async () => {
    await fixture(true, true)
    await admin.query('ALTER TABLE approval_ready_index MODIFY origin_bot_id VARCHAR(12)'); await expect(preflight()).rejects.toThrow('comparison')
    await admin.query('ALTER TABLE approval_ready_index MODIFY origin_bot_id VARBINARY(80)')
    await admin.query('ALTER TABLE flow_runs MODIFY origin_bot_id VARBINARY(80)'); await expect(preflight()).rejects.toThrow('comparison')
    await admin.query('ALTER TABLE approval_ready_index DROP COLUMN origin_bot_id'); await expect(preflight()).rejects.toThrow('comparison')
  })
  it('a coordinated flow-key change can make formerly absent cards eligible: a new check detects them', async () => {
    await fixture(true, true, false, false)
    await db.exec("INSERT INTO flow_runs(flow_id) VALUES ('RUN')"); await db.exec("INSERT INTO approval_cards(id,flow_id) VALUES (12,'run')")
    await batch(); await preflight(); expect(await readApprovalBaseline(db, 10, bot)).toEqual([])
    await admin.query(`ALTER TABLE approval_cards MODIFY flow_id ${ownerType(true)}`)
    await admin.query(`ALTER TABLE flow_runs MODIFY flow_id ${ownerType(true)} NOT NULL`)
    await preflight()
    expect(await db.query('SELECT card_id FROM approval_ready_index')).toEqual([])
    expect(ids(await readApprovalBaseline(db, 10, bot))).toEqual([12])
    expect(await batch(false)).toMatchObject({ missing: 1 })
  })
  it('pins the preflight tables against DDL while checking their definitions', async () => {
    await fixture(true, true); await batch()
    await admin.query('SET SESSION lock_wait_timeout=1')
    await db.transaction(async tx => {
      await assertReadyComparisons(tx)
      for (const table of ['flow_runs','approval_cards','approval_ready_index']) {
        await expect(admin.query(`ALTER TABLE ${table} ADD COLUMN mdl_probe INT`)).rejects.toMatchObject({code:'ER_LOCK_WAIT_TIMEOUT'})
      }
    })
    await alterTarget(false); await admin.query(`ALTER TABLE flow_runs MODIFY origin_bot_id ${ownerType(false)}`)
    await preflight()
    expect(await batch(false)).toMatchObject({ examined: 0 })
  })
})
