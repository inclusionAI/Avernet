import express from 'express';
import type { AddressInfo } from 'node:net';
import type { Server } from 'node:http';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { callbackCompensationSecurity, createCallbackCompensationsRouter } from '../callback-compensations.js';
import { fixture, NOW, type Fixture } from '../../services/callback-compensation/__tests__/fixture.js';
import type { CallbackCompensationServiceApi, PreviewDto, BatchItemDto } from '../../services/callback-compensation/types.js';

let f: Fixture;
const servers: Server[] = [];
beforeEach(() => { f = fixture(); f.run(); f.config(); });
afterEach(async () => {
  vi.restoreAllMocks();
  await Promise.all(servers.splice(0).map(server => new Promise<void>(resolve => server.close(() => resolve()))));
  await f.close();
});
async function start(service: CallbackCompensationServiceApi = f.service()) {
  const app = express();
  app.use(callbackCompensationSecurity(['https://console.example.test']));
  app.use(express.json());
  const principal = vi.fn(async () => ({ actorId: 'verified-admin', isAdmin: true }));
  app.use('/api/workflows', createCallbackCompensationsRouter({ service, principal }));
  const server = app.listen(0, '127.0.0.1'); servers.push(server);
  await new Promise<void>(resolve => server.once('listening', resolve));
  const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}/api/workflows/wf/callback-compensations`;
  const headers = { Origin: 'https://console.example.test', 'Content-Type': 'application/json', 'X-Callback-Compensation-CSRF': '1' };
  async function post(path: string, value: unknown) { return fetch(`${base}/${path}`, { method: 'POST', headers, body: JSON.stringify(value) }); }
  return { service, principal, base, headers, post };
}
const range = { configId: 'callback-string-id', from: new Date(NOW - 86_400_000).toISOString(), to: new Date(NOW).toISOString(), limit: 1 };

describe('real SQLite existing schema -> security/router -> service -> existing callback log', () => {
  it('previews, synchronously executes, logs once, then excludes it from a new time-range preview without compensation tables', async () => {
    const { base, headers, post } = await start();
    const beforeRuns = f.raw.prepare('SELECT * FROM flow_runs').all(), beforeNodes = f.raw.prepare('SELECT * FROM node_executions').all();
    const capabilityResponse = await fetch(`${base}/capabilities`, { headers });
    expect(capabilityResponse.status).toBe(200); expect(await capabilityResponse.json()).toMatchObject({ executionEnabled: true });
    const previewResponse = await post('preview', range); expect(previewResponse.status).toBe(200);
    expect(previewResponse.headers.get('cache-control')).toBe('no-store');
    const preview = await previewResponse.json() as PreviewDto;
    expect(preview.items).toHaveLength(1); expect(preview.items[0].status).toBe('eligible'); expect(f.calls).toHaveLength(0);
    const input = { configId: range.configId, flowId: preview.items[0].flowId, itemId: preview.items[0].itemId };
    const response = await post('execute', input); expect(response.status).toBe(200);
    expect(await response.json()).toMatchObject({ itemId: input.itemId, flowId: input.flowId, state: 'received', httpStatus: 204, auditPending: false });
    expect(f.calls).toHaveLength(1);
    expect(f.raw.prepare('SELECT flow_id, config_id, notify_event, status, attempt, max_attempts, request_body FROM http_callback_logs').all())
      .toEqual([{ flow_id: 'flow-1', config_id: range.configId, notify_event: 'workflow_succeeded', status: 'delivered', attempt: 1, max_attempts: 1, request_body: null }]);
    const next = await post('preview', range); expect(next.status).toBe(200);
    expect(await next.json()).toMatchObject({ items: [], summary: { eligible: 0 } });
    expect((await post('execute', input)).status).toBe(409); expect(f.calls).toHaveLength(1);
    expect(f.raw.prepare("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE '%compensation%'").all()).toEqual([]);
    expect(f.raw.prepare('SELECT * FROM flow_runs').all()).toEqual(beforeRuns); expect(f.raw.prepare('SELECT * FROM node_executions').all()).toEqual(beforeNodes);
    expect(JSON.stringify(preview)).not.toMatch(/SENSITIVE|TEST-TOKEN|fake/);
  });
  it('explicit-ID HTTP resends append repeatedly despite old logs while time previews remain missing-log only', async () => {
    f.log({ notify_event: 'workflow_failed', status: 'unknown', config_id: 'old-config' });
    const old = f.raw.prepare('SELECT * FROM http_callback_logs').get();
    const { post } = await start();
    const selection = { configId: range.configId, flowIds: ['flow-1'] };
    const preview = await (await post('preview', selection)).json() as PreviewDto;
    expect(preview.items[0]).toMatchObject({ status: 'eligible', reasons: ['EXPLICIT_RUN_RESEND'] });
    expect((await (await post('preview', range)).json() as PreviewDto).items).toEqual([]);
    const input = { configId: range.configId, flowId: 'flow-1', itemId: preview.items[0].itemId, resend: true };
    for (const httpStatus of [200, 204]) {
      f.outcome(httpStatus);
      const response = await post('execute', input); expect(response.status).toBe(200);
      expect(await response.json()).toMatchObject({ state: 'received', httpStatus, auditPending: false });
    }
    const rows = f.raw.prepare('SELECT * FROM http_callback_logs ORDER BY id').all();
    expect(rows).toHaveLength(3); expect(rows[0]).toEqual(old); expect(f.calls).toHaveLength(2);
    expect(rows.slice(1)).toEqual([200, 204].map(response_status_code => expect.objectContaining({
      notify_event: 'workflow_succeeded', status: 'delivered', response_status_code, error_message: null,
      attempt: 1, max_attempts: 1, request_body: null, request_headers: null, response_body: null })));
    const fresh = await (await post('preview', selection)).json() as PreviewDto;
    expect(fresh.items[0]).toMatchObject({ itemId: input.itemId, status: 'eligible', reasons: ['EXPLICIT_RUN_RESEND'] });
  });
  it('rejects policy escalation, missing/false explicit flags and non-boolean flags without a callback or audit', async () => {
    const { post } = await start();
    const ordinary = await (await post('preview', range)).json() as PreviewDto;
    const explicit = await (await post('preview', { configId: range.configId, flowIds: ['flow-1'] })).json() as PreviewDto;
    const input = { configId: range.configId, flowId: 'flow-1', itemId: ordinary.items[0].itemId };
    expect(explicit.items[0].itemId).not.toBe(input.itemId);
    const writes = vi.spyOn(f.db, 'exec');
    for (const attempt of [{ ...input, resend: true },
      { ...input, itemId: explicit.items[0].itemId }, { ...input, itemId: explicit.items[0].itemId, resend: false }]) {
      const response = await post('execute', attempt); expect(response.status).toBe(409);
      expect(await response.json()).toMatchObject({ code: 'ITEM_SNAPSHOT_DRIFT' });
    }
    f.log();
    const upgrade = await post('execute', { ...input, resend: true }); expect(upgrade.status).toBe(409);
    expect(await upgrade.json()).toMatchObject({ code: 'ITEM_SNAPSHOT_DRIFT' });
    for (const resend of [null, 0, 1, 'true', 'false', [], {}]) {
      const response = await post('execute', { ...input, itemId: explicit.items[0].itemId, resend });
      expect(response.status).toBe(400); expect(await response.json()).toMatchObject({ code: 'INVALID_INPUT' });
    }
    expect(f.calls).toHaveLength(0); expect(writes).not.toHaveBeenCalled();
    expect(f.raw.prepare('SELECT COUNT(*) n FROM http_callback_logs').get()).toEqual({ n: 1 });
  });
  it('rejects invalid reasons without side effects, then accepts a short reason for the same preview', async () => {
    const { post } = await start();
    const preview = await (await post('preview', range)).json() as PreviewDto;
    const input = { configId: range.configId, flowId: 'flow-1', itemId: preview.items[0].itemId };
    const writes = vi.spyOn(f.db, 'exec');
    for (const reason of [null, 1, false, [], {}, 'x'.repeat(501), ` ${'😀'.repeat(250)}x `]) {
      const response = await post('execute', { ...input, reason });
      expect(response.status).toBe(400);
      expect(await response.json()).toMatchObject({ code: typeof reason === 'string' ? 'REASON_TOO_LONG' : 'INVALID_INPUT' });
    }
    expect(f.calls).toHaveLength(0); expect(writes).not.toHaveBeenCalled();
    expect(f.raw.prepare('SELECT COUNT(*) n FROM http_callback_logs').get()).toEqual({ n: 0 });
    const response = await post('execute', { ...input, reason: 'ok' });
    expect(response.status).toBe(200); expect(await response.json()).toMatchObject({ state: 'received', auditPending: false });
    expect(f.calls).toHaveLength(1); expect(writes).toHaveBeenCalledTimes(1);
    expect(JSON.parse(f.calls[0].rawBody)).not.toHaveProperty('reason');
  });
  it('accepts a whitespace-only reason longer than the untrimmed cap', async () => {
    const { post } = await start();
    const preview = await (await post('preview', range)).json() as PreviewDto;
    const response = await post('execute', { configId: range.configId, flowId: 'flow-1', itemId: preview.items[0].itemId,
      reason: ' \t\n'.repeat(200) });
    expect(response.status).toBe(200); expect(await response.json()).toMatchObject({ state: 'received', auditPending: false });
    expect(f.calls).toHaveLength(1);
  });
  it.each([false, true])('resend=%s propagates audit failure and never re-POSTs in tick/close/restart', async resend => {
    const { post, service } = await start();
    if (resend) f.log();
    const selection = resend ? { configId: range.configId, flowIds: ['flow-1'] } : range;
    const preview = await (await post('preview', selection)).json() as PreviewDto;
    f.raw.exec("CREATE TRIGGER fail_audit BEFORE INSERT ON http_callback_logs BEGIN SELECT RAISE(ABORT, 'SENSITIVE audit database details'); END");
    const response = await post('execute', { configId: range.configId, flowId: 'flow-1', itemId: preview.items[0].itemId, resend });
    expect(response.status).toBe(503); const error = await response.json() as { code: string; item: BatchItemDto };
    expect(error).toMatchObject({ code: 'COMPENSATION_AUDIT_FAILED', item: { state: 'unknown', httpStatus: 204, auditPending: true } });
    expect(JSON.stringify(error)).not.toMatch(/SENSITIVE|database details/); expect(f.calls).toHaveLength(1);
    f.raw.exec('DROP TRIGGER fail_audit'); await service.tick(); await service.close(); await f.service().tick();
    expect(f.calls).toHaveLength(1); expect(f.raw.prepare('SELECT COUNT(*) n FROM http_callback_logs').get()).toEqual({ n: resend ? 1 : 0 });
    // No durable outcome exists after a failed audit: callers must stop, not claim recoverability or auto-retry.
  });
  it('does not let failed query reads become an eligible empty preview or a POST', async () => {
    const { post } = await start(); f.raw.exec('DROP TABLE http_callback_logs');
    const response = await post('preview', range); expect(response.status).toBe(503);
    expect(await response.text()).not.toMatch(/no such table|http_callback_logs|SELECT/); expect(f.calls).toHaveLength(0);
  });
  it('keeps security and verified-principal checks in front of the real service', async () => {
    const { base, headers, principal } = await start();
    expect((await fetch(`${base}/preview`, { method: 'POST', headers: { ...headers, Origin: 'https://evil.example.test' }, body: JSON.stringify(range) })).status).toBe(403);
    expect(principal).not.toHaveBeenCalled(); expect(f.calls).toHaveLength(0);
    principal.mockResolvedValue({ actorId: 'ordinary-editor', isAdmin: false });
    expect((await fetch(`${base}/preview`, { method: 'POST', headers, body: JSON.stringify(range) })).status).toBe(403);
    expect(f.calls).toHaveLength(0);
  });
});
