// @vitest-environment node
import Database from 'better-sqlite3'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db/sqlite-database'
import { sqliteApprovalReadyDdl } from '@avernet/clawweb-shared/server/schema-approval-consumption'
import { ApprovalCardRepository } from '../approval-card-repository.js'
import { createApprovalTodoAdminStore } from '../approval-todo-admin-store.js'
import { APPROVAL_CARD_LEGACY_COLUMNS } from '../approval-ready-sql.js'
import { syncReadyForFlow } from '../approval-ready-write.js'

let raw: Database.Database, db: SqliteDatabase, repo: ApprovalCardRepository
const rows = () => raw.prepare('SELECT card_id, origin_bot_id, resolved_at FROM approval_ready_index ORDER BY card_id').all()
const poll = (bot?: string) => repo.createReadyPoller('ready')(50, bot)
beforeEach(() => {
  raw = new Database(':memory:')
  db = new SqliteDatabase(raw)
  repo = new ApprovalCardRepository(db)
  const fields: Record<string, string> = {id: 'INTEGER PRIMARY KEY', resolved_at: 'INTEGER', processed_at: 'INTEGER'}
  raw.exec(`${sqliteApprovalReadyDdl}
    CREATE TABLE approval_cards (${APPROVAL_CARD_LEGACY_COLUMNS.map(c => `${c} ${fields[c] ?? 'TEXT'}`).join(',')});
    CREATE TABLE flow_runs (flow_id TEXT PRIMARY KEY, status TEXT, completed_at INTEGER, origin_bot_id TEXT);
    INSERT INTO flow_runs VALUES ('f', 'waiting', NULL, 'bot:owner');
    INSERT INTO approval_cards(id,flow_id,status,delivery_mode,approver_ids,approved_by,rejected_by,approval_policy)
      VALUES (17754,'f','pending','card-web','1,2','','','all');`)
})
afterEach(() => db.close())

describe('transactional approval index writes without a poller or config', () => {
  it('rejects an unsafe numeric card ID before a rounded ID can diverge from the persisted decision', async () => {
    const exact = '1000000000000000128'
    raw.prepare('UPDATE approval_cards SET id=? WHERE id=17754').run(exact)
    expect(String(Number(exact))).not.toBe(exact)
    expect(await repo.recordAction(Number(exact), '1', 'reject')).toMatchObject({ ok: false, error: '无效的审批 ID' })
    expect(raw.prepare('SELECT status FROM approval_cards WHERE id=?').pluck().get(exact)).toBe('pending')
    expect(rows()).toEqual([])
  })

  it.each(['approve', 'reject'] as const)('only projects a final %s and retains it until explicit consumption', async action => {
    expect(await repo.recordAction(17754, '1', 'approve')).toMatchObject({ status: 'pending' })
    expect(rows()).toEqual([])
    const status = action === 'approve' ? 'approved' : 'rejected'
    expect(await repo.recordAction(17754, '2', action)).toMatchObject({ ok: true, status })
    const card = await repo.findById(17754)
    expect(rows()).toEqual([{ card_id: 17754, origin_bot_id: 'bot:owner', resolved_at: card!.resolved_at }])
    expect(await poll('other')).toEqual([])
    expect(await poll('bot')).toEqual([card])
    expect(await repo.markProcessed(17754)).toBe(true)
    expect(await poll()).toEqual([card])
    expect(await repo.markProcessed(17754, true)).toBe(true)
    expect(rows()).toEqual([])
    expect(await poll()).toEqual([])
    const consumed = await repo.findById(17754)
    expect(consumed?.processed_at).toEqual(expect.any(Number))
    expect(await repo.markProcessed(17754, true)).toBe(true)
    expect(await repo.findById(17754)).toEqual(consumed)
  })

  it.each(["UPDATE flow_runs SET status=' Completed '", 'UPDATE flow_runs SET completed_at=0',
    'DELETE FROM flow_runs', "UPDATE approval_cards SET delivery_mode='other'"])('does not queue an ineligible decision: %s', async sql => {
    raw.exec(sql)
    expect(await repo.recordAction(17754, '1', 'reject')).toMatchObject({ok: true})
    expect(rows()).toEqual([])
  })

  it('rolls back a decision or a durable ACK on index failure, but keeps legacy ACKs read only', async () => {
    raw.exec('DROP TABLE approval_ready_index')
    await expect(repo.recordAction(17754, '1', 'reject')).rejects.toThrow('approval_ready_index')
    expect(await repo.findById(17754)).toMatchObject({status: 'pending', rejected_by: '', resolved_at: null})
    raw.exec(sqliteApprovalReadyDdl)
    await repo.recordAction(17754, '1', 'reject')
    raw.exec('DROP TABLE approval_ready_index')
    expect(await repo.markProcessed(17754)).toBe(true)
    await expect(repo.markProcessed(17754, true)).rejects.toThrow('approval_ready_index')
    expect((await repo.findById(17754))?.processed_at).toBeNull()
  })

  it('moves a decision with its flow, removes it on close, and never revives a consumed card', async () => {
    await repo.recordAction(17754, '2', 'reject')
    async function update(sql: string) {
      await db.transaction(async tx => { await tx.exec(sql); await syncReadyForFlow(tx, 'f') })
    }
    await update("UPDATE flow_runs SET origin_bot_id='other'")
    expect(await poll('bot')).toHaveLength(0)
    expect(await poll('other')).toHaveLength(1)
    await update("UPDATE flow_runs SET status='failed'")
    expect(rows()).toEqual([])
    await update("UPDATE flow_runs SET status='running'")
    expect(rows()).toHaveLength(1)
    await update('DELETE FROM flow_runs')
    expect(rows()).toEqual([])
    await repo.markProcessed(17754, true)
    await update("INSERT INTO flow_runs VALUES ('f','running',NULL,'other')")
    expect(rows()).toEqual([])
  })

  it('removes an orphan card and any stale index entry together', async () => {
    await repo.recordAction(17754, '1', 'reject')
    raw.exec('DELETE FROM flow_runs')
    expect(rows()).toHaveLength(1)
    expect(await createApprovalTodoAdminStore(db).apply('orphan', [17754])).toMatchObject([{outcome:'applied'}])
    expect(rows()).toEqual([])
    expect(await repo.findById(17754)).toBeNull()
  })
})
