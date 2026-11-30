import { afterEach, expect, it, vi } from 'vitest';
import { observeBotRuntimeHttp, runtimeHttpOperation, withBotRuntimeHttpObserver, type BotRuntimeHttpEvent } from '../http-observation.js';
import { BaasRuntimeProvider } from '../providers/baas.js';
import { executeBaasCommand } from '../internal/baas-command-transport.js';

afterEach(() => vi.unstubAllGlobals());
const config = { commandTenant: 'tenant', environments: { prod: { baseUrl: 'https://baas.example.test', apiKey: 'test-api-key' } } } as any;
const target = { ownerId: 'owner', botId: 'bot', environment: 'prod', provider: 'baas', bindingId: 'binding', deviceId: 'device', activeEngine: 'openclaw' } as const;
const provider = () => new BaasRuntimeProvider(config);
const observer = () => { const events: BotRuntimeHttpEvent[] = []; return { events, emit: (event: BotRuntimeHttpEvent) => { events.push(event); } }; };
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

it('counts connection discovery and the proxy hop separately, after each body is consumed', async () => {
  const o = observer();
  vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(json({ code: 0, data: { http_url: 'https://proxy.example.test/proxypass/secret?token=hidden', token: 'private-token' } }))
    .mockResolvedValueOnce(json({ success: true, data: 'private-content' })));
  const result = await withBotRuntimeHttpObserver(o.emit, () => provider().request({ target, method: 'GET', path: '/api/cron/private-id/runs?limit=10' }));
  expect(result.status).toBe(200);
  expect(o.events.map(e => [e.event, e.source, e.operation])).toEqual([
    ['request_started', 'baas', 'GET /api/v1/bots/{bot}/http-info'], ['request_finished', 'baas', 'GET /api/v1/bots/{bot}/http-info'],
    ['request_started', 'agentproxy', 'GET /api/cron/{id}/runs'], ['request_finished', 'agentproxy', 'GET /api/cron/{id}/runs'],
  ]);
  expect(o.events.filter(e => e.event === 'request_started').reduce((sum, e) => sum + e.count!, 0)).toBe(2);
  expect(o.events.filter(e => e.event === 'request_finished').every(e => e.count === undefined && e.httpStatus === 200)).toBe(true);
  expect(o.events[0].requestId).toBe(o.events[1].requestId);
  expect(o.events[2].requestId).toBe(o.events[3].requestId);
  expect(o.events[0].requestId).not.toBe(o.events[2].requestId);
  expect(JSON.stringify(o.events)).not.toMatch(/private-id|private-token|private-content|hidden|proxy.example/);
});

it('emits no proxy request if connection discovery fails, preserving the original error', async () => {
  const o = observer(), fetch = vi.fn(async () => json({ code: 9 }, 503)); vi.stubGlobal('fetch', fetch);
  await expect(withBotRuntimeHttpObserver(o.emit, () => provider().request({ target, method: 'GET', path: '/api/engine/status' })))
    .rejects.toMatchObject({ code: 'baas_connection_unavailable' });
  expect(fetch).toHaveBeenCalledOnce(); expect(o.events).toHaveLength(2);
  expect(o.events[1]).toMatchObject({ outcome: 'failed', httpStatus: 503 });
});

it.each([false, true])('observes exact-instance=%s command attempts without changing response parsing', async exact => {
  const o = observer(); vi.stubGlobal('fetch', vi.fn(async () => json({ code: 0, data: { exit_code: 0, stdout: 'ok' } })));
  const result = await withBotRuntimeHttpObserver(o.emit, () => executeBaasCommand({
    config: { ...config.environments.prod, environment: 'prod' }, tenant: 'tenant', deviceId: 'device',
    ...(exact ? { providerDeviceId: 'private-device' } : {}), cmd: 'private-command', timeoutSeconds: 10,
  }));
  expect(result.body.data?.stdout).toBe('ok');
  expect(o.events[0].operation).toBe(exact ? 'POST /api/v1/paas/devices/{providerDeviceId}/commands' : 'POST /api/v1/bots/{tenant}/{bot}/execute-command');
  expect(o.events).toHaveLength(2); expect(JSON.stringify(o.events)).not.toMatch(/private-command|private-device/);
});

it('records message requests while retaining unknown outcomes and avoiding implicit retries', async () => {
  const o = observer(), fetch = vi.fn(async () => { throw new Error('secret-token-in-error'); }); vi.stubGlobal('fetch', fetch);
  const result = await withBotRuntimeHttpObserver(o.emit, () => provider().sendMessage({ target, sessionKey: 'original', message: 'private-message', deliveryKey: 'send-1', deliveryId: 'id' }));
  expect(result.status).toBe('unknown'); expect(fetch).toHaveBeenCalledOnce();
  expect(o.events[1]).toMatchObject({ source: 'baas', outcome: 'failed', errorCode: 'Error' });
  expect(JSON.stringify(o.events)).not.toMatch(/secret-token|private-message/);
});

it('uses a new HTTP attempt ID for each retry and keeps concurrent caller contexts separate', async () => {
  const a = observer(), b = observer();
  const send = () => observeBotRuntimeHttp({ source: 'future-system', operation: 'GET /status' }, async received => {
    await new Promise(resolve => setTimeout(resolve, 1)); return received(new Response('ok'));
  });
  await Promise.all([withBotRuntimeHttpObserver(a.emit, async () => { await send(); await send(); }), withBotRuntimeHttpObserver(b.emit, send)]);
  expect(a.events).toHaveLength(4); expect(b.events).toHaveLength(2);
  expect(new Set([...a.events, ...b.events].map(e => e.requestId)).size).toBe(3);
});

it('never changes transport results when an observer throws and does not retain observers after the scope', async () => {
  const value = { ok: true }, run = () => observeBotRuntimeHttp({ source: 'baas', operation: 'GET /status' }, async received => { received(new Response()); return value; });
  expect(await withBotRuntimeHttpObserver(() => { throw new Error('log write failed'); }, run)).toBe(value);
  const o = observer(); await withBotRuntimeHttpObserver(o.emit, run); const n = o.events.length;
  expect(await run()).toBe(value); expect(o.events).toHaveLength(n);
});

it('finishes only after the response consumer completes and retains HTTP status on body failure', async () => {
  const o = observer(); let done!: () => void;
  const barrier = new Promise<void>(resolve => { done = resolve; });
  const work = withBotRuntimeHttpObserver(o.emit, () => observeBotRuntimeHttp({ source: 'baas', operation: 'GET /status' }, async received => {
    received(new Response('body')); await barrier; throw new SyntaxError('private-body');
  }));
  expect(o.events).toHaveLength(1); done(); await expect(work).rejects.toBeInstanceOf(SyntaxError);
  expect(o.events[1]).toMatchObject({ event: 'request_finished', httpStatus: 200, outcome: 'failed' });
});

it('strips queries and dynamic identifiers and collapses unknown routes', () => {
  expect(runtimeHttpOperation('GET', '/api/v1/bot/cron/secret/runs?token=private')).toBe('GET /api/v1/bot/cron/{id}/runs');
  expect(runtimeHttpOperation('GET', '/api/mcp/private-code')).toBe('GET /api/mcp/{code}');
  expect(runtimeHttpOperation('GET', '/unknown/private-path?token=private')).toBe('GET /{other}');
});

it.each([
  [{ code: 0 }, 'unknown'],
  [{ code: 0, data: { exit_code: 1 } }, 'failed'],
])('does not report a missing or failed command receipt as successful', async (body, status) => {
  const o = observer(); vi.stubGlobal('fetch', vi.fn(async () => json(body)));
  const result = await withBotRuntimeHttpObserver(o.emit, () => provider().executeShell({ target, command: 'check' }));
  expect(result.status).toBe(status);
  expect(o.events[1]).toMatchObject({ outcome: 'failed', httpStatus: 200 });
});

it('reports unusable connection URLs as failed while preserving connection validation', async () => {
  const o = observer();
  vi.stubGlobal('fetch', vi.fn(async () => json({ code: 0, data: { http_url: 'file:///private-target', token: 'private-token' } })));
  await expect(withBotRuntimeHttpObserver(o.emit, () => provider().request({ target, method: 'GET', path: '/api/engine/status' })))
    .rejects.toMatchObject({ code: 'baas_connection_invalid' });
  expect(o.events).toHaveLength(2); expect(o.events[1]).toMatchObject({ outcome: 'failed', httpStatus: 200 });
});
