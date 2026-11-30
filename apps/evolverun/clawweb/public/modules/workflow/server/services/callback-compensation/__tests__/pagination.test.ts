import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fixture, type Fixture, NOW } from './fixture.js';
import type { PreviewInput } from '../types.js';
let f: Fixture;
const range: PreviewInput = { configId: 'callback-string-id', from: new Date(NOW - 86_400_000).toISOString(), to: new Date(NOW).toISOString() };
beforeEach(() => { f = fixture(); f.config('callback-string-id', { notify_on: '["workflow_succeeded","workflow_failed","workflow_cancelled"]' }); });
afterEach(async () => { vi.restoreAllMocks(); await f.close(); });
const id = (i: number) => `flow-${String(i).padStart(3, '0')}`;

describe('SQL-bounded, filtered keyset time-range preview pages', () => {
  it('filters terminal aliases and ANY terminal log in SQL before loading only page snapshots/nodes', async () => {
    for (let i = 0; i < 120; i++) f.run(id(i));
    for (let i = 0; i < 90; i++) f.log({ flow_id: id(i), status: ['failed', 'unknown', 'pending'][i % 3],
      config_id: `deleted-${i}`, notify_event: ['workflow_succeeded', 'workflow_failed', 'workflow_cancelled'][i % 3] });
    f.run('running', { status: 'running' }); f.run('timed-out', { status: 'timed_out' });
    f.run('too-old', { completed_at: NOW / 1000 - 90_000 }); f.run('other-workflow', { workflow_id: 'other' });
    const reads = vi.spyOn(f.db, 'query'), writes = vi.spyOn(f.db, 'exec'); const s = f.service();
    const preview = await s.preview('wf', 'admin', { ...range, limit: 7 });
    expect(preview.items.map(item => item.flowId)).toEqual(Array.from({ length: 7 }, (_, i) => id(90 + i)));
    expect(preview.nextCursor).toBeTypeOf('string'); expect(writes).not.toHaveBeenCalled(); expect(f.calls).toHaveLength(0);
    const candidates = reads.mock.calls.filter(([sql]) => sql.includes('SELECT r.flow_id, r.completed_at'));
    expect(candidates).toHaveLength(1); const [sql, params] = candidates[0];
    expect(sql).toContain("r.status IN ('succeeded', 'completed', 'failed', 'cancelled', 'canceled', 'aborted')");
    expect(sql).toContain('NOT EXISTS (SELECT 1 FROM http_callback_logs'); expect(sql).toContain('h.workflow_id = r.workflow_id');
    expect(sql).toContain('h.flow_id = r.flow_id'); expect(sql).toContain("h.notify_event IN ('workflow_succeeded', 'workflow_failed', 'workflow_cancelled')");
    expect(sql).toMatch(/ORDER BY r.completed_at, r.flow_id LIMIT \?/); expect(params?.at(-1)).toBe(8);
    expect(sql).not.toMatch(/OFFSET|COUNT\(|h\.status|h\.config_id|h\.callback_url/);
    const snapshotReads = reads.mock.calls.filter(([query]) => query.includes('FROM flow_runs WHERE workflow_id'));
    const nodeReads = reads.mock.calls.filter(([query]) => query.includes('FROM node_executions'));
    expect(snapshotReads).toHaveLength(7); expect(nodeReads).toHaveLength(7);
    expect(snapshotReads.map(([, params]) => params?.[1])).toEqual(preview.items.map(item => item.flowId));
    expect(reads.mock.calls.findIndex(([query]) => query === sql)).toBeLessThan(reads.mock.calls.findIndex(([query]) => query.includes('FROM node_executions')));
  });
  it('traverses >100 matches with stable completion-time/flow tie breaks, no OFFSET or total count', async () => {
    for (let i = 0; i < 123; i++) f.run(id(i), { completed_at: NOW / 1000 - 100 + Math.floor(i / 3) });
    const reads = vi.spyOn(f.db, 'query'), s = f.service(); const seen: string[] = []; let cursor: string | undefined;
    do {
      const page = await s.preview('wf', 'admin', { ...range, limit: 11, ...(cursor ? { cursor } : {}) });
      expect(page.items.length).toBeLessThanOrEqual(11); seen.push(...page.items.map(item => item.flowId)); cursor = page.nextCursor;
    } while (cursor);
    expect(seen).toEqual(Array.from({ length: 123 }, (_, i) => id(i))); expect(new Set(seen).size).toBe(123);
    const scans = reads.mock.calls.filter(([sql]) => sql.includes('SELECT r.flow_id, r.completed_at'));
    expect(scans).toHaveLength(12); expect(scans.slice(1).every(([sql]) => sql.includes('r.completed_at > ? OR (r.completed_at = ? AND r.flow_id > ?)'))).toBe(true);
    expect(scans.some(([sql]) => /OFFSET|COUNT\(/.test(sql))).toBe(false);
  });
  it('pagination is stable when a previously displayed item is executed and excluded before the next page', async () => {
    for (let i = 0; i < 6; i++) f.run(id(i)); const s = f.service();
    const first = await s.preview('wf', 'admin', { ...range, limit: 2 });
    await s.execute('wf', 'admin', { configId: range.configId, flowId: first.items[0].flowId, itemId: first.items[0].itemId, reason: 'Reviewed notification recovery' });
    const second = await s.preview('wf', 'admin', { ...range, limit: 2, cursor: first.nextCursor });
    expect(second.items.map(i => i.flowId)).toEqual([id(2), id(3)]);
    const fresh = await s.preview('wf', 'admin', { ...range, limit: 2 }); expect(fresh.items.map(i => i.flowId)).toEqual([id(1), id(2)]);
  });
  it.each([undefined, 1, 20, 50])('default/max page limit %s bounds candidates and detail loads, no cursor when no extra row', async limit => {
    const size = limit ?? 20; for (let i = 0; i < size; i++) f.run(id(i));
    const preview = await f.service().preview('wf', 'admin', { ...range, ...(limit ? { limit } : {}) });
    expect(preview.items).toHaveLength(size); expect(preview).not.toHaveProperty('nextCursor');
  });
  it.each([0, -1, 51, 1.5, NaN, Infinity, null, '20'])('rejects invalid page limit %j before any snapshots', async limit => {
    const reads = vi.spyOn(f.db, 'query');
    await expect(f.service().preview('wf', 'admin', { ...range, limit } as PreviewInput)).rejects.toMatchObject({ code: 'INVALID_PAGE_LIMIT' });
    expect(reads.mock.calls.some(([sql]) => sql.includes('FROM node_executions'))).toBe(false);
  });
  it.each(['', 'bad=', 'not-a-cursor', ...[
    {}, [], [NOW / 1000], [NOW / 1000, 'flow', 'extra'], ['123', 'flow'], [1.5, 'flow'], [-1, 'flow'],
    [Number.MAX_SAFE_INTEGER + 1, 'flow'], [NOW / 1000, ''], [NOW / 1000, '  '], [NOW / 1000, 'x'.repeat(256)],
    [NOW / 1000 - 90_000, 'flow'], [NOW / 1000 + 1, 'flow'],
  ].map(value => Buffer.from(JSON.stringify(value)).toString('base64url'))])('rejects malformed/noncanonical/out-of-range cursor %j', async cursor => {
    await expect(f.service().preview('wf', 'admin', { ...range, cursor })).rejects.toMatchObject({ code: 'INVALID_CURSOR' });
  });
  it('the cursor does not replace workflow or time-range constraints; known node/start logs do not suppress', async () => {
    f.run('start-bound', { completed_at: NOW / 1000 - 86_400 }); f.run('end-bound', { status: 'aborted', completed_at: NOW / 1000 });
    f.log({ flow_id: 'start-bound', notify_event: 'workflow_started' }); f.log({ flow_id: 'end-bound', notify_event: 'node_succeeded' });
    f.run('other', { workflow_id: 'other' }); const s = f.service();
    const first = await s.preview('wf', 'admin', { ...range, limit: 1 }); expect(first.items[0].flowId).toBe('start-bound');
    const second = await s.preview('wf', 'admin', { ...range, limit: 1, cursor: first.nextCursor });
    expect(second.items[0].flowId).toBe('end-bound'); expect(second).not.toHaveProperty('nextCursor');
  });
  it('explicit flow IDs allow logged terminal resends and retain nonterminal results but reject pagination or mixed selectors', async () => {
    f.run('done'); f.run('running', { status: 'running' }); f.log({ flow_id: 'done' }); const s = f.service();
    expect((await s.preview('wf', 'admin', { configId: range.configId, flowIds: ['done', 'running'] })).items.map(i => i.status))
      .toEqual(['eligible', 'ineligible']);
    for (const extra of [{ limit: 1 }, { cursor: 'anything' }, { from: range.from, to: range.to }])
      await expect(s.preview('wf', 'admin', { configId: range.configId, flowIds: ['done'], ...extra })).rejects.toMatchObject({ code: 'AMBIGUOUS_RANGE' });
  });
});
