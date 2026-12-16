// @vitest-environment node
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { generateKeyPairSync, randomUUID, sign, type KeyObject } from 'node:crypto';
import { once } from 'node:events';
import type { Server } from 'node:http';
import Database from 'better-sqlite3';
import express from 'express';
import { SqliteDatabase, runMigrations, type IDatabase } from '@avernet/clawweb-shared/server/db';
import { APPROVAL_READY_POLLING_KEY } from '@avernet/workflow/server/config/approval-ready-polling';
import { ApprovalCardRepository } from '@avernet/workflow/server/repositories/approval-card-repository';
import { AdminUserRepository } from '@avernet/clawweb-shared/server/repositories/admin-user-repository';
import { invalidateResolvedCache } from '@avernet/workflow/server/routes/internal/approval-cards';
import type { ClawWebLifecycle } from '../bootstrap.js';

const state = vi.hoisted(() => ({ db: null as IDatabase | null, publicKeyB64: '' }));
vi.mock('@avernet/clawweb-shared/server/db', async original => ({
  ...await original<typeof import('@avernet/clawweb-shared/server/db')>(),
  initDatabase: async () => ({ db: state.db }), closeDatabase: vi.fn(),
  resolveSignatureConfig: () => ({ publicKeyB64: state.publicKeyB64 }),
}));
// Only unrelated providers and DB acquisition are replaced. The production
// bootstrap, engine authentication, approval routers, cache and SQL are real.
vi.mock('@avernet/clawevolve', async () => {
  const { Router } = await import('express');
  return { createClawevolveModule: () => ({ start: async () => {}, stop: async () => {}, publicRouter: Router(), benchRouter: Router() }) };
});
vi.mock('@avernet/clawinsight', async () => {
  const { Router } = await import('express');
  return { createInsightRuntime: () => ({ service: {} }), createInsightManagementRuntime: () => ({ router: Router() }), createInsightRouter: () => Router(), createSessionRecoveryRouter: () => Router() };
});
vi.mock('../repair-ais-execution.js', () => ({ resolveRepairAisConfiguration: async () => null }));
import { createClawWebBootstrap } from '../public-bootstrap.js';

const keys = generateKeyPairSync('ed25519');
const forgedKeys = generateKeyPairSync('ed25519');
const publicKeyB64 = keys.publicKey.export({ type: 'spki', format: 'der' }).toString('base64');
const wrongAlgorithmKey = generateKeyPairSync('ec', { namedCurve: 'prime256v1' })
  .publicKey.export({ type: 'spki', format: 'der' }).toString('base64');
const createBody = { flow_id: 'new-flow', node_id: 'review', workflow_id: 'workflow', approver_ids: 'reviewer' };
const consumedBody = { consumed: true };
const queries = ['?botId=bot-a', '?botId=bot-b', ''];
const initialIds = [[2, 1], [3, 1], [3, 2, 1]];
let raw: Database.Database;
let lifecycle: ClawWebLifecycle | void;
let server: Server;
let base: string;

function signed(body?: unknown, timestamp = String(Date.now()), privateKey: KeyObject = keys.privateKey) {
  return { 'X-Timestamp': timestamp, 'X-Signature': sign(null,
    Buffer.from(`${timestamp}.${body === undefined ? '' : JSON.stringify(body)}`), privateKey).toString('base64') };
}
async function start(environment: 'dev' | 'pre' | 'prod', key = publicKeyB64, options?: Parameters<typeof createClawWebBootstrap>[0]) {
  state.publicKeyB64 = key;
  vi.stubEnv('CLAWWEB_PUBLIC_BASE_URL', environment === 'dev' ? 'http://localhost:3001' : 'https://clawweb.alipay.com');
  lifecycle = await createClawWebBootstrap(options).start({ environment, profile: 'public',
    config: { auth: { admins: ['fixture-admin'] } }, configSources: [] });
  if (!server.listening) await once(server, 'listening');
  base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
}
async function stop() {
  await lifecycle?.stop?.(); lifecycle = undefined;
}
function request(path: string, method = 'GET', body?: unknown, headers: Record<string, string> = signed(body)) {
  return fetch(base + '/api/approval-cards' + path, { method,
    headers: { ...(body === undefined ? {} : { 'Content-Type': 'application/json' }), ...headers },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }) });
}
async function pollIds(query = '', headers = signed()) {
  const response = await request('/resolved' + query, 'GET', undefined, headers);
  expect(response.status).toBe(200);
  const body = await response.json(); expect(body.success).toBe(true);
  return body.data.map((row: { id: number }) => row.id);
}
async function primeCaches() {
  for (const [index, query] of queries.entries()) expect(await pollIds(query)).toEqual(initialIds[index]);
}
function history() {
  return raw.prepare('SELECT * FROM approval_cards ORDER BY id').all();
}
const invalidKinds = ['anonymous', 'spoofed-identity', 'missing-signature', 'malformed-signature',
  'malformed-timestamp', 'forged', 'expired', 'future', 'tampered-body'] as const;
function invalidHeaders(kind: typeof invalidKinds[number], body?: unknown): Record<string, string> {
  switch (kind) {
    case 'anonymous': return {};
    case 'spoofed-identity': return { 'X-User-Id': 'fixture-admin', cookie: 'staff_id=fixture-admin',
      'X-Forwarded-For': '127.0.0.1', 'X-ClawWeb-Dev-Mode': '1' };
    case 'missing-signature': return { 'X-Timestamp': String(Date.now()) };
    case 'malformed-signature': return { ...signed(body), 'X-Signature': 'not-base64!' };
    case 'malformed-timestamp': return { ...signed(body), 'X-Timestamp': '1e12' };
    case 'forged': return signed(body, String(Date.now()), forgedKeys.privateKey);
    case 'expired': return signed(body, String(Date.now() - 600_000));
    case 'future': return signed(body, String(Date.now() + 600_000));
    case 'tampered-body': return signed({ notTheActualPayload: true });
  }
}

beforeEach(async () => {
  invalidateResolvedCache();
  raw = new Database(':memory:'); state.db = new SqliteDatabase(raw);
  await runMigrations(state.db, 'sqlite');
  raw.exec(`INSERT INTO flow_runs (flow_id,workflow_id,status,started_at,origin_bot_id) VALUES
    ('flow-legacy','workflow','waiting',1,NULL),
    ('flow-a','workflow','waiting',1,'bot-a:owner'),
    ('flow-b','workflow','blocked',1,'bot-b:owner'),
    ('flow-pending','workflow','waiting',1,'bot-a:owner');
    INSERT INTO approval_cards (id,flow_id,node_id,workflow_id,approver_ids,status,delivery_mode,
      created_at,resolved_at,approved_by,rejected_by) VALUES
    (1,'flow-legacy','review','workflow','reviewer','approved','card-web',1,10,'reviewer',''),
    (2,'flow-a','review','workflow','reviewer','approved','card-web',1,20,'reviewer',''),
    (3,'flow-b','review','workflow','reviewer','rejected','card-web',1,30,'','reviewer'),
    (4,'flow-pending','review','workflow','reviewer','pending','card-web',1,NULL,'','');`);
  vi.stubEnv('PORT', '0');
  const listen = express.application.listen;
  vi.spyOn(express.application, 'listen').mockImplementation(function (...args: Parameters<typeof listen>) {
    server = listen.apply(this, args); return server;
  });
});
afterEach(async () => {
  await stop();
  invalidateResolvedCache();
  await state.db?.close(); state.db = null;
  vi.restoreAllMocks(); vi.unstubAllEnvs();
});

it('never serves a legacy result on cold start while reading a persisted ON switch', async () => {
  vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
  try {
    raw.prepare('INSERT INTO cm_app_config (config_key, config_yaml) VALUES (?, ?)').run(APPROVAL_READY_POLLING_KEY, 'true');
    const db = state.db!;
    const query = db.query.bind(db);
    let unavailable = true;
    vi.spyOn(db, 'query').mockImplementation((sql, params) => {
      if (unavailable && sql.includes('FROM cm_app_config') && params?.includes(APPROVAL_READY_POLLING_KEY)) {
        return Promise.reject(new Error('configuration read unavailable'));
      }
      return query(sql, params);
    });
    const legacy = vi.spyOn(ApprovalCardRepository.prototype, 'findResolvedCardWeb');
    const ready = vi.spyOn(ApprovalCardRepository.prototype, 'createReadyPoller');
    await start('prod');
    for (const path of queries) {
      const response = await request(`/resolved${path}`);
      expect(response.status).toBe(503);
      expect(response.headers.get('Retry-After')).toBe('2');
      expect(await response.json()).toMatchObject({ success: false });
    }
    expect(legacy).not.toHaveBeenCalled();
    expect(ready).not.toHaveBeenCalled();
    unavailable = false;
    await vi.advanceTimersByTimeAsync(10_000);
    expect(await pollIds()).toEqual([]); // The switch is now known and the index is empty.
    expect(ready).toHaveBeenCalledExactlyOnceWith('ready');
    expect(legacy).not.toHaveBeenCalled();
  } finally { await stop(); vi.useRealTimers(); }
});

it('hot-switches all signed polls from cm_app_config without a per-request config read or legacy fallback', async () => {
  vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
  try {
    vi.stubEnv('CLAWWEB_APPROVAL_READY_MODE', 'ready'); // ignored even when there is no row
    vi.stubEnv('CLAWWEB_APPROVAL_READY_BOTS', 'all');
    vi.stubEnv('CLAWWEB_APPROVAL_READY_GLOBAL', '1');
    const query = vi.spyOn(state.db!, 'query');
    const configReads = () => query.mock.calls.filter(([sql, params]) =>
      sql.includes('FROM cm_app_config') && params?.includes(APPROVAL_READY_POLLING_KEY)).length;
    const legacy = vi.spyOn(ApprovalCardRepository.prototype, 'findResolvedCardWeb');
    const readers = vi.spyOn(ApprovalCardRepository.prototype, 'createReadyPoller');
    const tick = () => vi.advanceTimersByTimeAsync(10_000);
    await start('prod');
    const botA = '?botId=bot-a';
    for (let i = 0; i < 12; ++i) expect(await pollIds(botA)).toEqual([2, 1]);
    expect(legacy).toHaveBeenCalledTimes(1);
    expect(readers).not.toHaveBeenCalled();
    expect(configReads()).toBe(1);

    const writeBoolean = raw.prepare('UPDATE cm_app_config SET config_yaml=?, enabled=? WHERE config_key=?');
    raw.prepare('INSERT INTO cm_app_config(config_key,config_yaml) VALUES (?,?)')
      .run(APPROVAL_READY_POLLING_KEY, 'mode: ready\nbots: all\nglobal: true');
    await tick();
    expect(await pollIds(botA)).toEqual([2, 1]);
    expect(readers).not.toHaveBeenCalled(); // not a boolean, regardless of provisional scope
    writeBoolean.run('true', 0, APPROVAL_READY_POLLING_KEY);
    await tick();
    expect(await pollIds(botA)).toEqual([2, 1]);
    expect(readers).not.toHaveBeenCalled(); // disabled row still gates a true scalar

    writeBoolean.run('true', 1, APPROVAL_READY_POLLING_KEY);
    await tick();
    raw.exec(`UPDATE approval_cards SET processed_at=1 WHERE id=1;
      INSERT INTO approval_ready_index (card_id, origin_bot_id, resolved_at) VALUES (3, 'bot-b:owner', 30);`);
    expect(await pollIds(botA)).toEqual([]); // Neither the cached result nor the unindexed card is delivered.
    expect(await pollIds('?botId=bot-b')).toEqual([3]);
    expect(await pollIds()).toEqual([3]);
    raw.exec('DROP TABLE approval_ready_index');
    for (let i = 0; i < 4; ++i) {
      for (const query of queries) {
        const response = await request('/resolved' + query);
        expect(response.status).toBe(503);
        expect(response.headers.get('retry-after')).not.toBeNull();
        expect(await response.json()).toMatchObject({ success: false });
      }
    }
    expect(readers.mock.calls).toEqual([['ready']]);
    expect(legacy).toHaveBeenCalledTimes(1);
    expect(configReads()).toBe(4);

    writeBoolean.run('false', 1, APPROVAL_READY_POLLING_KEY);
    await tick();
    expect(await pollIds(botA)).toEqual([2]); // no pre-switch legacy payload
    expect(await pollIds('?botId=bot-b')).toEqual([3]);
    expect(legacy).toHaveBeenCalledTimes(3);
    // Even a router with no requests during an entire ON epoch must forget its old OFF cache.
    writeBoolean.run('true', 1, APPROVAL_READY_POLLING_KEY);
    await tick();
    raw.exec('UPDATE approval_cards SET processed_at=1 WHERE id=2');
    writeBoolean.run('true', 0, APPROVAL_READY_POLLING_KEY);
    await tick(); expect(await pollIds(botA)).toEqual([]);
    expect(legacy).toHaveBeenCalledTimes(4);
    await stop(); await tick(); expect(configReads()).toBe(7);
  } finally { await stop(); vi.useRealTimers(); }
});

it.each(invalidKinds)('rejects %s production engine reads/writes before ACK persistence or cache invalidation', async kind => {
  await start('prod');
  const find = vi.spyOn(ApprovalCardRepository.prototype, 'findResolvedCardWeb');
  const ack = vi.spyOn(ApprovalCardRepository.prototype, 'markProcessed');
  const create = vi.spyOn(ApprovalCardRepository.prototype, 'create');
  await primeCaches();
  const before = history();
  for (const [path, method, body] of [['/2/processed', 'POST', consumedBody], ['/resolved?botId=bot-a', 'GET', undefined],
    ['/', 'POST', createBody]] as const) {
    const response = await request(path, method, body, invalidHeaders(kind, body));
    expect(response.status).toBe(401);
    expect(response.headers.get('cache-control')).toBe('private, no-store');
    expect(await response.json()).toMatchObject({ success: false, error: 'Unauthorized' });
    expect(history()).toEqual(before);
    await primeCaches();
    expect(find).toHaveBeenCalledTimes(3);
  }
  expect(ack).not.toHaveBeenCalled(); expect(create).not.toHaveBeenCalled();
});

it.each([['missing', ''], ['invalid', 'not-an-ed25519-key'], ['wrong algorithm', wrongAlgorithmKey]])(
  'fails closed with %s production key configuration without reading or sharing caches across mounts', async (_kind, key) => {
    await start('prod');
    const find = vi.spyOn(ApprovalCardRepository.prototype, 'findResolvedCardWeb');
    const ack = vi.spyOn(ApprovalCardRepository.prototype, 'markProcessed');
    const create = vi.spyOn(ApprovalCardRepository.prototype, 'create');
    await primeCaches();
    expect(find).toHaveBeenCalledTimes(queries.length);
    await stop();
    await start('prod', key);
    const before = history();
    for (const [path, method, body] of [['/2/processed', 'POST', consumedBody], ['/resolved?botId=bot-a', 'GET', undefined],
      ['/', 'POST', createBody]] as const) {
      const response = await request(path, method, body);
      expect(response.status).toBe(503);
      expect(await response.json()).toMatchObject({ success: false, error: 'Service Unavailable' });
      expect(history()).toEqual(before);
      expect(find).toHaveBeenCalledTimes(queries.length); // denied requests never reached the repository
    }
    expect(ack).not.toHaveBeenCalled(); expect(create).not.toHaveBeenCalled();
    await stop();
    await start('prod');
    await primeCaches();
    expect(find).toHaveBeenCalledTimes(2 * queries.length); // a fresh mount, not the old cache
  },
);

it.each([
  { name: 'bodyless', body: undefined },
  { name: 'empty object', body: {} },
  { name: 'object without consumed', body: { legacy: true } },
])('accepts a signed legacy $name ACK without consuming a waiting card or invalidating caches', async ({ body }) => {
  await start('prod');
  const find = vi.spyOn(ApprovalCardRepository.prototype, 'findResolvedCardWeb');
  const ack = vi.spyOn(ApprovalCardRepository.prototype, 'markProcessed');
  await primeCaches();
  const before = history();
  const response = await request('/2/processed', 'POST', body);
  expect(response.status).toBe(200); expect(await response.json()).toEqual({ success: true });
  expect(ack).toHaveBeenCalledWith(2, false);
  expect(history()).toEqual(before);
  expect((await new ApprovalCardRepository(state.db!).findById(2))?.processed_at).toBeNull();
  await primeCaches();
  expect(find).toHaveBeenCalledTimes(3);
  // An uncached read must retain the card too, not only the pre-ACK cache.
  invalidateResolvedCache();
  await primeCaches();
  expect(find).toHaveBeenCalledTimes(6);
});

it('rejects a legacy-body signature reused for a consumed-v1 ACK without persistence or cache invalidation', async () => {
  await start('prod');
  const find = vi.spyOn(ApprovalCardRepository.prototype, 'findResolvedCardWeb');
  const ack = vi.spyOn(ApprovalCardRepository.prototype, 'markProcessed');
  await primeCaches();
  const before = history();
  const response = await request('/2/processed', 'POST', consumedBody, signed({}));
  expect(response.status).toBe(401);
  expect(response.headers.get('cache-control')).toBe('private, no-store');
  expect(await response.json()).toMatchObject({ success: false, error: 'Unauthorized' });
  expect(ack).not.toHaveBeenCalled(); expect(history()).toEqual(before);
  await primeCaches();
  expect(find).toHaveBeenCalledTimes(3);
});

it.each([
  { name: 'null body', body: null },
  { name: 'array body', body: [] },
  { name: 'boolean body', body: true },
  { name: 'number body', body: 1 },
  { name: 'string body', body: 'consumed' },
  { name: 'false consumed', body: { consumed: false } },
  { name: 'null consumed', body: { consumed: null } },
  { name: 'numeric consumed', body: { consumed: 1 } },
  { name: 'string consumed', body: { consumed: 'true' } },
  { name: 'object consumed', body: { consumed: {} } },
  { name: 'array consumed', body: { consumed: [] } },
])('rejects a signed malformed $name ACK without persistence or cache invalidation', async ({ body }) => {
  await start('prod');
  const find = vi.spyOn(ApprovalCardRepository.prototype, 'findResolvedCardWeb');
  const ack = vi.spyOn(ApprovalCardRepository.prototype, 'markProcessed');
  await primeCaches();
  const before = history();
  const response = await request('/2/processed', 'POST', body);
  expect(response.status).toBe(400);
  // Strict JSON parsing may reject scalar/null bodies before the engine guard.
  expect(ack).not.toHaveBeenCalled(); expect(history()).toEqual(before);
  await primeCaches();
  expect(find).toHaveBeenCalledTimes(3);
});

it.each([['approved', 2], ['rejected', 3]] as const)(
  'permits signed GET and durable %s ACK while preserving Bot isolation and the first timestamp', async (_status, id) => {
    await start('prod');
    const find = vi.spyOn(ApprovalCardRepository.prototype, 'findResolvedCardWeb');
    await primeCaches();
    const before = history();
    const now = Date.now(); const clock = vi.spyOn(Date, 'now').mockReturnValue(now);
    const response = await request(`/${id}/processed`, 'POST', consumedBody);
    expect(response.status).toBe(200); expect(await response.json()).toEqual({ success: true });
    const card = await new ApprovalCardRepository(state.db!).findById(id);
    expect(card).toMatchObject({ id, processed_at: Math.floor(now / 1000) });
    const { processed_at: _processed, gmt_modified: _modified, ...audit } = card! as typeof card & { gmt_modified: number };
    const original = before.find((row: { id: number }) => row.id === id) as Record<string, unknown>;
    const {
      processed_at: _oldProcessed, gmt_modified: _oldModified,
      params_json: _params, input_json: _input, input_snapshot_at: _inputAt,
      notification_ids: _notificationIds, notification_names: _notificationNames,
      ...oldAudit
    } = original;
    // The legacy reader intentionally omits immutable snapshot columns.
    expect(audit).toEqual(oldAudit);
    for (const [index, query] of queries.entries()) {
      expect(await pollIds(query)).toEqual(initialIds[index].filter(value => value !== id));
    }
    expect(find).toHaveBeenCalledTimes(6);
    clock.mockReturnValue(now + 1_000);
    const repeated = await request(`/${id}/processed`, 'POST', consumedBody);
    expect(repeated.status).toBe(200); expect(await repeated.json()).toEqual({ success: true });
    expect((await new ApprovalCardRepository(state.db!).findById(id))?.processed_at).toBe(Math.floor(now / 1000));
    for (const [index, query] of queries.entries()) {
      expect(await pollIds(query)).toEqual(initialIds[index].filter(value => value !== id));
    }
    expect(find).toHaveBeenCalledTimes(9);
    const consumedHistory = history();
    for (const legacyBody of [undefined, {}, { legacy: true }]) {
      const legacy = await request(`/${id}/processed`, 'POST', legacyBody);
      expect(legacy.status).toBe(200); expect(await legacy.json()).toEqual({ success: true });
      expect(history()).toEqual(consumedHistory);
      for (const [index, query] of queries.entries()) {
        expect(await pollIds(query)).toEqual(initialIds[index].filter(value => value !== id));
      }
      expect(find).toHaveBeenCalledTimes(9);
    }
  },
);

it('accepts signed JSON card creation only after verifying the actual payload', async () => {
  await start('prod');
  const before = history();
  const denied = await request('/', 'POST', createBody, signed({ ...createBody, flow_id: 'tampered' }));
  expect(denied.status).toBe(401); expect(history()).toEqual(before);
  const response = await request('/', 'POST', createBody);
  expect(response.status).toBe(201);
  const body = await response.json(); expect(body.success).toBe(true);
  expect(await new ApprovalCardRepository(state.db!).findById(body.data.id))
    .toMatchObject({ flow_id: 'new-flow', status: 'pending', processed_at: null });
});

it.each(['dev', 'prod'] as const)('keeps user-facing approval details and CSRF-before-auth semantics in %s', async environment => {
  await start(environment);
  const publicOrigin = environment === 'dev' ? 'http://localhost:3001' : 'https://clawweb.alipay.com';
  const detail = await fetch(base + '/api/approval/4');
  expect(detail.status).toBe(200); expect(await detail.json()).toMatchObject({ id: 4, status: 'pending' });
  const body = { action: 'approve' };
  const noOrigin = await fetch(base + '/api/approval/4/resolve/session', { method: 'POST',
    headers: { 'Content-Type': 'application/json', cookie: 'staff_id=stranger' }, body: JSON.stringify(body) });
  expect(noOrigin.status).toBe(403);
  const response = await fetch(base + '/api/approval/4/resolve/session', { method: 'POST',
    headers: { 'Content-Type': 'application/json', cookie: 'staff_id=stranger', Origin: publicOrigin,
      'Sec-Fetch-Site': 'same-origin' }, body: JSON.stringify(body) });
  // A dev session reaches the actor check; production still has no verified browser session.
  expect(response.status).toBe(environment === 'dev' ? 403 : 401);
  if (environment === 'prod') {
    const engine = await fetch(base + '/api/approval/4/resolve/session', { method: 'POST',
      headers: { 'Content-Type': 'application/json', cookie: 'staff_id=reviewer', Origin: publicOrigin,
        'Sec-Fetch-Site': 'same-origin', ...signed(body) }, body: JSON.stringify(body) });
    expect(engine.status).toBe(401);
  }
  expect(await new ApprovalCardRepository(state.db!).findById(4))
    .toMatchObject({ status: 'pending', processed_at: null });
});

it('mounts authenticated workbench routes before legacy approval endpoints and ignores spoofed identity headers', async () => {
  await start('dev');
  const publicOrigin = 'http://localhost:3001';
  const hasRole = vi.spyOn(AdminUserRepository.prototype, 'hasRole');
  const adminSearch = await fetch(base + '/api/approval/search?role=notifier', {
    headers: { cookie: 'staff_id=fixture-admin', Origin: publicOrigin, 'Sec-Fetch-Site': 'same-origin' },
  });
  expect(adminSearch.status).toBe(200);
  expect(await adminSearch.json()).toMatchObject({ role: 'notifier', items: [] });
  expect(hasRole).toHaveBeenLastCalledWith(['fixture-admin', 'fixture-admin'], 'admin');

  const spoofed = await fetch(base + '/api/approval/search?role=notifier', {
    headers: { cookie: 'staff_id=stranger', 'X-User-Id': 'fixture-admin', 'X-Is-Admin': 'true',
      Origin: publicOrigin, 'Sec-Fetch-Site': 'same-origin' },
  });
  expect(spoofed.status).toBe(200);
  expect(await spoofed.json()).toMatchObject({ role: 'notifier', items: [] });
  expect(hasRole).toHaveBeenLastCalledWith(['stranger', 'stranger'], 'admin');

  const workbenchDetail = await fetch(base + '/api/approval/workbench/4', {
    headers: { cookie: 'staff_id=reviewer', Origin: publicOrigin, 'Sec-Fetch-Site': 'same-origin' },
  });
  expect(workbenchDetail.status).toBe(200);
  const workbenchBody = await workbenchDetail.json();
  expect(workbenchBody).toMatchObject({ id: 4, canAct: true });
  expect(workbenchBody).not.toHaveProperty('params_json');

  raw.prepare('UPDATE approval_cards SET notification_ids = ?, notification_names = ? WHERE id = 4')
    .run('100,200', 'Notify One,');
  const legacyDetail = await fetch(base + '/api/approval/4', {
    headers: { cookie: 'staff_id=reviewer', Origin: publicOrigin, 'Sec-Fetch-Site': 'same-origin' },
  });
  expect(legacyDetail.status).toBe(200);
  const legacyBody = await legacyDetail.json();
  expect(legacyBody).toMatchObject({ notificationIds: ['100', '200'], notificationNames: ['Notify One', ''] });
  expect(legacyBody).not.toHaveProperty('params_json');
  expect(legacyBody).not.toHaveProperty('paramsJson');

  const legacyByFlow = await fetch(base + '/api/approval/by-flow/flow-pending?empId=reviewer', {
    headers: { cookie: 'staff_id=reviewer', Origin: publicOrigin, 'Sec-Fetch-Site': 'same-origin' },
  });
  expect(legacyByFlow.status).toBe(200);
  expect(await legacyByFlow.json()).toMatchObject({ items: [{ id: 4, isApprover: true, notificationIds: ['100', '200'] }] });
});

it('retains the existing unsigned dev socket-loopback policy only when no key is configured', async () => {
  await start('dev', '');
  expect(await pollIds('?botId=bot-a', {})).toEqual([2, 1]);
  const response = await request('/2/processed', 'POST', consumedBody, {});
  expect(response.status).toBe(200);
  expect((await new ApprovalCardRepository(state.db!).findById(2))?.processed_at).toEqual(expect.any(Number));
});

// Make card 4 genuinely eligible for deletion in this test's isolated database.
function orphanCard() {
  raw.prepare('DELETE FROM flow_runs WHERE flow_id = ?').run('flow-pending');
  return () => raw.prepare('SELECT id FROM approval_cards WHERE id = 4').get();
}
function todoPost(action: 'apply' | 'preview' | 'search' | 'poll-policy', headers: Record<string, string> = {}, extraBody = {}) {
  const selection = action === 'search' ? {} : { cardIds: [4] };
  return fetch(`${base}/api/approval/todo-admin/${action}`, { method: 'POST',
    headers: { 'Content-Type': 'application/json', origin: 'http://localhost:3001', 'Sec-Fetch-Site': 'same-origin', ...headers },
    body: JSON.stringify(action === 'poll-policy' ? extraBody : { mode: 'orphan', ...selection, ...(action === 'apply' && { confirmation: '删除' }), ...extraBody }),
  });
}

it('denies todo administration by default even when the dev display identity is an admin', async () => {
  await start('dev');
  const card = orphanCard();
  const me = await fetch(base + '/api/auth/me');
  expect(await me.json()).toMatchObject({ userId: 'dev_local', isAdmin: true });
  for (const action of ['search', 'preview', 'apply', 'poll-policy'] as const) {
    expect((await todoPost(action)).status).toBe(401);
  }
  for (const headers of [ { 'X-ClawWeb-Dev-Mode': '1' }, { cookie: 'staff_id=dev_local' },
    { 'X-User-Id': 'fixture-admin', cookie: 'staff_id=fixture-admin' } ] as Record<string, string>[]) {
    expect((await todoPost('apply', headers)).status).toBe(401);
  }
  expect((await todoPost('apply', {}, { userId: 'fixture-admin', isAdmin: true })).status).toBe(401);
  expect(card()).toEqual({ id: 4 });
});

it('shows the saved policy to a verified admin without advertising an absent public editor', async () => {
  await start('dev', publicKeyB64, { resolveVerifiedTodoAdminPrincipal: async () => ({ userId: 'verified-admin', isAdmin: true }) });
  expect(await (await todoPost('poll-policy')).json()).toEqual({ enabled: false, configUrl: null });
  raw.prepare('INSERT INTO cm_app_config (config_key, config_yaml) VALUES (?, ?)').run(APPROVAL_READY_POLLING_KEY, 'true');
  expect(await (await todoPost('poll-policy')).json()).toEqual({ enabled: true, configUrl: null });
});

it('deletes an eligible card only for the admin verified by the injected session resolver', async () => {
  const memberSession = randomUUID(), adminSession = randomUUID();
  const sessions = new Map([
    [memberSession, { userId: 'member', isAdmin: false }],
    [adminSession, { userId: 'verified-admin', isAdmin: true }],
  ]);
  await start('dev', publicKeyB64, { resolveVerifiedTodoAdminPrincipal: async request =>
    sessions.get(request.cookies.session) ?? null });
  const card = orphanCard();
  const apply = (session: string, headers = {}) => todoPost('apply', {
    cookie: `session=${session}; staff_id=fixture-admin`, 'X-User-Id': 'fixture-admin', ...headers,
  });
  expect((await apply('no-such-session')).status).toBe(401);
  expect((await apply(memberSession)).status).toBe(403);
  expect((await apply(adminSession, { origin: 'https://other.example' })).status).toBe(403);
  expect(card()).toEqual({ id: 4 });
  const applied = await apply(adminSession);
  expect(applied.status).toBe(200);
  expect(await applied.json()).toMatchObject({ results: [{ cardId: 4, outcome: 'applied' }] });
  expect(card()).toBeUndefined();
});
