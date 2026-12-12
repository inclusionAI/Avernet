// @vitest-environment node
import { createHash } from 'node:crypto';
import { once } from 'node:events';
import type { Server } from 'node:http';
import type { AddressInfo } from 'node:net';
import express from 'express';
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AbnormalRunItem } from '../../../shared/abnormal-runs.js';
import type { AbnormalRunPage, AbnormalRunReader } from '../../contracts/abnormal-runs.js';
import { createAbnormalRunService } from '../../services/abnormal-run-service.js';
import { createAbnormalRunsRouter } from '../abnormal-runs.js';

const baseTime = 1_790_000_000;
const scope = { bots: [{ botId: 'support', ownerId: 'team' }] };
const sample = {
  runId: 'run-1', workflowVersion: 4, engine: null, matchCount: 2,
  node: { id: 'llm', title: '分析节点', attempt: 2, startedAt: baseTime - 1800, elapsedSeconds: 1800 },
};
const idleSample = {
  kind: 'flow-no-running-node', runId: 'idle-1', workflowVersion: 4, engine: null,
  flow: { startedAt: baseTime - 21_600, elapsedSeconds: 21_600, runningNodeCount: 0, hasNodeHistory: false, lastFinishedNode: null },
} satisfies AbnormalRunItem;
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
    const key = { sortStartedAt: sample.node.startedAt, runId: sample.runId };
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
    const key = { sortStartedAt: sample.node.startedAt, runId };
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

  it('continues a node-only cursor issued before typed detection was added', async () => {
    const filter = createHash('sha256').update(JSON.stringify(['example', 'llm'])).digest('base64url');
    const cursor = Buffer.from(JSON.stringify({
      nodeStartedAt: sample.node.startedAt, runId: sample.runId, observedAt: baseTime, filter,
    })).toString('base64url');
    expect((await request(`?query=llm&cursor=${cursor}`)).status).toBe(200);
    expect(list).toHaveBeenCalledWith(expect.objectContaining({ cursor: { sortStartedAt: sample.node.startedAt, runId: sample.runId } }));
  });

  it.each([['all', '', 21_600], ['flow-no-running-node', '', 21_600], ['all', '&flowThresholdSeconds=1800', 1800],
    ['flow-no-running-node', '&flowThresholdSeconds=604800', 604_800]] as const)(
    'applies %s flow threshold %s to the authorized request (%d seconds)', async (kind, extra, seconds) => {
      const items = kind === 'all' ? [idleSample, { ...sample, kind: 'node-long-running' as const }] : [idleSample];
      list.mockResolvedValueOnce({ items, nextCursor: null });
      const response = await request(`?kind=${kind}${extra}`);
      expect(response.status).toBe(200);
      expect(response.headers.get('cache-control')).toBe('no-store');
      expect(list).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ scope, kind, flowThresholdSeconds: seconds, thresholdSeconds: 1800 }));
      expect(await response.json()).toEqual({ observedAt: baseTime, thresholdSeconds: 1800, flowThresholdSeconds: seconds, items, nextCursor: null });
    },
  );

  it('binds new cursors to the kind and effective flow threshold, and still enforces permission', async () => {
    const cursor = { sortStartedAt: idleSample.flow.startedAt, runId: idleSample.runId };
    list.mockResolvedValueOnce({ items: [idleSample], nextCursor: cursor });
    const first = await request('?kind=all');
    const { nextCursor } = await first.json();
    clock.mockReturnValue((baseTime + 300) * 1000);
    const page = `&cursor=${nextCursor}`;
    const next = await request(`?kind=all&flowThresholdSeconds=21600${page}`);
    expect(next.status).toBe(200);
    expect((await next.json()).observedAt).toBe(baseTime);
    expect(list).toHaveBeenLastCalledWith(expect.objectContaining({ kind: 'all', cursor, observedAt: baseTime }));
    expect((await request(`?kind=all&flowThresholdSeconds=21600${page}`, 'outsider-session')).status).toBe(403);
    expect((await request(`?kind=flow-no-running-node${page}`)).status).toBe(400);
    expect((await request(`?kind=all&flowThresholdSeconds=10800${page}`)).status).toBe(400);
    expect((await request(`?cursor=${nextCursor}`)).status).toBe(400);
    expect(list).toHaveBeenCalledTimes(2);
    expect(resolveScope).toHaveBeenCalledTimes(3);
  });

  it('accepts explicit node-only mode without a flow threshold', async () => {
    const response = await request('?kind=node-long-running');
    expect(response.status).toBe(200);
    expect(list).toHaveBeenCalledWith(expect.objectContaining({ kind: 'node-long-running', thresholdSeconds: 1800 }));
    expect(await response.json()).not.toHaveProperty('flowThresholdSeconds');
  });

  it.each([
    '?kind=unknown', '?kind=all&kind=all', '?kind=', '?kind[0]=all', '?flowThresholdSeconds=21600',
    '?kind=node-long-running&flowThresholdSeconds=21600', '?kind=all&flowThresholdSeconds=',
    '?kind=all&flowThresholdSeconds=1799', '?kind=all&flowThresholdSeconds=606600', '?kind=all&flowThresholdSeconds=21601',
    '?kind=all&flowThresholdSeconds=1800.0', '?kind=all&flowThresholdSeconds=18e2',
    '?kind=all&flowThresholdSeconds[]=21600', '?kind=all&flowThresholdSeconds=21600&flowThresholdSeconds=21600',
  ])('rejects invalid detection filters: %s', async suffix => {
    expect((await request(suffix)).status).toBe(400);
    expect(list).not.toHaveBeenCalled();
  });

  it('keeps unavailable separate from a healthy empty result without leaking storage errors', async () => {
    list.mockRejectedValueOnce(new Error('private error information'));
    const unavailable = await request();
    expect(unavailable.status).toBe(503);
    expect(await unavailable.json()).toEqual({ error: 'Abnormal runs unavailable' });
    const healthy = await request();
    expect(await healthy.json()).toEqual({ observedAt: baseTime, thresholdSeconds: 1800, items: [], nextCursor: null });
  });
});
