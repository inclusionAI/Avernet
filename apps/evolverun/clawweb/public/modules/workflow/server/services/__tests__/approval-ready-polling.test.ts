// @vitest-environment node
import { describe, expect, it, vi } from 'vitest';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import type { ApprovalCardRow } from '../../repositories/approval-card-repository.js';
import { ApprovalPollUnavailable, createReadyPoller } from '../approval-ready-polling.js';

type Operations = NonNullable<Parameters<typeof createReadyPoller>[2]>;
const rows = [{ id: 7, message: 'authoritative' }] as ApprovalCardRow[];

function fixture(mode: 'shadow' | 'ready') {
  const tx = {} as IDatabase;
  const transaction = vi.fn((work: (snapshot: IDatabase) => Promise<unknown>) => work(tx));
  const db = { transaction } as unknown as IDatabase;
  const gate = vi.fn<Operations['gate']>().mockResolvedValue(true);
  const baseline = vi.fn<Operations['baseline']>().mockResolvedValue(rows);
  const ready = vi.fn<Operations['ready']>().mockResolvedValue(rows);
  const events: string[] = [];
  const poll = createReadyPoller(db, mode, { gate, baseline, ready }, event => events.push(event));
  return { db, tx, transaction, gate, baseline, ready, events, poll };
}

function latch() {
  let open!: () => void;
  const promise = new Promise<void>(resolve => { open = resolve; });
  return { open, promise };
}

describe('approval ready polling', () => {
  it('compares complete rows in one snapshot and serves the baseline even on mismatch', async () => {
    const { tx, transaction, gate, ready, baseline, poll, events } = fixture('shadow');
    ready.mockResolvedValueOnce([{ ...rows[0], message: 'different' }]);
    expect(await poll(2, 'bot-a')).toBe(rows);
    expect(await poll(2, 'bot-a')).toBe(rows);
    expect(gate).toHaveBeenCalledWith(tx);
    expect(ready).toHaveBeenCalledWith(tx, 2, 'bot-a');
    expect(baseline).toHaveBeenCalledWith(tx, 2, 'bot-a');
    expect(transaction).toHaveBeenCalledWith(expect.any(Function), { isolation: 'repeatable-read' });
    expect(events).toEqual(['shadowMismatch', 'shadowMatch']);
  });

  it('does not retry a failing shadow baseline or leak comparison slots on errors', async () => {
    const { tx, baseline, ready, events, poll } = fixture('shadow');
    baseline.mockRejectedValueOnce(new Error('baseline failed')).mockRejectedValueOnce(new Error('baseline failed'));
    for (let i = 0; i < 2; ++i) await expect(poll(1)).rejects.toBeInstanceOf(ApprovalPollUnavailable);
    expect(baseline.mock.calls).toEqual([[tx, 1, undefined], [tx, 1, undefined]]);
    expect(await poll(1)).toBe(rows);
    expect(ready).toHaveBeenCalledTimes(3);
    expect(events).toEqual(['error', 'error', 'shadowMatch']);
  });

  it('serves a verified empty or nonempty ready result without a baseline read', async () => {
    const { ready, baseline, poll, events } = fixture('ready');
    ready.mockResolvedValueOnce([]);
    expect(await poll(2)).toEqual([]);
    expect(await poll(2)).toBe(rows);
    expect(baseline).not.toHaveBeenCalled();
    expect(events).toEqual(['empty', 'indexed']);
  });

  const failures = ['not caught up', 'gate error', 'index error', 'transaction error'] as const;
  function failOnce({ gate, ready, transaction }: ReturnType<typeof fixture>, failure: typeof failures[number]) {
    if (failure === 'not caught up') gate.mockResolvedValueOnce(false);
    if (failure === 'gate error') gate.mockRejectedValueOnce(new Error('gate'));
    if (failure === 'index error') ready.mockRejectedValueOnce(new Error('index'));
    if (failure === 'transaction error') transaction.mockRejectedValueOnce(new Error('snapshot'));
  }

  it.each(failures)('rejects ready poll without reading baseline on %s and retries on the next poll', async failure => {
    const f = fixture('ready');
    failOnce(f, failure);
    await expect(f.poll(3, 'bot-b')).rejects.toBeInstanceOf(ApprovalPollUnavailable);
    expect(f.ready).toHaveBeenCalledTimes(failure === 'index error' ? 1 : 0);
    expect(f.events).toEqual([failure === 'not caught up' ? 'notReady' : 'error']);
    expect(await f.poll(3, 'bot-b')).toBe(rows);
    expect(f.baseline).not.toHaveBeenCalled();
  });

  describe('shadow contingency reads', () => {
    it.each(failures)('uses a fresh baseline on %s', async failure => {
      const f = fixture('shadow');
      failOnce(f, failure);
      expect(await f.poll(3, 'bot-b')).toBe(rows);
      expect(f.ready).toHaveBeenCalledTimes(failure === 'index error' ? 1 : 0);
      expect(f.baseline.mock.calls).toEqual([[f.db, 3, 'bot-b']]);
      expect(f.events).toEqual([failure === 'not caught up' ? 'notReady' : 'error', 'fallback']);
    });

    it('reports fallback failure as unavailable, releases the slot, and does not return an empty delivery', async () => {
      const { gate, baseline, poll } = fixture('shadow');
      gate.mockResolvedValue(false);
      baseline.mockRejectedValue(new Error('db failed'));
      for (let i = 0; i < 2; ++i) await expect(poll(1)).rejects.toBeInstanceOf(ApprovalPollUnavailable);
      baseline.mockResolvedValue(rows);
      expect(await poll(1)).toBe(rows);
      expect(baseline).toHaveBeenCalledTimes(3);
    });
  });

  it('skips only the optional index read on saturation and keeps both emergency slots independent', async () => {
    const { db, gate, ready, baseline, events, poll } = fixture('shadow');
    const comparing = latch(), releaseComparisons = latch(), fallingBack = latch(), releaseFallbacks = latch();
    let comparisons = 0, fallbacks = 0;
    baseline.mockImplementation(async (connection, _limit, bot) => {
      if (connection === db) {
        if (++fallbacks === 2) fallingBack.open();
        await releaseFallbacks.promise;
      } else if (bot === 'comparing') {
        if (++comparisons === 2) comparing.open();
        await releaseComparisons.promise;
      }
      return rows;
    });
    const samples = Promise.all([poll(1, 'comparing'), poll(1, 'comparing')]);
    try {
      await Promise.race([comparing.promise, samples]);
      expect(await Promise.all([poll(1, 'healthy'), poll(1, 'healthy')])).toEqual([rows, rows]);
      expect(ready).toHaveBeenCalledTimes(2);
      expect(events).toEqual(['shadowSkipped', 'shadowSkipped']);

      gate.mockResolvedValue(false);
      const contingencies = Promise.all([poll(1), poll(1)]);
      try {
        await Promise.race([fallingBack.promise, contingencies]);
        await expect(poll(1)).rejects.toBeInstanceOf(ApprovalPollUnavailable);
        expect(fallbacks).toBe(2);
        expect(events.filter(e => e === 'busy')).toHaveLength(1);
        gate.mockResolvedValue(true);
        // Even when both pools are occupied, a healthy poll gets an authoritative response.
        expect(await poll(1, 'healthy')).toBe(rows);
        expect(events.at(-1)).toBe('shadowSkipped');
      } finally { releaseFallbacks.open(); }
      expect(await contingencies).toEqual([rows, rows]);
    } finally { releaseComparisons.open(); }
    expect(await samples).toEqual([rows, rows]);
    expect(await poll(1)).toBe(rows);
    expect(ready).toHaveBeenCalledTimes(3);
    expect(events.filter(e => e === 'shadowMatch')).toHaveLength(3);
  });
});
