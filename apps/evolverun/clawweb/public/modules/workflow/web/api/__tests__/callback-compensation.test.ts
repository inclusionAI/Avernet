import { gunzipSync } from 'node:zlib';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { callbackCompensationService as service } from '../callback-compensation';

// Keep native fetchJson real: display headers never grant administrator access.
vi.mock('@avernet/clawweb-shared/web/hooks/useClientUser', () => ({
  getClientUser: () => ({ userId: 'display-only-user', nickName: '显示用户', isAdmin: false }),
}));
const scope = { workflowId: 'wf/a ?#中文', environment: 'PRE' };
const base = `/api/workflows/${encodeURIComponent(scope.workflowId)}/callback-compensations`;
const receiver = { configId: 'cfg', name: '通知接收者', receiverId: 'receiver', targetOrigin: 'https://receiver.example' };
const capabilities = { ...scope, canPreview: true, executionEnabled: true, blockedReasons: [], configs: [receiver] };
const preview = {
  ...scope, previewId: 'preview', receiver, expiresAt: '2099-11-28T10:00:00Z',
  items: [{ itemId: 'fingerprint', flowId: 'run-1', status: 'eligible', reasons: [], payload: { redacted: true } }],
  summary: { eligible: 1, delivered: 0, review: 0, ineligible: 0 },
};
const result = { itemId: 'fingerprint', flowId: 'run-1', state: 'received', auditPending: false, httpStatus: 204 };
const previewInput = { configId: 'cfg', flowIds: ['run-1'] };
const executeInput = { configId: 'cfg', flowId: 'run-1', itemId: 'fingerprint', reason: '人工核实后只补发终态回调通知' };
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), {
  status, headers: { 'Content-Type': 'application/json' },
});
const http = vi.fn<typeof fetch>();
const calls = {
  capabilities: (signal?: AbortSignal) => service.capabilities(scope.workflowId, signal),
  preview: (signal?: AbortSignal) => service.preview(scope, previewInput, signal),
  execute: (signal?: AbortSignal) => service.execute(scope, executeInput, signal),
};
async function rejection(promise: Promise<unknown>) {
  try { await promise; } catch (error) {
    expect(error).toBeInstanceOf(Error);
    return error as Error & { status?: number; data?: unknown };
  }
  throw new Error('Expected rejection');
}
function expectRedacted(error: Error, sensitive: string) {
  const retained = Object.fromEntries(Object.getOwnPropertyNames(error).map((key) => [key, Reflect.get(error, key)]));
  expect(JSON.stringify(retained)).not.toContain(sensitive);
  expect(error).not.toHaveProperty('body');
  expect(error).not.toHaveProperty('response');
}
beforeEach(() => { http.mockReset(); vi.stubGlobal('fetch', http); });
afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });

describe('native compensation transport', () => {
  it('exposes only capabilities/read-only preview/single execute with encoded scoped routes and CSRF', async () => {
    http.mockResolvedValueOnce(json(capabilities)).mockResolvedValueOnce(json(preview)).mockResolvedValueOnce(json(result));
    const signal = new AbortController().signal;
    await expect(calls.capabilities(signal)).resolves.toEqual(capabilities);
    await expect(calls.preview(signal)).resolves.toEqual(preview);
    await expect(calls.execute(signal)).resolves.toEqual(result);
    expect(Object.keys(service)).toEqual(['capabilities', 'preview', 'execute']);
    expect(http.mock.calls.map(([url]) => url)).toEqual([`${base}/capabilities`, `${base}/preview`, `${base}/execute`]);
    for (const [index, [url, init]] of http.mock.calls.entries()) {
      expect(url).not.toContain('user_id');
      expect(init).toMatchObject({ credentials: 'include', cache: 'no-store' });
      const headers = new Headers(init?.headers);
      expect(headers.get('X-User-Id')).toBe('display-only-user');
      for (const header of ['Authorization', 'X-Admin', 'X-Is-Admin']) expect(headers.has(header)).toBe(false);
      expect(init?.signal?.aborted).toBe(false);
      if (index) {
        expect(init?.method).toBe('POST');
        expect(headers.get('Content-Type')).toBe('application/json');
        expect(headers.get('X-Callback-Compensation-CSRF')).toBe('1');
      } else expect(init?.body).toBeUndefined();
    }
    expect(JSON.parse(http.mock.calls[1][1]?.body as string)).toEqual(previewInput);
    expect(JSON.parse(http.mock.calls[2][1]?.body as string)).toEqual(executeInput);
  });
  it('submits without a reason and preserves a provided short reason with the same write protection', async () => {
    const { reason: _reason, ...input } = executeInput;
    http.mockImplementation(async () => json(result));
    await expect(service.execute(scope, input)).resolves.toEqual(result);
    await expect(service.execute(scope, { ...input, reason: '短' })).resolves.toEqual(result);
    expect(http.mock.calls.map(([, init]) => JSON.parse(init?.body as string))).toEqual([input, { ...input, reason: '短' }]);
    for (const [, init] of http.mock.calls) {
      expect(init).toMatchObject({ method: 'POST', credentials: 'include' });
      expect(new Headers(init?.headers).get('X-Callback-Compensation-CSRF')).toBe('1');
    }
    expect(http).toHaveBeenCalledTimes(2);
  });
  it.each([undefined, false, true])('allowlists execute resend=%s only when defined, without copying policy overrides', async (resend) => {
    http.mockResolvedValue(json(result));
    await service.execute(scope, { ...executeInput, resend,
      ...{ force: true, flowIds: ['other-run'], environment: 'other', executionMode: 'range' } });
    expect(JSON.parse(http.mock.calls[0][1]?.body as string)).toEqual({
      ...executeInput, ...(resend === undefined ? {} : { resend }),
    });
    expect(http).toHaveBeenCalledOnce();
  });
  it('retains only the structured REASON_TOO_LONG rejection without retries or raw input', async () => {
    http.mockResolvedValue(json({ code: 'REASON_TOO_LONG', message: 'private-input' }, 400));
    const error = await rejection(service.execute(scope, { ...executeInput, reason: 'x'.repeat(501) }));
    expect(error.status).toBe(400);
    expect(error.data).toEqual({ code: 'REASON_TOO_LONG' });
    expectRedacted(error, 'private-input');
    expect(http).toHaveBeenCalledOnce();
  });
  it('copies absolute range, bounded page limit and opaque cursor without execution overrides', async () => {
    const input = { configId: 'cfg', from: '2026-11-27T00:00:00+08:00', to: '2026-11-28T00:00:00+08:00', limit: 20, cursor: 'opaque-next' };
    http.mockResolvedValue(json({ ...preview, nextCursor: 'next' }));
    await service.preview(scope, { ...input, ...{ userId: 'ignored', force: true, resend: true } });
    expect(JSON.parse(http.mock.calls[0][1]?.body as string)).toEqual(input);
    expect(http).toHaveBeenCalledOnce();
  });
  it.each(Object.keys(calls) as (keyof typeof calls)[])('cancels %s without retries or raw error retention', async (method) => {
    http.mockImplementation((_url, init) => new Promise((_resolve, reject) => {
      init?.signal?.addEventListener('abort', () => reject(new Error('private-timeout-detail')), { once: true });
    }));
    const controller = new AbortController();
    const pending = rejection(calls[method](controller.signal));
    controller.abort();
    expect(http.mock.calls[0][1]?.signal?.aborted).toBe(true);
    expectRedacted(await pending, 'private-timeout-detail');
    expect(http).toHaveBeenCalledOnce();
  });
  it.each(Object.keys(calls) as (keyof typeof calls)[])('retains only numeric status and structured code on %s failure', async (method) => {
    http.mockResolvedValue(json({ code: 'ORIGIN_NOT_ALLOWED', message: 'private-error', config: { secret: 'private-error' } }, 403));
    const error = await rejection(calls[method]());
    expect(error.status).toBe(403);
    expect(error.data).toEqual({ code: 'ORIGIN_NOT_ALLOWED' });
    expectRedacted(error, 'private-error');
    expect(http).toHaveBeenCalledOnce();
  });
  it.each(['preview', 'execute'] as const)('never retries ambiguous %s or retains private network errors', async (method) => {
    http.mockRejectedValue(new Error('private-network-detail'));
    expectRedacted(await rejection(calls[method]()), 'private-network-detail');
    expect(http).toHaveBeenCalledOnce();
  });
  it('waits beyond the 30s callback policy cap, then bounds execute to 60s with no replay', async () => {
    vi.useFakeTimers();
    http.mockImplementation((_url, init) => new Promise((_resolve, reject) => {
      init?.signal?.addEventListener('abort', () => reject(new Error('private-timeout')), { once: true });
    }));
    const pending = rejection(calls.execute());
    await vi.advanceTimersByTimeAsync(30_001);
    expect(http.mock.calls[0][1]?.signal?.aborted).toBe(false);
    await vi.advanceTimersByTimeAsync(29_999);
    expect(http.mock.calls[0][1]?.signal?.aborted).toBe(true);
    expectRedacted(await pending, 'private-timeout');
    await vi.advanceTimersByTimeAsync(120_000);
    expect(http).toHaveBeenCalledOnce();
  });
  it('preserves native compression, cookies and JSON CSRF for 100 long run IDs', async () => {
    http.mockResolvedValue(json(preview));
    const input = { configId: 'cfg', flowIds: Array.from({ length: 100 }, (_, i) => `run-${i}-${'a'.repeat(160)}`) };
    await service.preview(scope, input);
    const init = http.mock.calls[0][1]!;
    expect(new Headers(init.headers).get('Content-Encoding')).toBe('gzip');
    expect(new Headers(init.headers).get('X-Callback-Compensation-CSRF')).toBe('1');
    expect(JSON.parse(gunzipSync(init.body as Uint8Array).toString('utf8'))).toEqual(input);
  });
  it.each([
    new Response('<html>private-data</html>', { status: 503 }),
    new Response('{"secret":"private-data', { headers: { 'Content-Type': 'application/json' } }),
  ])('redacts unstructured gateways and invalid JSON', async (response) => {
    http.mockResolvedValue(response);
    expectRedacted(await rejection(calls.capabilities()), 'private-data');
  });
});

describe('strict scoped network DTO parsing', () => {
  it('accepts actual false capability booleans without inventing schema requirements', async () => {
    const blocked = { ...capabilities, canPreview: false, executionEnabled: false, blockedReasons: ['EXECUTION_DISABLED'] };
    http.mockResolvedValue(json(blocked));
    await expect(calls.capabilities()).resolves.toEqual(blocked);
    for (const key of ['canPreview', 'executionEnabled']) for (const value of [undefined, null, 'false', 0, 1, [], {}]) {
      http.mockResolvedValueOnce(json({ ...blocked, [key]: value }));
      await expect(calls.capabilities()).rejects.toThrow('补偿服务响应与当前工作流契约不一致');
    }
  });
  it.each([
    ['capabilities', { ...capabilities, workflowId: 'other' }],
    ['capabilities', { ...capabilities, configs: [receiver, receiver] }],
    ['preview', { ...preview, workflowId: 'other' }],
    ['preview', { ...preview, environment: 'PROD' }],
    ['preview', { ...preview, receiver: { ...receiver, configId: 'other' } }],
    ['preview', { ...preview, expiresAt: 'invalid' }],
    ['preview', { ...preview, items: [preview.items[0], preview.items[0]] }],
    ['preview', { ...preview, items: [{ ...preview.items[0], status: 'force-resend' }] }],
    ['execute', { ...result, itemId: 'other' }],
    ['execute', { ...result, flowId: 'other' }],
    ...['queued', 'sending', 'retry', null].map((state) => ['execute', { ...result, state }]),
    ...[null, 'false', undefined].map((auditPending) => ['execute', { ...result, auditPending }]),
    ...[undefined, 0, 99, 199, 300, 500, 600, '204', null].map((httpStatus) => ['execute', { ...result, httpStatus }]),
  ])('rejects malformed %s responses before admitting them to UI state', async (method, body) => {
    http.mockResolvedValue(json(body));
    await expect(calls[method as keyof typeof calls]()).rejects.toThrow('补偿服务响应与当前工作流契约不一致');
  });
  it('strictly validates optional continuation cursors', async () => {
    for (const nextCursor of [undefined, 'opaque', 'x'.repeat(2048)]) {
      const body = { ...preview, ...(nextCursor === undefined ? {} : { nextCursor }) };
      http.mockResolvedValueOnce(json(body));
      await expect(calls.preview()).resolves.toEqual(body);
    }
    for (const nextCursor of [null, '', '  ', 1, false, [], {}, 'x'.repeat(2049)]) {
      http.mockResolvedValueOnce(json({ ...preview, nextCursor }));
      await expect(calls.preview()).rejects.toThrow('补偿服务响应与当前工作流契约不一致');
    }
  });
  it.each(['preview', 'execute'] as const)('preserves only provided valid metadata in %s, never deriving events', async (method) => {
    for (const metadata of [{}, { runStatus: 'failed', notifyEvent: 'workflow_failed' }, { runStatus: 'aborted', notifyEvent: 'workflow_cancelled' }]) {
      const body = method === 'preview' ? { ...preview, items: [{ ...preview.items[0], ...metadata }] } : { ...result, ...metadata };
      http.mockResolvedValueOnce(json(body));
      await expect(calls[method]()).resolves.toEqual(body);
    }
    for (const fields of [{ runStatus: null }, { runStatus: '' }, { notifyEvent: 'workflow_started' }, { notifyEvent: 'workflow_completed' }, { notifyEvent: 42 }]) {
      http.mockResolvedValueOnce(json(method === 'preview' ? { ...preview, items: [{ ...preview.items[0], ...fields }] } : { ...result, ...fields }));
      await expect(calls[method]()).rejects.toThrow('补偿服务响应与当前工作流契约不一致');
    }
  });
  it('allowlists receiver and execution fields, retaining preview payload only from the sanitized boundary', async () => {
    http.mockResolvedValueOnce(json({ ...capabilities, secret: 'private-extra', configs: [{ ...receiver, secret: 'private-extra', url: 'private-extra' }] }));
    await expect(calls.capabilities()).resolves.toEqual(capabilities);
    http.mockResolvedValueOnce(json({ ...result, payload: 'private-extra', headers: { authorization: 'private-extra' }, wireBody: 'private-extra' }));
    await expect(calls.execute()).resolves.toEqual(result);
  });
});

it('accepts received only with actual 2xx evidence; missing or non-2xx receipt cannot reach allReceived UI', async () => {
  for (const httpStatus of [200, 201, 204, 299]) {
    http.mockResolvedValueOnce(json({ ...result, httpStatus }));
    await expect(calls.execute()).resolves.toMatchObject({ state: 'received', httpStatus });
  }
});

it('rejects received with pending audit while preserving unknown with pending audit', async () => {
  http.mockResolvedValueOnce(json({ ...result, httpStatus: 204, auditPending: true }));
  await expect(calls.execute()).rejects.toThrow('补偿服务响应与当前工作流契约不一致');
  const unknown = { ...result, state: 'unknown', httpStatus: 204, auditPending: true };
  http.mockResolvedValueOnce(json(unknown));
  await expect(calls.execute()).resolves.toEqual(unknown);
});
