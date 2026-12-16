// @vitest-environment node
import { randomUUID } from 'node:crypto'
import Database from 'better-sqlite3'
import mysql, { type Connection, type Pool } from 'mysql2/promise'
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import type { IDatabase } from '@avernet/clawweb-shared/server/db'
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db/sqlite-database'
import { MysqlDatabase } from '@avernet/clawweb-shared/server/db/mysql-database'
import { generateReadyCaptureDDL, readReadyCaptureGeneration, verifyReadyCapture } from '../approval-ready-capture.js'

const generation = randomUUID().replaceAll('-', '')
const replacement = randomUUID().replaceAll('-', '')
const socketPath = process.env.CLAWWEB_TODO_TEST_MYSQL_SOCKET // local socket only; never deployment configuration
const schema = 'cw_capture_' + randomUUID().replaceAll('-', '')
let db: IDatabase, admin: Connection, pool: Pool

async function fixture() {
  const mysql = db.dialect.driver === 'mysql2'
  const type = mysql ? 'VARCHAR(80)' : 'TEXT COLLATE NOCASE'
  const engine = mysql ? ' ENGINE=InnoDB' : ''
  await db.exec(`CREATE TABLE flow_runs (flow_id ${type} PRIMARY KEY, status ${type}, completed_at BIGINT,
    origin_bot_id ${type}, note BIGINT DEFAULT 0)${engine}`)
  await db.exec(`CREATE TABLE approval_cards (id BIGINT NOT NULL PRIMARY KEY, flow_id ${type} NOT NULL,
    delivery_mode ${type} DEFAULT 'card-web', status ${type} DEFAULT 'approved', resolved_at BIGINT, processed_at BIGINT,
    note BIGINT DEFAULT 0)${engine}`)
  await db.exec('CREATE INDEX capture_fixture_flow ON approval_cards(flow_id)')
  await db.exec(`CREATE TABLE approval_ready_index (card_id BIGINT NOT NULL PRIMARY KEY, origin_bot_id ${type}, resolved_at BIGINT,
    gmt_modify INTEGER NOT NULL DEFAULT 0)${engine}`)
  // More demanding than ON UPDATE CURRENT_TIMESTAMP: even a useless target
  // UPDATE increments this counter, so replay stability is observable immediately.
  await db.exec(mysql ? 'CREATE TRIGGER fixture_touch BEFORE UPDATE ON approval_ready_index FOR EACH ROW SET NEW.gmt_modify = OLD.gmt_modify + 1'
    : 'CREATE TRIGGER fixture_touch AFTER UPDATE OF origin_bot_id, resolved_at ON approval_ready_index BEGIN UPDATE approval_ready_index SET gmt_modify = OLD.gmt_modify + 1 WHERE card_id = NEW.card_id; END')
}
const statements = (gen = generation) => generateReadyCaptureDDL(db.dialect.driver === 'mysql2' ? 'mysql2' : 'sqlite', gen)
  .filter(sql => sql.startsWith('CREATE TRIGGER '))
const install = async () => { for (const ddl of statements()) await db.exec(ddl) }
const ready = () => db.query('SELECT card_id, origin_bot_id, resolved_at, gmt_modify FROM approval_ready_index ORDER BY card_id')
const row = (card_id: number, origin_bot_id: string | null, resolved_at: number | null = null, gmt_modify = 0) =>
  ({card_id, origin_bot_id, resolved_at, gmt_modify})
const card = (id: number, flow: string) => db.exec('INSERT INTO approval_cards (id, flow_id) VALUES (?,?)', [id, flow])
const flow = (id: string, bot: string | null) => db.exec('INSERT INTO flow_runs (flow_id, origin_bot_id) VALUES (?,?)', [id, bot])

function directWriterCases() {
  it('requires all six exact definitions of the same generation (diagnosis is read-only)', async () => {
    const exec = vi.spyOn(db, 'exec')
    expect(await readReadyCaptureGeneration(db)).toBeNull()
    expect(exec).not.toHaveBeenCalled()
    const ddls = statements()
    expect(ddls).toHaveLength(6)
    for (const sql of ddls) {
      expect(sql).toMatch(/^CREATE TRIGGER /); expect(sql).not.toMatch(/\bJOIN\b|CREATE TABLE|INSERT IGNORE/i)
    }
    for (const sql of ddls.slice(0, 5)) await db.exec(sql)
    expect(await verifyReadyCapture(db)).toBe(false)
    const ddl = ddls[5]
    const name = ddl.split(' ')[2]
    // Test timing, event, table, body and generation independently.
    for (const different of [ddl.replace('AFTER DELETE', 'BEFORE DELETE'), ddl.replace('AFTER DELETE', 'AFTER UPDATE'),
      ddl.replace(' ON flow_runs ', ' ON approval_cards '), ddl.replace('OLD.flow_id = c.flow_id', "'wrong' = c.flow_id"),
      statements(replacement)[5]]) {
      await db.exec(different)
      expect(await readReadyCaptureGeneration(db)).toBeNull()
      await db.exec(`DROP TRIGGER ${name}`)
    }
    await db.exec(ddl)
    expect(await readReadyCaptureGeneration(db)).toBe(generation)
    expect(await verifyReadyCapture(db, replacement)).toBe(false)
    expect(await verifyReadyCapture(db, generation)).toBe(true)
    for (const sql of ddls) await db.exec(`DROP TRIGGER ${sql.split(' ')[2]}`)
    for (const sql of statements(replacement)) await db.exec(sql)
    expect(await verifyReadyCapture(db, generation)).toBe(false)
    expect(await verifyReadyCapture(db, replacement)).toBe(true)
  })

  it('captures orphan-first and parent-first raw DML, NULL and raw bot changes under insensitive collations', async () => {
    await install(); await card(1, 'a'); expect(await ready()).toEqual([])
    await flow('a', null); await card(2, 'a'); expect(await ready()).toEqual([row(1, null), row(2, null)])
    for (const [n, bot] of ['', 'Bot', 'bot', 'bot  '].entries()) {
      await db.exec('UPDATE flow_runs SET origin_bot_id=? WHERE flow_id=?', [bot, 'a'])
      expect(await ready()).toEqual([row(1, bot, null, n + 1), row(2, bot, null, n + 1)])
    }
    await db.exec("UPDATE approval_cards SET status='rejected', resolved_at=0 WHERE id=1")
    await db.exec("UPDATE approval_cards SET note=1, resolved_at=resolved_at WHERE id=1")
    await db.exec("UPDATE approval_cards SET status='approved' WHERE id=1") // changed decision, identical payload
    await db.exec("UPDATE flow_runs SET status='running'") // effective projection unchanged; do not touch either target
    expect(await ready()).toEqual([row(1, 'bot  ', 0, 5), row(2, 'bot  ', null, 4)])
    await db.exec('UPDATE approval_cards SET processed_at=COALESCE(processed_at, NULL) WHERE id=1') // empty legacy ACK
    expect(await ready()).toEqual([row(1, 'bot  ', 0, 5), row(2, 'bot  ', null, 4)])
    await db.exec('UPDATE approval_cards SET processed_at=0 WHERE id=1')
    await db.exec("UPDATE flow_runs SET status='failed'"); await db.exec('UPDATE flow_runs SET status=NULL')
    expect(await ready()).toEqual([row(2, 'bot  ')]) // reopening MUST NOT resurrect a consumed card
  })

  it('uses SQL LOWER(TRIM(status)), nullable completion, card mode, decision and processed_at', async () => {
    await install(); await flow('f', '')
    await db.exec(`INSERT INTO approval_cards (id, flow_id, status, delivery_mode, processed_at) VALUES
      (1,'f','approved','card-web',NULL),(2,'f','rejected','card-web',NULL),(3,'f','pending','card-web',NULL),
      (4,'f',NULL,'card-web',NULL),(5,'f','approved',NULL,NULL),(6,'f','approved','other',NULL),(7,'f','approved','card-web',0)`)
    for (const terminal of [' SucCEEDEd ', 'Failed', ' CANCELLED', 'canceled ', ' COMPLETED ']) {
      await db.exec('UPDATE flow_runs SET status=?', [terminal]); expect(await ready()).toEqual([])
      await db.exec("UPDATE flow_runs SET status='future-phase'"); expect(await ready()).toEqual([row(1, ''), row(2, '')])
    }
    await db.exec('UPDATE flow_runs SET status=NULL, completed_at=0'); expect(await ready()).toEqual([])
    await db.exec('UPDATE flow_runs SET completed_at=NULL'); expect(await ready()).toEqual([row(1, ''), row(2, '')])
    await db.exec("UPDATE approval_cards SET delivery_mode='other' WHERE id=1")
    await db.exec("UPDATE approval_cards SET status='expired' WHERE id=2"); expect(await ready()).toEqual([])
    await db.exec("UPDATE approval_cards SET status='approved' WHERE id=3"); expect(await ready()).toEqual([row(3, '')])
  })

  it('handles card id and flow key moves, old-key cleanup, reuse, delete and rollback', async () => {
    await install(); await flow('a', 'A'); await flow('b', 'B'); await card(1, 'a'); await card(2, 'z')
    await db.exec("UPDATE approval_cards SET id=3, flow_id='b' WHERE id=1"); expect(await ready()).toEqual([row(3, 'B')])
    await db.exec("UPDATE flow_runs SET flow_id='z' WHERE flow_id='b'"); expect(await ready()).toEqual([row(2, 'B')])
    await flow('b', 'B2'); expect(await ready()).toEqual([row(2, 'B'), row(3, 'B2')])
    await db.exec("UPDATE approval_cards SET flow_id='missing' WHERE id=2"); expect(await ready()).toEqual([row(3, 'B2')])
    await expect(db.transaction(async tx => { await tx.exec('DELETE FROM flow_runs'); throw new Error('rollback test') })).rejects.toThrow('rollback test')
    expect(await ready()).toEqual([row(3, 'B2')]); await db.exec("DELETE FROM flow_runs WHERE flow_id='b'")
    expect(await ready()).toEqual([]); await flow('b', 'B3'); await db.exec('DELETE FROM approval_cards WHERE id=3')
    expect(await ready()).toEqual([])
  })

  it('does not repair history on unrelated source updates; capture write failures abort the source mutation', async () => {
    await flow('f', null); await card(1, 'f'); await install()
    await db.exec("UPDATE flow_runs SET note=1, status='still-open'"); await db.exec('UPDATE approval_cards SET note=1')
    expect(await ready()).toEqual([])
    await db.exec(db.dialect.driver === 'mysql2'
      ? "CREATE TRIGGER fixture_fault BEFORE INSERT ON approval_ready_index FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='capture fault'"
      : "CREATE TRIGGER fixture_fault BEFORE INSERT ON approval_ready_index BEGIN SELECT RAISE(ABORT, 'capture fault'); END")
    await expect(db.exec("UPDATE flow_runs SET origin_bot_id='lost' WHERE flow_id='f'")).rejects.toThrow(/capture fault/)
    await expect(card(2, 'f')).rejects.toThrow(/capture fault/)
    expect(await db.query('SELECT origin_bot_id FROM flow_runs')).toEqual([{origin_bot_id: null}])
    expect(await db.query('SELECT id FROM approval_cards')).toEqual([{id: 1}])
  })
}

describe('approval ready capture: real SQLite', () => {
  beforeEach(async () => { db = new SqliteDatabase(new Database(':memory:')); await fixture() })
  afterEach(async () => { await db.close() })
  directWriterCases()
  it('uses the parent key collation when reconciling card-first and run-first writes', async () => {
    await db.exec(`DROP TABLE approval_cards; CREATE TABLE approval_cards (id INTEGER PRIMARY KEY, flow_id TEXT COLLATE BINARY,
      delivery_mode TEXT DEFAULT 'card-web', status TEXT DEFAULT 'approved', resolved_at INTEGER, processed_at INTEGER)`)
    await install(); await card(1, 'RUN'); await flow('run', 'a'); await card(2, 'Run')
    expect(await ready()).toEqual([row(1, 'a'), row(2, 'a')])
    await db.exec("UPDATE flow_runs SET flow_id='another'"); expect(await ready()).toEqual([])
    await flow('rUN', 'b'); await db.exec("DELETE FROM flow_runs WHERE flow_id='run'"); expect(await ready()).toEqual([])
  })
  it('rejects malformed generations and propagates catalog failures', async () => {
    for (const bad of ['', 'A'.repeat(32), '0'.repeat(31), '0'.repeat(31) + '\n', "';SELECT 1;--"]) {
      expect(() => generateReadyCaptureDDL('sqlite', bad)).toThrow(RangeError)
    }
    const fault = new Error('catalog denied')
    vi.spyOn(db, 'query').mockRejectedValue(fault)
    await expect(verifyReadyCapture(db)).rejects.toBe(fault)
  })
})

describe.runIf(socketPath)('approval ready capture: disposable local MySQL/InnoDB', () => {
  beforeAll(async () => {
    admin = await mysql.createConnection({socketPath, user: 'root'})
    await admin.query(`CREATE DATABASE ${schema} CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci`)
    pool = mysql.createPool({socketPath, user: 'root', database: schema, connectionLimit: 4})
    for (const ddl of generateReadyCaptureDDL('mysql2', generation).filter(sql => !sql.startsWith('CREATE TRIGGER '))) await pool.query(ddl)
  })
  beforeEach(async () => { db = new MysqlDatabase(pool); await fixture() })
  afterEach(async () => { await pool.query('DROP TABLE IF EXISTS approval_cards, flow_runs, approval_ready_index') })
  afterAll(async () => {
    await pool?.end()
    if (admin) { try { await admin.query(`DROP DATABASE IF EXISTS ${schema}`) } finally { await admin.end() } }
  })
  directWriterCases()
  it('does not authorize card or parent capture with a stale repeatable-read snapshot', async () => {
    await install(); await flow('f', 'before'); await card(1, 'f')
    const a = await pool.getConnection()
    try {
      await a.query('SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ')
      await a.beginTransaction(); await a.query('SELECT * FROM flow_runs')
      await db.exec("UPDATE flow_runs SET origin_bot_id='after'")
      await a.query('UPDATE approval_cards SET resolved_at=17 WHERE id=1'); await a.commit()
      expect(await ready()).toEqual([row(1, 'after', 17, 2)])
      await a.beginTransaction(); await a.query('SELECT * FROM approval_cards')
      await db.exec('UPDATE approval_cards SET processed_at=1 WHERE id=1')
      await a.query("UPDATE flow_runs SET origin_bot_id='latest'"); await a.commit()
      expect(await ready()).toEqual([])
    } finally { await a.rollback(); a.release() }
  })
  it('uses current child IDs when a parent delete races a reparent after the delete transaction established a snapshot', async () => {
    await install(); await flow('from', 'old bot'); await flow('to', 'new bot'); await card(1, 'from')
    const a = await pool.getConnection()
    try {
      await a.query('SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ')
      await a.beginTransaction(); await a.query('SELECT * FROM approval_cards')
      await db.exec("UPDATE approval_cards SET flow_id='to' WHERE id=1")
      await a.query("DELETE FROM flow_runs WHERE flow_id='from'"); await a.commit()
      expect(await ready()).toEqual([row(1, 'new bot', null, 1)])
    } finally { await a.rollback(); a.release() }
  })
  it('never mistakes a target delete failure for end-of-cursor', async () => {
    await install(); await flow('f', 'bot'); await card(1, 'f')
    await db.exec("CREATE TRIGGER fixture_fault BEFORE DELETE ON approval_ready_index FOR EACH ROW SIGNAL SQLSTATE '02000' SET MESSAGE_TEXT='delete fault'")
    await expect(db.exec("UPDATE flow_runs SET status='failed'")).rejects.toThrow(/delete fault/)
    expect(await ready()).toEqual([row(1, 'bot')])
    expect(await db.query('SELECT status FROM flow_runs')).toEqual([{status: null}])
  })
  it.each(['parent-first', 'orphan-first'])('serializes overlapping inserts at READ COMMITTED (%s)', async order => {
    await install()
    const a = await pool.getConnection(), b = await pool.getConnection()
    const insertParent = "INSERT INTO flow_runs (flow_id, origin_bot_id) VALUES ('overlap','raw')"
    const insertCard = "INSERT INTO approval_cards (id, flow_id) VALUES (8,'overlap')"
    const [first, second] = order === 'parent-first' ? [insertParent, insertCard] : [insertCard, insertParent]
    try {
      for (const conn of [a, b]) await conn.query('SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED')
      await b.query('SET SESSION innodb_lock_wait_timeout = 1')
      await a.beginTransaction(); await a.query(first)
      // The dependency on the uncommitted opposite row must not look like an
      // absent parent/card. Prove blocking without a time-based Promise race.
      await expect(b.query(second)).rejects.toMatchObject({code: 'ER_LOCK_WAIT_TIMEOUT'})
      await a.commit(); await b.query(second); expect(await ready()).toEqual([row(8, 'raw')])
    } finally { await a.rollback(); a.release(); b.release() }
  })
})
