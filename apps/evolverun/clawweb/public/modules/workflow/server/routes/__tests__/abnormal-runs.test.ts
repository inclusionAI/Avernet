// @vitest-environment node
import { once } from 'node:events';
import type { Server } from 'node:http';
import type { AddressInfo } from 'node:net';
import express from 'express';
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AbnormalRunPage, AbnormalRunReader } from '../../contracts/abnormal-runs.js';
import { createAbnormalRunService } from '../../services/abnormal-run-service.js';
import { createAbnormalRunsRouter } from '../abnormal-runs.js';

const baseTime = 1_790_000_000;
const scope = { bots: [{ botId: 'support', ownerId: 'team' }] };
const sample = {
  runId: 'run-1', workflowVersion: 4, engine: null, matchCount: 2,
  node: { id: 'llm', title: '分析节点', attempt: 2, startedAt: baseTime - 1800, elapsedSeconds: 1800 },
};
const empty: AbnormalRunPage = { items: [], nextCursor: null };

describe('GET workflow abnormal runs', () => {
  let server: Server;
  let url: string;
  const list = vi.fn<AbnormalRunReader['list']>();
  const clock = vi.fn(() => baseTime * 1000);
  const resolveScope = vi.fn(async (_workflowId: string, actor: string) => actor === 'viewer' ? scope : 'deny' as const);
  const actors = {
    'viewer-session': { actorId: 'viewer', isAdmin: false },
    'outsider-session': { actorId: 'outsider', isAdmin: false },
    'admin-session': { actorId: 'admin', isAdmin: true },
  };
  beforeAll(async () => {
    const app = express();
    app.use('/api/workflows', createAbnormalRunsRouter({
      service: createAbnormalRunService({ list }),
      resolvePrincipal: async req => actors[req.header('x-fixture-verified-session')] ?? null,
      resolveViewScope: resolveScope,
      now: clock,
    }));
    server = app.listen(0, '127.0.0.1');
    await once(server, 'listening');
    url = `http://127.0.0.1:${(server.address() as AddressInfo).port}/api/workflows`;
  });
  beforeEach(() => {
    list.mockReset().mockResolvedValue(empty);
    resolveScope.mockClear();
    clock.mockReset().mockReturnValue(baseTime * 1000);
  });
  afterAll(async () => { await new Promise<void>((resolve, reject) => server.close(error => error ? reject(error) : resolve())); });
  const request = (suffix = '', session = 'viewer-session', workflow = 'example') => fetch(
    `${url}/${workflow}/abnormal-runs${suffix}`, { headers: { 'x-fixture-verified-session': session } },
  );

  it('scopes the query to the verified caller and returns only read evidence', async () => {
    list.mockResolvedValueOnce({ items: [sample], nextCursor: null });
    const response = await request('?query=%20%E5%88%86%E6%9E%90%20&limit=3');
    expect(response.status).toBe(200);
    expect(response.headers.get('cache-control')).toBe('no-store');
    expect(resolveScope).toHaveBeenCalledWith('example', 'viewer');
    expect(list).toHaveBeenCalledExactlyOnceWith({
      workflowId: 'example', scope, observedAt: baseTime, thresholdSeconds: 1800,
      limit: 3, cursor: null, query: '分析',
    });
    expect(await response.json()).toEqual({ observedAt: baseTime, thresholdSeconds: 1800, items: [sample], nextCursor: null });
  });

  it('rejects unverified identity even if headers and cookies claim valid users, and denies out-of-scope callers', async () => {
    const response = await fetch(`${url}/example/abnormal-runs`, { headers: { 'x-user-id': 'admin', cookie: 'staff_id=viewer' } });
    expect(response.status).toBe(401);
    expect(response.headers.get('cache-control')).toBe('no-store');
    expect((await request('', 'outsider-session')).status).toBe(403);
    expect(list).not.toHaveBeenCalled();
  });

  it('lets only authenticated host admins query the full workflow scope', async () => {
    expect((await request('', 'admin-session')).status).toBe(200);
    expect(resolveScope).not.toHaveBeenCalled();
    expect(list).toHaveBeenCalledWith(expect.objectContaining({ scope: 'all', limit: 20 }));
  });

  it('keeps observation time, rechecks permission on page reads and rejects a cursor from another filter', async () => {
    const key = { nodeStartedAt: sample.node.startedAt, runId: sample.runId };
    list.mockResolvedValueOnce({ items: [sample], nextCursor: key });
    const first = await request('?query=llm');
    const { nextCursor } = await first.json();
    expect(typeof nextCursor).toBe('string');
    clock.mockReturnValue((baseTime + 60) * 1000);
    const suffix = `?query=llm&cursor=${nextCursor}`;
    const second = await request(suffix);
    expect(second.status).toBe(200);
    expect((await second.json()).observedAt).toBe(baseTime);
    expect(list).toHaveBeenLastCalledWith(expect.objectContaining({ observedAt: baseTime, cursor: key }));
    expect(resolveScope).toHaveBeenCalledTimes(2);
    expect((await request(suffix, 'outsider-session')).status).toBe(403);
    expect((await request(suffix, 'viewer-session', 'other-workflow')).status).toBe(400);
    expect((await request(`?query=other&cursor=${nextCursor}`)).status).toBe(400);
    expect(list).toHaveBeenCalledTimes(2);
  });

  it.each([['padded', 'legacy key '], ['255 supplementary characters', '𠮷'.repeat(255)]])('round-trips a stored Run ID (%s)', async (_label, runId) => {
    const key = { nodeStartedAt: sample.node.startedAt, runId };
    list.mockResolvedValueOnce({ items: [{ ...sample, runId }], nextCursor: key });
    const first = await request();
    expect(first.status).toBe(200);
    const { nextCursor } = await first.json();
    expect((await request(`?cursor=${nextCursor}`)).status).toBe(200);
    expect(list).toHaveBeenLastCalledWith(expect.objectContaining({ cursor: key }));
  });

  it.each(['?limit=0', '?limit=51', '?limit=1&limit=2', '?query=x&query=y', '?query[0]=x', '?cursor=', '?cursor=malformed', '?botOwnerId=admin'])(
    'returns a bounded validation error for %s', async suffix => {
      expect((await request(suffix)).status).toBe(400);
      expect(list).not.toHaveBeenCalled();
    },
  );

  it('keeps unavailable separate from a healthy empty result without leaking storage errors', async () => {
    list.mockRejectedValueOnce(new Error('private error information'));
    const unavailable = await request();
    expect(unavailable.status).toBe(503);
    expect(await unavailable.json()).toEqual({ error: 'Abnormal runs unavailable' });
    const healthy = await request();
    expect(await healthy.json()).toEqual({ observedAt: baseTime, thresholdSeconds: 1800, items: [], nextCursor: null });
  });
});
