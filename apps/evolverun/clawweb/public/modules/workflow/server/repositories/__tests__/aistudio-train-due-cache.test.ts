import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { dialectFor } from '@avernet/clawweb-shared/server/db/dialect';
import { MAX_WATCH_EPOCH_SECONDS } from '../../contracts/aistudio-train.js';
import { watchFixture } from '../../contracts/__tests__/aistudio-train.fixture.js';
import { aistudioStateKey, watchStateDescription, type AIStudioStateRow } from '../aistudio-train-state.js';
import { AIStudioTrainWatchRepository } from '../aistudio-train-watch-repository.js';

type Header = Omit<AIStudioStateRow, 'config_yaml'>;
function row(w = watchFixture()): AIStudioStateRow {
  return {
    config_key: aistudioStateKey('aisw:', [w.flowId, w.nodeId, w.attempt]), config_yaml: JSON.stringify(w),
    enabled: 0, version: w.version, description: watchStateDescription(w),
  };
}

function pendingScan() {
  let resolve!: (headers: Header[]) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<Header[]>((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}

// Keep root polling SQL separate from locked transaction reads. Tests control
// when changes become visible to the root, including the commit boundary.
function remote(dbType: 'mysql' | 'zdas', rows: AIStudioStateRow[] = []) {
  const headers = vi.fn(async (): Promise<Header[]> => rows.map(({ config_yaml, ...header }) => header));
  const query = vi.fn(async (sql: string, params: unknown[] = []) => {
    if (sql.includes('FROM flow_runs')) return [{ flow_id: params[0], workflow_id: 'wf-1', origin_bot_id: 'bot:owner', status: 'waiting' }];
    if (sql.includes('config_yaml')) return rows.filter(r => r.description === params[0]);
    if (sql.includes('FROM cm_app_config')) return headers();
    throw new Error(`Unexpected poll SQL: ${sql}`);
  });
  const exec = vi.fn(async () => ({ affectedRows: 1 }));
  const commit = vi.fn(async () => {});
  const db: IDatabase = {
    dbType, dialect: dialectFor(dbType), query: query as IDatabase['query'], exec, close: vi.fn(),
    async transaction(fn) {
      const result = await fn({ ...db, async query<T>(sql: string, params?: unknown[]): Promise<T[]> {
        if (sql.includes('LIMIT 0')) return [];
        if (sql.includes('information_schema.STATISTICS')) return [{ index_name: 'key', column_name: 'config_key', prefix_length: null }] as T[];
        if (sql.includes('FOR UPDATE')) return rows.filter(r => !params || r.config_key === params[0]) as T[];
        throw new Error(`Unexpected transaction SQL: ${sql}`);
      } });
      await commit();
      return result;
    },
  };
  const reader = new AIStudioTrainWatchRepository(db);
  const writer = new AIStudioTrainWatchRepository(db);
  const poll = (owner = 'bot:owner') => reader.findDue(owner, 700, 10);
  return { rows, headers, query, exec, commit, reader, writer, poll };
}

beforeEach(() => { vi.useFakeTimers(); });
afterEach(() => { vi.useRealTimers(); });

describe.each(['mysql', 'zdas'] as const)('%s AIStudio due owner scan', dbType => {
  it('shares a single header-only SQL across 350 concurrent Bots and multiple repositories', async () => {
    const { reader, writer, query } = remote(dbType);
    const pages = await Promise.all(Array.from({ length: 350 }, (_, i) =>
      (i % 2 ? reader : writer).findDue(`bot:${i}`, 700 + i, 1)));
    expect(pages).toEqual(Array.from({ length: 350 }, () => []));
    expect(query).toHaveBeenCalledTimes(1);
    expect(query.mock.calls[0][0]).toContain("config_key,version,enabled,description FROM cm_app_config WHERE config_key LIKE 'aisw:%'");
    expect(query.mock.calls[0][0]).not.toMatch(/config_yaml|LIMIT/i);
  });

  it('uses one scan for 350 sequential empty polls in one second and rescans at 30s, including inactive owners', async () => {
    const { poll, query } = remote(dbType, [row(watchFixture({ ownerBotId: 'bot:0', phase: 'resolved' }))]);
    for (let tick = 0; tick < 50; tick++) {
      for (let i = 0; i < 7; i++) expect(await poll(`bot:${tick * 7 + i}`)).toEqual([]);
      vi.advanceTimersByTime(20);
    }
    expect(query).toHaveBeenCalledTimes(1);
    vi.advanceTimersByTime(29_000);
    expect(await poll('bot:0')).toEqual([]);
    expect(query).toHaveBeenCalledTimes(2);
    for (const [sql] of query.mock.calls) expect(sql).not.toContain('config_yaml');
  });

  it('never lets a stale negative hide a leased or future watch from one-shot MCP discovery', async () => {
    const { reader, poll, rows, headers, query } = remote(dbType);
    expect(await poll()).toEqual([]);
    vi.advanceTimersByTime(29_999);
    const pending = watchFixture({ leaseOwner: 'peer', leaseExpiresAt: 950, nextPollAt: 900 });
    rows.push(row(pending)); // Another ClawWeb process committed inside our TTL.
    expect(await reader.findDue('bot:owner', MAX_WATCH_EPOCH_SECONDS, 1)).toEqual([pending]);
    expect(headers).toHaveBeenCalledTimes(2);
    query.mockClear();
    expect(await poll()).toEqual([]);
    expect(query).not.toHaveBeenCalled();
  });

  it('isolates DB handles and case-sensitive owners; never caches active JSON or run liveness', async () => {
    const idle = remote(dbType);
    const peer = watchFixture({ ownerBotId: 'bot:peer', flowId: 'flow-2', watchId: 'peer', phase: 'polling', nextPollAt: 900 });
    const { poll, rows, query, headers } = remote(dbType, [row(), row(peer)]);
    expect(await idle.poll()).toEqual([]);
    await expect(idle.reader.findDue('bot:owner', 700, 1, { manualPriority: 0, nextPollAt: 700, watchId: '' }))
      .rejects.toThrow(/cursor/);
    expect(await poll('bot:Owner')).toEqual([]);
    expect(query).toHaveBeenCalledTimes(1);
    expect(await Promise.all([poll(), poll(peer.ownerBotId)])).toEqual([[watchFixture()], []]);
    rows[0] = row(watchFixture({ version: 2, leaseOwner: 'worker', leaseExpiresAt: 701 }));
    expect(await poll()).toEqual([]);
    const manual = watchFixture({ version: 3, nextPollAt: 999, manualRequestedAt: 600, manualRequestedBy: 'owner' });
    rows[0] = row(manual);
    expect(await poll()).toEqual([manual]);
    expect(headers).toHaveBeenCalledTimes(1);
    const payloads = query.mock.calls.filter(([sql]) => sql.includes('config_yaml'));
    for (const [sql] of payloads) expect(sql).toContain('BINARY description = BINARY ?');
    const owner = ['aistudio-train-watch:v1:active:bot:owner'];
    expect(payloads.map(([, params]) => params)).toEqual([owner, ['aistudio-train-watch:v1:active:bot:peer'], owner, owner]);
    expect(query.mock.calls.filter(([sql]) => sql.includes('BINARY flow_id = BINARY ?'))).toHaveLength(2);
  });

  it('expires 30s from scan start, not completion or last access', async () => {
    const { poll, headers, rows } = remote(dbType);
    const scan = pendingScan();
    headers.mockReturnValueOnce(scan.promise);
    const first = poll();
    const scanMs = 4_000;
    vi.advanceTimersByTime(scanMs);
    scan.resolve([]);
    expect(await first).toEqual([]);
    rows.push(row()); // External writer, no local invalidation.
    vi.advanceTimersByTime(29_999 - scanMs);
    expect(await poll()).toEqual([]);
    expect(headers).toHaveBeenCalledTimes(1);
    vi.advanceTimersByTime(1);
    expect(await poll()).toEqual([watchFixture()]);
    expect(headers).toHaveBeenCalledTimes(2);
  });

  it('queues one fresh scan behind a slow expired scan without reusing its result', async () => {
    const { poll, headers, rows } = remote(dbType);
    const scan = pendingScan();
    headers.mockReturnValueOnce(scan.promise);
    const first = poll();
    vi.advanceTimersByTime(29_999);
    const shared = poll();
    vi.advanceTimersByTime(1);
    rows.push(row());
    const waiting = Promise.all([poll(), poll('bot:other')]);
    vi.advanceTimersByTime(30_000);
    expect(headers).toHaveBeenCalledTimes(1);
    scan.resolve([]);
    expect(await first).toEqual([]);
    expect(await shared).toEqual([]);
    expect(await waiting).toEqual([[watchFixture()], []]);
    expect(await poll()).toEqual([watchFixture()]);
    expect(headers).toHaveBeenCalledTimes(2);
  });

  it('retries shared SQL failures and validates every header before serving any owner', async () => {
    const { poll, headers, query, rows } = remote(dbType);
    expect(await poll()).toEqual([]);
    vi.advanceTimersByTime(30_000);
    rows.push(row());
    headers.mockRejectedValueOnce(new Error('scan failed'));
    await Promise.all([expect(poll()).rejects.toThrow('scan failed'), expect(poll('bot:other')).rejects.toThrow('scan failed')]);
    expect(headers).toHaveBeenCalledTimes(2);
    const cold = row(watchFixture({ nodeId: 'other', ownerBotId: 'bot:other', phase: 'resolved' }));
    for (const invalid of [{ enabled: 1 }, { config_key: 'aisw:bad' }, { version: '0' }, { description: 'aistudio-train-watch:v1:inactive:bad' }]) {
      headers.mockResolvedValueOnce([row(), { ...cold, ...invalid }]);
      await expect(poll()).rejects.toThrow(/Corrupt AIStudio/);
    }
    expect(query).toHaveBeenCalledTimes(6);
    expect(await poll()).toEqual([watchFixture()]);
    expect(headers).toHaveBeenCalledTimes(7);
  });

  it('propagates malformed active JSON and reads the repaired row immediately', async () => {
    const { rows, poll } = remote(dbType, [{ ...row(), config_yaml: '{' }]);
    await expect(poll()).rejects.toThrow(SyntaxError);
    rows[0] = row();
    expect(await poll()).toEqual([watchFixture()]);
  });

  it('invalidates on committed create, manual and CAS, not on a lost CAS or a failed commit', async () => {
    const { poll, headers, writer, commit, rows, exec } = remote(dbType);
    const w = watchFixture();
    expect(await poll()).toEqual([]);
    vi.advanceTimersByTime(29_999);
    commit.mockImplementationOnce(async () => {
      expect(await poll()).toEqual([]);
      expect(headers).toHaveBeenCalledTimes(1);
      rows.push(row(w));
    });
    expect(await writer.create(w)).toEqual(w);
    expect(await poll()).toEqual([w]);
    expect(headers).toHaveBeenCalledTimes(2);
    const manual = { ...w, version: 2, manualRequestedAt: 600, lastManualRequestedAt: 600, manualRequestedBy: 'owner' };
    exec.mockResolvedValueOnce({ affectedRows: 0 });
    expect(await writer.compareAndSwap(1, manual)).toBe(false);
    expect(await poll()).toEqual([w]);
    expect(headers).toHaveBeenCalledTimes(2);
    commit.mockRejectedValueOnce(new Error('commit failed'));
    await expect(writer.requestManualPoll(1, manual)).rejects.toThrow('commit failed');
    expect(await poll()).toEqual([w]);
    expect(headers).toHaveBeenCalledTimes(2);
    expect(await writer.requestManualPoll(1, manual)).toBe(true);
    rows[0] = row(manual);
    expect(await poll()).toEqual([manual]);
    expect(headers).toHaveBeenCalledTimes(3);
    const retired = { ...manual, version: 3, canceled: true };
    expect(await writer.compareAndSwap(2, retired)).toBe(true);
    rows[0] = row(retired);
    expect(await poll()).toEqual([]);
    expect(headers).toHaveBeenCalledTimes(4);
  });

  it.each(['success', 'failure'])('does not let a pre-commit scan overwrite or evict its replacement on late %s', async outcome => {
    const { poll, headers, writer, rows } = remote(dbType);
    const scan = pendingScan();
    headers.mockReturnValueOnce(scan.promise);
    const earlier = poll();
    await writer.create(watchFixture());
    rows.push(row());
    const fresh = poll();
    expect(headers).toHaveBeenCalledTimes(2);
    expect(await fresh).toEqual([watchFixture()]);
    if (outcome === 'success') {
      scan.resolve([]);
      await earlier;
    } else {
      scan.reject(new Error('old scan failed'));
      await expect(earlier).rejects.toThrow('old scan failed');
    }
    expect(await poll()).toEqual([watchFixture()]);
    expect(headers).toHaveBeenCalledTimes(2);
  });
});
