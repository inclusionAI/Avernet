import { EventEmitter } from 'node:events';
import { expect, it } from 'vitest';
import { withRequestCancellation } from '../request-cancellation.js';

it('cancels pending work on client disconnect and detaches the response listener', async () => {
  const req = { aborted: false }, res = Object.assign(new EventEmitter(), { writableEnded: false, destroyed: false });
  const result = withRequestCancellation(req as any, res as any, signal => new Promise(resolve => {
    signal.addEventListener('abort', () => resolve('removed from queue'), { once: true });
  }));
  res.emit('close'); expect(await result).toBe('removed from queue'); expect(res.listenerCount('close')).toBe(0);
});

it('does not mistake a completed response close for cancellation', async () => {
  const req = { aborted: false }, res = Object.assign(new EventEmitter(), { writableEnded: true, destroyed: false });
  await withRequestCancellation(req as any, res as any, async signal => { res.emit('close'); expect(signal.aborted).toBe(false); });
  expect(res.listenerCount('close')).toBe(0);
});
