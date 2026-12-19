// @vitest-environment node
import { sqliteApprovalReadyDdl } from '@avernet/clawweb-shared/server/schema-approval-consumption'
import Database from 'better-sqlite3';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db/sqlite-database';
import { migrations } from '@avernet/clawweb-shared/server/schema';
import { approvalInputSnapshotDdl } from '@avernet/clawweb-shared/server/schema-approval-input-snapshot';
import { approvalConsumptionColumnDdl } from '@avernet/clawweb-shared/server/schema-approval-consumption';
import {
  ApprovalCardRepository, APPROVAL_CARD_LEGACY_COLUMNS, APPROVAL_CARD_WORKBENCH_COLUMNS,
  approvalCardWorkbenchProjection, type ApprovalCardRow,
} from '../approval-card-repository.js';

const databases: SqliteDatabase[] = [];
afterEach(async () => { vi.restoreAllMocks(); await Promise.all(databases.splice(0).map(db => db.close())); });

function fixture() {
  const raw = new Database(':memory:'); const db = new SqliteDatabase(raw); databases.push(db);
  raw.exec(sqliteApprovalReadyDdl);
  for (const ddl of migrations.find(m => m.version === 15)!.sql) raw.exec(db.dialect.renderDdl(ddl));
  raw.exec(db.dialect.renderDdl(approvalConsumptionColumnDdl));
  for (const ddl of approvalInputSnapshotDdl) raw.exec(db.dialect.renderDdl(ddl));
  raw.exec('CREATE TABLE flow_runs (flow_id TEXT PRIMARY KEY, params_json TEXT, input_json TEXT, state_json TEXT, credentials_json TEXT, origin_bot_id TEXT, status TEXT, completed_at INTEGER)');
  const repo = new ApprovalCardRepository(db);
  const read = (id: number) => raw.prepare('SELECT params_json,input_json,input_snapshot_at,notification_ids,notification_names FROM approval_cards WHERE id = ?').get(id);
  return { raw, db, repo, read };
}
const card = { flowId: 'f', nodeId: 'n', workflowId: 'wf', approverIds: ['001', '002'], approverNames: ['Alice', 'Bob'] };

describe('approval snapshot persistence', () => {
  it('captures source inputs once on create, excludes runtime/credentials and stays immutable', async () => {
    const { raw, db, repo, read } = fixture();
    raw.prepare('INSERT INTO flow_runs(flow_id,params_json,input_json,state_json,credentials_json,origin_bot_id) VALUES (?,?,?,?,?,?)').run('f',
      JSON.stringify({ ticket_id: 'PERCEPTION-123', _clawmind_state: { state: 'hidden-runtime' }, password: 'placeholder' }),
      JSON.stringify({ nested: [{ accessToken: 'hidden-token', keep: true }] }),
      'hidden-state-json', 'hidden-credentials-json', 'bot:owner');
    const query = vi.spyOn(db, 'query');
    const before = Math.floor(Date.now() / 1000);
    const id = await repo.create(card);
    expect(query).toHaveBeenCalledTimes(1);
    expect(query).toHaveBeenCalledWith('SELECT params_json, input_json FROM flow_runs WHERE flow_id = ? LIMIT 1', ['f']);
    const captured = read(id);
    expect(captured).toEqual({ params_json: '{"ticket_id":"PERCEPTION-123","password":"[REDACTED]"}',
      input_json: '{"nested":[{"accessToken":"[REDACTED]","keep":true}]}', input_snapshot_at: expect.any(Number),
      notification_ids: null, notification_names: null });
    expect((captured as {input_snapshot_at:number}).input_snapshot_at).toBeGreaterThanOrEqual(before);
    raw.exec("UPDATE flow_runs SET params_json='{}',input_json='{}'");
    await repo.recordAction(id, '001', 'approve');
    await repo.markProcessed(id);
    expect(read(id)).toEqual(captured);
  });

  it('distinguishes a missing run from present NULL/invalid fields', async () => {
    const { raw, repo, read } = fixture();
    const missing = await repo.create(card);
    expect(read(missing)).toMatchObject({ params_json: null, input_json: null, input_snapshot_at: null });
    raw.prepare('INSERT INTO flow_runs (flow_id,params_json,input_json) VALUES (?,?,?)').run('f', null, null);
    const absent = await repo.create(card);
    expect(read(absent)).toMatchObject({ params_json: null, input_json: null, input_snapshot_at: expect.any(Number) });
    raw.prepare('UPDATE flow_runs SET params_json=?,input_json=?').run('{bad', '1e400');
    const invalid = await repo.create(card);
    expect(read(invalid)).toMatchObject({ params_json: null, input_json: null, input_snapshot_at: expect.any(Number) });
  });

  it('persists actual notification recipients separately with matching name slots', async () => {
    const { repo, read } = fixture();
    const id = await repo.create({ ...card, notificationIds: ['900', '', '901', '902'], notificationNames: ['Nora', 'ignored', '', 'Zoe'] });
    expect(read(id)).toMatchObject({ notification_ids: '900,901,902', notification_names: 'Nora,901,Zoe' });
    await expect(repo.create({ ...card, notificationIds: [] })).rejects.toThrow('nonempty notificationIds');
    await expect(repo.create({ ...card, notificationNames: ['orphan'] })).rejects.toThrow('requires notificationIds');
    const fallback = await repo.create({ ...card, approverNames: undefined });
    expect(read(fallback)).toMatchObject({ notification_ids: null, notification_names: null });
  });

  it('propagates source read and insert failures without logging their contents', async () => {
    const { raw, db, repo } = fixture();
    const logging = vi.spyOn(console, 'error').mockImplementation(() => {});
    const failure = Object.assign(new Error('hidden-input secret'), { sql: 'hidden-sql', sqlMessage: 'hidden-driver' });
    const query = vi.spyOn(db, 'query').mockRejectedValueOnce(failure);
    await expect(repo.create(card)).rejects.toBe(failure);
    expect(raw.prepare('SELECT COUNT(*) AS count FROM approval_cards').get()).toEqual({ count: 0 });
    query.mockRestore();
    vi.spyOn(db, 'exec').mockRejectedValueOnce(failure);
    await expect(repo.create(card)).rejects.toBe(failure);
    expect(raw.prepare('SELECT COUNT(*) AS count FROM approval_cards').get()).toEqual({ count: 0 });
    expect(JSON.stringify(logging.mock.calls)).not.toMatch(/hidden-input|hidden-sql|hidden-driver/);
    raw.exec('DROP TABLE flow_runs');
    await expect(repo.create(card)).rejects.toThrow('no such table');
  });

  it.each([
    { affectedRows: 0, insertId: 0 }, { affectedRows: 0, insertId: 1 },
    { affectedRows: 1 }, { affectedRows: 1, insertId: 0 },
  ])('rejects a no-op or unidentified insert rather than returning a success ID: %s', async result => {
    const { db, repo } = fixture();
    vi.spyOn(console, 'error').mockImplementation(() => {});
    vi.spyOn(db, 'exec').mockResolvedValueOnce(result);
    await expect(repo.create(card)).rejects.toThrow('did not produce a row');
  });

  it('uses explicit old projections for EVERY legacy read, including bot-scoped polling', async () => {
    const { raw, db, repo } = fixture();
    raw.exec("INSERT INTO flow_runs (flow_id) VALUES ('f')");
    const id = await repo.create({ ...card, notificationIds: ['private-recipient'] });
    raw.exec("UPDATE approval_cards SET params_json='\"private-param\"',input_json='\"private-input\"',input_snapshot_at=123");
    const query = vi.spyOn(db, 'query');
    const reads = [await repo.findById(id), ...(await repo.findByFlowNode('f', 'n')),
      await repo.findPendingByFlowNode('f', 'n'), ...(await repo.findByFlowId('f'))];
    raw.exec("UPDATE approval_cards SET status='approved',resolved_at=123");
    reads.push(...await repo.findResolvedCardWeb(), ...await repo.findResolvedCardWeb(50, 'bot'));
    expect(reads).toHaveLength(6);
    for (const row of reads) {
      expect(Object.keys(row!).sort()).toEqual([...APPROVAL_CARD_LEGACY_COLUMNS].sort());
      expect(JSON.stringify(row)).not.toMatch(/params_json|input_json|input_snapshot_at|notification_ids|notification_names|private-/);
    }
    expect(query.mock.calls).toHaveLength(6);
    expect(query.mock.calls.every(([sql]) => !/SELECT\s+(?:\w+\.)?\*/i.test(sql))).toBe(true);
    const [workbench] = await db.query<ApprovalCardRow & {params_json:string|null}>(`SELECT ${approvalCardWorkbenchProjection('a')} FROM approval_cards a WHERE a.id = ?`, [id]);
    expect(Object.keys(workbench).sort()).toEqual([...APPROVAL_CARD_WORKBENCH_COLUMNS].sort());
    expect(workbench.notification_ids).toBe('private-recipient');
  });
});

it('preserves a valid input larger than 64 KiB under the MEDIUMTEXT snapshot budget', async () => {
  const {raw,repo,read} = fixture();
  const input = JSON.stringify({text:'界'.repeat(30_000),apiKey:'hidden-key',_clawmind_state:{internal:'hidden-state'}});
  expect(Buffer.byteLength(input,'utf8')).toBeGreaterThan(65_535);
  raw.prepare('INSERT INTO flow_runs (flow_id,params_json,input_json) VALUES (?,?,?)').run('f',input,'null');
  const id = await repo.create(card);
  expect(read(id)).toMatchObject({params_json:JSON.stringify({text:'界'.repeat(30_000),apiKey:'[REDACTED]'}),input_json:'null',input_snapshot_at:expect.any(Number),notification_ids:null});
});

it('validates and pairs direct-writer recipient arrays without guessing missing lists', async () => {
  const {repo,read} = fixture();
  const id = await repo.create({...card,approverIds:['001','','002'],approverNames:['Alice','ignored',''],notificationIds:['900','','901'],notificationNames:['Nora','ignored','']});
  expect(read(id)).toMatchObject({notification_ids:'900,901',notification_names:'Nora,901'});
  for (const notificationIds of [null,42,['900',null],['900,901']]) {
    await expect(repo.create({...card,notificationIds} as never)).rejects.toThrow('string arrays');
  }
  await expect(repo.create({...card,approverIds:['',' ']})).rejects.toThrow('nonempty approverIds');
});

it('uses exact employee identities, not display names or empty CSV slots, for legacy authority', async () => {
  const {repo} = fixture();
  const record = {approver_ids:' ,00123,,456, ',approver_names:'999,0'} as ApprovalCardRow;
  expect(repo.isApprover(record,'123')).toBe(true);
  for (const actor of ['',' ','0','999','9123','1234']) expect(repo.isApprover(record,actor)).toBe(false);
});

it('logs only operation literals when driver errors contain interpolated inputs, names and stacks', async () => {
  const {raw,db,repo} = fixture();
  raw.prepare('INSERT INTO flow_runs(flow_id,params_json,input_json) VALUES(?,?,?)').run('f','{"business":"private-business"}','{"private":"input"}');
  const log = vi.spyOn(console,'error').mockImplementation(()=>{});
  const failure = Object.assign(new Error('private-message Alice Bob {"business":"private-business"}'),{
    sql:'INSERT INTO approval_cards VALUES (\'{"business":"private-business"}\',\'Alice\',\'Nora\')',
    sqlMessage:'private-sqlMessage',stack:'private-stack',code:'private-driver-code',
  });
  const query = vi.spyOn(db,'query').mockRejectedValueOnce(failure);
  await expect(repo.create({...card,notificationIds:['900'],notificationNames:['Nora']})).rejects.toBe(failure);
  expect(raw.prepare('SELECT COUNT(*) AS count FROM approval_cards').get()).toEqual({count:0});
  query.mockRestore();
  const exec = vi.spyOn(db,'exec').mockRejectedValueOnce(failure);
  await expect(repo.create({...card,notificationIds:['900'],notificationNames:['Nora']})).rejects.toBe(failure);
  exec.mockRestore();
  const id = await repo.create(card);
  const write = vi.spyOn(SqliteDatabase.prototype, 'exec').mockRejectedValueOnce(failure);
  await expect(repo.recordAction(id,'001','approve','private-comment')).rejects.toBe(failure);
  write.mockRestore();
  expect(log.mock.calls).toEqual([['[approval-card] create failed'],['[approval-card] create failed'],['[approval-card] recordAction failed']]);
  expect(JSON.stringify(log.mock.calls)).not.toMatch(/private-|Alice|Bob|Nora|INSERT|business|sqlMessage|stack/);
});
