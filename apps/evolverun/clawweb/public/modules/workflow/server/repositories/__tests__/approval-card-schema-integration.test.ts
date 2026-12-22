// @vitest-environment node
import Database from 'better-sqlite3';
import { afterEach, expect, it, vi } from 'vitest';
import { runMigrations, SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import { migrations } from '@avernet/clawweb-shared/server/schema';
import { approvalInputSnapshotMigrations } from '@avernet/clawweb-shared/server/schema-approval-input-snapshot';
import {
  ApprovalCardRepository, APPROVAL_CARD_LEGACY_COLUMNS, APPROVAL_CARD_WORKBENCH_COLUMNS,
} from '../approval-card-repository.js';
import { reconcileReadyBatch } from '../approval-ready-backfill.js';
import { createApprovalWorkbenchStore } from '../approval-workbench-store.js';

const snapshotVersion = approvalInputSnapshotMigrations[0].version;
afterEach(() => vi.restoreAllMocks());

it.each(['fresh public database', 'existing action-comment column'])('reads legacy and workbench details after complete migrations: %s', async installation => {
  vi.spyOn(console, 'log').mockImplementation(() => {});
  const warning = vi.spyOn(console, 'warn').mockImplementation(() => {});
  const raw = new Database(':memory:'); const db = new SqliteDatabase(raw);
  const existingComment = installation === 'existing action-comment column';
  const insertHistorical = () => raw.prepare(`INSERT INTO approval_cards
    (flow_id,node_id,workflow_id,approver_ids,created_at) VALUES ('historical','n','wf','001',1)`).run();
  try {
    if (existingComment) {
      for (const ddl of migrations.find(m => m.version === 15)!.sql) raw.exec(db.dialect.renderDdl(ddl));
      raw.exec('ALTER TABLE approval_cards ADD COLUMN comment TEXT NULL DEFAULT NULL');
      insertHistorical();
      raw.exec("UPDATE approval_cards SET comment='keep existing comment'");
    }
    // No manually supplied missing columns: initialize using the complete real migration list.
    await runMigrations(db, 'sqlite');
    const columns = raw.prepare('PRAGMA table_info(approval_cards)').all() as {name:string;type:string}[];
    expect(columns.filter(column=>['params_json','input_json'].includes(column.name)).map(column=>column.type)).toEqual(['TEXT','TEXT']);
    expect(columns.find(column=>column.name==='input_snapshot_at')?.type).toBe('INTEGER');
    if (!existingComment) insertHistorical();
    const repo = new ApprovalCardRepository(db), store = createApprovalWorkbenchStore(db);
    const historical = await repo.findById(1);
    expect(Object.keys(historical!).sort()).toEqual([...APPROVAL_CARD_LEGACY_COLUMNS].sort());
    expect(historical).toMatchObject({ flow_id: 'historical', comment: existingComment ? 'keep existing comment' : null });
    const historicalDetail = await store.findWorkbenchById!(1);
    expect(Object.keys(historicalDetail!).sort()).toEqual([...APPROVAL_CARD_WORKBENCH_COLUMNS].sort());
    expect(historicalDetail).toMatchObject({ comment: historical!.comment, params_json: null, input_json: null,
      input_snapshot_at: null, notification_ids: null, notification_names: null });
    if (existingComment) expect(warning.mock.calls.some(([message]) => new RegExp(`v${snapshotVersion}.*duplicate column name: comment`, 'i').test(String(message)))).toBe(true);

    raw.prepare(`INSERT INTO flow_runs (flow_id,workflow_id,status,started_at,params_json,input_json)
      VALUES ('new','wf','running',1,?,?)`).run('{"ticketId":"BUSINESS-123","password":"secret"}', '{"_clawmind_state":{"hidden":true},"keep":1}');
    const id = await repo.create({ flowId: 'new', nodeId: 'n', workflowId: 'wf', approverIds: ['001'], notificationIds: ['900'] });
    expect(await repo.findById(id)).toMatchObject({ flow_id: 'new', comment: null });
    expect(Object.keys((await repo.findById(id))!).sort()).toEqual([...APPROVAL_CARD_LEGACY_COLUMNS].sort());
    const detail = await store.findWorkbenchById!(id);
    expect(detail).toMatchObject({ params_json: '{"ticketId":"BUSINESS-123","password":"[REDACTED]"}', input_json: '{"keep":1}',
      input_snapshot_at: expect.any(Number), notification_ids: '900', notification_names: '900' });
    expect(await repo.recordAction(id, '001', 'approve', 'reviewed')).toMatchObject({ ok: true, status: 'approved' });
    expect(await repo.findById(id)).toMatchObject({ comment: 'reviewed' });
    expect((await repo.createReadyPoller('ready')(10)).map(card => card.id)).toEqual([id]);
    expect(await reconcileReadyBatch(db, {before: null, batchSize: 20, apply: false})).toMatchObject({
      examined: 2, missing: 0, changed: 0, stale: 0,
    });
    await runMigrations(db, 'sqlite');
    expect(await store.findWorkbenchById!(1)).toEqual(historicalDetail);
    expect(await store.findWorkbenchById!(id)).toMatchObject({ params_json: detail!.params_json, input_json: detail!.input_json,
      input_snapshot_at: detail!.input_snapshot_at, notification_ids: '900', comment: 'reviewed' });
    expect(raw.prepare('SELECT COUNT(*) AS count FROM schema_version WHERE version=?').get(snapshotVersion)).toEqual({ count: 1 });
  } finally { await db.close(); }
});

it('propagates failed legacy and workbench detail queries rather than returning an empty card', async () => {
  vi.spyOn(console, 'log').mockImplementation(() => {});
  vi.spyOn(console, 'warn').mockImplementation(() => {});
  const db = new SqliteDatabase(new Database(':memory:'));
  try {
    await runMigrations(db, 'sqlite');
    const failure = new Error('database read failed');
    vi.spyOn(db, 'query').mockRejectedValue(failure);
    await expect(new ApprovalCardRepository(db).findById(1)).rejects.toBe(failure);
    await expect(createApprovalWorkbenchStore(db).findWorkbenchById!(1)).rejects.toBe(failure);
  } finally { await db.close(); }
});
