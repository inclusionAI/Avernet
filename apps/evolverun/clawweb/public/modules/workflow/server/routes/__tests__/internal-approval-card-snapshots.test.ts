// @vitest-environment node
import Database from 'better-sqlite3';
import express from 'express';
import type { Server } from 'node:http';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db/sqlite-database';
import { migrations } from '@avernet/clawweb-shared/server/schema';
import { approvalInputSnapshotDdl } from '@avernet/clawweb-shared/server/schema-approval-input-snapshot';
import { approvalConsumptionColumnDdl, sqliteApprovalReadyDdl } from '@avernet/clawweb-shared/server/schema-approval-consumption';
import { ApprovalCardRepository } from '../../repositories/approval-card-repository.js';
import { createInternalApprovalCardsRouter, invalidateResolvedCache } from '../internal/approval-cards.js';
import { createApprovalRouter } from '../approval.js';
import { apiLog, apiLogBody } from '../internal-logger.js';

vi.mock('../internal-logger.js', () => ({ apiLog: vi.fn(), apiLogBody: vi.fn() }));
const servers: Server[] = [], databases: SqliteDatabase[] = [];
afterEach(async () => {
  invalidateResolvedCache();
  await Promise.all(servers.splice(0).map(server => new Promise<void>((resolve, reject) => server.close(error => error ? reject(error) : resolve()))));
  await Promise.all(databases.splice(0).map(db => db.close()));
  vi.restoreAllMocks(); vi.clearAllMocks();
});

async function fixture({ legacySchema = false, publicBaseUrl, trustedOrigins }: {
  legacySchema?: boolean; publicBaseUrl?: string; trustedOrigins?: readonly string[];
} = {}) {
  const raw = new Database(':memory:'); const db = new SqliteDatabase(raw); databases.push(db);
  for (const ddl of migrations.find(m => m.version === 15)!.sql) raw.exec(db.dialect.renderDdl(ddl));
  raw.exec(db.dialect.renderDdl(approvalConsumptionColumnDdl));
  raw.exec(sqliteApprovalReadyDdl);
  if (legacySchema) raw.exec('ALTER TABLE approval_cards ADD COLUMN comment TEXT NULL DEFAULT NULL');
  else for (const ddl of approvalInputSnapshotDdl) raw.exec(db.dialect.renderDdl(ddl));
  raw.exec('CREATE TABLE flow_runs (flow_id TEXT PRIMARY KEY, params_json TEXT, input_json TEXT, origin_bot_id TEXT, status TEXT, completed_at INTEGER)');
  raw.prepare('INSERT INTO flow_runs(flow_id,params_json,input_json,origin_bot_id) VALUES (?,?,?,?)').run('f', '{"ticketId":"PERCEPTION-123","password":"do-not-log"}',
    '{"requested":"source-input","_clawmind_state":{"runtime":"hidden"}}', 'bot:owner');
  const repo = new ApprovalCardRepository(db), app = express();
  app.use(express.json());
  app.use('/internal/approval-cards', createInternalApprovalCardsRouter(repo));
  app.use('/approval', createApprovalRouter(db, {
    publicBaseUrl,
    trustedOrigins,
    resolveSessionIdentity: async req => {
      const match = /^test-session=(001|900|999)$/.exec(req.get('cookie') ?? '');
      return match ? { ok: true, userId: match[1] } : { ok: false, error: 'No session' };
    },
  }));
  const server = app.listen(0, '127.0.0.1'); servers.push(server);
  await new Promise<void>(resolve => server.once('listening', resolve));
  const base = `http://127.0.0.1:${(server.address() as {port:number}).port}`;
  const post = (body: unknown) => fetch(`${base}/internal/approval-cards`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  const read = () => raw.prepare('SELECT * FROM approval_cards ORDER BY id').all() as Record<string, unknown>[];
  return { raw, db, repo, base, post, read };
}
function passThroughTransaction(db: SqliteDatabase): void {
  vi.spyOn(db, 'transaction').mockImplementation(async fn => fn(db));
}

const valid = { flow_id: 'f', node_id: 'n', workflow_id: 'wf', approver_ids: '001,002', approver_names: 'Alice,Bob' };

describe('internal approval-card write snapshots', () => {
  it('pairs actual notification CSV slots and ignores HTTP-supplied raw snapshots', async () => {
    const { db, post, read } = await fixture();
    passThroughTransaction(db);
    const query = vi.spyOn(db, 'query');
    const response = await post({ ...valid, notification_ids: '900,,901,902', notification_names: 'Nora,ignored,,Zoe',
      params_json: '{"forged":"http-secret"}', input_json: '{"forged":true}', input_snapshot_at: 1 });
    expect(response.status).toBe(201);
    expect(await response.json()).toEqual({ success: true, data: { id: 1, snapshot_capability: "approval-input-snapshot-v45" } });
    expect(read()[0]).toMatchObject({ notification_ids: '900,901,902', notification_names: 'Nora,901,Zoe',
      approver_ids: '001,002', approver_names: 'Alice,Bob', params_json: '{"ticketId":"PERCEPTION-123","password":"[REDACTED]"}',
      input_json: '{"requested":"source-input"}', input_snapshot_at: expect.any(Number) });
    expect(query.mock.calls.filter(([sql]) => /SELECT params_json, input_json FROM flow_runs/.test(sql))).toHaveLength(1);
    expect(JSON.stringify(read())).not.toMatch(/forged|http-secret|do-not-log|runtime/);
  });

  it('does not invalidate a cached baseline poll when a pending card is inserted or reused', async () => {
    const { base, post, repo, read } = await fixture();
    const find = vi.spyOn(repo, 'findResolvedCardWeb');
    const poll = async () => {
      const response = await fetch(`${base}/internal/approval-cards/resolved?botId=bot`);
      expect(response.status).toBe(200);
      expect(await response.json()).toEqual({ success: true, data: [] });
    };
    await poll();
    expect((await post(valid)).status).toBe(201);
    await poll();
    expect((await post(valid)).status).toBe(200);
    await poll();
    expect(read()).toMatchObject([{ status: 'pending' }]);
    expect(find).toHaveBeenCalledTimes(1);
  });

  it('reuses a pending card without rereading source or changing any snapshots/recipients', async () => {
    const { raw, db, post, read } = await fixture();
    expect((await post(valid)).status).toBe(201);
    const original = read();
    raw.exec("UPDATE flow_runs SET params_json='{}',input_json='{}'");
    const query = vi.spyOn(SqliteDatabase.prototype, 'query'), exec = vi.spyOn(SqliteDatabase.prototype, 'exec');
    const response = await post({ ...valid, params_json: '"forged"' });
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ success: true, data: { id: 1, snapshot_capability: "approval-input-snapshot-v45" } });
    expect(read()).toEqual(original);
    expect(query.mock.calls.filter(([sql]) => sql.includes('FROM approval_cards'))).toHaveLength(1);
    expect(query.mock.calls.some(([sql]) => /SELECT params_json, input_json FROM flow_runs/.test(sql))).toBe(false);
    expect(exec).not.toHaveBeenCalled();
  });

  it('accepts the pre-snapshot engine nullable payload for creation and immutable retry', async () => {
    const { raw, db, post, read } = await fixture();
    // Shape sent by deployed pre-change ClawMind/taskguard callbacks, not the new helper.
    const oldPayload = { ...valid, workflow_title: null, approval_type: null, message: null,
      card_fields_json: null, approver_names: null, approval_policy: 'any', delivery_mode: 'card-web' };
    expect((await post(oldPayload)).status).toBe(201);
    const original = read();
    expect(original[0]).toMatchObject({ workflow_title: null, approval_type: null, message: null,
      card_fields_json: null, approver_names: '001,002', notification_ids: null, notification_names:null });
    raw.exec("UPDATE flow_runs SET params_json='{}',input_json='{}'");
    const query = vi.spyOn(SqliteDatabase.prototype, 'query'), exec = vi.spyOn(SqliteDatabase.prototype, 'exec');
    const retry = await post(oldPayload);
    expect(retry.status).toBe(200);
    expect(await retry.json()).toEqual({ success: true, data: { id: 1, snapshot_capability: "approval-input-snapshot-v45" } });
    expect(read()).toEqual(original);
    expect(query.mock.calls.filter(([sql]) => sql.includes('FROM approval_cards'))).toHaveLength(1);
    expect(query.mock.calls.some(([sql]) => /SELECT params_json, input_json FROM flow_runs/.test(sql))).toBe(false);
    expect(exec).not.toHaveBeenCalled();
  });

  it.each(['workflow_title', 'approval_type', 'message', 'card_fields_json', 'approver_names',
    'approval_policy', 'delivery_mode'])('normalizes legacy NULL %s without accepting wrong non-null types', async field => {
    const { post, read } = await fixture();
    for (const value of [false, 42, [], {}]) {
      expect((await post({ ...valid, [field]: value })).status).toBe(400);
    }
    expect(read()).toEqual([]);
    expect((await post({ ...valid, [field]: null })).status).toBe(201);
    expect(read()).toHaveLength(1);
  });

  it('preserves omitted recipients as unknown for old writers and keeps approver slots aligned', async () => {
    const { post, read } = await fixture();
    expect((await post({ ...valid, approver_ids: '001,,002,003', approver_names: 'Alice,ignored,,Chris' })).status).toBe(201);
    expect(read()[0]).toMatchObject({ approver_ids: '001,002,003', approver_names: 'Alice,002,Chris',
      notification_ids: null, notification_names: null });
  });

  it.each([
    { notification_ids: '' }, { notification_ids: ' , , ' }, { notification_ids: null },
    { notification_ids: ['900'] }, { notification_names: 'orphan' },
    { approver_ids: ', ,' }, { card_fields_json: '{bad' },
  ])('rejects malformed/explicit empty card-web recipient input: %s', async extra => {
    const { post, read } = await fixture();
    const response = await post({ ...valid, ...extra });
    expect(response.status).toBe(400);
    expect(read()).toEqual([]);
  });

  it('logs safe counts only and returns a safe failure on database errors', async () => {
    const { db, post, read } = await fixture();
    const consoleErrors = vi.spyOn(console, 'error').mockImplementation(() => {});
    passThroughTransaction(db);
    const error = Object.assign(new Error('hidden-source-input'), { sql: 'hidden-insert', sqlMessage: 'hidden-driver' });
    vi.spyOn(db, 'exec').mockRejectedValueOnce(error);
    const response = await post({ ...valid, message: 'hidden-message', workflow_title: 'hidden-title',
      card_fields_json: '[{"label":"hidden-label","value":"hidden-content"}]', params_json: 'hidden-forged' });
    expect(response.status).toBe(500);
    expect(await response.json()).toEqual({ success: false, error: 'Internal Server Error', message: 'Approval card creation failed' });
    expect(read()).toEqual([]);
    expect(apiLogBody).not.toHaveBeenCalled();
    expect(apiLog).toHaveBeenCalledWith('WRITE', '/approval-cards', { approverCount: 2, notificationCount: null });
    expect(JSON.stringify([vi.mocked(apiLog).mock.calls, consoleErrors.mock.calls])).not.toMatch(/hidden-|do-not-log|Alice|Bob|source-input|params_json/);
  });

  it('returns a failure on source-read errors, not a successful NULL snapshot', async () => {
    const { db, post, read } = await fixture();
    vi.spyOn(console, 'error').mockImplementation(() => {});
    passThroughTransaction(db);
    const query = db.query.bind(db);
    vi.spyOn(db, 'query').mockImplementation((sql, params) => sql.includes('SELECT params_json')
      ? Promise.reject(new Error('hidden-query-input')) : query(sql, params));
    const response = await post(valid);
    expect(response.status).toBe(500);
    expect(read()).toEqual([]);
    expect(JSON.stringify(await response.json())).not.toContain('hidden-query-input');
  });

  it('concurrent creation reconciles to one pending card', async () => {
    const { post, read } = await fixture();
    const [first, second] = await Promise.all([post(valid), post(valid)]);
    const statuses = [first.status, second.status].sort();
    expect(statuses).toEqual([200, 201]);
    for (const response of [first, second]) {
      expect(await response.json()).toEqual({ success: true, data: { id: 1, snapshot_capability: "approval-input-snapshot-v45" } });
    }
    expect(read()).toHaveLength(1);
  });

  it('advertises the capability when the transaction finds a pending card missed by the initial lookup', async () => {
    const { repo, post, read } = await fixture();
    expect((await post(valid)).status).toBe(201);
    const original = read();
    vi.spyOn(repo, 'findPendingForCreation').mockResolvedValueOnce(null);

    const response = await post(valid);

    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ success: true, data: { id: 1, snapshot_capability: "approval-input-snapshot-v45" } });
    expect(read()).toEqual(original);
  });

  it('keeps snapshots and recipients off unauthenticated reads and the resolved poller', async () => {
    const { raw, base, post } = await fixture();
    expect((await post({ ...valid, notification_ids: 'private-recipient' })).status).toBe(201);
    raw.exec("UPDATE approval_cards SET status='approved',resolved_at=123");
    for (const path of ['/approval/1', '/approval/by-flow/f', '/approval/1/status',
      '/internal/approval-cards/resolved', '/internal/approval-cards/resolved?botId=bot']) {
      const response = await fetch(base + path);
      expect(response.status).toBe(200);
      const body = await response.json();
      if (path.startsWith('/internal/')) expect(body).toMatchObject({ success: true, data: [{ id: 1 }] });
      expect(JSON.stringify(body)).not.toMatch(/params_json|input_json|input_snapshot_at|notification_ids|notification_names|notificationIds|notificationNames|private-recipient|source-input|PERCEPTION-123/);
    }
  });

  it('returns stored recipients only on authorized detail and run-list reads for the specific card', async () => {
    const { raw, base, post } = await fixture();
    expect((await post({ ...valid, notification_ids: '00900,901,902', notification_names: 'Nora,901,Zoe' })).status).toBe(201);
    expect((await post({ ...valid, node_id: 'other', approver_ids: '555', notification_ids: '888', notification_names: 'Other' })).status).toBe(201);
    // Retain positional pairing for historical CSV with missing ID/name slots.
    raw.exec("UPDATE approval_cards SET notification_ids='00900,,901,902', notification_names='Nora,ignore,,Zoe' WHERE id=1");
    const expected = { notificationIds: ['00900', '901', '902'], notificationNames: ['Nora', '', 'Zoe'] };
    for (const viewer of ['001', '900']) {
      const headers = { cookie: `test-session=${viewer}` };
      const response = await fetch(`${base}/approval/1`, { headers });
      expect(response.status).toBe(200);
      expect(response.headers.get('cache-control')).toBe('no-store');
      const detail = await response.json();
      expect(detail).toMatchObject({ ...expected, approverIds: ['001', '002'] });
      expect(JSON.stringify(detail)).not.toMatch(/params_json|input_json|input_snapshot_at|notification_ids|notification_names|source-input|PERCEPTION-123/);

      const listResponse = await fetch(`${base}/approval/by-flow/f`, { headers });
      expect(listResponse.status).toBe(200);
      expect(listResponse.headers.get('cache-control')).toBe('no-store');
      const { items } = await listResponse.json() as { items: Array<{ id: number }> };
      expect(items).toHaveLength(2);
      expect(items.find(item => item.id === 1)).toMatchObject(expected);
      expect(items.find(item => item.id === 2)).not.toHaveProperty('notificationIds');
      expect(items.find(item => item.id === 2)).not.toHaveProperty('notificationNames');
    }
    for (const headers of [
      {},
      { cookie: 'test-session=999' },
      { cookie: 'test-session=001', origin: 'https://untrusted.example' },
      { cookie: 'test-session=001', 'sec-fetch-site': 'same-site' },
    ] as HeadersInit[]) {
      for (const path of ['1', 'by-flow/f']) {
        const response = await fetch(`${base}/approval/${path}?empId=001`, { headers });
        expect(response.status).toBe(200);
        expect(await response.text()).not.toMatch(/notificationIds|notificationNames|Nora|Other/);
      }
    }
    const headers = { cookie: 'test-session=900', origin: new URL(base).origin };
    const status = await fetch(`${base}/approval/1/status`, { headers });
    expect(status.status).toBe(200);
    expect(await status.text()).not.toMatch(/notificationIds|notificationNames|Nora/);
    const resolve = await fetch(`${base}/approval/1/resolve/session`, {
      method: 'POST', headers: { ...headers, 'content-type': 'application/json' }, body: JSON.stringify({ action: 'approve' }),
    });
    expect(resolve.status).toBe(403);
    expect(await resolve.text()).not.toMatch(/notificationIds|notificationNames|Nora/);
  });

  it.each([false, true])('keeps unknown targets null for historical cards (pre-recipient schema: %s)', async (legacySchema) => {
    const { raw, base } = await fixture({ legacySchema });
    raw.exec("INSERT INTO approval_cards (flow_id,node_id,workflow_id,approver_ids,created_at) VALUES ('f','n','wf','001',1)");
    const headers = { cookie: 'test-session=001' };
    const response = await fetch(`${base}/approval/1`, { headers });
    expect(response.status).toBe(200);
    expect(await response.json()).toMatchObject({ approverIds: ['001'], notificationIds: null, notificationNames: null });
    const list = await fetch(`${base}/approval/by-flow/f`, { headers });
    expect(list.status).toBe(200);
    expect(await list.json()).toMatchObject({ items: [{ id: 1, notificationIds: null, notificationNames: null }] });
    if (!legacySchema) {
      raw.exec("UPDATE approval_cards SET notification_ids='', notification_names='' WHERE id=1");
      expect(await (await fetch(`${base}/approval/1`, { headers })).json()).toMatchObject({ notificationIds: [], notificationNames: [] });
    }
    const action = await fetch(`${base}/approval/1/resolve/session`, {
      method: 'POST', headers: { ...headers, origin: new URL(base).origin, 'content-type': 'application/json' },
      body: JSON.stringify({ action: 'approve' }),
    });
    expect(action.status).toBe(200);
    expect(await action.json()).toMatchObject({ status: 'approved', approvedBy: ['001'] });
  });

  it('does not mistake other projection errors for an old recipient schema', async () => {
    const { db, base, post } = await fixture();
    expect((await post({ ...valid, notification_ids: '900' })).status).toBe(201);
    vi.spyOn(console, 'error').mockImplementation(() => {});
    const query = db.query.bind(db);
    const attempted = vi.spyOn(db, 'query').mockImplementation(async (sql, params) => {
      if (sql.includes('notification_ids')) throw new Error('no such column: notification_ids_unrelated');
      return query(sql, params);
    });
    const response = await fetch(`${base}/approval/1`, { headers: { cookie: 'test-session=001' } });
    expect(response.status).toBe(503);
    expect(attempted).toHaveBeenCalledTimes(1);
    expect(await response.text()).not.toContain('notification_ids_unrelated');
  });

  it('keeps recipient IDs visible when a partially migrated database lacks names', async () => {
    const { raw, base, post } = await fixture();
    expect((await post({ ...valid, notification_ids: '900', notification_names: 'Nora' })).status).toBe(201);
    raw.exec('ALTER TABLE approval_cards DROP COLUMN notification_names');
    const headers = { cookie: 'test-session=900' };
    const expected = { id: 1, notificationIds: ['900'], notificationNames: null };
    const detail = await fetch(`${base}/approval/1`, { headers });
    expect(detail.status).toBe(200);
    expect(await detail.json()).toMatchObject(expected);
    const list = await fetch(`${base}/approval/by-flow/f`, { headers });
    expect(list.status).toBe(200);
    expect(await list.json()).toMatchObject({ items: [expected] });
  });

  it.each(["Unknown column 'notification_ids' in 'field list'", "ER_BAD_FIELD_ERROR: Unknown column: 'notification_ids' in 'field list'"])(
    'serves the approval when the driver reports %s', async (message) => {
      const { db, base, post } = await fixture();
      expect((await post({ ...valid, notification_ids: '900' })).status).toBe(201);
      const query = db.query.bind(db);
      vi.spyOn(db, 'query').mockImplementation(async (sql, params) => {
        if (sql.includes('notification_ids')) throw new Error(message);
        return query(sql, params);
      });
      const headers = { cookie: 'test-session=001' };
      const expected = { id: 1, notificationIds: null, notificationNames: null };
      const detail = await fetch(`${base}/approval/1`, { headers });
      expect(detail.status).toBe(200);
      expect(await detail.json()).toMatchObject(expected);
      const list = await fetch(`${base}/approval/by-flow/f`, { headers });
      expect(list.status).toBe(200);
      expect(await list.json()).toMatchObject({ items: [expected] });
    },
  );

  it('uses the configured browser origin over HTTP ingress without trusting forwarding headers', async () => {
    const publicOrigin = 'https://clawweb.example';
    const { base, post } = await fixture({ publicBaseUrl: `${publicOrigin}/` });
    expect((await post({ ...valid, notification_ids: '900' })).status).toBe(201);
    for (const path of ['1', 'by-flow/f']) {
      const fetchAsApprover = (origin: string, forwardedHost: string) => fetch(`${base}/approval/${path}`, { headers: {
        cookie: 'test-session=001', origin, 'sec-fetch-site': 'same-origin',
        'x-forwarded-proto': 'https', 'x-forwarded-host': forwardedHost,
      } });
      const sameOrigin = await fetchAsApprover(publicOrigin, 'ignored.example');
      expect(sameOrigin.status).toBe(200);
      expect(await sameOrigin.text()).toContain('"notificationIds":["900"]');
      const spoofed = await fetchAsApprover('https://sibling.example', 'sibling.example');
      expect(spoofed.status).toBe(200);
      expect(await spoofed.text()).not.toContain('notificationIds');
    }
  });

  it('uses the same explicit origin allowlist as workbench reads, independent of the canonical URL', async () => {
    const trustedOrigins = ['https://primary.example', 'https://secondary.example'];
    const { base, post } = await fixture({ publicBaseUrl: 'https://canonical.example/path', trustedOrigins });
    expect((await post({ ...valid, notification_ids: '900' })).status).toBe(201);
    for (const path of ['1', 'by-flow/f']) {
      for (const [origin, fetchSite, allowed] of [
        [trustedOrigins[0], 'same-origin', true],
        [trustedOrigins[1], 'same-origin', true],
        ['https://canonical.example', 'same-origin', false],
        [trustedOrigins[1], 'same-site', false],
        [trustedOrigins[1], '', false],
        ['', 'same-origin', false],
      ] as const) {
        const response = await fetch(`${base}/approval/${path}`, { headers: {
          cookie: 'test-session=001', origin, 'sec-fetch-site': fetchSite,
        } });
        expect(response.status).toBe(200);
        const body = await response.text();
        if (allowed) expect(body).toContain('"notificationIds":["900"]');
        else expect(body).not.toContain('notificationIds');
      }
    }
  });
});

it.each([
  {initial:undefined,retry:'900'},
  {initial:'900',retry:'901'},
  {initial:'900',retry:undefined},
])('fails closed for pending recipient conflicts/unknown history without overwriting: %j', async ({initial,retry}) => {
  const {post,read} = await fixture();
  expect((await post({...valid,notification_ids:initial})).status).toBe(201);
  const original = read(), query = vi.spyOn(SqliteDatabase.prototype,'query'), exec = vi.spyOn(SqliteDatabase.prototype,'exec');
  const response = await post({...valid,notification_ids:retry,notification_names:retry?'changed-name':undefined});
  expect(response.status).toBe(409);
  expect(await response.json()).toMatchObject({success:false,code:'NOTIFICATION_RECIPIENTS_RECONCILE_REQUIRED',message:expect.stringContaining('reconciliation')});
  expect(read()).toEqual(original);
  expect(exec).not.toHaveBeenCalled();
  expect(query.mock.calls.filter(([sql]) => sql.includes('FROM approval_cards'))).toHaveLength(1);
    expect(query.mock.calls.some(([sql]) => /SELECT params_json, input_json FROM flow_runs/.test(sql))).toBe(false);
  expect(query.mock.calls.find(([sql]) => sql.includes('FROM approval_cards'))![0]).not.toMatch(/params_json|input_json/);
});

it.each(['api', 'direct'])('reuses exact ID/name pairs independent of order for a %s-created card', async writer => {
  const {raw,repo,post,read} = await fixture();
  const notificationIds = ['900','901','900'], notificationNames = ['Nora','Zoe','Nora'];
  if (writer === 'api') {
    expect((await post({...valid,notification_ids:notificationIds.join(','),notification_names:notificationNames.join(',')})).status).toBe(201);
  } else {
    await repo.create({flowId:'f',nodeId:'n',workflowId:'wf',approverIds:['001','002'],notificationIds,notificationNames});
  }
  const original = read();
  raw.exec('DELETE FROM flow_runs');
  const query = vi.spyOn(SqliteDatabase.prototype,'query'), exec = vi.spyOn(SqliteDatabase.prototype,'exec');
  const response = await post({...valid,notification_ids:'901,900,900',notification_names:'Zoe,Nora,Nora'});
  expect(response.status).toBe(200);
  expect(await response.json()).toEqual({success:true,data:{id:1,snapshot_capability:"approval-input-snapshot-v45"}});
  expect(read()).toEqual(original);
  expect(query.mock.calls.filter(([sql]) => sql.includes('FROM approval_cards'))).toHaveLength(1);
    expect(query.mock.calls.some(([sql]) => /SELECT params_json, input_json FROM flow_runs/.test(sql))).toBe(false);
  expect(query.mock.calls.find(([sql]) => sql.includes('FROM approval_cards'))![0]).not.toMatch(/params_json|input_json/);
  expect(exec).not.toHaveBeenCalled();
});

it('keeps a known empty non-card-web list distinct from unknown on retry', async () => {
  const {post,read} = await fixture();
  const body = {...valid,delivery_mode:'text',notification_ids:'',notification_names:''};
  expect((await post(body)).status).toBe(201);
  const original = read(), query = vi.spyOn(SqliteDatabase.prototype,'query'), exec = vi.spyOn(SqliteDatabase.prototype,'exec');
  expect((await post(body)).status).toBe(200);
  expect(read()).toEqual(original);
  expect(query.mock.calls.filter(([sql]) => sql.includes('FROM approval_cards'))).toHaveLength(1);
    expect(query.mock.calls.some(([sql]) => /SELECT params_json, input_json FROM flow_runs/.test(sql))).toBe(false);
  expect(exec).not.toHaveBeenCalled();
  expect((await post({...valid,delivery_mode:'text'})).status).toBe(409);
  expect(read()).toEqual(original);
});

const pairConflicts = [
  {label:'changed name',ids:'900,901',names:'Renamed,Zoe'},
  {label:'swapped names',ids:'900,901',names:'Zoe,Nora'},
  {label:'IDs reordered without names',ids:'901,900',names:'Nora,Zoe'},
  {label:'changed leading-zero storage ID',ids:'00900,901',names:'Nora,Zoe'},
  {label:'added duplicate pair',ids:'900,901,900',names:'Nora,Zoe,Nora'},
  {label:'duplicate ID with conflicting name',ids:'900,901,900',names:'Nora,Zoe,Other'},
  {label:'names omitted on retry',ids:'900,901',names:undefined},
];
for (const writer of ['api', 'direct']) {
  it.each(pairConflicts)(`rejects $label on pending retry of a ${writer}-created card`, async ({ids,names}) => {
    const {repo,post,read} = await fixture();
    if (writer === 'api') {
      expect((await post({...valid,notification_ids:'900,901',notification_names:'Nora,Zoe'})).status).toBe(201);
    } else {
      await repo.create({flowId:'f',nodeId:'n',workflowId:'wf',approverIds:['001','002'],notificationIds:['900','901'],notificationNames:['Nora','Zoe']});
    }
    const original = read(), query = vi.spyOn(SqliteDatabase.prototype,'query'), exec = vi.spyOn(SqliteDatabase.prototype,'exec');
    const response = await post({...valid,notification_ids:ids,notification_names:names});
    expect(response.status).toBe(409);
    expect(await response.json()).toMatchObject({success:false,code:'NOTIFICATION_RECIPIENTS_RECONCILE_REQUIRED',message:expect.stringContaining('reconciliation')});
    expect(read()).toEqual(original);
    expect(query.mock.calls.filter(([sql]) => sql.includes('FROM approval_cards'))).toHaveLength(1);
    expect(query.mock.calls.some(([sql]) => /SELECT params_json, input_json FROM flow_runs/.test(sql))).toBe(false);
    expect(query.mock.calls.find(([sql]) => sql.includes('FROM approval_cards'))![0]).not.toMatch(/params_json|input_json/);
    expect(exec).not.toHaveBeenCalled();
    expect(JSON.stringify(vi.mocked(apiLog).mock.calls)).not.toMatch(/Nora|Zoe|Renamed|Other/);
    expect(apiLogBody).not.toHaveBeenCalled();
  });
}

it.each([
  {ids:'900,901',names:null},
  {ids:'900,901',names:'Nora'},
  {ids:'900,901',names:'Nora,Zoe,Extra'},
  {ids:null,names:'orphan'},
])('requires reconciliation for incomplete stored ID/name pairs: %j', async ({ids,names}) => {
  const {raw,post,read} = await fixture();
  expect((await post({...valid,notification_ids:'900,901',notification_names:'Nora,Zoe'})).status).toBe(201);
  raw.prepare('UPDATE approval_cards SET notification_ids=?,notification_names=?').run(ids,names);
  const original = read(), query = vi.spyOn(SqliteDatabase.prototype,'query'), exec = vi.spyOn(SqliteDatabase.prototype,'exec');
  const response = await post({...valid,notification_ids:ids ?? undefined,notification_names:ids === null ? undefined : 'Nora,Zoe'});
  expect(response.status).toBe(409);
  expect(await response.json()).toMatchObject({success:false,code:'NOTIFICATION_RECIPIENTS_RECONCILE_REQUIRED'});
  expect(read()).toEqual(original);
  expect(query.mock.calls.filter(([sql]) => sql.includes('FROM approval_cards'))).toHaveLength(1);
    expect(query.mock.calls.some(([sql]) => /SELECT params_json, input_json FROM flow_runs/.test(sql))).toBe(false);
  expect(exec).not.toHaveBeenCalled();
});

it('keeps API and direct writers consistent for snapshot sanitizing, recipients and unknown omission', async () => {
  const {post,repo,read} = await fixture();
  expect((await post({...valid,approver_ids:'001,,002',approver_names:'Alice,ignored,',notification_ids:'900,,901',notification_names:'Nora,ignored,'})).status).toBe(201);
  await repo.create({flowId:'f',nodeId:'direct',workflowId:'wf',approverIds:['001','','002'],approverNames:['Alice','ignored',''],notificationIds:['900','','901'],notificationNames:['Nora','ignored','']});
  const [api,direct] = read();
  for (const field of ['approver_ids','approver_names','params_json','input_json','notification_ids','notification_names']) expect(direct[field]).toEqual(api[field]);
  expect(api.input_snapshot_at).toEqual(expect.any(Number));
  expect(direct.input_snapshot_at).toEqual(expect.any(Number));
  expect((await post({...valid,node_id:'legacy-api'})).status).toBe(201);
  await repo.create({flowId:'f',nodeId:'legacy-direct',workflowId:'wf',approverIds:['001','002']});
  for (const row of read().slice(2)) expect(row).toMatchObject({notification_ids:null,notification_names:null});
});

it('captures >64KiB input without live updates and records missing source as NULL', async () => {
  const {raw,post,read} = await fixture();
  const source = JSON.stringify({text:'x'.repeat(70_000),secret:'hidden-secret'});
  raw.prepare('UPDATE flow_runs SET params_json=?,input_json=?').run(source,'{"nested":{"_clawmind_state":{"hidden":"runtime"},"keep":true}}');
  expect((await post(valid)).status).toBe(201);
  const saved = read()[0];
  expect(saved).toMatchObject({params_json:JSON.stringify({text:'x'.repeat(70_000),secret:'[REDACTED]'}),input_json:'{"nested":{"keep":true}}',input_snapshot_at:expect.any(Number)});
  raw.exec("UPDATE flow_runs SET params_json='{}',input_json='{}'");
  expect(read()[0]).toEqual(saved);
  expect((await post({...valid,node_id:'new'})).status).toBe(201);
  expect(read()[1]).toMatchObject({params_json:'{}',input_json:'{}'});
  raw.exec('DELETE FROM flow_runs');
  expect((await post({...valid,node_id:'missing'})).status).toBe(201);
  expect(read()[2]).toMatchObject({params_json:null,input_json:null,input_snapshot_at:null});
});

it('does not reflect SQL diagnostics from polling or marking processed', async () => {
  const {db,base} = await fixture();
  const error = Object.assign(new Error('hidden-sql-with-input'),{sql:'secret interpolated SQL'});
  vi.spyOn(db,'query').mockRejectedValue(error);
  const resolved = await fetch(`${base}/internal/approval-cards/resolved`);
  expect(resolved.status).toBe(500);
  expect(await resolved.text()).not.toMatch(/hidden-sql|interpolated/);
  vi.spyOn(db,'exec').mockRejectedValue(error);
  const processed = await fetch(`${base}/internal/approval-cards/1/processed`,{method:'POST'});
  expect(processed.status).toBe(500);
  expect(await processed.text()).not.toMatch(/hidden-sql|interpolated/);
});

it.each(['pending-read','source-read','insert'])('does not log or respond with driver diagnostics on %s failure', async operation => {
  const {db,post,read} = await fixture();
  const consoleErrors = vi.spyOn(console,'error').mockImplementation(()=>{});
  passThroughTransaction(db);
  const failure = Object.assign(new Error('private-message Alice Nora'),{
    sql:'INSERT INTO approval_cards VALUES (\'{"private":"business-json"}\',\'Alice\',\'Nora\')',
    sqlMessage:'private-sqlMessage',stack:'private-stack',code:'private-code',
  });
  const query = db.query.bind(db);
  if (operation==='insert') vi.spyOn(db,'exec').mockRejectedValueOnce(failure);
  else vi.spyOn(db,'query').mockImplementation((sql,params)=>
    (operation==='source-read'?sql.startsWith('SELECT params_json'):sql.includes("status = 'pending'"))?Promise.reject(failure):query(sql,params));
  const response = await post({...valid,notification_ids:'900',notification_names:'Nora',message:'private-body',params_json:'private-forged'});
  expect(response.status).toBe(500);
  expect(read()).toEqual([]);
  const text = JSON.stringify([await response.json(),consoleErrors.mock.calls,vi.mocked(apiLog).mock.calls]);
  expect(text).not.toMatch(/private-|Alice|Nora|business-json|INSERT|sqlMessage|stack/);
  expect(apiLogBody).not.toHaveBeenCalled();
});
