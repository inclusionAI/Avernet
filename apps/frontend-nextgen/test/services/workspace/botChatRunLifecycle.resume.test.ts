/** @jest-environment jsdom */
import { installBotChatRunLifecycle, type BotChatRunResumeState } from '@/services/workspace/botChatRunLifecycle';
import {
  readPersistedBotChatRun,
  savePersistedBotChatRun,
  type BotChatResumeScope,
} from '@/services/workspace/botChatRunResumeStorage';
import type { ResumedRunIdentity } from '@/services/workspace/botChatResumeReconcile';
import type { OpenClawProvider } from '@tc-chat/adapters';
import type { ChatMessage } from '@tc-chat/core';
import { afterEach, beforeEach, describe, expect, it, jest } from '@jest/globals';

const scopeA: BotChatResumeScope = {
  botId: 'bot-a',
  ownerId: 'owner-1',
  stage: 'online',
  subject: 'user-1',
  sessionKey: 's1',
};

function createHarness(options?: {
  sessionKey?: string;
  resumeScope?: BotChatResumeScope;
  sessionResumeEnabled?: boolean;
}) {
  const sessionKey = options?.sessionKey ?? 's1';
  const onMessage = jest.fn<(message: ChatMessage) => void>();
  const onComplete = jest.fn<(messages: ChatMessage[]) => void>();
  const onError = jest.fn<(error: Error) => void>();
  const receivedFrames = jest.fn<(frame: Record<string, unknown>) => void>();
  const onResumeStateChange = jest.fn<(state: BotChatRunResumeState) => void>();
  const onResumedTerminalMessage = jest.fn<(message: ChatMessage, run: ResumedRunIdentity) => void>();

  let parseContent = '';
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const inner: any = {
    _isRequesting: false,
    currentMessageId: '',
    currentSessionKey: '',
    onMessage,
    onComplete,
    onError,
    getParseResult: () => ({ content: parseContent, blocks: [], sessionKey }),
  };
  const transport = {
    isConnected: true,
    onMessage: (frame: Record<string, unknown>) => {
      receivedFrames(frame);
      const payload = frame.payload as Record<string, unknown> | undefined;
      if (frame.type === 'res' && frame.ok === false) {
        inner.onError?.(new Error('leaked res error'));
        return;
      }
      if (frame.type === 'event' && frame.event === 'agent' && payload?.stream === 'assistant') {
        const data = payload.data as { delta?: string; text?: string } | undefined;
        parseContent = data?.text ?? `${parseContent}${data?.delta ?? ''}`;
        inner.onMessage?.({
          id: inner.currentMessageId,
          role: 'assistant',
          content: parseContent,
          status: 'streaming',
          sessionKey,
        });
      }
      if (frame.type === 'event' && frame.event === 'chat' && payload?.state === 'final') {
        const msg = payload.message as { content?: string } | undefined;
        if (typeof msg?.content === 'string') parseContent = msg.content;
        const finalMsg: ChatMessage = {
          id: inner.currentMessageId,
          role: 'assistant',
          content: parseContent,
          status: 'done',
          sessionKey,
        };
        inner.onMessage?.(finalMsg);
        inner.onComplete?.([finalMsg]);
      }
    },
    onClose: jest.fn(),
    connect: jest.fn(async () => {}),
    onReconnectFailed: jest.fn(),
    send: jest.fn(async () => {}),
    sendRequest: jest.fn<any>(),
  };

  const parser = {
    buildRequest: (params: Record<string, unknown>) => ({
      type: 'req',
      id: 'req-1',
      method: 'chat.send',
      params,
    }),
    reset: jest.fn(() => {
      parseContent = '';
    }),
    setSessionKey: jest.fn(),
  };

  inner.parser = parser;
  inner.transport = transport;

  const dispose = installBotChatRunLifecycle(inner as unknown as OpenClawProvider, sessionKey, {
    resumeScope: options?.resumeScope,
    sessionResumeEnabled: options?.sessionResumeEnabled,
    onResumeStateChange,
    onResumedTerminalMessage,
  });

  const emit = (frame: Record<string, unknown>) => transport.onMessage(frame);

  return {
    inner,
    transport,
    parser,
    onMessage,
    onComplete,
    onError,
    receivedFrames,
    onResumeStateChange,
    onResumedTerminalMessage,
    dispose,
    emit,
  };
}

describe('botChatRunLifecycle session resume on switch-back', () => {
  beforeEach(() => {
    sessionStorage.clear();
    jest.useFakeTimers();
  });

  afterEach(() => {
    jest.clearAllTimers();
    jest.useRealTimers();
    sessionStorage.clear();
  });

  it('persists ticket across disconnect/dispose and resumes with buffered pre-response frames on switch-back', async () => {
    // Provider 1 starts a run and receives ACK with resumeTicket, then user switches away.
    const first = createHarness({ resumeScope: scopeA, sessionResumeEnabled: true });
    first.inner._isRequesting = true;
    first.inner.parser.buildRequest({ sessionKey: 's1' });
    first.emit({
      type: 'res',
      id: 'req-1',
      ok: true,
      payload: { accepted: true, runId: 'run-1', resumeTicket: 'ticket-secret-1' },
    });
    expect(readPersistedBotChatRun(scopeA)?.resumeTicket).toBe('ticket-secret-1');

    // Switching away calls dispose(): must preserve sessionStorage ticket!
    first.dispose();
    expect(readPersistedBotChatRun(scopeA)?.resumeTicket).toBe('ticket-secret-1');

    // Provider 2 connects after switching back: replay frames arrive BEFORE chat.resume res!
    const second = createHarness({ resumeScope: scopeA, sessionResumeEnabled: true });
    let resolveResume!: (value: unknown) => void;
    second.transport.sendRequest.mockImplementation(
      () => new Promise((resolve) => { resolveResume = resolve; }),
    );

    const connecting = second.transport.connect();
    await Promise.resolve();
    expect(second.transport.sendRequest).toHaveBeenCalledWith('chat.resume', {
      sessionKey: 's1',
      resumeTicket: 'ticket-secret-1',
    });

    // Replay delta arrives BEFORE chat.resume response resolves -> must be buffered, not dropped!
    second.emit({
      type: 'event',
      event: 'agent',
      payload: {
        sessionKey: 's1',
        runId: 'run-1',
        resumeSeq: 1,
        stream: 'assistant',
        data: { text: 'part 1', delta: 'part 1' },
      },
    });
    expect(second.onMessage).not.toHaveBeenCalled();

    resolveResume({
      resumed: true,
      runId: 'run-1',
      state: 'running',
      replayCount: 1,
      lastResumeSeq: 1,
      startedAt: 1_700_000_000_000,
    });
    await connecting;

    expect(second.inner._isRequesting).toBe(true);
    expect(second.inner.currentSessionKey).toBe('s1');
    expect(second.onResumeStateChange).toHaveBeenCalledWith({
      active: true,
      runId: 'run-1',
      messageId: 'resume:run-1',
      startedAt: 1_700_000_000_000,
      resumed: true,
    });
    expect(second.onMessage).toHaveBeenCalledWith(
      expect.objectContaining({
        id: 'resume:run-1',
        content: 'part 1',
        extra: expect.objectContaining({
          runId: 'run-1',
          resumedRun: true,
          resumeStartedAt: 1_700_000_000_000,
        }),
      }),
    );

    // Subsequent live delta + final settle cleanly and clear sessionStorage.
    second.emit({
      type: 'event',
      event: 'agent',
      payload: {
        sessionKey: 's1',
        runId: 'run-1',
        resumeSeq: 2,
        stream: 'assistant',
        data: { text: 'part 1 + part 2', delta: ' + part 2' },
      },
    });
    second.emit({
      type: 'event',
      event: 'chat',
      payload: {
        sessionKey: 's1',
        runId: 'run-1',
        resumeSeq: 3,
        state: 'final',
        ts: 1_700_000_005_000,
        message: { content: 'part 1 + part 2' },
      },
    });

    expect(second.inner._isRequesting).toBe(false);
    expect(second.onComplete).toHaveBeenCalledTimes(1);
    expect(second.onResumeStateChange).toHaveBeenLastCalledWith({
      active: false,
      settled: true,
      runId: 'run-1',
      messageId: 'resume:run-1',
      startedAt: 1_700_000_000_000,
      finalTs: 1_700_000_005_000,
    });
    expect(readPersistedBotChatRun(scopeA)).toBeUndefined();
    second.dispose();
  });

  it('falls back to ticketless chat.resume({ sessionKey }) when sessionStorage is empty', async () => {
    const h = createHarness({ resumeScope: scopeA, sessionResumeEnabled: true });
    h.transport.sendRequest.mockResolvedValueOnce({
      resumed: true,
      runId: 'run-remote',
      state: 'running',
      replayCount: 0,
      lastResumeSeq: 0,
      startedAt: 1_700_000_100_000,
    });

    await h.transport.connect();

    expect(h.transport.sendRequest).toHaveBeenCalledTimes(1);
    const [method, params] = h.transport.sendRequest.mock.calls[0];
    expect(method).toBe('chat.resume');
    expect(params).toEqual({ sessionKey: 's1' });
    expect('resumeTicket' in (params as Record<string, unknown>)).toBe(false);
    expect(h.inner._isRequesting).toBe(true);
    expect(h.onResumeStateChange).toHaveBeenCalledWith(
      expect.objectContaining({ active: true, runId: 'run-remote' }),
    );
    h.dispose();
  });

  it('downgrades from stale ticket to ticketless chat.resume({ sessionKey }) and clears stale storage', async () => {
    savePersistedBotChatRun(scopeA, {
      runId: 'run-old',
      resumeTicket: 'stale-ticket',
      updatedAt: Date.now(),
    });
    const h = createHarness({ resumeScope: scopeA, sessionResumeEnabled: true });
    h.transport.sendRequest
      .mockResolvedValueOnce({ resumed: false, reason: 'NO_ACTIVE_RUN' })
      .mockResolvedValueOnce({
        resumed: true,
        runId: 'run-new-device',
        state: 'running',
        replayCount: 0,
        lastResumeSeq: 0,
      });

    await h.transport.connect();

    expect(h.transport.sendRequest).toHaveBeenNthCalledWith(1, 'chat.resume', {
      sessionKey: 's1',
      resumeTicket: 'stale-ticket',
    });
    expect(h.transport.sendRequest).toHaveBeenNthCalledWith(2, 'chat.resume', {
      sessionKey: 's1',
    });
    expect(readPersistedBotChatRun(scopeA)).toBeUndefined();
    expect(h.inner._isRequesting).toBe(true);
    expect(h.onError).not.toHaveBeenCalled();
    h.dispose();
  });

  it.each([
    ['NO_ACTIVE_RUN', { resumed: false, reason: 'NO_ACTIVE_RUN' }],
    ['CACHE_LIMIT', { resumed: false, reason: 'CACHE_LIMIT' }],
  ])('settles quietly without error or busy state on %s', async (_label, response) => {
    const h = createHarness({ resumeScope: scopeA, sessionResumeEnabled: true });
    h.transport.sendRequest.mockResolvedValueOnce(response);

    await h.transport.connect();

    expect(h.inner._isRequesting).toBe(false);
    expect(h.onError).not.toHaveBeenCalled();
    expect(h.onResumeStateChange).not.toHaveBeenCalled();
    h.dispose();
  });

  it('suppresses error res frames for internal chat.resume RPCs so parser never emits error bubbles', async () => {
    const h = createHarness({ resumeScope: scopeA, sessionResumeEnabled: true });
    h.transport.sendRequest.mockImplementation(async (method: string, params: Record<string, unknown>) => {
      const id = 'internal-rpc-1';
      await h.transport.send({ type: 'req', id, method, params });
      // Simulate OpenClawTransport forwarding the error res frame to transport.onMessage.
      h.emit({
        type: 'res',
        id,
        ok: false,
        error: { code: 'AMBIGUOUS_RUN', message: 'Multiple active runs' },
      });
      throw Object.assign(new Error('Multiple active runs'), { code: 'AMBIGUOUS_RUN' });
    });

    await h.transport.connect();

    expect(h.onError).not.toHaveBeenCalled();
    expect(h.inner._isRequesting).toBe(false);
    h.dispose();
  });

  it('skips chat.resume for non-OpenClaw engines or when hello-ok omits chat.resume', async () => {
    const nonOpenClaw = createHarness({ resumeScope: scopeA, sessionResumeEnabled: false });
    await nonOpenClaw.transport.connect();
    expect(nonOpenClaw.transport.sendRequest).not.toHaveBeenCalled();
    nonOpenClaw.dispose();

    const oldAdapter = createHarness({ resumeScope: scopeA, sessionResumeEnabled: true });
    oldAdapter.transport.connect = jest.fn(async () => {
      oldAdapter.emit({
        type: 'res',
        id: 'connect-1',
        ok: true,
        payload: { type: 'hello-ok', features: { methods: ['chat.send', 'chat.history'] } },
      });
    });
    // Reinstall lifecycle so connect wrapper wraps the updated connect mock.
    oldAdapter.dispose();
    const disposeOld = installBotChatRunLifecycle(oldAdapter.inner, 's1', {
      resumeScope: scopeA,
      sessionResumeEnabled: true,
    });
    await oldAdapter.transport.connect();
    expect(oldAdapter.transport.sendRequest).not.toHaveBeenCalled();
    disposeOld();
  });

  it('handles already-terminal resumed runs silently without flipping isRequesting and emits terminal callback', async () => {
    savePersistedBotChatRun(scopeA, {
      runId: 'run-done',
      resumeTicket: 'ticket-done',
      updatedAt: Date.now(),
    });
    const h = createHarness({ resumeScope: scopeA, sessionResumeEnabled: true });
    h.transport.sendRequest.mockResolvedValueOnce({
      resumed: true,
      runId: 'run-done',
      state: 'final',
      replayCount: 2,
      lastResumeSeq: 2,
      startedAt: 10_000,
    });

    await h.transport.connect();

    expect(h.inner._isRequesting).toBe(false);
    expect(h.onResumeStateChange).not.toHaveBeenCalled();
    expect(readPersistedBotChatRun(scopeA)).toBeUndefined();

    h.emit({
      type: 'event',
      event: 'agent',
      payload: {
        sessionKey: 's1',
        runId: 'run-done',
        resumeSeq: 1,
        stream: 'assistant',
        data: { text: 'finished text', delta: 'finished text' },
      },
    });
    // Intermediate silent replay frames do not leak into onMessage.
    expect(h.onMessage).not.toHaveBeenCalled();

    h.emit({
      type: 'event',
      event: 'chat',
      payload: {
        sessionKey: 's1',
        runId: 'run-done',
        resumeSeq: 2,
        state: 'final',
        ts: 12_000,
        message: { content: 'finished text' },
      },
    });

    expect(h.onResumedTerminalMessage).toHaveBeenCalledWith(
      expect.objectContaining({
        id: 'resume:run-done',
        content: 'finished text',
        status: 'done',
      }),
      expect.objectContaining({
        runId: 'run-done',
        messageId: 'resume:run-done',
        startedAt: 10_000,
        finalTs: 12_000,
        terminal: true,
      }),
    );
    h.dispose();
  });

  it('recovers mid-stream disconnect after a ticketless resume without failing', async () => {
    const h = createHarness({ resumeScope: scopeA, sessionResumeEnabled: true });
    h.transport.sendRequest
      .mockResolvedValueOnce({
        resumed: true,
        runId: 'run-tl',
        state: 'running',
        replayCount: 1,
        lastResumeSeq: 1,
      })
      .mockResolvedValueOnce({
        resumed: true,
        runId: 'run-tl',
        state: 'running',
        replayCount: 1,
        lastResumeSeq: 2,
      });

    await h.transport.connect();
    h.emit({
      type: 'event',
      event: 'agent',
      payload: { sessionKey: 's1', runId: 'run-tl', resumeSeq: 1, stream: 'assistant', data: { text: 'a', delta: 'a' } },
    });
    h.transport.onClose();
    expect(h.inner._isRequesting).toBe(true);

    await h.transport.connect();
    expect(h.transport.sendRequest).toHaveBeenNthCalledWith(2, 'chat.resume', { sessionKey: 's1' });
    // Duplicate seq 1 ignored, seq 2 processed.
    const callsBeforeDup = h.onMessage.mock.calls.length;
    h.emit({
      type: 'event',
      event: 'agent',
      payload: { sessionKey: 's1', runId: 'run-tl', resumeSeq: 1, stream: 'assistant', data: { text: 'a', delta: 'a' } },
    });
    expect(h.onMessage).toHaveBeenCalledTimes(callsBeforeDup);
    h.emit({
      type: 'event',
      event: 'agent',
      payload: { sessionKey: 's1', runId: 'run-tl', resumeSeq: 2, stream: 'assistant', data: { text: 'ab', delta: 'b' } },
    });
    expect(h.onMessage).toHaveBeenCalledTimes(callsBeforeDup + 1);
    expect(h.onError).not.toHaveBeenCalled();
    h.dispose();
  });
});
