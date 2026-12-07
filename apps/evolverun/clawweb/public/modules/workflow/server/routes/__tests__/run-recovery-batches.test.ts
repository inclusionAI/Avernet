import { once } from 'node:events';
import type { AddressInfo } from 'node:net';
import express from 'express';
import { afterEach, expect, it, vi } from 'vitest';
import { createDirectRunRecoveryRouter, createRunRecoveryBatchesRouter, type RecoveryPrincipalResolver } from '../run-recovery-batches.js';
import { runRecoverySecurity } from '../run-recovery-security.js';
import { RecoveryBatchError, type RecoveryReadOnlyPreview } from '../../services/run-recovery-batch/types.js';

const ORIGIN = 'https://trusted.example.test';
const HEADERS = { Origin: ORIGIN, 'X-Run-Recovery-CSRF': '1', 'Content-Type': 'application/json', Authorization: 'Bearer admin-fixture' };
const ADMIN_GET = { Authorization: HEADERS.Authorization, 'Sec-Fetch-Site': 'same-origin' };
const SCOPE = { mode: 'retry', from: '2026-12-02T06:00:00.000Z', to: '2026-12-02T08:00:00.000Z', maxRounds: '1', intervalSeconds: '60' };
const QUERY = new URLSearchParams(SCOPE).toString();
const close: (() => Promise<void>)[] = [];
afterEach(async () => { for (const done of close.splice(0)) await done(); });

async function fixture({ security = true, origins = [ORIGIN], readOnly = false, direct = false, fresh = false } = {}) {
  const app = express();
  if (security) app.use(['/api/runs', '/api/workflows'], runRecoverySecurity(origins));
  app.use(express.json());
  const previewReadOnly = vi.fn(async (_workflow: string, _actor: string, _scope: unknown): Promise<RecoveryReadOnlyPreview> => ({
    previewOnly: true, items: [],
  }));
  const service = {
    capabilities: vi.fn(async () => readOnly ? { allowed: true, previewOnly: true as const } : { allowed: true }),
    preview: vi.fn(async (_workflowId: string, _actorId: string, _body: unknown) => ({ previewId: 'test-id', expiresAt: 42, items: [] })),
    activate: vi.fn(), latest: vi.fn(async () => null), get: vi.fn(), stop: vi.fn(),
    ...(readOnly ? { previewReadOnly } : {}),
  };
  const principal: RecoveryPrincipalResolver = async req => {
    const token = req.get('authorization');
    if (token === 'Bearer admin-fixture') return { actorId: 'admin-verified', isAdmin: true };
    if (token === 'Bearer viewer-fixture') return { actorId: 'viewer-verified' };
    return null;
  };
  const directService = {
    ...(fresh && { retryInNewSession: true as const }),
    preview: vi.fn(async () => ({ items: [], snapshot: {}, hasMore: false, continuation: null as string | null, expiresAt: 42 })),
    send: vi.fn(),
  };
  app.use('/api/workflows', direct
    ? createDirectRunRecoveryRouter({ principal, service: readOnly ? null : directService,
      previewOnlyReason: readOnly ? '仅预览' : null, previewReadOnly })
    : createRunRecoveryBatchesRouter({ service, principal }));
  const server = app.listen(0, '127.0.0.1');
  await once(server, 'listening');
  close.push(async () => { server.close(); await once(server, 'close'); });
  const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}/api/workflows/test-flow/run-recoveries`;
  const post = (path: string, headers: Record<string, string>, body: unknown = {}) => fetch(`${base}/${path}`, {
    method: 'POST', headers, body: JSON.stringify(body),
  });
  return { base, service, post, previewReadOnly, directService };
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
  const preview = await f.post('preview', HEADERS, { mode: 'retry' });
  expect(preview.status).toBe(200);
  expect(await preview.json()).toEqual({ previewId: 'test-id', expiresAt: 42, items: [] });
  expect(f.service.preview).toHaveBeenCalledWith('test-flow', 'admin-verified', { mode: 'retry' });
});

it('only registers GET preview for an opting-in service and does not require POST origins for same-origin reads', async () => {
  const legacy = await fixture();
  expect((await fetch(`${legacy.base}/preview?${QUERY}`, { headers: HEADERS })).status).toBe(404);
  expect(legacy.service.preview).not.toHaveBeenCalled();

  const f = await fixture({ readOnly: true, origins: [] });
  const capability = await fetch(`${f.base}/capabilities`, { headers: ADMIN_GET });
  expect(await capability.json()).toEqual({ allowed: true, previewOnly: true });
  const item = { flowId: 'run-1', completedAt: 42, nodeId: 'node-a', status: 'ready' as const, detail: null, round: 0, newFlowId: null };
  const adapterItem = { ...item, fingerprint: 'not-for-clients' };
  const adapterPreview = { previewOnly: true as const, previewId: 'not-for-clients', items: [adapterItem] };
  f.previewReadOnly.mockResolvedValueOnce(adapterPreview);
  const preview = await fetch(`${f.base}/preview?${QUERY}`, { headers: ADMIN_GET });
  expect(preview.status).toBe(200);
  expect(preview.headers.get('cache-control')).toBe('no-store');
  expect(preview.headers.has('access-control-allow-origin')).toBe(false);
  expect(await preview.json()).toEqual({ previewOnly: true, items: [item] });
  expect(f.previewReadOnly).toHaveBeenCalledExactlyOnceWith('test-flow', 'admin-verified', { ...SCOPE, maxRounds: 1, intervalSeconds: 60 });
  expect((await f.post('preview', HEADERS, { mode: 'retry' })).status).toBe(403);
  expect(f.service.preview).not.toHaveBeenCalled();
});

it('protects GET preview with the same verified administrator and origin checks', async () => {
  const f = await fixture({ readOnly: true, origins: [] });
  const url = `${f.base}/preview?${QUERY}`;
  expect((await fetch(url, { headers: { 'X-User-Id': 'admin-verified' } })).status).toBe(401);
  expect((await fetch(url, { headers: { ...ADMIN_GET, Authorization: 'Bearer viewer-fixture' } })).status).toBe(403);
  expect((await fetch(url, { headers: { ...ADMIN_GET, Origin: ORIGIN } })).status).toBe(403);
  expect((await fetch(url, { headers: { ...ADMIN_GET, 'Sec-Fetch-Site': 'cross-site' } })).status).toBe(403);
  expect(f.previewReadOnly).not.toHaveBeenCalled();
  const unguarded = await fixture({ readOnly: true, security: false });
  expect((await fetch(`${unguarded.base}/preview?${QUERY}`, { headers: ADMIN_GET })).status).toBe(503);
  expect(unguarded.previewReadOnly).not.toHaveBeenCalled();
});

it('rejects malformed GET scopes before calling the service and preserves safe domain errors', async () => {
  const f = await fixture({ readOnly: true });
  const withScope = (patch: Partial<typeof SCOPE>) => new URLSearchParams({ ...SCOPE, ...patch }).toString();
  for (const query of ['', `${QUERY}&mode=retry`, `${QUERY}&extra=1`, QUERY.replace('maxRounds=', 'maxRounds%5B%5D='),
    QUERY.replace('mode=retry&', ''), withScope({ mode: 'all' }), withScope({ maxRounds: '01' }), withScope({ maxRounds: '1.0' }),
    withScope({ intervalSeconds: ' 60' }), withScope({ intervalSeconds: '6e1' }), withScope({ intervalSeconds: '120' }),
    withScope({ from: '2026-12-02T14:00:00+08:00' }), withScope({ from: '2026-11-31T00:00:00Z' }),
    withScope({ from: SCOPE.to }), withScope({ from: '2026-11-01T00:00:00Z' })]) {
    expect((await fetch(`${f.base}/preview?${query}`, { headers: ADMIN_GET })).status, query).toBe(400);
  }
  expect(f.previewReadOnly).not.toHaveBeenCalled();

  f.previewReadOnly.mockRejectedValueOnce(new RecoveryBatchError(413, 'RECOVERY_SCOPE_TOO_LARGE', '请缩短时间范围。'));
  const response = await fetch(`${f.base}/preview?${withScope({ mode: 'rerun', maxRounds: '3', intervalSeconds: '600' })}`, { headers: ADMIN_GET });
  expect(response.status).toBe(413);
  expect(await response.json()).toEqual({ code: 'RECOVERY_SCOPE_TOO_LARGE', message: '请缩短时间范围。' });
  expect(f.previewReadOnly).toHaveBeenCalledExactlyOnceWith('test-flow', 'admin-verified', {
    ...SCOPE, mode: 'rerun', maxRounds: 3, intervalSeconds: 600,
  });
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


it('direct routes require an administrator and explicit, scoped JSON confirmation; no durable endpoints are mounted', async () => {
  const f = await fixture({ direct: true });
  expect(await (await fetch(`${f.base}/capabilities`, { headers: HEADERS })).json())
    .toEqual({ allowed: true, directSend: true, singleRoundOnly: true, deliveryMode: 'openclaw-message' });
  expect((await f.post('preview', HEADERS, { mode: 'retry' })).status).toBe(200);
  expect(f.directService.send).not.toHaveBeenCalled();
  const nextPage = { continuation: 'fixture-cursor' };
  expect((await f.post('preview', { ...HEADERS, Authorization: 'Bearer viewer-fixture' }, nextPage)).status).toBe(403);
  expect((await f.post('preview', { ...HEADERS, Origin: '' }, nextPage)).status).toBe(403);
  expect(f.directService.preview).toHaveBeenCalledTimes(1);
  expect((await f.post('preview', HEADERS, nextPage)).status).toBe(200);
  expect(f.directService.preview).toHaveBeenLastCalledWith('test-flow', 'admin-verified', nextPage);
  const confirmation = { flowId: 'run-1', snapshot: 'fixture-ticket' };
  expect((await f.post('send', { ...HEADERS, Authorization: 'Bearer viewer-fixture' }, confirmation)).status).toBe(403);
  expect((await f.post('send', { ...HEADERS, Origin: '' }, confirmation)).status).toBe(403);
  expect((await f.post('send', HEADERS, { ...confirmation, sessionId: 'override' })).status).toBe(400);
  expect((await f.post('send', HEADERS, { flowId: 'run-1' })).status).toBe(400);
  expect((await f.post('batches', HEADERS, {})).status).toBe(404);
  expect((await fetch(`${f.base}/batches/latest`, { headers: HEADERS })).status).toBe(404);
  expect(f.directService.send).not.toHaveBeenCalled();
  const item = { flowId: 'run-1', status: 'sent' };
  f.directService.send.mockResolvedValueOnce(item);
  expect(await (await f.post('send', HEADERS, confirmation)).json()).toEqual(item);
  expect(f.directService.send).toHaveBeenCalledExactlyOnceWith('test-flow', 'admin-verified', 'run-1', 'fixture-ticket');
});

it('keeps the direct host read-only when its transport is unavailable', async () => {
  const f = await fixture({ direct: true, readOnly: true });
  expect(await (await fetch(`${f.base}/capabilities`, { headers: HEADERS })).json())
    .toEqual({ allowed: true, previewOnly: true, previewOnlyReason: '仅预览', entireRange: true });
  expect((await fetch(`${f.base}/preview?${QUERY}`, { headers: ADMIN_GET })).status).toBe(200);
  expect((await f.post('send', HEADERS, { flowId: 'run-1', snapshot: 'ticket' })).status).toBe(503);
  expect(f.directService.send).not.toHaveBeenCalled();
});

it('advertises fresh messages only for an executable direct host, never as a send override', async () => {
  const f = await fixture({ direct: true, fresh: true });
  expect(await (await fetch(`${f.base}/capabilities`, { headers: HEADERS })).json()).toEqual({
    allowed: true, directSend: true, singleRoundOnly: true, deliveryMode: 'openclaw-message', retryInNewSession: true,
  });
  for (const override of [{ retryInNewSession: true }, { mode: 'rerun' }, { botId: 'another:owner' }, { nodeId: 'other' }]) {
    expect((await f.post('send', HEADERS, { flowId: 'flow', snapshot: 'ticket', ...override })).status).toBe(400);
  }
  expect(f.directService.send).not.toHaveBeenCalled();
});
