import express from 'express';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { callbackCompensationSecurity, createCallbackCompensationsRouter } from '../callback-compensations.js';
import type { CallbackCompensationPrincipal } from '../callback-compensations.js';
import type { AddressInfo } from 'node:net';

const servers: import('node:http').Server[] = [];
afterEach(async () => { await Promise.all(servers.splice(0).map(server => new Promise<void>(resolve => server.close(() => resolve())))); });
async function start(actor: CallbackCompensationPrincipal | null = { actorId: 'admin', isAdmin: true }) {
  const service = { capabilities: vi.fn(async () => ({ environment: 'test', configs: [] })),
    preview: vi.fn(async () => ({ previewId: 'preview-1' })), execute: vi.fn(async () => ({ itemId: 'item-1', state: 'received', auditPending: false })) };
  const principal = vi.fn(async () => actor);
  const app = express();
  app.use(callbackCompensationSecurity(['https://console.example.test']));
  app.use(express.json());
  app.use('/api/workflows', createCallbackCompensationsRouter({ service: service as never, principal }));
  const server = app.listen(0, '127.0.0.1'); servers.push(server);
  await new Promise<void>(resolve => server.once('listening', resolve));
  const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}/api/workflows/wf/callback-compensations`;
  const headers = { Origin: 'https://console.example.test', 'Content-Type': 'application/json', 'X-Callback-Compensation-CSRF': '1' };
  return { service, principal, base, headers };
}
describe('callback compensation authorization and delivery adapter', () => {
  it('does not accept an asserted header administrator', async () => {
    const { base, service } = await start(null);
    const r = await fetch(`${base}/capabilities`, { headers: { 'X-User-Id': 'admin' } });
    expect(r.status).toBe(401); expect(service.capabilities).not.toHaveBeenCalled();
  });
  it('does not grant ordinary edit/view identities compensation access', async () => {
    const { base, service } = await start({ actorId: 'editor', isAdmin: false });
    expect((await fetch(`${base}/capabilities`)).status).toBe(403);
    expect(service.capabilities).not.toHaveBeenCalled();
  });
  it('denies foreign origins, missing CSRF, no-origin writes and form bodies before service calls', async () => {
    const { base, headers, service } = await start();
    for (const h of [{ ...headers, Origin: 'https://evil.example.test' }, { Origin: headers.Origin, 'Content-Type': 'application/json' },
      { 'Content-Type': 'application/json', 'X-Callback-Compensation-CSRF': '1' }, { ...headers, 'Content-Type': 'text/plain' }]) {
      expect((await fetch(`${base}/preview`, { method: 'POST', headers: h, body: '{}' })).status).toBe(403);
      expect((await fetch(`${base}/execute`, { method: 'POST', headers: h,
        body: JSON.stringify({ configId: 'c', flowId: 'f', itemId: 'i', resend: true }) })).status).toBe(403);
    }
    expect(service.preview).not.toHaveBeenCalled(); expect(service.execute).not.toHaveBeenCalled();
  });
  it('returns only approved CORS preflights', async () => {
    const { base, headers } = await start();
    const ok = await fetch(base, { method: 'OPTIONS', headers: { Origin: headers.Origin,
      'Access-Control-Request-Method': 'POST', 'Access-Control-Request-Headers': 'content-type,x-callback-compensation-csrf' } });
    expect(ok.status).toBe(204); expect(ok.headers.get('access-control-allow-origin')).toBe(headers.Origin);
    const bad = await fetch(base, { method: 'OPTIONS', headers: { Origin: headers.Origin, 'Access-Control-Request-Method': 'DELETE' } });
    expect(bad.status).toBe(403);
  });
  it('rejects arbitrary targets/secrets and invalid selection types', async () => {
    const { base, headers, service } = await start();
    for (const value of [{ configId: 'c', from: 'a', to: 'b', url: 'https://evil.example.test' },
      { configId: 'c', from: 'a', to: 'b', flowIds: [4] }, { configId: 'c', from: 'a', to: 'b', secret: 'not-a-secret' }]) {
      expect((await fetch(`${base}/preview`, { method: 'POST', headers, body: JSON.stringify(value) })).status).toBe(400);
    }
    expect(service.preview).not.toHaveBeenCalled();
  });
  it('passes verified actor/path, optional reasons and strict resend booleans unchanged', async () => {
    const { base, headers, service } = await start();
    for (const reasonInput of [{}, { reason: '' }, { reason: ' \t\n', resend: false }, { reason: 'ok', resend: true }]) {
      const value = { configId: 'c', flowId: 'f', itemId: 'i', ...reasonInput };
      const r = await fetch(`${base}/execute`, { method: 'POST', headers, body: JSON.stringify(value) });
      expect(r.status).toBe(200); expect(r.headers.get('cache-control')).toBe('no-store');
      expect(service.execute).toHaveBeenLastCalledWith('wf', 'admin', value);
    }
    expect(service.execute).toHaveBeenCalledTimes(4);
  });
  it('requires fresh administrator authorization for every execute', async () => {
    const { base, headers, principal, service } = await start();
    const value = { configId: 'c', flowId: 'f', itemId: 'i', reason: 'Reviewed missing notification', resend: true };
    expect((await fetch(`${base}/execute`, { method: 'POST', headers, body: JSON.stringify(value) })).status).toBe(200);
    principal.mockResolvedValue(null as never);
    expect((await fetch(`${base}/execute`, { method: 'POST', headers, body: JSON.stringify(value) })).status).toBe(401);
    expect(service.execute).toHaveBeenCalledTimes(1);
  });
  it('removes create/get/stop routes, not just their service implementations', async () => {
    const { base, headers } = await start();
    for (const [url, method] of [[base, 'POST'], [`${base}/old-batch`, 'GET'], [`${base}/old-batch/stop`, 'POST']])
      expect((await fetch(url, { method, headers, ...(method === 'POST' ? { body: '{}' } : {}) })).status).toBe(404);
  });
  it('rejects execute body overrides, obsolete durable request fields and wrong types', async () => {
    const { base, headers, service } = await start();
    const value = { configId: 'c', flowId: 'f', itemId: 'i', reason: 'Reviewed missing notification' };
    for (const extra of [{ url: 'https://evil.example.test' }, { secret: 'private' }, { actorId: 'forged' },
      { payload: {} }, { previewId: 'old-preview' }, { requestKey: 'old-key' }, { flowId: 2 },
      ...[null, 1, false, [], {}].map(reason => ({ reason })),
      ...[null, 0, 1, 'true', 'false', [], {}].map(resend => ({ resend }))]) {
      const response = await fetch(`${base}/execute`, { method: 'POST', headers, body: JSON.stringify({ ...value, ...extra }) });
      expect(response.status).toBe(400); expect(await response.json()).toMatchObject({ code: 'INVALID_INPUT' });
    }
    expect(service.execute).not.toHaveBeenCalled();
  });
  it('passes pagination fields only through preview', async () => {
    const { base, headers, service } = await start();
    const value = { configId: 'c', from: '2026-11-01T00:00:00Z', to: '2026-11-02T00:00:00Z', limit: 7, cursor: 'opaque' };
    expect((await fetch(`${base}/preview`, { method: 'POST', headers, body: JSON.stringify(value) })).status).toBe(200);
    expect(service.preview).toHaveBeenCalledWith('wf', 'admin', value);
    for (const change of [{ limit: '7' }, { cursor: 1 }])
      expect((await fetch(`${base}/preview`, { method: 'POST', headers, body: JSON.stringify({ ...value, ...change }) })).status).toBe(400);
  });
  it('redacts service/authorization exceptions rather than returning database or transport messages', async () => {
    const { base, service } = await start();
    service.capabilities.mockRejectedValue(new Error('database body contains private credentials'));
    const r = await fetch(`${base}/capabilities`);
    expect(r.status).toBe(503); expect(await r.text()).not.toMatch(/credentials|database body/);
  });
  it('does not consume unrelated workflow routes', async () => {
    const guard = callbackCompensationSecurity([]); const next = vi.fn();
    guard({ path: '/api/workflows/wf/history' } as never, {} as never, next);
    expect(next).toHaveBeenCalledOnce();
  });
});
