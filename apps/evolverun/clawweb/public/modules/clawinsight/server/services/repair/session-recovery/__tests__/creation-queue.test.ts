import { expect, it } from 'vitest';
import { RecoveryCreationQueue } from '../creation-queue.js';

function deferred() { let resolve!: () => void; const promise = new Promise<void>(done => { resolve = done; }); return { promise, resolve }; }
const options = { max_waiting: 3, wait_timeout_ms: 1000 };

it('runs one creation at a time in FIFO order and moves straight to the next after failure', async () => {
  const queue = new RecoveryCreationQueue(), release = deferred(), entered = deferred(), order: string[] = [];
  const failure = new Error('write failed');
  const first = queue.run(options, async () => { order.push('first'); entered.resolve(); await release.promise; throw failure; });
  const rejected = expect(first).rejects.toBe(failure); await entered.promise;
  const second = queue.run(options, async () => { order.push('second'); return 2; });
  const third = queue.run(options, async () => { order.push('third'); return 3; });
  expect(order).toEqual(['first']); release.resolve();
  await rejected; expect(await Promise.all([second, third])).toEqual([2, 3]);
  expect(order).toEqual(['first', 'second', 'third']);
});

it('counts only waiting requests against queue length and allows an idle worker with zero waiting slots', async () => {
  const queue = new RecoveryCreationQueue(), release = deferred(), entered = deferred();
  const active = queue.run({ ...options, max_waiting: 0 }, async () => { entered.resolve(); await release.promise; });
  await entered.promise;
  await expect(queue.run({ ...options, max_waiting: 0 }, async () => 'never')).rejects.toMatchObject({ reason: 'queue_full', status: 503 });
  release.resolve(); await active;
  await expect(queue.run({ ...options, max_waiting: 0 }, async () => 'idle')).resolves.toBe('idle');
});

it('expires a waiting request without starting it later or timing out an active creation', async () => {
  const queue = new RecoveryCreationQueue(), entered = deferred(), release = deferred();
  let ran = false;
  const active = queue.run({ ...options, wait_timeout_ms: 10 }, async () => { entered.resolve(); await release.promise; return 'committed'; });
  await entered.promise;
  await expect(queue.run({ ...options, wait_timeout_ms: 25 }, async () => { ran = true; })).rejects.toMatchObject({ reason: 'queue_timeout' });
  expect(ran).toBe(false); release.resolve(); expect(await active).toBe('committed');
  await queue.run(options, async () => {}); expect(ran).toBe(false);
});

it('removes a canceled waiter, freeing its place without canceling active persistence', async () => {
  const queue = new RecoveryCreationQueue(), entered = deferred(), release = deferred(), controller = new AbortController();
  let canceledRan = false;
  const active = queue.run(options, async () => { entered.resolve(); await release.promise; }); await entered.promise;
  const waiting = queue.run({ ...options, max_waiting: 1 }, async () => { canceledRan = true; }, controller.signal);
  const rejected = expect(waiting).rejects.toMatchObject({ code: 'recovery_creation_canceled' }); controller.abort(); await rejected;
  const next = queue.run({ ...options, max_waiting: 1 }, async () => 'next');
  release.resolve(); await active; expect(await next).toBe('next'); expect(canceledRan).toBe(false);
});

it('rejects an already canceled request before it can start', async () => {
  const controller = new AbortController(); controller.abort();
  await expect(new RecoveryCreationQueue().run(options, async () => { throw new Error('must not start'); }, controller.signal))
    .rejects.toMatchObject({ code: 'recovery_creation_canceled' });
});
