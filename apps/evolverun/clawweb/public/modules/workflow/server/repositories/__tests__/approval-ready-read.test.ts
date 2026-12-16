// @vitest-environment node
import Database from 'better-sqlite3'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db/sqlite-database'
import { APPROVAL_CARD_LEGACY_COLUMNS } from '../approval-card-repository.js'
import { readApprovalBaseline, readApprovalReady } from '../approval-ready-read.js'

const databases: SqliteDatabase[] = []
afterEach(async () => {
  vi.restoreAllMocks()
  await Promise.all(databases.splice(0).map(db => db.close()))
})

function fixture(enforceUnique = true) {
  const raw = new Database(':memory:')
  const db = new SqliteDatabase(raw)
  databases.push(db)
  raw.exec(`CREATE TABLE approval_cards (
    id INTEGER PRIMARY KEY, flow_id TEXT NOT NULL, status TEXT DEFAULT 'approved', delivery_mode TEXT DEFAULT 'card-web',
    processed_at INTEGER, resolved_at INTEGER, node_id TEXT, workflow_id TEXT, workflow_title TEXT, approval_type TEXT,
    message TEXT, card_fields_json TEXT, approver_ids TEXT, approver_names TEXT, approval_policy TEXT, approved_by TEXT,
    rejected_by TEXT, created_at INTEGER, comment TEXT, gmt_create INTEGER, gmt_modified INTEGER,
    notification_ids TEXT DEFAULT 'private', params_json TEXT DEFAULT 'secret');
    CREATE TABLE flow_runs (flow_id TEXT COLLATE NOCASE PRIMARY KEY, origin_bot_id TEXT COLLATE NOCASE, status TEXT, completed_at INTEGER);
    CREATE TABLE approval_ready_index (card_id INTEGER ${enforceUnique ? 'PRIMARY KEY' : ''}, origin_bot_id TEXT COLLATE NOCASE, resolved_at INTEGER);
    CREATE INDEX idx_ready_bot_time ON approval_ready_index (origin_bot_id, resolved_at, card_id);
    CREATE INDEX idx_ready_time ON approval_ready_index (resolved_at, card_id);`)
  const insertFlow = raw.prepare('INSERT INTO flow_runs VALUES (?, ?, ?, ?)')
  const insertCard = raw.prepare('INSERT INTO approval_cards (id, flow_id, message, resolved_at) VALUES (?, ?, ?, ?)')
  const insertIndex = raw.prepare('INSERT INTO approval_ready_index VALUES (?, ?, ?)')
  const flow = (key: string, bot: string | null = null, status: string | null = null, completed: number | null = null) =>
    insertFlow.run(key, bot, status, completed)
  const card = (id: number | bigint, key: string, at: number | bigint | null, owner: string | null = null) => {
    insertCard.run(id, key, String(id), at)
    insertIndex.run(id, owner, at)
  }
  return { raw, db, flow, card }
}

const literalBot = 'Bot!_%'

describe('approval-ready polling reads', () => {
  it.each([
    [undefined, [12, 5, 4, 3, 2, 1, 6]],
    [' ', [12, 5, 4, 3, 2, 1, 6]],
    [` ${literalBot} `, [12, 4, 3, 2, 1]],
    ['other', [12, 3, 6]],
  ] as const)('agrees with corrected baseline under scope %s, with the legacy wire projection', async (bot, expected) => {
    const { db, raw, flow, card } = fixture()
    flow('Exact', 'BOT!_%'); flow('prefix', 'BOT!_%:owner', 'waiting'); flow('shared', ''); flow('null')
    flow('wildcard', 'Bot!?anything:owner'); flow('other', 'other:owner')
    flow('done', null, 'running', 0); flow('stopped', '', '  CaNCelLed  ')
    card(1, 'exact', 10, 'BOT!_%'); card(2, 'PREFIX', 10, 'BOT!_%:owner'); card(3, 'shared', 10, '')
    card(4, 'EXACT', 20, 'BOT!_%'); card(5, 'wildcard', 30, 'Bot!?anything:owner'); card(6, 'other', null, 'other:owner')
    card(7, 'done', 90); card(8, 'stopped', 90); card(9, 'missing', 99); card(10, 'shared', 90); card(11, 'shared', 90)
    card(12, 'null', 35); card(13, 'null', 90)
    raw.exec(`UPDATE approval_cards SET delivery_mode='audited-retry-card-web' WHERE id=10;
      UPDATE approval_cards SET status='pending' WHERE id=11; UPDATE approval_cards SET processed_at=0 WHERE id=13;
      UPDATE approval_cards SET status='rejected' WHERE id=2;`)
    await db.transaction(async tx => {
      const baseline = await readApprovalBaseline(tx, 50, bot)
      expect(baseline.map(row => row.id)).toEqual(expected)
      const ready = await readApprovalReady(tx, 50, bot)
      expect(ready).toEqual(baseline)
      for (const row of ready) expect(Object.keys(row).sort()).toEqual([...APPROVAL_CARD_LEGACY_COLUMNS].sort())
      expect(await readApprovalReady(tx, 2, bot)).toEqual(baseline.slice(0, 2))
    })
  })

  it('checks both live facts; skips stale pages, caches repeated parents only within the snapshot', async () => {
    const { db, raw, flow, card } = fixture()
    flow('not-ours', 'other'); flow('inactive', null, 'failed'); flow('active', literalBot)
    for (let i = 0; i < 220; i++) card(i + 1, i < 2 ? 'ACTIVE' : i % 2 ? 'not-ours' : 'inactive', i, literalBot)
    raw.exec(`INSERT INTO approval_ready_index VALUES (300, NULL, 1000);`)
    await db.transaction(async tx => {
      const query = vi.spyOn(tx, 'query')
      expect((await readApprovalReady(tx, 2, literalBot)).map(row => row.id)).toEqual([2, 1])
      const reads = query.mock.calls.map(([sql]) => sql)
      expect(reads.every(sql => /^SELECT /i.test(sql) && !/\b(join|offset|count)\b|SELECT\s+(?:\w+\.)?\*/i.test(sql))).toBe(true)
      const pages = reads.filter(sql => sql.includes('FROM approval_ready_index i'))
      expect(pages).toHaveLength(4)
      expect(pages.every(sql => !/approval_cards|flow_runs|message/i.test(sql) && /ORDER BY i.resolved_at DESC, i.card_id DESC LIMIT \?/.test(sql))).toBe(true)
      expect(query.mock.calls.find(([sql]) => sql === pages[0])?.[1]).toEqual([literalBot, 'Bot!!!_!%:%', 65])
      const parents = reads.filter(sql => sql.includes('FROM flow_runs fr'))
      expect(parents).toHaveLength(2) // positive and negative results both cached across pages
      expect(parents.every(sql => !/approval_cards|approval_ready_index/.test(sql) && /fr.flow_id = \?/.test(sql))).toBe(true)
      expect(parents[0]).toContain(' UNION ALL ')
      expect(reads.filter(sql => sql.includes('ac.message')).every(sql => /ac.id IN \(/.test(sql))).toBe(true)
      expect(reads.length).toBe(10)
    })
    raw.exec("UPDATE flow_runs SET status='running' WHERE flow_id='inactive'")
    expect((await db.transaction(tx => readApprovalReady(tx, 1, literalBot)))[0].id).toBe(219)
  })

  it('uses single-table, key-backed plans for a page of distinct parents', async () => {
    const { db, raw, flow, card } = fixture()
    for (let i = 1; i <= 64; i++) {
      flow(`PARENT-${i}`, 'bot')
      card(i, `parent-${i}`, 50, 'bot')
    }
    await db.transaction(async tx => {
      const reads = vi.spyOn(tx, 'query')
      expect(await readApprovalReady(tx, 64)).toHaveLength(64)
      expect(reads).toHaveBeenCalledTimes(3)
      for (const [[sql, params], table] of reads.mock.calls.map((call, index) =>
        [call, ['approval_ready_index', 'approval_cards', 'flow_runs'][index]] as const)) {
        expect(new Set([...sql.matchAll(/FROM (\w+)/g)].map(match => match[1]))).toEqual(new Set([table]))
        const plan = raw.prepare(`EXPLAIN QUERY PLAN ${sql}`).all(...params) as { detail: string }[]
        const detail = plan.map(step => step.detail).join('\n')
        if (table === 'approval_ready_index') expect(detail).toMatch(/USING COVERING INDEX idx_ready_time/)
        if (table === 'approval_cards') expect(detail).toMatch(/SEARCH ac USING INTEGER PRIMARY KEY/)
        if (table === 'flow_runs') expect(detail.match(/SEARCH fr USING INDEX /g)).toHaveLength(64)
      }
    })
  })

  it.each([0, 64, 105, 160])('keysets across ties and NULL at %i non-NULL rows, preserving full BIGINTs internally', async timed => {
    const { db, flow, card } = fixture()
    flow('parent')
    const max = 9223372036854775807n
    for (let i = 0; i < 160; i++) card(max - BigInt(i), 'parent', i < timed ? max - BigInt(Math.floor(i / 70)) : null)
    await db.transaction(async tx => {
      const baseline = await readApprovalBaseline(tx, 200)
      const ready = await readApprovalReady(tx, 200)
      expect(ready.map(row => row.message)).toEqual(Array.from({ length: 160 }, (_, i) => String(max - BigInt(i))))
      expect(ready).toEqual(baseline) // wire id retains the old driver representation, never used as a paging key
    })
  })

  it('deduplicates candidate IDs without conflating per-card eligibility on a shared parent', async () => {
    const { db, raw, flow, card } = fixture(false)
    flow('f'); card(1, 'f', null); card(2, 'f', 12); card(3, 'f', 14)
    raw.exec(`INSERT INTO approval_ready_index VALUES (2, '', 12),(2, NULL, 12); UPDATE approval_cards SET processed_at=99 WHERE id=3`)
    expect((await db.transaction(tx => readApprovalReady(tx, 3, 'bot'))).map(row => row.id)).toEqual([2, 1])
  })

  it('rejects a stale ordering key rather than claiming a misordered top-K', async () => {
    const { db, raw, flow, card } = fixture()
    flow('f'); card(1, 'f', null); card(2, 'f', 40)
    raw.exec('UPDATE approval_ready_index SET resolved_at=99 WHERE card_id=1')
    await expect(db.transaction(tx => readApprovalReady(tx, 1))).rejects.toThrow('ordering key')
    expect((await readApprovalBaseline(db, 1))[0].id).toBe(2)
  })

  it('rejects budget overflow, never a partial page, but accepts an exactly exhausted source', async () => {
    const { db, raw, flow, card } = fixture()
    flow('f'); card(1, 'f', null); card(1025, 'f', 9)
    const stmt = raw.prepare('INSERT INTO approval_ready_index VALUES (?, NULL, NULL)')
    for (let id = 2; id <= 1024; id++) stmt.run(id)
    await expect(db.transaction(tx => readApprovalReady(tx, 2))).rejects.toThrow('budget')
    expect((await readApprovalBaseline(db, 2)).map(row => row.id)).toEqual([1025, 1])
    raw.exec('DELETE FROM approval_ready_index WHERE card_id=512')
    expect((await db.transaction(tx => readApprovalReady(tx, 10))).map(row => row.id)).toEqual([1025, 1])
  })

  it('reads only the ready index on an empty page; the fallback never reads it', async () => {
    const { db, raw } = fixture()
    await db.transaction(async tx => {
      const query = vi.spyOn(tx, 'query')
      expect(await readApprovalReady(tx, 50)).toEqual([])
      expect(query).toHaveBeenCalledExactlyOnceWith(expect.stringContaining('FROM approval_ready_index'), [65])
    })
    raw.exec('DROP TABLE approval_ready_index')
    await expect(db.transaction(tx => readApprovalReady(tx, 50))).rejects.toThrow('no such table')
    expect(await readApprovalBaseline(db, 50)).toEqual([])
  })
})
