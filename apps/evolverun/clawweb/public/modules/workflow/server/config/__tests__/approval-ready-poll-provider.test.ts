// @vitest-environment node
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createReadyPollPolicyProvider } from '../approval-ready-poll-provider.js';
import { APPROVAL_READY_POLLING_KEY as key } from '../approval-ready-polling.js';

const row = { config_key: key, enabled: 1, config_yaml: 'true' };
const provisional = { ...row, config_yaml: 'mode: ready\nbots: all\nglobal: true' };
const tick = () => vi.advanceTimersByTimeAsync(10_000);
const flush = () => vi.advanceTimersByTimeAsync(0);

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(settle => { resolve = settle; });
  return { promise, resolve };
}

describe('ready polling config refresh', () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it('starts unknown, does not overlap slow reads, and ignores a late result after stop', async () => {
    const slow = deferred<typeof row>();
    const stopping = deferred<typeof row>();
    const findByKey = vi.fn().mockReturnValueOnce(slow.promise).mockReturnValueOnce(stopping.promise);
    const p = createReadyPollPolicyProvider({ findByKey });
    const initial = p.current();
    expect(initial.mode).toBe('unknown');
    p.start(); p.start();
    await tick();
    expect(p.current()).toBe(initial);
    expect(findByKey.mock.calls).toEqual([[key]]);
    slow.resolve(row); await flush();
    const on = p.current();
    expect(on.mode).toBe('ready');
    await tick(); await tick();
    expect(findByKey.mock.calls).toEqual([[key], [key]]);
    expect(p.current()).toBe(on);
    p.stop();
    expect(p.current().mode).toBe('unknown');
    stopping.resolve(row); await flush();
    expect(p.current().mode).toBe('unknown');
    expect(vi.getTimerCount()).toBe(0);
    await tick(); expect(findByKey).toHaveBeenCalledTimes(2);
  });

  it.each([
    ['missing', null], ['disabled', { ...row, enabled: 0 }], ['false', { ...row, config_yaml: 'false' }],
    ['noncanonical key', { ...row, config_key: key.toUpperCase() }],
    ['malformed YAML', { ...row, config_yaml: '[' }], ['provisional mapping', provisional],
  ] as const)('turns a previously enabled policy off after reading %s', async (_kind, off) => {
    const findByKey = vi.fn().mockResolvedValue(row);
    const p = createReadyPollPolicyProvider({ findByKey });
    p.start(); await flush();
    const first = p.current();
    expect(first.mode).toBe('ready');
    findByKey.mockResolvedValueOnce({ ...row, config_yaml: 'true # Same policy' });
    await tick(); expect(p.current()).toBe(first);
    findByKey.mockResolvedValueOnce(off);
    await tick(); expect(p.current().mode).toBe('off');
    await tick(); expect(p.current()).toEqual(first); expect(p.current()).not.toBe(first);
    p.stop();
  });

  it('never opts in from a provisional mapping or a failed initial read', async () => {
    const findByKey = vi.fn().mockRejectedValueOnce(new Error('unavailable')).mockResolvedValueOnce(provisional)
      .mockResolvedValue(row);
    const p = createReadyPollPolicyProvider({ findByKey });
    p.start(); await flush();
    expect(p.current().mode).toBe('unknown');
    await tick(); expect(p.current().mode).toBe('off');
    await tick(); expect(p.current().mode).toBe('ready');
    p.stop();
  });

  it('retains confirmed ON through SQL read failures until a successful off value arrives', async () => {
    const findByKey = vi.fn().mockResolvedValueOnce(row).mockRejectedValueOnce(new Error('unavailable'))
      .mockRejectedValueOnce(new Error('unavailable'))
      .mockResolvedValue({ ...row, config_yaml: 'false' });
    const p = createReadyPollPolicyProvider({ findByKey });
    p.start(); await flush();
    const on = p.current();
    expect(on.mode).toBe('ready');
    for (let i = 0; i < 2; i++) {
      await tick(); expect(p.current()).toBe(on);
    }
    await tick(); expect(p.current().mode).toBe('off');
    p.stop();
  });

  it('refreshes separate instances independently; request volume does not change read frequency', async () => {
    const findByKey = vi.fn().mockResolvedValue(row);
    const a = createReadyPollPolicyProvider({ findByKey }), b = createReadyPollPolicyProvider({ findByKey });
    a.start(); await vi.advanceTimersByTimeAsync(5_000);
    b.start(); await flush();
    expect([a.current().mode, b.current().mode]).toEqual(['ready', 'ready']);
    findByKey.mockResolvedValue({ ...row, config_yaml: 'false' });
    await vi.advanceTimersByTimeAsync(5_000);
    for (let i = 0; i < 1000; i++) { a.current(); b.current(); }
    expect([a.current().mode, b.current().mode]).toEqual(['off', 'ready']);
    await vi.advanceTimersByTimeAsync(5_000);
    expect(b.current()).toEqual(a.current());
    expect(findByKey.mock.calls).toEqual([[key], [key], [key], [key]]);
    a.stop(); await tick(); expect(findByKey).toHaveBeenCalledTimes(5);
    b.stop(); expect(vi.getTimerCount()).toBe(0);
  });
});
