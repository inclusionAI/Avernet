import { installBotChatRunLifecycle } from '@/services/workspace/botChatRunLifecycle';
import type { OpenClawProvider } from '@tc-chat/adapters';
function setup() {
  const complete = jest.fn(); const error = jest.fn(); const received = jest.fn();
  const transport = {
    onMessage: received, onClose: jest.fn(),
    connect: jest.fn(async () => {}), onReconnectFailed: jest.fn(), sendRequest: jest.fn(),
  };
  const inner = {
    _isRequesting: true, currentMessageId: 'm1',
    parser: { buildRequest: (params: Record<string, unknown>) => ({ type: 'req', id: 'req1', method: 'chat.send', params }) },
    transport, onComplete: complete, onError: error,
    getParseResult: () => ({ content: 'partial result', blocks: [], sessionKey: 's1' }),
  };
  transport.onClose.mockImplementation(() => { inner._isRequesting = false; });
  const dispose = installBotChatRunLifecycle(inner as unknown as OpenClawProvider, 's1');
  const start = () => { inner._isRequesting = true; return inner.parser.buildRequest({ sessionKey: 's1' }); };
  const emit = (event: string, payload: Record<string, unknown>) => transport.onMessage({ type: 'event', event, payload });
  const accept = () => transport.onMessage({ type: 'res', id: 'req1', ok: true, payload: { accepted: true, runId: 'r1', resumeTicket: 'secret' } });
  start(); return { inner, transport, complete, error, received, dispose, start, emit, accept };
}
const flush = async () => { await Promise.resolve(); await Promise.resolve(); await Promise.resolve(); };
beforeEach(() => jest.useFakeTimers());
afterEach(() => { jest.clearAllTimers(); jest.useRealTimers(); });
it.each(['item', 'command_output', 'tool', 'lifecycle'])('keeps busy through %s/end and model silence', (stream) => {
  const s = setup(); s.emit('agent', { sessionKey: 's1', runId: 'r1', stream, data: { phase: 'end' } });
  jest.advanceTimersByTime(45_000); expect(s.complete).not.toHaveBeenCalled();
  expect(s.inner._isRequesting).toBe(true); expect(s.transport.sendRequest).not.toHaveBeenCalled(); s.dispose();
});
it('only finishes the current run and has no stale completion timer', () => {
  const s = setup(); s.accept();
  s.emit('chat', { runId: 'other', state: 'final' });
  s.emit('chat', { sessionKey: 'other', runId: 'r1', state: 'final' });
  expect(s.complete).not.toHaveBeenCalled();
  s.emit('chat', { sessionKey: 's1', runId: 'r1', state: 'final' });
  expect(s.complete).toHaveBeenCalledTimes(1); expect(s.inner._isRequesting).toBe(false);
  s.start(); jest.advanceTimersByTime(2500); expect(s.complete).toHaveBeenCalledTimes(1); s.dispose();
});
it.each(['error', 'aborted'])('handles %s without a message body', (state) => {
  const s = setup(); s.accept(); s.emit('chat', { runId: 'r1', state });
  expect(s.inner._isRequesting).toBe(false); expect(state === 'error' ? s.error : s.complete).toHaveBeenCalledTimes(1); s.dispose();
});
it('opts into recovery and probes only on silence without resending chat.send', async () => {
  const s = setup(); expect(s.start().params).toEqual({ sessionKey: 's1', resumeEnabled: true }); s.accept();
  s.transport.sendRequest.mockResolvedValue({ found: true, resumable: true, runId: 'r1', state: 'running' });
  jest.advanceTimersByTime(15_000); await flush();
  expect(s.transport.sendRequest).toHaveBeenCalledTimes(1); expect(s.transport.sendRequest.mock.calls[0][0]).toBe('chat.status');
  expect(s.complete).not.toHaveBeenCalled(); s.dispose();
});
it('recovers on reconnect and deduplicates replay', async () => {
  const s = setup(); s.accept(); s.emit('agent', { runId: 'r1', resumeSeq: 1, data: { delta: 'hello' } });
  s.transport.onClose(); expect(s.inner._isRequesting).toBe(true);
  s.transport.sendRequest.mockResolvedValueOnce({ found: true, resumable: true, runId: 'r1', state: 'final' })
    .mockResolvedValueOnce({ resumed: true, runId: 'r1' });
  await s.transport.connect(); await flush();
  expect(s.transport.sendRequest.mock.calls.map(([method]) => method)).toEqual(['chat.status', 'chat.resume']);
  const count = s.received.mock.calls.length;
  s.emit('agent', { runId: 'r1', resumeSeq: 1, data: { delta: 'hello' } }); expect(s.received).toHaveBeenCalledTimes(count);
  s.emit('chat', { runId: 'r1', resumeSeq: 2, state: 'final' }); expect(s.complete).toHaveBeenCalledTimes(1);
  jest.advanceTimersByTime(30_000); expect(s.error).not.toHaveBeenCalled(); s.dispose();
});
it('ignores recovery responses belonging to a previous send', async () => {
  const s = setup(); s.accept(); let resolve!: (value: unknown) => void;
  s.transport.sendRequest.mockReturnValue(new Promise((r) => { resolve = r; }));
  jest.advanceTimersByTime(15_000); s.emit('chat', { runId: 'r1', state: 'final' }); s.start();
  resolve({ found: true, runId: 'r1', state: 'final' }); await flush();
  expect(s.transport.sendRequest).toHaveBeenCalledTimes(1); expect(s.inner._isRequesting).toBe(true); s.dispose();
});
it('reports exhausted reconnect without reporting success', () => {
  const s = setup(); s.accept(); s.transport.onClose(); s.transport.onReconnectFailed();
  expect(s.error).toHaveBeenCalledTimes(1); expect(s.complete).not.toHaveBeenCalled();
  expect(s.inner._isRequesting).toBe(false); s.dispose();
});
it('restores SDK hooks and cancels work on disposal', () => {
  const s = setup(); s.accept(); s.dispose(); expect(s.transport.onMessage).toBe(s.received);
  expect(s.inner.onComplete).toBe(s.complete); jest.advanceTimersByTime(60_000); expect(s.transport.sendRequest).not.toHaveBeenCalled();
});
it('waits for the protocol handshake before recovery requests', async () => {
  const s = setup(); s.accept(); s.transport.onClose();
  // The installed connect wrapper awaits the original handshake promise.
  // A response to the old probe cannot stand in for a new socket's handshake.
  s.transport.sendRequest.mockResolvedValueOnce({ found: true, resumable: true, runId: 'r1', state: 'running' })
    .mockResolvedValueOnce({ resumed: true, runId: 'r1' });
  const connecting = s.transport.connect();
  expect(s.transport.sendRequest).not.toHaveBeenCalled();
  await connecting;
  expect(s.transport.sendRequest).toHaveBeenCalledTimes(2); s.dispose();
});
it('does not clear a healthy run on a transient status lookup failure', async () => {
  const s = setup(); s.accept(); s.transport.sendRequest.mockRejectedValue(new Error('temporary'));
  jest.advanceTimersByTime(15_000); await flush();
  expect(s.inner._isRequesting).toBe(true); expect(s.error).not.toHaveBeenCalled(); s.dispose();
});
it('keeps inject events separate from the active run', () => {
  const s = setup(); s.accept();
  s.emit('chat', { runId: 'inject-1', state: 'final', sessionKey: 's1' });
  expect(s.received).toHaveBeenCalled(); expect(s.complete).not.toHaveBeenCalled(); s.dispose();
});
it('cleans up after an explicit stop callback and ignores pending probes', async () => {
  const s = setup(); s.accept(); let resolve!: (value: unknown) => void;
  s.transport.sendRequest.mockReturnValue(new Promise((r) => { resolve = r; }));
  jest.advanceTimersByTime(15_000); s.inner.onComplete([]);
  resolve({ found: true, runId: 'r1', state: 'final' }); await flush();
  expect(s.transport.sendRequest).toHaveBeenCalledTimes(1); expect(s.complete).toHaveBeenCalledTimes(1); s.dispose();
});
it('ignores a settled run terminal even before the next send is acknowledged', () => {
  const s = setup(); s.accept(); s.emit('chat', { runId: 'r1', state: 'final' });
  s.start(); const count = s.received.mock.calls.length;
  s.emit('chat', { runId: 'r1', state: 'final' });
  s.emit('agent', { runId: 'r1', stream: 'assistant', data: { delta: 'late' } });
  expect(s.received).toHaveBeenCalledTimes(count);
  expect(s.complete).toHaveBeenCalledTimes(1); expect(s.inner._isRequesting).toBe(true); s.dispose();
});
it('preserves child agent delivery without using it to end the parent run', () => {
  const s = setup(); s.accept();
  s.emit('agent', { runId: 'child', stream: 'tool', data: { phase: 'end' } });
  expect(s.received).toHaveBeenCalledTimes(2); expect(s.complete).not.toHaveBeenCalled(); s.dispose();
});
