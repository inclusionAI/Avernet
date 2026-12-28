import { test } from 'node:test';
import assert from 'node:assert/strict';
import { Runtime } from '../src/runtime.js';

test('abort waits for cancellation, fences late results and isolates sessions', async () => {
  const frames: Record<string, any>[] = [];
  const pending = new Map<string, (text: string) => void>();
  const runtime = new Runtime(frame => frames.push(frame as Record<string, any>), (_message, session) => new Promise(resolve => pending.set(session, resolve)));
  const send = (id: string, session: string) => runtime.dispatch({ type: 'req', id, method: 'chat.send', params: { session_key: session, bcs_session_id: session } });
  await send('a', 'session-a');
  await send('b', 'session-b');
  await runtime.dispatch({ type: 'req', id: 'wrong', method: 'chat.abort', params: { run_id: 'a', session_key: 'session-b' } });
  assert.equal(frames.at(-1)?.ok, false);
  const cancel = runtime.dispatch({ type: 'req', id: 'cancel', method: 'chat.abort', params: { run_id: 'a', session_key: 'session-a' } });
  assert.equal(frames.some(frame => frame.id === 'cancel'), false);
  pending.get('session-a')?.('late');
  pending.get('session-b')?.('valid');
  await cancel;
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(frames.filter(frame => frame.type === 'event').map(frame => frame.payload.state).sort(), ['aborted', 'final']);
  assert.equal(frames.find(frame => frame.payload?.content === 'late'), undefined);
  assert.deepEqual(frames.find(frame => frame.id === 'cancel')?.payload.aborted_run_ids, ['a']);
  await runtime.dispatch({ type: 'req', id: 'again', method: 'chat.abort', params: { run_id: 'a', session_key: 'session-a' } });
  assert.deepEqual(frames.at(-1)?.payload.aborted_run_ids, []);
});

test('requires canonical session and makes duplicate delivery idempotent', async () => {
  const frames: Record<string, any>[] = [];
  let executions = 0;
  const runtime = new Runtime(frame => frames.push(frame as Record<string, any>), async () => { executions++; return 'ok'; });
  await runtime.dispatch({ type: 'req', id: 'bad', method: 'chat.send', params: { session_key: 'group' } });
  assert.equal(frames.at(-1)?.ok, false);
  const request = { type: 'req', id: 'same', method: 'chat.send', params: { session_key: 'group:session', bcs_session_id: 'group:session' } };
  await runtime.dispatch(request);
  await runtime.dispatch(request);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(executions, 1);
  assert.equal(frames.filter(frame => frame.type === 'event').length, 1);
});

test('unconfirmed cancellation fails and late model completion stays hidden', async () => {
  const frames: Record<string, any>[] = [];
  let release!: (value: string) => void;
  const runtime = new Runtime(frame => frames.push(frame as Record<string, any>), () => new Promise(resolve => { release = resolve; }));
  await runtime.dispatch({ type: 'req', id: 'a', method: 'chat.send', params: { session_key: 's', bcs_session_id: 's' } });
  await runtime.dispatch({ type: 'req', id: 'cancel', method: 'chat.abort', params: { run_id: 'a', session_key: 's' } });
  assert.equal(frames.find(frame => frame.id === 'cancel')?.ok, false);
  release('late');
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(frames.some(frame => frame.type === 'event'), false);
  await runtime.dispatch({ type: 'req', id: 'retry', method: 'chat.abort', params: { run_id: 'a', session_key: 's' } });
  assert.deepEqual(frames.at(-1)?.payload.aborted_run_ids, []);
});

test('closing a connection aborts active work and suppresses results', async () => {
  const frames: Record<string, any>[] = [];
  let signal!: AbortSignal;
  let release!: (value: string) => void;
  const runtime = new Runtime(frame => frames.push(frame as Record<string, any>), (_message, _session, value) => { signal = value; return new Promise(resolve => { release = resolve; }); });
  await runtime.dispatch({ type: 'req', id: 'a', method: 'chat.send', params: { session_key: 's', bcs_session_id: 's' } });
  runtime.close();
  assert.equal(signal.aborted, true);
  release('late');
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(frames.some(frame => frame.type === 'event'), false);
});
