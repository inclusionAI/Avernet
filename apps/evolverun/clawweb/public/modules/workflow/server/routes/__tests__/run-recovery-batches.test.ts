import { once } from 'node:events';
import type { AddressInfo } from 'node:net';
import express from 'express';
import { afterEach, expect, it, vi } from 'vitest';
import { createRunRecoveryBatchesRouter } from '../run-recovery-batches.js';
import { runRecoverySecurity } from '../run-recovery-security.js';
import { RecoveryBatchError } from '../../services/run-recovery-batch/types.js';

const ORIGIN = 'https://trusted.example.test';
const HEADERS = { Origin: ORIGIN, 'X-Run-Recovery-CSRF': '1', 'Content-Type': 'application/json', Authorization: 'Bearer admin-fixture' };
const close: (() => Promise<void>)[] = [];
afterEach(async () => { for (const done of close.splice(0)) await done(); });

async function fixture({ security = true } = {}) {
  const app = express();
  if (security) app.use(['/api/runs', '/api/workflows'], runRecoverySecurity([ORIGIN]));
  app.use(express.json());
  const service = {
    capabilities: vi.fn(async () => ({ allowed: true })),
    preview: vi.fn(async (_workflowId: string, _actorId: string, _body: unknown) => ({ previewId: 'test-id', expiresAt: 42, items: [] })),
    activate: vi.fn(), latest: vi.fn(async () => null), get: vi.fn(), stop: vi.fn(),
  };
  app.use('/api/workflows', createRunRecoveryBatchesRouter({ service, principal: async req => {
    const token = req.get('authorization');
    if (token === 'Bearer admin-fixture') return { actorId: 'admin-verified', isAdmin: true };
    if (token === 'Bearer viewer-fixture') return { actorId: 'viewer-verified' };
    return null;
  } }));
  const server = app.listen(0, '127.0.0.1');
  await once(server, 'listening');
  close.push(async () => { server.close(); await once(server, 'close'); });
  const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}/api/workflows/test-flow/run-recoveries`;
  const post = (path: string, headers: Record<string, string>, body: unknown = {}) => fetch(`${base}/${path}`, {
    method: 'POST', headers, body: JSON.stringify(body),
  });
  return { base, service, post };
}

it('only advertises the capability to a verified administrator', async () => {
  const f = await fixture();
  expect((await fetch(`${f.base}/capabilities`, { headers: { 'x-user-id': 'admin-verified', 'x-forwarded-user': 'admin-verified' } })).status).toBe(401);
  expect((await fetch(`${f.base}/capabilities`, { headers: { Authorization: 'Bearer viewer-fixture' } })).status).toBe(403);
  const authorized = await fetch(`${f.base}/capabilities`, { headers: HEADERS });
  expect(authorized.status).toBe(200);
  expect(await authorized.json()).toEqual({ allowed: true });
  expect(authorized.headers.get('cache-control')).toBe('no-store');
  expect(authorized.headers.get('access-control-allow-origin')).toBe(ORIGIN);
  expect(f.service.capabilities).toHaveBeenCalledTimes(1);
});

it('requires a trusted exact Origin, JSON, and CSRF header before touching the service', async () => {
  const f = await fixture();
  for (const patch of [{ Origin: '' }, { Origin: `${ORIGIN}.attacker.test` }, { 'X-Run-Recovery-CSRF': '' },
    { Origin: 'https://elsewhere.test', 'X-Forwarded-Host': 'elsewhere.test' }, { 'Content-Type': 'text/plain' }]) {
    expect((await f.post('preview', { ...HEADERS, ...patch })).status).toBe(403);
  }
  expect((await f.post('batches', HEADERS, { previewId: '00000000-0000-4000-8000-000000000000', mode: 'retry' })).status).toBe(400);
  expect(f.service.preview).not.toHaveBeenCalled(); expect(f.service.activate).not.toHaveBeenCalled();
  expect((await f.post('preview', HEADERS, { mode: 'retry' })).status).toBe(200);
  expect(f.service.preview).toHaveBeenCalledWith('test-flow', 'admin-verified', { mode: 'retry' });
});

it('handles credentialed preflight without wildcard headers or untrusted origins', async () => {
  const f = await fixture();
  const preflight = (origin: string, requested: string) => fetch(`${f.base}/preview`, { method: 'OPTIONS', headers: {
    Origin: origin, 'Access-Control-Request-Method': 'POST', 'Access-Control-Request-Headers': requested,
  } });
  const valid = await preflight(ORIGIN, 'Content-Type, X-Run-Recovery-CSRF');
  expect(valid.status).toBe(204);
  expect(valid.headers.get('access-control-allow-credentials')).toBe('true');
  expect((await preflight(ORIGIN, 'X-Admin-Override')).status).toBe(403);
  expect((await preflight('null', 'Content-Type')).status).toBe(403);
  expect(f.service.preview).not.toHaveBeenCalled();
});

it('fails closed if mounted without security and redacts unexpected failures', async () => {
  const unguarded = await fixture({ security: false });
  expect((await unguarded.post('preview', HEADERS)).status).toBe(503);
  expect(unguarded.service.preview).not.toHaveBeenCalled();
  const f = await fixture();
  f.service.preview.mockRejectedValueOnce(new Error('sensitive private adapter output'));
  const failed = await f.post('preview', HEADERS);
  expect(failed.status).toBe(503);
  expect(await failed.text()).not.toContain('sensitive private');
  f.service.preview.mockRejectedValueOnce(new RecoveryBatchError(413, 'RECOVERY_SCOPE_TOO_LARGE', '请缩短时间范围。'));
  const limited = await f.post('preview', HEADERS);
  expect(limited.status).toBe(413);
  expect(await limited.json()).toEqual({ code: 'RECOVERY_SCOPE_TOO_LARGE', message: '请缩短时间范围。' });
});
