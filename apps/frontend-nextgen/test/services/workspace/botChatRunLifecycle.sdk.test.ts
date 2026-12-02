import { Chat } from '@tc-chat/core';
import { OpenClawProvider } from '@tc-chat/adapters';
import { installBotChatRunLifecycle } from '@/services/workspace/botChatRunLifecycle';

/** Real SDK Parser -> Provider -> outer Chat; only outgoing network is replaced. */
it('keeps dots/stop state after a tool end, then releases both layers on the matching terminal', () => {
  jest.useFakeTimers();
  const inner = new OpenClawProvider({ url: 'ws://localhost/ws', sessionKey: 's1', immediateConnect: false });
  const mutable = inner as unknown as {
    _isRequesting: boolean; currentMessageId: string;
    parser: { buildRequest: (p: Record<string, unknown>) => { id: string }; reset: () => void; setSessionKey: (s: string) => void };
    transport: { onMessage: (m: unknown) => void };
  };
  // Match the host wiring: the inner callback forwards to the outer Chat provider.
  const bridge = {
    connect: async () => {}, disconnect: () => {}, isConnected: true,
    request: async () => {
      mutable._isRequesting = true; mutable.currentMessageId = 'm1';
      mutable.parser.reset(); mutable.parser.setSessionKey('s1');
      mutable.parser.buildRequest({ query: 'q', sessionKey: 's1' });
    },
    abort: () => inner.abort(), onMessage: inner.onMessage, onComplete: inner.onComplete, onError: inner.onError,
  };
  const chat = new Chat(bridge);
  inner.onMessage = (m) => bridge.onMessage?.(m);
  inner.onComplete = (m) => bridge.onComplete?.(m);
  inner.onError = (e) => bridge.onError?.(e);
  const dispose = installBotChatRunLifecycle(inner, 's1');
  chat.send({});
  mutable.transport.onMessage({ type: 'event', event: 'agent', payload: {
    runId: 'r1', sessionKey: 's1', stream: 'assistant', data: { text: '工具后继续分析', delta: '工具后继续分析' },
  } });
  mutable.transport.onMessage({ type: 'event', event: 'agent', payload: {
    runId: 'r1', sessionKey: 's1', stream: 'command_output', data: { phase: 'end', exitCode: 0 },
  } });
  jest.advanceTimersByTime(45_000);
  expect(chat.getIsRequesting()).toBe(true); expect(mutable._isRequesting).toBe(true);
  mutable.transport.onMessage({ type: 'event', event: 'chat', payload: {
    runId: 'other', sessionKey: 's1', state: 'final',
  } });
  expect(chat.getIsRequesting()).toBe(true);
  mutable.transport.onMessage({ type: 'event', event: 'chat', payload: {
    runId: 'r1', sessionKey: 's1', state: 'final', message: { role: 'assistant', content: [{ type: 'text', text: '工具后继续分析' }] },
  } });
  expect(chat.getIsRequesting()).toBe(false); expect(mutable._isRequesting).toBe(false);
  expect(chat.getMessages()).toHaveLength(1);
  expect(chat.getMessages()[0].content).toBe('工具后继续分析');
  dispose(); chat.destroy(); jest.clearAllTimers(); jest.useRealTimers();
});
