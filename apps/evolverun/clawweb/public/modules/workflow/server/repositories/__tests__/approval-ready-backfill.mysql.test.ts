// @vitest-environment node
import { randomUUID } from 'node:crypto'
import mysql, { type Connection, type Pool } from 'mysql2/promise'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type { IDatabase, TransactionOptions } from '@avernet/clawweb-shared/server/db'
import { MysqlDatabase } from '@avernet/clawweb-shared/server/db/mysql-database'
import { generateReadyCaptureDDL } from '../approval-ready-capture.js'
import { advanceReadyBackfill, invalidateReadyBackfill, isReadyBackfilled, READY_BACKFILL_SEED_SQL, readyBackfillSeedDescription } from '../approval-ready-backfill.js'

// Explicitly opted-in disposable local socket only, like approval-todo-admin-store.mysql.test.
const socketPath = process.env.CLAWWEB_TODO_TEST_MYSQL_SOCKET
const schema = 'cw_backfill_' + randomUUID().replaceAll('-', '')
const generation = randomUUID().replaceAll('-', '')
let admin: Connection, pool: Pool, db: MysqlDatabase

// Start a real RR snapshot with the historical PK scans. Then allow an independent
// legacy writer to COMMIT before the worker gets its first source lock. Nothing
// about the selected window's prior eligibility or ownership is still authority.
class InterleavedBackfill extends MysqlDatabase {
  constructor(pool: Pool, private afterWindow: () => Promise<void>) { super(pool) }
  override transaction<T>(batch: (tx: IDatabase) => Promise<T>, options?: TransactionOptions): Promise<T> {
    return super.transaction(async tx => {
      const query = tx.query.bind(tx); let interleaved = false
      tx.query = async <R>(sql: string, args?: unknown[]) => {
        const rows = await query<R>(sql, args)
        if (!interleaved && /FROM approval_ready_index\s+ORDER BY card_id DESC LIMIT/i.test(sql)) {
          interleaved = true
          await this.afterWindow()
        }
        return rows
      }
      const result = await batch(tx)
      expect(interleaved).toBe(true)
      return result
    }, options)
  }
}

describe.runIf(socketPath)('InnoDB historical backfill lock fences', () => {
  beforeAll(async () => {
    admin = await mysql.createConnection({ socketPath, user: 'root' })
    await admin.query(`CREATE DATABASE ${schema}`); await admin.query(`USE ${schema}`)
    pool = mysql.createPool({ socketPath, user: 'root', database: schema, connectionLimit: 3 })
    db = new MysqlDatabase(pool)
    await admin.query('CREATE TABLE schema_version (id BIGINT AUTO_INCREMENT PRIMARY KEY, version INT NOT NULL, description TEXT) ENGINE=InnoDB')
    await admin.query('CREATE TABLE approval_cards (id BIGINT PRIMARY KEY, flow_id VARCHAR(80) NOT NULL, status VARCHAR(30), delivery_mode VARCHAR(30), processed_at BIGINT, resolved_at BIGINT, KEY by_flow(flow_id)) ENGINE=InnoDB')
    await admin.query('CREATE TABLE flow_runs (flow_id VARCHAR(80) PRIMARY KEY, status VARCHAR(30), completed_at BIGINT, origin_bot_id VARCHAR(80)) ENGINE=InnoDB')
    await admin.query('CREATE TABLE approval_ready_index (card_id BIGINT PRIMARY KEY, origin_bot_id VARCHAR(80), resolved_at BIGINT) ENGINE=InnoDB')
    await admin.query("INSERT INTO flow_runs VALUES ('run',NULL,NULL,'old'), ('new','open',NULL,'new raw owner'), ('closing','open',NULL,NULL)")
    await admin.query(`INSERT INTO approval_cards VALUES (1,'run','approved','card-web',NULL,7),(2,'run','approved','card-web',NULL,8),
      (3,'closing','approved','card-web',NULL,9),(4,'run','approved','card-web',NULL,10),(6,'run','approved','card-web',NULL,11),
      (7,'new','approved','card-web',NULL,9223372036854775807)`)
    await admin.query("INSERT INTO approval_ready_index VALUES (5,'orphan stale',0),(7,'repair',1),(8,'still orphan',0)")
    for (const ddl of generateReadyCaptureDDL('mysql2', generation)) await admin.query(ddl)
    await admin.query(READY_BACKFILL_SEED_SQL, [readyBackfillSeedDescription(generation)])
  })
  afterAll(async () => {
    try { await pool?.end() } finally {
      if (admin) try { await admin.query(`DROP DATABASE IF EXISTS ${schema}`) } finally { await admin.end() }
    }
  })

  it('never resurrects consumed or deleted cards, erases a concurrent insert, or undoes a reparent/close', async () => {
    const worker = new InterleavedBackfill(pool, async () => {
      await admin.beginTransaction()
      await admin.query('UPDATE approval_cards SET processed_at=0 WHERE id=1')
      await admin.query("UPDATE approval_cards SET flow_id='new', resolved_at=NULL WHERE id=2")
      await admin.query("UPDATE flow_runs SET status='  SuCCeeDed ' WHERE flow_id='closing'")
      await admin.query('DELETE FROM approval_cards WHERE id=4')
      await admin.query("INSERT INTO approval_cards VALUES (5,'new','rejected','card-web',NULL,5)")
      await admin.commit()
    })
    expect(await advanceReadyBackfill(worker, 50)).toEqual({ caughtUp: true, examined: 8 })
    expect(await db.transaction(isReadyBackfilled, { isolation: 'repeatable-read' })).toBe(true)
    expect(await db.query('SELECT card_id, origin_bot_id, CAST(resolved_at AS CHAR) AS resolved_at FROM approval_ready_index ORDER BY card_id')).toEqual([
      { card_id: 2, origin_bot_id: 'new raw owner', resolved_at: null }, { card_id: 5, origin_bot_id: 'new raw owner', resolved_at: '5' },
      { card_id: 6, origin_bot_id: 'old', resolved_at: '11' }, { card_id: 7, origin_bot_id: 'new raw owner', resolved_at: '9223372036854775807' },
    ])
    await admin.query('SET SESSION innodb_lock_wait_timeout=1')
    await db.transaction(async tx => {
      expect(await isReadyBackfilled(tx)).toBe(true)
      await expect(admin.query('DELETE FROM schema_version WHERE id=-17001')).rejects.toMatchObject({ code: 'ER_LOCK_WAIT_TIMEOUT' })
    }, { isolation: 'repeatable-read' })
    await invalidateReadyBackfill(db)
    expect(await db.transaction(isReadyBackfilled)).toBe(false)
  })
})
