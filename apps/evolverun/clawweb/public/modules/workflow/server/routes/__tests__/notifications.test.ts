// @vitest-environment node
import { request as httpRequest, type Server } from 'node:http';
import express from 'express';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createNotificationsRouter, type NotificationReadDependencies } from '../notifications.js';
import { createInternalNotificationsRouter } from '../internal/notifications.js';
import { notificationTargetKey } from '../../contracts/notifications.js';
import { input, notificationFixture } from '../../repositories/__tests__/notification-fixture.js';

const cleanups: Array<() => Promise<unknown>> = [];
afterEach(async () => { for (const close of cleanups.splice(0)) await close(); });
async function fixture() {
  const f = await notificationFixture(); cleanups.push(() => f.db.close()); return f;
}
async function serve(router: express.Router, path = '/api') {
  const app = express(); app.use(express.json()); app.use(path, router);
  // All requests are isolated loopback HTTP. No live/global transport is used.
  const server = await new Promise<Server>(resolve => { const s = app.listen(0, '127.0.0.1', () => resolve(s)); });
  cleanups.unshift(() => new Promise<void>((resolve, reject) => { server.close(err => err ? reject(err) : resolve()); server.closeAllConnections(); }));
  const port = (server.address() as { port: number }).port;
  return (route: string, method = 'GET', body?: unknown) => new Promise<{ status: number; body: any; cache: string | undefined }>((resolve, reject) => {
    const req = httpRequest({ hostname: '127.0.0.1', port, path: `${path}${route}?userId=admin&ownerId=owner-1`, method,
      headers: { 'content-type': 'application/json', 'x-user-id': 'admin', 'x-avernet-principal': 'forged' } }, res => {
      const chunks: Buffer[] = []; res.on('data', chunk => chunks.push(chunk)); res.on('error', reject);
      res.on('end', () => { const text = Buffer.concat(chunks).toString(); resolve({ status: res.statusCode!, body: text.startsWith('{') ? JSON.parse(text) : text, cache: res.headers['cache-control'] }); });
    }); req.on('error', reject); req.end(body === undefined ? undefined : JSON.stringify(body));
  });
}
const wire = { notification_id: input.notificationId, flow_id: input.flowId, node_id: input.nodeId, workflow_id: input.workflowId, snapshot: input.snapshot };
const key = notificationTargetKey('user', '000123');

describe('signed internal notification persistence router (host supplies signature)', () => {
  it('exposes GET-first/create/claim/receipt camelCase envelopes with replay safety', async () => {
    const f = await fixture(); const call = await serve(createInternalNotificationsRouter(f.repository), '/api/internal/notifications');
    expect((await call(`/${input.notificationId}`)).status).toBe(404);
    const created = await call('', 'POST', wire); expect(created.status).toBe(200); expect(created.cache).toBe('no-store');
    expect(created.body.notification).toMatchObject(input);
    expect((await call(`/${input.notificationId}`)).body).toEqual(created.body);
    expect((await call('', 'POST', { ...wire, snapshot: { ...input.snapshot, title: 'drift' } })).status).toBe(409);
    const claim = { target_key: key, attempt_id: 'a' };
    expect((await call(`/${input.notificationId}/claim`, 'POST', claim)).body.claimed).toBe(true);
    expect((await call(`/${input.notificationId}/claim`, 'POST', claim)).body.claimed).toBe(false);
    const receipt = { ...claim, status: 'accepted', receipt: { outcome: 'accepted', attemptId: 'a', httpStatus: 200 } };
    expect((await call(`/${input.notificationId}/receipt`, 'POST', receipt)).body.notification.deliveries[0]).toMatchObject({ status: 'accepted', receipt: receipt.receipt });
    expect((await call(`/${input.notificationId}/receipt`, 'POST', receipt)).status).toBe(200);
    expect((await call(`/${input.notificationId}/receipt`, 'POST', { ...receipt, receipt: { outcome: 'accepted' } })).status).toBe(400);
  });
  it('rejects unknown/raw fields and hides database exception messages', async () => {
    const f = await fixture(); const call = await serve(createInternalNotificationsRouter(f.repository), '/api/internal/notifications');
    expect((await call('', 'POST', { ...wire, credentials: 'NEVER_PERSIST' })).status).toBe(400);
    vi.spyOn(f.repository, 'create').mockRejectedValue(new Error('private DB error + secret'));
    const result = await call('', 'POST', wire); expect(result.status).toBe(503);
    expect(JSON.stringify(result.body)).not.toContain('secret');
  });
  it('fails closed without persistence', async () => {
    const call = await serve(createInternalNotificationsRouter(null), '/api/internal/notifications');
    expect(await call(`/${input.notificationId}`)).toMatchObject({ status: 503, cache: 'no-store' });
  });
});

describe('read-only notification router exact existing run ACL', () => {
  async function readFixture() {
    const f = await fixture(); await f.repository.create(input);
    const deps: NotificationReadDependencies = { ...f,
      resolvePrincipal: vi.fn(async () => ({ actorId: 'trusted', isAdmin: false })),
      resolveViewScope: vi.fn(async () => ({ bots: [{ botId: 'bot-1', ownerId: 'owner-1' }] })),
    };
    return { ...f, deps, call: await serve(createNotificationsRouter(deps)) };
  }
  it('lists persisted same-source DTOs and resolves exact workflow using verified actor', async () => {
    const { deps, call } = await readFixture();
    const list = await call('/runs/flow-1/notifications');
    expect(list).toMatchObject({ status: 200, cache: 'no-store', body: { notifications: [input] } });
    expect(deps.resolveViewScope).toHaveBeenCalledWith('wf-1', 'trusted');
    expect((await call(`/notifications/${input.notificationId}`)).body.notification).toEqual(list.body.notifications[0]);
    expect((await call(`/notifications/${input.notificationId}`, 'POST', { decision: 'approve' })).status).toBe(404);
  });
  it.each([
    { bots: [{ botId: 'bot-1', ownerId: 'different-owner' }] },
    { bots: [{ botId: 'different-bot', ownerId: 'owner-1' }] },
    { bots: [] },
  ])('nonmembers cannot read list or detail despite spoofed headers/query (%#)', async scope => {
    const { deps, call } = await readFixture(); vi.mocked(deps.resolveViewScope).mockResolvedValue(scope);
    const missing = await call('/notifications/' + '0'.repeat(64));
    expect(await call(`/notifications/${input.notificationId}`)).toEqual(missing);
    expect((await call('/runs/flow-1/notifications')).status).toBe(404);
  });
  it('does not read a nonmember snapshot or reveal corrupted private content', async () => {
    const { deps, raw, call } = await readFixture();
    vi.mocked(deps.resolvePrincipal).mockResolvedValue(null);
    raw.prepare('UPDATE workflow_notifications SET snapshot_json = ?').run('{corrupt private content');
    const read = vi.spyOn(deps.repository, 'findById');
    const denied = await call(`/notifications/${input.notificationId}`);
    expect(denied.status).toBe(404); expect(read).not.toHaveBeenCalled();
    expect(denied).toEqual(await call('/notifications/' + '0'.repeat(64)));
  });
  it('rejects absent principal and ambiguous legacy bot identities; accepts only explicit owner wildcard', async () => {
    const { deps, raw, call } = await readFixture();
    vi.mocked(deps.resolvePrincipal).mockResolvedValueOnce(null);
    expect((await call('/runs/flow-1/notifications')).status).toBe(404);
    raw.prepare('UPDATE flow_runs SET origin_bot_id = ?').run('bot-1:owner-1:extra');
    expect((await call(`/notifications/${input.notificationId}`)).status).toBe(404);
    raw.prepare('UPDATE flow_runs SET origin_bot_id = ?').run('bot-1:other');
    vi.mocked(deps.resolveViewScope).mockResolvedValue({ bots: [{ botId: 'bot-1', ownerId: '*' }] });
    expect((await call(`/notifications/${input.notificationId}`)).status).toBe(200);
  });
  it('admin follows existing run override, but notification cannot refer to another workflow', async () => {
    const { deps, raw, call } = await readFixture();
    vi.mocked(deps.resolvePrincipal).mockResolvedValue({ actorId: 'verified-admin', isAdmin: true });
    expect((await call(`/notifications/${input.notificationId}`)).status).toBe(200);
    raw.prepare('UPDATE flow_runs SET workflow_id = ?').run('other-workflow');
    expect((await call(`/notifications/${input.notificationId}`)).status).toBe(404);
    expect((await call('/runs/flow-1/notifications')).status).toBe(404);
  });
  it('permission failures are sanitized and unavailable, not accidental grants', async () => {
    const { deps, call } = await readFixture();
    vi.mocked(deps.resolveViewScope).mockRejectedValue(new Error('secret access service error'));
    const result = await call(`/notifications/${input.notificationId}`);
    expect(result.status).toBe(503); expect(result.cache).toBe('no-store'); expect(JSON.stringify(result.body)).not.toContain('secret');
  });
});
