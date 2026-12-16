// @vitest-environment node
import { mkdtempSync, rmSync } from 'node:fs'
import { join } from 'node:path'
import Database from 'better-sqlite3'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db/sqlite-database'
import { reconcileReadyBatch } from '../approval-ready-backfill.js'
import { syncReadyForFlow } from '../approval-ready-write.js'

let dir: string, path: string, raw: Database.Database, db: SqliteDatabase
function open() {
  raw = new Database(path, { timeout: 0 })
  db = new SqliteDatabase(raw)
}
beforeEach(() => {
  dir = mkdtempSync(join(process.cwd(), '.ready-backfill-test-')); path = join(dir, 'local.sqlite')
  open()
  raw.exec(`PRAGMA journal_mode=WAL;
    CREATE TABLE flow_runs (flow_id TEXT COLLATE NOCASE PRIMARY KEY, status TEXT, origin_bot_id TEXT, completed_at INTEGER);
    CREATE TABLE approval_cards (id INTEGER PRIMARY KEY, flow_id TEXT COLLATE NOCASE NOT NULL, status TEXT DEFAULT 'approved',
      delivery_mode TEXT DEFAULT 'card-web', processed_at INTEGER, resolved_at INTEGER) STRICT;
    CREATE INDEX approval_cards_flow ON approval_cards(flow_id);
    CREATE TABLE approval_ready_index (card_id INTEGER PRIMARY KEY, origin_bot_id TEXT, resolved_at INTEGER,
      gmt_create INTEGER DEFAULT 4, gmt_modify INTEGER DEFAULT 4) STRICT;`)
})
afterEach(() => { if (raw?.open) raw.close(); rmSync(dir, { recursive: true, force: true }) })
const keys = () => raw.prepare('SELECT CAST(card_id AS TEXT) AS k FROM approval_ready_index ORDER BY card_id').pluck().all()
function seedHistory() {
  raw.exec(`INSERT INTO flow_runs VALUES ('OPEN', NULL, NULL, NULL), ('empty','running','',NULL),
    ('done','  cAnCeLeD  ','old',NULL), ('timestamp','running','old',0), ('raw','open',' B ',NULL);
    INSERT INTO approval_cards(id,flow_id,status,resolved_at) VALUES (1,'oPeN','rejected',NULL),
    (2,'empty','approved',0), (3,'done','approved',1), (4,'timestamp','approved',2), (5,'absent','approved',3),
    (6,'raw','pending',4), (7,'raw','rejected',5), (8,'raw','approved',6), (9,'raw','approved',9223372036854775807);
    UPDATE approval_cards SET processed_at=0 WHERE id=7;
    UPDATE approval_cards SET delivery_mode='other' WHERE id=8;
    INSERT INTO approval_ready_index(card_id,origin_bot_id,resolved_at) VALUES (2,NULL,NULL),(3,'stale',0),
    (4,'stale',0),(5,'stale',0),(6,'stale',0),(7,'stale',0),(8,'stale',0),(-9223372036854775808,'orphan',0),
    (9,' B ',9223372036854775807),(9007199254740993,'adjacent stale',0);
    INSERT INTO approval_cards(id,flow_id,resolved_at) VALUES (9007199254740992,'raw',10), (9223372036854775807,'raw',20);`)
}

const batch = (apply: boolean, before: string | null = null, batchSize = 50) => reconcileReadyBatch(db, { before, batchSize, apply })

describe('offline approval ready reconciliation', () => {
  it('checks both directions without writes and repairs only differences, including exact signed keys', async () => {
    seedHistory()
    const original = keys()
    const differences = { missing: 3, stale: 8, changed: 1, examined: 13, nextBefore: null }
    expect(await batch(false)).toEqual(differences)
    expect(keys()).toEqual(original)
    expect(await batch(true)).toEqual(differences)
    expect(keys()).toEqual(['1','2','9','9007199254740992','9223372036854775807'])
    expect(await batch(false)).toEqual({ missing: 0, stale: 0, changed: 0, examined: 11, nextBefore: null })
    const changes = () => raw.prepare('SELECT total_changes()').pluck().get()
    const before = changes()
    expect(await batch(true)).toMatchObject({ missing: 0, stale: 0, changed: 0 })
    expect(changes()).toBe(before)
  })

  it('uses exact keyset pages while application writes change rows on both sides of the cursor', async () => {
    seedHistory()
    let { nextBefore } = await batch(true, null, 2)
    expect(nextBefore).toBe('9007199254740993')
    await db.close(); open()
    await db.transaction(async tx => {
      await tx.exec("UPDATE flow_runs SET status='failed' WHERE flow_id='raw'")
      await syncReadyForFlow(tx, 'raw')
    })
    let pages = 0
    while (nextBefore !== null) {
      expect(++pages).toBeLessThan(10)
      const page = await batch(true, nextBefore, 2)
      expect(page.examined).toBeLessThanOrEqual(2)
      nextBefore = page.nextBefore
    }
    expect(keys()).toEqual(['1', '2'])
    expect(await batch(true)).toMatchObject({ missing: 0, stale: 0, changed: 0 })
  })

  it('rolls back the entire batch on a write failure; restarting from the top is safe', async () => {
    seedHistory()
    const original = keys()
    raw.exec('CREATE UNIQUE INDEX block_insert ON approval_ready_index(card_id % 100000) WHERE card_id IN (1,100001)')
    raw.exec("INSERT INTO approval_cards(id,flow_id) VALUES(100001,'OPEN')")
    await expect(batch(true)).rejects.toThrow(/unique/i)
    expect(keys()).toEqual(original)
    raw.exec('DROP INDEX block_insert')
    expect(await batch(true)).toMatchObject({ missing: 4, changed: 1, stale: 8 })
    expect(await batch(false)).toMatchObject({ missing: 0, changed: 0, stale: 0 })
  })

  it('does not race an uncommitted source write from another SQLite connection', async () => {
    seedHistory()
    const other = new Database(path, { timeout: 0 })
    try {
      other.exec('BEGIN IMMEDIATE; UPDATE approval_cards SET processed_at=1 WHERE id=1')
      await expect(batch(true)).rejects.toMatchObject({ code: 'SQLITE_BUSY' })
      other.exec('COMMIT')
      await batch(true)
      expect(keys()).not.toContain('1')
    } finally { other.close() }
  })

  it('rejects malformed cursors and invalid budgets before touching history', async () => {
    for (const size of [0, -1, 1.1, Infinity, 201]) await expect(batch(true, null, size)).rejects.toThrow(RangeError)
    for (const before of ['1.0', '01', '9223372036854775808', '-9223372036854775809']) await expect(batch(true, before)).rejects.toThrow(RangeError)
  })
})
