// @vitest-environment node
import { mkdtempSync, rmSync } from 'node:fs'
import { join } from 'node:path'
import Database from 'better-sqlite3'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db/sqlite-database'
import { generateReadyCaptureDDL } from '../approval-ready-capture.js'
import { advanceReadyBackfill, invalidateReadyBackfill, isReadyBackfilled, READY_BACKFILL_SEED_SQL, readyBackfillSeedDescription } from '../approval-ready-backfill.js'

const first = '50f1a5974bbd47eeba954bbfc576da53', second = 'bafcef66ba174a01b8eb75933d33d2cf'
let dir: string, path: string, raw: Database.Database, db: SqliteDatabase
function open() {
  raw = new Database(path, { timeout: 0 })
  db = new SqliteDatabase(raw)
}
beforeEach(() => {
  dir = mkdtempSync(join(process.cwd(), '.ready-backfill-test-')); path = join(dir, 'local.sqlite')
  open()
  raw.exec(`PRAGMA journal_mode=WAL;
    CREATE TABLE schema_version (id INTEGER PRIMARY KEY AUTOINCREMENT, version INTEGER NOT NULL, description TEXT);
    INSERT INTO schema_version (version, description) VALUES (159, 'other migration');
    CREATE TABLE cm_app_config (config_key TEXT PRIMARY KEY, config_yaml TEXT);
    CREATE TABLE flow_runs (flow_id TEXT COLLATE NOCASE PRIMARY KEY, status TEXT, origin_bot_id TEXT, completed_at INTEGER);
    CREATE TABLE approval_cards (id INTEGER PRIMARY KEY, flow_id TEXT NOT NULL, status TEXT DEFAULT 'approved',
      delivery_mode TEXT DEFAULT 'card-web', processed_at INTEGER, resolved_at INTEGER) STRICT;
    CREATE INDEX approval_cards_flow ON approval_cards(flow_id);
    CREATE TABLE approval_ready_index (card_id INTEGER PRIMARY KEY, origin_bot_id TEXT, resolved_at INTEGER,
      gmt_create INTEGER DEFAULT 4, gmt_modify INTEGER DEFAULT 4) STRICT;`)
})
afterEach(() => { if (raw?.open) raw.close(); rmSync(dir, { recursive: true, force: true }) })
function install(generation = first) { for (const ddl of generateReadyCaptureDDL('sqlite', generation)) raw.exec(ddl) }
function seed(generation = first) { raw.prepare(READY_BACKFILL_SEED_SQL).run(readyBackfillSeedDescription(generation)) }
function dropCapture() {
  const names = raw.prepare("SELECT name FROM sqlite_master WHERE type = 'trigger' AND name LIKE 'ar_v1_%'").all() as {name: string}[]
  for (const { name } of names) raw.exec(`DROP TRIGGER ${name}`)
}
const ready = () => db.transaction(isReadyBackfilled)
const keys = () => raw.prepare('SELECT CAST(card_id AS TEXT) AS k FROM approval_ready_index ORDER BY card_id').pluck().all()
const checkpoint = () => raw.prepare('SELECT description FROM schema_version WHERE id=-17001').pluck().get()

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

describe('durable approval ready backfill', () => {
  it('resumes by exact key after a restart, reconciles stale and missing rows, and replays without rewriting a correct target', async () => {
    seedHistory(); install(); seed()
    raw.exec(`CREATE TRIGGER preserve_equal BEFORE UPDATE ON approval_ready_index WHEN OLD.card_id=9
      BEGIN SELECT RAISE(ABORT,'updated equal target'); END`)
    expect(await advanceReadyBackfill(db, 2)).toEqual({ caughtUp: false, examined: 2 })
    expect(checkpoint()).toMatch(new RegExp(`^approval-ready/v1:${first}:9007199254740993:[0-9a-f]{64}$`))
    expect(await ready()).toBe(false)
    await db.close(); open()
    // Synchronous legacy DML between batches: processed rows on BOTH sides
    // of the cursor cannot later be resurrected from the historical view.
    raw.exec('UPDATE approval_cards SET processed_at=8 WHERE id IN (9223372036854775807,9007199254740992)')
    raw.exec("INSERT INTO approval_cards(id,flow_id,resolved_at) VALUES (9223372036854775806,'empty',99)")
    for (let i = 0; i < 6; i++) {
      const batch = await advanceReadyBackfill(db, 2)
      expect(batch.examined).toBeLessThanOrEqual(2)
      if (batch.caughtUp) break
    }
    expect(await ready()).toBe(true)
    expect(keys()).toEqual(['1', '2', '9', '9223372036854775806'])
    expect(raw.prepare('SELECT origin_bot_id, CAST(resolved_at AS TEXT) AS t FROM approval_ready_index ORDER BY card_id').all()).toEqual([
      { origin_bot_id: null, t: null }, { origin_bot_id: '', t: '0' }, { origin_bot_id: ' B ', t: '9223372036854775807' }, { origin_bot_id: '', t: '99' },
    ])
    expect(await advanceReadyBackfill(db)).toEqual({ caughtUp: true, examined: 0 })
    expect(raw.prepare('SELECT MAX(version) FROM schema_version').pluck().get()).toBe(159)
  })

  it('requires the seeded, verified install and cannot be authorized by config or another ledger entry', async () => {
    raw.exec(`INSERT INTO cm_app_config VALUES ('approval-ready', 'approval-ready/v1:${first}:done');
      INSERT INTO schema_version(version,description) VALUES (0,'approval-ready/v1:${first}:done')`)
    install()
    expect(await ready()).toBe(false)
    await expect(advanceReadyBackfill(db)).rejects.toThrow('not seeded')
    expect(checkpoint()).toBeUndefined()
    seed(second)
    await expect(advanceReadyBackfill(db)).rejects.toThrow('not verified')
    expect(checkpoint()).toBe(readyBackfillSeedDescription(second))
    await invalidateReadyBackfill(db); seed()
    expect(await advanceReadyBackfill(db)).toEqual({ caughtUp: true, examined: 0 })
    raw.exec('DROP TRIGGER ar_v1_card_au')
    expect(await ready()).toBe(false)
    dropCapture(); install(second)
    expect(await ready()).toBe(false) // six canonical triggers, but the wrong installation
    await expect(advanceReadyBackfill(db)).rejects.toThrow('not verified')
    await invalidateReadyBackfill(db); await invalidateReadyBackfill(db); seed(second)
    expect(await ready()).toBe(false)
    expect(await advanceReadyBackfill(db)).toEqual({ caughtUp: true, examined: 0 })
    expect(await ready()).toBe(true)
  })

  it.each(['done', '1'])('will not inherit a pre-comparison checkpoint %s, but permits invalidation', async old => {
    install(); seed()
    raw.prepare('UPDATE schema_version SET description=? WHERE id=-17001').run(`approval-ready/v1:${first}:${old}`)
    expect(await ready()).toBe(false)
    await expect(advanceReadyBackfill(db)).rejects.toThrow('comparison')
    await invalidateReadyBackfill(db); expect(checkpoint()).toBeUndefined()
  })

  it('a rebuild after a partial batch restarts at the top rather than trusting an old-generation cursor', async () => {
    seedHistory(); install(); seed()
    await advanceReadyBackfill(db, 1)
    expect(keys()).toContain('9223372036854775807')
    await invalidateReadyBackfill(db)
    dropCapture()
    raw.exec(`DELETE FROM approval_ready_index;
      UPDATE approval_cards SET processed_at=0 WHERE id=2;
      UPDATE flow_runs SET origin_bot_id='new-owner' WHERE flow_id='raw'`)
    install(second); seed(second)
    expect(await ready()).toBe(false)
    expect(await advanceReadyBackfill(db, 1)).toEqual({ caughtUp: false, examined: 1 })
    expect(raw.prepare('SELECT origin_bot_id FROM approval_ready_index WHERE card_id=9223372036854775807').pluck().get()).toBe('new-owner')
    expect(await advanceReadyBackfill(db)).toMatchObject({ caughtUp: true })
    expect(keys()).toEqual(['1','9','9007199254740992','9223372036854775807'])
  })

  it('commits neither repairs nor progress on a checkpoint failure or an ignored write; replay repairs exactly once', async () => {
    seedHistory(); install(); seed()
    const original = keys()
    raw.exec(`CREATE TRIGGER fail_progress BEFORE UPDATE ON schema_version BEGIN SELECT RAISE(ABORT,'ledger unwritable'); END`)
    await expect(advanceReadyBackfill(db, 50)).rejects.toThrow('ledger unwritable')
    expect(checkpoint()).toBe(readyBackfillSeedDescription(first)); expect(keys()).toEqual(original)
    raw.exec(`DROP TRIGGER fail_progress;
      CREATE TRIGGER refuse_insert BEFORE INSERT ON approval_ready_index WHEN NEW.card_id=1 BEGIN SELECT RAISE(IGNORE); END`)
    await expect(advanceReadyBackfill(db, 50)).rejects.toThrow('all expected keys')
    expect(checkpoint()).toBe(readyBackfillSeedDescription(first)); expect(keys()).toEqual(original)
    raw.exec('DROP TRIGGER refuse_insert')
    expect((await advanceReadyBackfill(db, 50)).caughtUp).toBe(true)
    expect(keys()).toEqual(['1','2','9','9007199254740992','9223372036854775807'])
  })

  it('fences a competing worker, source writer and installer on separate connections, then resumes the committed cursor', async () => {
    seedHistory(); install(); seed()
    const other = new Database(path, { timeout: 0 }), peer = new SqliteDatabase(other)
    try {
      await db.transaction(async tx => {
        expect(await advanceReadyBackfill(tx, 1)).toEqual({ caughtUp: false, examined: 1 })
        await expect(advanceReadyBackfill(peer, 1)).rejects.toMatchObject({ code: 'SQLITE_BUSY' })
        await expect(invalidateReadyBackfill(peer)).rejects.toMatchObject({ code: 'SQLITE_BUSY' })
        expect(() => other.exec('UPDATE approval_cards SET processed_at=1 WHERE id=9223372036854775807')).toThrow(/locked/)
        // The peer never observed uncommitted data or progress.
        expect(other.prepare('SELECT description FROM schema_version WHERE id=-17001').pluck().get()).toBe(readyBackfillSeedDescription(first))
      })
      other.exec('UPDATE approval_cards SET processed_at=1 WHERE id=9223372036854775807')
      expect(await advanceReadyBackfill(peer, 1)).toEqual({ caughtUp: false, examined: 1 })
      expect(checkpoint()).toMatch(new RegExp(`^approval-ready/v1:${first}:9007199254740993:[0-9a-f]{64}$`))
      expect(await advanceReadyBackfill(db, 50)).toMatchObject({ caughtUp: true })
      await db.transaction(async tx => {
        expect(await isReadyBackfilled(tx)).toBe(true)
        await expect(invalidateReadyBackfill(peer)).rejects.toMatchObject({ code: 'SQLITE_BUSY' })
      })
      await invalidateReadyBackfill(peer)
      expect(await ready()).toBe(false)
      expect(keys()).not.toContain('9223372036854775807')
    } finally { await peer.close() }
  })

  it.each(['approval_cards','approval_ready_index'])('catches bad historical storage in a restored %s during its bounded walk', async table => {
    // Local file fixture with a STRICT declaration but a pre-existing REAL.
    // Only constructing the damaged image uses writable_schema, never the worker.
    const ddl = raw.prepare('SELECT sql FROM sqlite_schema WHERE name=?').pluck().get(table) as string
    raw.exec(`DROP TABLE ${table}`); raw.exec(ddl.replace(/ STRICT$/i, ''))
    raw.exec(table === 'approval_cards' ? "INSERT INTO approval_cards(id,flow_id,resolved_at) VALUES (1,'f',9.75)"
      : 'INSERT INTO approval_ready_index(card_id,resolved_at) VALUES (1,9.75)')
    raw.unsafeMode(true)
    try {
      raw.exec('PRAGMA writable_schema=ON')
      raw.prepare('UPDATE sqlite_schema SET sql=? WHERE name=?').run(ddl,table)
    } finally { raw.exec('PRAGMA writable_schema=RESET'); raw.unsafeMode(false) }
    expect(raw.prepare('SELECT strict FROM pragma_table_list WHERE name=?').pluck().get(table)).toBe(1)
    install(); seed()
    await expect(advanceReadyBackfill(db,1)).rejects.toThrow('nonintegral SQLite ordering data')
    expect(checkpoint()).toBe(readyBackfillSeedDescription(first)); expect(await ready()).toBe(false)
  })

  it('rejects malformed progress, colliding metadata and invalid budgets without modifying anything', async () => {
    install(); seed()
    for (const budget of [0, -1, 1.1, Infinity, 201]) await expect(advanceReadyBackfill(db, budget)).rejects.toThrow(RangeError)
    for (const invalid of [`approval-ready/v1:${first}:9223372036854775808`, `approval-ready/v1:${first}:done:extra`, 'foreign private slot']) {
      raw.prepare('UPDATE schema_version SET description=? WHERE id=-17001').run(invalid)
      await expect(ready()).rejects.toThrow('Incompatible')
      await expect(advanceReadyBackfill(db)).rejects.toThrow('Incompatible')
      await expect(invalidateReadyBackfill(db)).rejects.toThrow('Incompatible')
      expect(checkpoint()).toBe(invalid)
    }
  })
})
