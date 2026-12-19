// @vitest-environment node
import { setImmediate as nextCheckPhase } from 'node:timers/promises';
import { describe, expect, it, vi } from 'vitest';
import { batchReadyPolls, MAX_PENDING_READY_KEYS } from '../approval-ready-batch.js';
import type { ReaderService } from '../approval-ready-polling.js';

type Rows = Awaited<ReturnType<ReaderService>>;
const rows = [{ id: 7 }] as Rows;

describe('ready poll admission before dispatch', () => {
  it('joins through microtasks, starts at the first immediate, caches neither hits nor misses', async () => {
    const read = vi.fn<ReaderService>().mockResolvedValueOnce(rows).mockResolvedValueOnce([]).mockResolvedValueOnce(rows);
    const poll = batchReadyPolls(read);
    const a = poll(1, 'bot');
    await Promise.resolve();
    const b = poll(1, 'bot');
    expect(read).not.toHaveBeenCalled();
    await nextCheckPhase();
    expect(read.mock.calls).toEqual([[1, 'bot']]);
    expect(await Promise.all([a, b])).toEqual([rows, rows]);
    expect(await poll(1, 'bot')).toEqual([]);
    expect(await poll(1, 'bot')).toEqual(rows);
    expect(read).toHaveBeenCalledTimes(3);
  });

  it('starts a fresh read even while the previous read of the same key is unresolved', async () => {
    let finish!: (value: Rows) => void;
    const read = vi.fn<ReaderService>().mockReturnValueOnce(new Promise(resolve => { finish = resolve; })).mockResolvedValue([]);
    const poll = batchReadyPolls(read);
    const first = poll(1);
    try {
      await nextCheckPhase();
      expect(read).toHaveBeenCalledTimes(1);
      const late = poll(1);
      await nextCheckPhase();
      expect(read).toHaveBeenCalledTimes(2);
      expect(await late).toEqual([]);
    } finally { finish(rows); }
    expect(await first).toEqual(rows);
  });

  it('detaches the whole batch before the first reader can re-enter for another queued key', async () => {
    let reentered!: Promise<Rows>;
    const read = vi.fn<ReaderService>();
    const poll = batchReadyPolls(read);
    read.mockImplementationOnce(async () => { reentered = poll(2); return rows; })
      .mockResolvedValueOnce(rows).mockResolvedValue([]);
    expect(await Promise.all([poll(1), poll(2)])).toEqual([rows, rows]);
    expect(await reentered).toEqual([]);
    expect(read.mock.calls.map(([limit]) => limit)).toEqual([1, 2, 2]);
  });

  it.each(['reject', 'throw'])('propagates a %s to both waiters without losing other keys or the retry', async failure => {
    const error = new Error('unavailable');
    const read = vi.fn<ReaderService>().mockResolvedValue(rows);
    if (failure === 'throw') read.mockImplementationOnce(() => { throw error; });
    else read.mockRejectedValueOnce(error);
    const poll = batchReadyPolls(read);
    expect(await Promise.allSettled([poll(1), poll(1), poll(2)])).toEqual([
      { status: 'rejected', reason: error }, { status: 'rejected', reason: error }, { status: 'fulfilled', value: rows },
    ]);
    expect(await poll(1)).toEqual(rows);
    expect(read.mock.calls.map(([limit]) => limit)).toEqual([1, 2, 1]);
  });

  it('bypasses scheduling for new keys at capacity; queued duplicates still join', async () => {
    const read = vi.fn<ReaderService>().mockResolvedValue([]);
    const poll = batchReadyPolls(read);
    const queued = Array.from({ length: MAX_PENDING_READY_KEYS }, (_, i) => poll(1, String(i)));
    queued.push(poll(1, '0'), poll(1, 'overflow'), poll(1, 'overflow'));
    expect(read.mock.calls).toEqual([[1, 'overflow'], [1, 'overflow']]);
    await Promise.all(queued);
    expect(read).toHaveBeenCalledTimes(MAX_PENDING_READY_KEYS + 2);
    await Promise.all([poll(1, 'overflow'), poll(1, 'overflow')]);
    expect(read).toHaveBeenCalledTimes(MAX_PENDING_READY_KEYS + 3);
  });
});
