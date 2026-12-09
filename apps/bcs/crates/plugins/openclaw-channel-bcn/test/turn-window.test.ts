import { strict as assert } from 'node:assert';
import { setTimeout as delay } from 'node:timers/promises';
import { withBcsTurnWindow } from '../src/turn-window.js';

const context = { url: 'http://127.0.0.1:1', token: 'fixture' };
const dispatchArgs = { ctx: { Provider: 'bcs', ConversationLabel: 'BCS Group fixture' },
  replyOptions: { runId: 'pending' } };

describe('BCN turn window finish receipts', () => {
  it('terminates a queued turn without retrying an unconfirmed expiry receipt', async () => {
    const receipts: Record<string, unknown>[] = [];
    let queued: { abortSignal: AbortSignal; onAgentRunStart(runId: string): void } | undefined;
    let emit: ((event: { runId: string; stream: string }) => void) | undefined;
    const active = new Set<string>();
    const runtime = withBcsTurnWindow({
      events: { onAgentEvent(callback: NonNullable<typeof emit>) { emit = callback; } },
      channel: { reply: { async dispatchReplyWithBufferedBlockDispatcher(args: unknown) {
        queued = (args as { replyOptions: typeof queued }).replyOptions;
      } } },
    }, { context, async rpc(operation, body) {
      if (operation === 'admit') {
        active.add('pending');
        return { ok: true, seconds_left: .02 };
      }
      if (operation === 'finish') {
        receipts.push({ ...body });
        if (receipts.length === 1) throw new Error('temporary RPC failure');
        active.delete('pending');
      }
      return { ok: true };
    } });
    runtime.events.onAgentEvent(() => {});
    await runtime.channel.reply.dispatchReplyWithBufferedBlockDispatcher(dispatchArgs);
    assert.ok(queued);
    const pending = queued;
    pending.abortSignal.addEventListener('abort', () => emit?.({ runId: 'pending', stream: 'error' }));
    for (let i = 0; i < 100 && !pending.abortSignal.aborted; i++) await delay(10);
    assert.equal(pending.abortSignal.aborted, true);
    assert.throws(() => pending.onAgentRunStart('late'), /BCN_TURN_WINDOW_CLOSED/);
    emit?.({ runId: 'pending', stream: 'error' });
    await delay(150);
    assert.deepEqual(receipts, [{ run_id: 'pending', outcome: 'window_closed' }]);
    assert.deepEqual([...active], ['pending']);
  });

  it('aborts the dispatch signal and propagates an unconfirmed finish', async () => {
    const receipts: Record<string, unknown>[] = [];
    let signal: AbortSignal | undefined;
    const runtime = withBcsTurnWindow({
      events: { onAgentEvent() {} },
      channel: { reply: { async dispatchReplyWithBufferedBlockDispatcher(args: unknown) {
        signal = (args as { replyOptions: { abortSignal: AbortSignal } }).replyOptions.abortSignal;
        throw new Error('dispatch failed');
      } } },
    }, { context, async rpc(operation, body) {
      if (operation === 'admit') return { ok: true, seconds_left: 10 };
      if (operation === 'finish') {
        receipts.push({ ...body });
        throw new Error('finish unavailable');
      }
      return { ok: true };
    } });
    await assert.rejects(runtime.channel.reply.dispatchReplyWithBufferedBlockDispatcher(dispatchArgs), /finish unavailable/);
    assert.equal(signal?.aborted, true);
    assert.deepEqual(receipts, [{ run_id: 'pending', outcome: 'error' }]);
  });
});
