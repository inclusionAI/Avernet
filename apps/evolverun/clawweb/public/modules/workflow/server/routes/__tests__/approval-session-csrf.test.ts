// @vitest-environment node
import Database from 'better-sqlite3';
import express from 'express';
import type { Server } from 'node:http';
import { afterEach, expect, it, vi } from 'vitest';
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db/sqlite-database';
import { migrations } from '@avernet/clawweb-shared/server/schema';
import { approvalInputSnapshotDdl } from '@avernet/clawweb-shared/server/schema-approval-input-snapshot';
import { approvalConsumptionColumnDdl, sqliteApprovalReadyDdl } from '@avernet/clawweb-shared/server/schema-approval-consumption';
import { ApprovalCardRepository } from '../../repositories/approval-card-repository.js';
import { createApprovalRouter } from '../approval.js';
import { createApprovalWorkbenchRouter } from '../approval-workbench.js';
import { createApprovalWorkbenchStore } from '../../repositories/approval-workbench-store.js';

const servers: Server[] = [], connections: SqliteDatabase[] = [];
afterEach(async () => {
  await Promise.all(servers.splice(0).map(server => new Promise<void>(resolve => server.close(() => resolve()))));
  vi.restoreAllMocks();
  await Promise.all(connections.splice(0).map(db => db.close()));
});
const publicOrigin = 'https://workbench.example';
async function fixture(guardedWorkbench = false) {
  const raw = new Database(':memory:'), db = new SqliteDatabase(raw); connections.push(db);
  for (const ddl of migrations.find(m => m.version === 15)!.sql) raw.exec(db.dialect.renderDdl(ddl));
  raw.exec(db.dialect.renderDdl(approvalConsumptionColumnDdl));
  raw.exec(sqliteApprovalReadyDdl);
  for (const ddl of approvalInputSnapshotDdl) raw.exec(db.dialect.renderDdl(ddl));
  raw.exec(`CREATE TABLE flow_runs (flow_id TEXT PRIMARY KEY, params_json TEXT, input_json TEXT, status TEXT, origin_bot_id TEXT, completed_at INTEGER);
    INSERT INTO flow_runs VALUES ('f',NULL,NULL,'running',NULL,NULL)`);
  const repo = new ApprovalCardRepository(db);
  const id = await repo.create({ flowId: 'f', nodeId: 'n', workflowId: 'wf',
    approverIds: ['reviewer', 'second'], approvalPolicy: 'all' });
  const identity = vi.fn(async (request: express.Request) => request.headers.cookie === 'session=reviewer'
    ? { ok: true as const, userId: 'reviewer' } : { ok: false as const, error: 'unauthenticated' });
  const exchange = vi.fn(async (code: string) => code === 'valid-code'
    ? { ok: true as const, userId: 'reviewer' } : { ok: false as const, error: 'invalid code' });
  const app = express(); app.use(express.json());
  const guardedPrincipal = vi.fn(async (request: express.Request) => request.headers.cookie === 'session=reviewer'
    ? { userId: 'reviewer', isAdmin: false } : null);
  // Match production ordering: the configured workbench mount precedes archive/legacy.
  if (guardedWorkbench) app.use('/api/approval', createApprovalWorkbenchRouter(createApprovalWorkbenchStore(db),
    guardedPrincipal, { publicBaseUrl: publicOrigin }));
  const legacyReached = vi.fn();
  app.use('/api/approval', (_req, _res, next) => { legacyReached(); next(); });
  app.use('/api/approval', createApprovalRouter(db, { resolveSessionIdentity: identity,
    dingTalk: { clientId: 'client', corpId: 'corp', exchangeAuthCode: exchange } }));
  const server = app.listen(0, '127.0.0.1'); servers.push(server);
  await new Promise<void>(resolve => server.once('listening', resolve));
  const origin = `http://127.0.0.1:${(server.address() as {port: number}).port}`;
  const read = () => raw.prepare('SELECT * FROM approval_cards WHERE id=?').get(id);
  const write = vi.spyOn(SqliteDatabase.prototype, 'exec'), transaction = vi.spyOn(db, 'transaction');
  const submit = (path: string, body: unknown, headers: Record<string, string> = {}, cardId = String(id)) => fetch(`${origin}/api/approval/${cardId}/${path}`, {
    method: 'POST', headers: { 'content-type': 'application/json', cookie: 'session=reviewer', ...headers },
    body: JSON.stringify(body),
  });
  return { origin, read, write, transaction, identity, exchange, submit, legacyReached, guardedPrincipal, raw, repo, trustProxy: app.get('trust proxy') };
}

it.each(['1000000000000000128', '1x', '0'])('rejects invalid decision key %s before writing either table', async id => {
  const { origin, submit, write } = await fixture();
  const response = await submit('resolve/session', { action: 'reject' }, { origin }, id);
  expect(response.status).toBe(400);
  expect(write).not.toHaveBeenCalled();
});

it.each(['approve', 'reject'])('rejects same-site cross-Origin %s at the actual UI session endpoint without any DB write', async action => {
  const { origin, read, write, identity, submit } = await fixture(); const before = read();
  const response = await submit('resolve/session', { action, comment: 'forged-vote' }, {
    origin: 'https://sibling.example', 'sec-fetch-site': 'same-site',
    'x-forwarded-host': 'sibling.example', 'x-forwarded-proto': 'https',
  });
  expect(response.status).toBe(403);
  expect(await response.json()).toMatchObject({ error: 'Forbidden' });
  expect(read()).toEqual(before); expect(write).not.toHaveBeenCalled(); expect(identity).not.toHaveBeenCalled();
  const allowed = await submit('resolve/session', { action, comment: 'intentional-vote' }, {
    origin, 'sec-fetch-site': 'same-origin',
  });
  expect(allowed.status).toBe(200);
  expect(read()).toMatchObject({ approved_by: action === 'approve' ? 'reviewer' : '',
    rejected_by: action === 'reject' ? 'reviewer' : '', status: action === 'approve' ? 'pending' : 'rejected', comment: 'intentional-vote' });
  expect(write).toHaveBeenCalledTimes(action === 'reject' ? 2 : 1);
  if (action === 'reject') expect(write.mock.calls[1][0]).toContain('INSERT INTO approval_ready_index');
});

it('fails closed on missing/null, different scheme/port/host Origin and non-same-origin Fetch-Site', async () => {
  const { origin, read, write, identity, submit } = await fixture(); const before = read();
  const blocked: Record<string, string>[] = [
    {}, { origin: 'null' }, { origin: origin.replace('http:', 'https:') },
    { origin: origin.replace(/:\d+$/, ':1') }, { origin: origin.replace('127.0.0.1', 'localhost') },
    { origin: `${origin}/` }, { origin: `${origin}, https://evil.example` },
    { origin, 'sec-fetch-site': 'same-site' }, { origin, 'sec-fetch-site': 'cross-site' }, { origin, 'sec-fetch-site': 'none' },
    { origin: 'https://evil.example', 'sec-fetch-site': 'same-origin' },
  ];
  for (const headers of blocked) {
    expect((await submit('resolve/session', { action: 'approve' }, headers)).status, JSON.stringify(headers)).toBe(403);
    expect(read()).toEqual(before);
  }
  expect(write).not.toHaveBeenCalled(); expect(identity).not.toHaveBeenCalled();
  // Older same-origin clients may omit Fetch Metadata, but must send their exact Origin.
  expect((await submit('resolve/session', { action: 'approve' }, { origin })).status).toBe(200);
  expect(read()).toMatchObject({ approved_by: 'reviewer', status: 'pending' });
});

it('still requires the verified session and real approver after a valid same-origin check', async () => {
  const { origin, read, write, submit } = await fixture(); const before = read();
  expect((await submit('resolve/session', { action: 'approve', empId: 'reviewer' }, { origin, cookie: 'session=stranger' })).status).toBe(401);
  expect(read()).toEqual(before); expect(write).not.toHaveBeenCalled();
});

it.each([{}, { origin: 'https://card.example', 'sec-fetch-site': 'cross-site' }])('does not apply cookie CSRF checks to the existing verified authCode action path: %s', async headers => {
  const { read, write, identity, exchange, submit } = await fixture(); const before = read();
  expect((await submit('resolve', { action: 'approve', empId: 'reviewer' }, headers)).status).toBe(401);
  expect((await submit('resolve', { action: 'approve', authCode: 'invalid' }, headers)).status).toBe(401);
  expect(read()).toEqual(before); expect(write).not.toHaveBeenCalled();
  expect((await submit('resolve', { action: 'approve', authCode: 'valid-code' }, headers)).status).toBe(200);
  expect(read()).toMatchObject({ approved_by: 'reviewer', status: 'pending' });
  expect(identity).not.toHaveBeenCalled(); expect(exchange).toHaveBeenCalledWith('valid-code');
});


it.each(['approve', 'reject'])('routes the actual UI %s through the configured HTTPS workbench guard over HTTP ingress with trust proxy false', async action => {
  const { origin, read, write, transaction, identity, submit, legacyReached, guardedPrincipal, trustProxy } = await fixture(true);
  expect(origin).toMatch(/^http:/); expect(trustProxy).toBe(false);
  const before = read();
  for (const fetchSite of ['same-site', 'same-origin']) {
    const denied = await submit('resolve/session', { action, comment: 'forged-vote' }, {
      origin: 'https://sibling.example', 'sec-fetch-site': fetchSite,
      'x-forwarded-proto': 'https', 'x-forwarded-host': 'sibling.example',
    });
    expect(denied.status).toBe(403);
    expect(read()).toEqual(before);
  }
  expect(write).not.toHaveBeenCalled(); expect(transaction).not.toHaveBeenCalled();
  expect(guardedPrincipal).not.toHaveBeenCalled(); expect(legacyReached).not.toHaveBeenCalled();
  // Public Origin is authoritative, independent of HTTP transport and untrusted proxy headers.
  const detail = { review: { decision: 'verified' } };
  const allowed = await submit('resolve/session', { action, comment: 'checked', detail }, {
    origin: publicOrigin, 'sec-fetch-site': 'same-origin',
    'x-forwarded-proto': 'http', 'x-forwarded-host': 'evil.example',
  });
  expect(allowed.status).toBe(200); expect(await allowed.json()).toMatchObject({ ok: true, action, comment: 'checked' });
  expect(read()).toMatchObject({ approved_by: action === 'approve' ? 'reviewer' : '',
    rejected_by: action === 'reject' ? 'reviewer' : '', status: action === 'approve' ? 'pending' : 'rejected',
    comment: JSON.stringify({ note: 'checked', detail }) });
  expect(transaction).toHaveBeenCalledTimes(1);
  expect(legacyReached).not.toHaveBeenCalled(); expect(identity).not.toHaveBeenCalled();
});

it.each(['cancelled', 'superseded', 'already-voted'])('does not fall through to the legacy session action for a %s card', async state => {
  const { read, submit, raw, repo, legacyReached, identity } = await fixture(true);
  const headers = { origin: publicOrigin, 'sec-fetch-site': 'same-origin' };
  if (state === 'cancelled') raw.exec("UPDATE flow_runs SET status='cancelled'");
  if (state === 'superseded') await repo.create({ flowId: 'f', nodeId: 'n', workflowId: 'wf', approverIds: ['reviewer'] });
  if (state === 'already-voted') expect((await submit('resolve/session', { action: 'approve' }, headers)).status).toBe(200);
  const before = read();
  expect((await submit('resolve/session', { action: 'reject' }, headers)).status).toBe(409);
  expect(read()).toEqual(before);
  expect(legacyReached).not.toHaveBeenCalled(); expect(identity).not.toHaveBeenCalled();
});

// Preserve the response shape at the pre-existing UI URL, not only persistence.
it.each([undefined, null, ''])('preserves session comment response compatibility for %s', async comment => {
  const { submit, read, legacyReached } = await fixture(true);
  const response = await submit('resolve/session', { action: 'approve', comment }, {
    origin: publicOrigin, 'sec-fetch-site': 'same-origin',
  });
  expect(response.status).toBe(200);
  expect(await response.json()).toMatchObject({ ok: true, action: 'approve', comment: comment ?? null });
  expect(read()).toMatchObject({ approved_by: 'reviewer', comment: comment ?? null });
  expect(legacyReached).not.toHaveBeenCalled();
});
