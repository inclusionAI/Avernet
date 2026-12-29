/** @jest-environment jsdom */
import { afterEach, beforeEach, describe, expect, it, jest } from '@jest/globals';
import * as ctrl from '@/services/backendApi/bots/privateBotSessionController';
import { getBotIamToken } from '@/services/backendApi/privateChat/iamTokenController';
import * as botSessionService from '@/services/workspace/botSessionService';
import type { BotChatSessionView, ChatBotView } from '@/services/workspace/botSessionService';
import { mapBotSessionMessages } from '@/services/workspace/botSessionMessageMapper';
import { useBotChat } from '@/pages/Workspace/hooks/useBotChat';
import { readPersistedBotChatRun } from '@/services/workspace/botChatRunResumeStorage';
import { useConversationStore } from '@/stores/conversationStore';
import { useWorkspaceStore } from '@/stores/workspaceStore';
import type { ChatMessage } from '@tc-chat/core';
import { act, renderHook, waitFor } from '@testing-library/react';

jest.mock('@/services/backendApi/bots/privateBotSessionController');
jest.mock('@/services/backendApi/privateChat/iamTokenController');
jest.mock('@/services/bcs/libraryCdnInjector');
jest.mock('sonner');

interface FakeSocketController {
  botUrl: string;
  sessionKey: string;
  sendRequestCalls: Array<{ method: string; params: Record<string, unknown> }>;
  sentFrames: Array<Record<string, unknown>>;
  emitFrame: (frame: Record<string, unknown>) => void;
  setSendRequestHandler: (fn: (method: string, params: Record<string, unknown>) => Promise<unknown>) => void;
  deferConnect: () => () => void;
}

const mockControllers: FakeSocketController[] = [];
let mockNextConnectDeferred = false;
let mockNextSendRequestHandler:
  | ((method: string, params: Record<string, unknown>, ctrl: FakeSocketController) => Promise<unknown>)
  | null = null;

function mockCreateOpenClawProvider(
  RealOpenClawProvider: new (cfg: Record<string, unknown>) => unknown,
  config: { url: string; sessionKey?: string },
) {
  const provider = new RealOpenClawProvider({
    url: config.url,
    sessionKey: config.sessionKey,
    immediateConnect: false,
  });
  const mutable = provider as unknown as {
    transport: {
      isConnected: boolean;
      connect: () => Promise<void>;
      disconnect: () => void;
      send: (frame: Record<string, unknown>) => Promise<void>;
      sendRequest: (method: string, params: Record<string, unknown>) => Promise<unknown>;
      onMessage?: (frame: Record<string, unknown>) => void;
      onOpen?: () => void;
      onClose?: () => void;
    };
  };

  let connected = false;
  let resolveDeferredConnect: (() => void) | null = null;
  let customHandler: ((method: string, params: Record<string, unknown>) => Promise<unknown>) | null = null;
  const controller: FakeSocketController = {
    botUrl: config.url,
    sessionKey: config.sessionKey ?? '',
    sendRequestCalls: [],
    sentFrames: [],
    emitFrame: (frame) => mutable.transport.onMessage?.(frame),
    setSendRequestHandler: (fn) => {
      customHandler = fn;
    },
    deferConnect: () => () => {
      resolveDeferredConnect?.();
      resolveDeferredConnect = null;
    },
  };
  if (mockNextSendRequestHandler) {
    const bound = mockNextSendRequestHandler;
    customHandler = (method, params) => bound(method, params, controller);
  }
  const shouldDefer = mockNextConnectDeferred;
  mockNextConnectDeferred = false;

  Object.defineProperty(mutable.transport, 'isConnected', {
    get: () => connected,
    configurable: true,
  });
  mutable.transport.connect = async () => {
    if (shouldDefer) {
      await new Promise<void>((resolve) => {
        resolveDeferredConnect = resolve;
      });
    }
    connected = true;
    mutable.transport.onOpen?.();
    mutable.transport.onMessage?.({
      type: 'res',
      id: 'connect-1',
      ok: true,
      payload: {
        type: 'hello-ok',
        features: {
          methods: config.url.includes('claude_code')
            ? ['chat.send', 'chat.history']
            : ['chat.send', 'chat.history', 'chat.status', 'chat.resume'],
        },
      },
    });
  };
  mutable.transport.disconnect = () => {
    connected = false;
  };
  mutable.transport.send = async (frame) => {
    controller.sentFrames.push(frame);
  };
  mutable.transport.sendRequest = async (method, params) => {
    controller.sendRequestCalls.push({ method, params: { ...params } });
    if (customHandler) return customHandler(method, params);
    return { resumed: false, reason: 'NO_ACTIVE_RUN' };
  };

  mockControllers.push(controller);
  return provider;
}

jest.mock('@tc-chat/adapters', () => {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const actual: any = jest.requireActual('@tc-chat/adapters');
  return {
    ...actual,
    OpenClawProvider: jest.fn((cfg: { url: string; sessionKey?: string }) =>
      mockCreateOpenClawProvider(actual.OpenClawProvider, cfg),
    ),
  };
});

const mockedGetConnection = (ctrl as unknown as { getBotConnection: jest.Mock<any> }).getBotConnection;
const mockedGetIamToken = getBotIamToken as unknown as jest.Mock<any>;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
const cdnModule: any = require('@/services/bcs/libraryCdnInjector');

const botA: ChatBotView = {
  botId: 'bot-a:owner-1',
  realBotId: 'bot-a',
  ownerId: 'owner-1',
  displayName: 'Bot A',
  engine: 'openclaw',
  botType: 'service',
  runtimeStage: 'online',
  online: true,
  chatable: true,
};
const botB: ChatBotView = {
  botId: 'bot-b:owner-1',
  realBotId: 'bot-b',
  ownerId: 'owner-1',
  displayName: 'Bot B',
  engine: 'openclaw',
  botType: 'service',
  runtimeStage: 'online',
  online: true,
  chatable: true,
};
const claudeBot: ChatBotView = {
  botId: 'bot-cc:owner-1',
  realBotId: 'bot-cc',
  ownerId: 'owner-1',
  displayName: 'Claude Bot',
  engine: 'claude_code',
  botType: 'service',
  runtimeStage: 'online',
  online: true,
  chatable: true,
};

const sessionA: BotChatSessionView = {
  sessionId: 'sess-shared',
  botId: botA.botId,
  title: 'A',
  messageCount: 1,
  gmtModified: '',
  gmtCreate: '',
};
const sessionB: BotChatSessionView = {
  sessionId: 'sess-shared',
  botId: botB.botId,
  title: 'B',
  messageCount: 0,
  gmtModified: '',
  gmtCreate: '',
};
const sessionCC: BotChatSessionView = {
  sessionId: 'sess-cc',
  botId: claudeBot.botId,
  title: 'CC',
  messageCount: 0,
  gmtModified: '',
  gmtCreate: '',
};

describe('useBotChat cross-bot switch-back session resume integration', () => {
  let listMessagesPageSpy: jest.SpiedFunction<typeof botSessionService.botSessionService.listMessagesPage>;

  beforeEach(() => {
    jest.clearAllMocks();
    mockControllers.length = 0;
    mockNextConnectDeferred = false;
    mockNextSendRequestHandler = null;
    sessionStorage.clear();
    cdnModule.queryAndRegisterBotLibraryCdn.mockResolvedValue(0);
    useWorkspaceStore.getState().resetWorkspace();
    useWorkspaceStore.setState({ activeIdentityId: 'human_1001' });
    useConversationStore.setState({ instanceSelectionByBotId: {} });
    mockedGetIamToken.mockResolvedValue('iam-token');
    mockedGetConnection.mockImplementation(async (botId: string) => ({
      data: {
        engine: botId === 'bot-cc' ? 'claude_code' : 'openclaw',
        sockets: [
          {
            kind: 'chat',
            url:
              botId === 'bot-cc'
                ? 'wss://gw.example/api/claude_code/ws'
                : `wss://gw.example/${botId}/api/openclaw/ws`,
          },
        ],
      },
    }));
    listMessagesPageSpy = jest
      .spyOn(botSessionService.botSessionService, 'listMessagesPage')
      .mockResolvedValue({ messages: [], total: 0, rawCount: 0 });
  });

  afterEach(() => {
    jest.restoreAllMocks();
    sessionStorage.clear();
  });

  it('resumes streaming seamlessly after switching from Bot A to Bot B (same sessionKey) and back to Bot A', async () => {
    const historyA: ChatMessage[] = [
      { id: 'u1', role: 'user', content: 'generate report', status: 'history', createdAt: 1_000 },
    ];
    listMessagesPageSpy.mockImplementation(async (bot: ChatBotView) =>
      bot.realBotId === 'bot-a'
        ? { messages: historyA, total: 1, rawCount: 1 }
        : { messages: [], total: 0, rawCount: 0 },
    );

    const { result, rerender } = renderHook(
      ({ bot, session }) => useBotChat(bot, session),
      { initialProps: { bot: botA, session: sessionA } },
    );

    await waitFor(() => expect(mockControllers).toHaveLength(1));
    await waitFor(() => expect(result.current.historyReady).toBe(true));

    // Send prompt on Bot A and receive accepted ACK with resumeTicket.
    act(() => {
      result.current.send('generate report');
    });
    await waitFor(() => expect(mockControllers[0].sentFrames.length).toBeGreaterThan(0));
    const sendFrame = mockControllers[0].sentFrames.find((f) => f.method === 'chat.send')!;
    act(() => {
      mockControllers[0].emitFrame({
        type: 'res',
        id: sendFrame.id,
        ok: true,
        payload: { accepted: true, runId: 'run-a1', resumeTicket: 'ticket-a1' },
      });
      mockControllers[0].emitFrame({
        type: 'event',
        event: 'agent',
        payload: {
          sessionKey: 'sess-shared',
          runId: 'run-a1',
          resumeSeq: 1,
          stream: 'assistant',
          data: { text: 'Step 1', delta: 'Step 1' },
        },
      });
    });
    expect(result.current.chat.isRequesting).toBe(true);

    // Switch to Bot B (same sessionId!): Bot B must NOT receive Bot A's ticket.
    rerender({ bot: botB, session: sessionB });
    await waitFor(() => expect(mockControllers).toHaveLength(2));
    await waitFor(() => expect(mockControllers[1].sendRequestCalls).toHaveLength(1));
    expect(mockControllers[1].sendRequestCalls[0]).toEqual({
      method: 'chat.resume',
      params: { sessionKey: 'sess-shared' },
    });
    expect(result.current.chat.isRequesting).toBe(false);

    // Prepare Bot A's server handler for switch-back.
    mockNextSendRequestHandler = async (method, params, controller) => {
      if (method === 'chat.resume' && params.resumeTicket === 'ticket-a1') {
        // Server emits replayed frame before/alongside resume response.
        controller.emitFrame({
          type: 'event',
          event: 'agent',
          payload: {
            sessionKey: 'sess-shared',
            runId: 'run-a1',
            resumeSeq: 1,
            stream: 'assistant',
            data: { text: 'Step 1', delta: 'Step 1' },
          },
        });
        return {
          resumed: true,
          runId: 'run-a1',
          state: 'running',
          replayCount: 1,
          lastResumeSeq: 1,
          startedAt: 1_100,
        };
      }
      return { resumed: false, reason: 'NO_ACTIVE_RUN' };
    };

    // Switch back to Bot A.
    rerender({ bot: botA, session: sessionA });
    await waitFor(() => expect(mockControllers).toHaveLength(3));
    await waitFor(() => expect(result.current.chat.isRequesting).toBe(true));
    expect(mockControllers[2].sendRequestCalls[0]).toEqual({
      method: 'chat.resume',
      params: { sessionKey: 'sess-shared', resumeTicket: 'ticket-a1' },
    });

    // Live deltas continue updating UI without page refresh.
    act(() => {
      mockControllers[2].emitFrame({
        type: 'event',
        event: 'agent',
        payload: {
          sessionKey: 'sess-shared',
          runId: 'run-a1',
          resumeSeq: 2,
          stream: 'assistant',
          data: { text: 'Step 1 -> Step 2', delta: ' -> Step 2' },
        },
      });
    });

    await waitFor(() => {
      const assistantMsgs = result.current.chat.messages.filter((m) => m.role === 'assistant');
      expect(assistantMsgs).toHaveLength(1);
      expect(assistantMsgs[0].content).toBe('Step 1 -> Step 2');
    });

    // Final event settles run and clears persisted sessionStorage ticket.
    act(() => {
      mockControllers[2].emitFrame({
        type: 'event',
        event: 'chat',
        payload: {
          sessionKey: 'sess-shared',
          runId: 'run-a1',
          resumeSeq: 3,
          state: 'final',
          ts: 2_000,
          message: { role: 'assistant', content: [{ type: 'text', text: 'Step 1 -> Step 2 -> Done' }] },
        },
      });
    });

    await waitFor(() => expect(result.current.chat.isRequesting).toBe(false));
    expect(result.current.chat.messages.filter((m) => m.role === 'assistant')).toHaveLength(1);
    expect(result.current.chat.messages.at(-1)?.content).toBe('Step 1 -> Step 2 -> Done');
    expect(
      readPersistedBotChatRun({
        botId: 'bot-a',
        ownerId: 'owner-1',
        stage: 'online',
        subject: '1001',
        sessionKey: 'sess-shared',
      }),
    ).toBeUndefined();
  });

  it('race 1: loadHistory finishes BEFORE chat.resume (ticketless fallback) without duplicating partial history', async () => {
    listMessagesPageSpy.mockResolvedValue({
      messages: [
        { id: 'u1', role: 'user', content: 'analyze', status: 'history', createdAt: 1_000 },
        { id: 'h-part', role: 'assistant', content: 'old partial', status: 'history', extra: { runId: 'run-r1' }, createdAt: 1_100 },
      ],
      total: 2,
      rawCount: 2,
    });
    mockNextConnectDeferred = true;
    mockNextSendRequestHandler = async () => ({
      resumed: true,
      runId: 'run-r1',
      state: 'running',
      replayCount: 0,
      lastResumeSeq: 0,
      startedAt: 1_050,
    });

    const { result } = renderHook(() => useBotChat(botA, sessionA));
    // loadHistory completes first while WS connect is still pending.
    await waitFor(() => expect(result.current.historyReady).toBe(true));
    expect(result.current.chat.messages).toHaveLength(2);

    // Now WS connect + ticketless chat.resume completes.
    await waitFor(() => expect(mockControllers).toHaveLength(1));
    act(() => {
      mockControllers[0].deferConnect()();
    });
    await waitFor(() => expect(result.current.chat.isRequesting).toBe(true));
    expect(mockControllers[0].sendRequestCalls[0]).toEqual({
      method: 'chat.resume',
      params: { sessionKey: 'sess-shared' },
    });

    act(() => {
      mockControllers[0].emitFrame({
        type: 'event',
        event: 'agent',
        payload: {
          sessionKey: 'sess-shared',
          runId: 'run-r1',
          resumeSeq: 1,
          stream: 'assistant',
          data: { text: 'live stream answer', delta: 'live stream answer' },
        },
      });
    });

    await waitFor(() => {
      const assistants = result.current.chat.messages.filter((m) => m.role === 'assistant');
      expect(assistants).toHaveLength(1);
      expect(assistants[0].content).toBe('live stream answer');
    });
  });

  it('race 2: chat.resume streams BEFORE slow loadHistory resolves — history never overwrites live stream', async () => {
    let resolveHistory!: (page: botSessionService.BotMessagePageView) => void;
    listMessagesPageSpy.mockImplementation(
      () => new Promise((resolve) => { resolveHistory = resolve; }),
    );
    mockNextSendRequestHandler = async () => ({
      resumed: true,
      runId: 'run-r2',
      state: 'running',
      replayCount: 0,
      lastResumeSeq: 0,
      startedAt: 1_050,
    });

    const { result } = renderHook(() => useBotChat(botA, sessionA));
    await waitFor(() => expect(result.current.chat.isRequesting).toBe(true));

    // Stream arrives BEFORE loadHistory finishes.
    act(() => {
      mockControllers[0].emitFrame({
        type: 'event',
        event: 'agent',
        payload: {
          sessionKey: 'sess-shared',
          runId: 'run-r2',
          resumeSeq: 1,
          stream: 'assistant',
          data: { text: 'streaming chunk 1', delta: 'streaming chunk 1' },
        },
      });
    });
    await waitFor(() => expect(result.current.chat.messages).toHaveLength(1));

    // Slow loadHistory finally resolves with the user turn + stale partial entry for run-r2.
    act(() => {
      resolveHistory({
        messages: [
          { id: 'u1', role: 'user', content: 'prompt', status: 'history', createdAt: 1_000 },
          { id: 'h-stale', role: 'assistant', content: 'stale', status: 'history', extra: { runId: 'run-r2' }, createdAt: 1_060 },
        ],
        total: 2,
        rawCount: 2,
      });
    });
    await waitFor(() => expect(result.current.historyReady).toBe(true));

    // Live streaming message must remain intact and NOT be overwritten or duplicated.
    expect(result.current.chat.messages.map((m) => m.role)).toEqual(['user', 'assistant']);
    expect(result.current.chat.messages[1].content).toBe('streaming chunk 1');

    // Subsequent live deltas still append smoothly.
    act(() => {
      mockControllers[0].emitFrame({
        type: 'event',
        event: 'agent',
        payload: {
          sessionKey: 'sess-shared',
          runId: 'run-r2',
          resumeSeq: 2,
          stream: 'assistant',
          data: { text: 'streaming chunk 1 + chunk 2', delta: ' + chunk 2' },
        },
      });
    });
    await waitFor(() => expect(result.current.chat.messages[1].content).toBe('streaming chunk 1 + chunk 2'));
  });

  it('deduplicates recently completed run (state=final within TTL) when persisted in history without flashing busy', async () => {
    listMessagesPageSpy.mockResolvedValue({
      messages: [
        { id: 'u1', role: 'user', content: 'done prompt', status: 'history', createdAt: 10_000 },
        { id: 'a1', role: 'assistant', content: 'already saved', status: 'history', createdAt: 12_000 },
      ],
      total: 2,
      rawCount: 2,
    });
    mockNextSendRequestHandler = async (_method, _params, controller) => {
      controller.emitFrame({
        type: 'event',
        event: 'chat',
        payload: {
          sessionKey: 'sess-shared',
          runId: 'run-finished',
          resumeSeq: 1,
          state: 'final',
          ts: 12_100,
          message: { role: 'assistant', content: [{ type: 'text', text: 'already saved' }] },
        },
      });
      return {
        resumed: true,
        runId: 'run-finished',
        state: 'final',
        replayCount: 1,
        lastResumeSeq: 1,
        startedAt: 10_200,
      };
    };

    const { result } = renderHook(() => useBotChat(botA, sessionA));
    await waitFor(() => expect(result.current.historyReady).toBe(true));
    await waitFor(() => expect(mockControllers[0]?.sendRequestCalls.length).toBe(1));

    expect(result.current.chat.isRequesting).toBe(false);
    expect(result.current.chat.messages).toHaveLength(2);
    expect(result.current.chat.messages[1].id).toBe('a1');
  });

  it('race 3: chat.resume finishes BEFORE slow loadHistory resolves — keeps unpersisted answer and deduplicates persisted answer', async () => {
    let resolveHistory!: (page: botSessionService.BotMessagePageView) => void;
    listMessagesPageSpy.mockImplementation(
      () => new Promise((resolve) => { resolveHistory = resolve; }),
    );
    mockNextSendRequestHandler = async () => ({
      resumed: true,
      runId: 'run-r3',
      state: 'running',
      replayCount: 0,
      lastResumeSeq: 0,
      startedAt: 10_000,
    });

    const { result, unmount } = renderHook(() => useBotChat(botA, sessionA));
    await waitFor(() => expect(result.current.chat.isRequesting).toBe(true));

    act(() => {
      mockControllers[0].emitFrame({
        type: 'event',
        event: 'chat',
        payload: {
          sessionKey: 'sess-shared',
          runId: 'run-r3',
          resumeSeq: 1,
          state: 'final',
          ts: 12_000,
          message: { role: 'assistant', content: [{ type: 'text', text: 'completed before history' }] },
        },
      });
    });
    await waitFor(() => expect(result.current.chat.isRequesting).toBe(false));

    // History snapshot was taken before persistence -> does NOT contain assistant answer yet.
    act(() => {
      resolveHistory({
        messages: [{ id: 'u1', role: 'user', content: 'prompt', status: 'history', createdAt: 9_900 }],
        total: 1,
        rawCount: 1,
      });
    });
    await waitFor(() => expect(result.current.historyReady).toBe(true));
    expect(result.current.chat.messages.map((m) => m.role)).toEqual(['user', 'assistant']);
    expect(result.current.chat.messages[1].content).toBe('completed before history');
    unmount();

    // Variant B: history snapshot already contains persisted final answer -> deduplicated.
    listMessagesPageSpy.mockImplementation(
      () => new Promise((resolve) => { resolveHistory = resolve; }),
    );
    const { result: result2 } = renderHook(() => useBotChat(botA, sessionA));
    await waitFor(() => expect(result2.current.chat.isRequesting).toBe(true));

    act(() => {
      mockControllers[1].emitFrame({
        type: 'event',
        event: 'chat',
        payload: {
          sessionKey: 'sess-shared',
          runId: 'run-r3',
          resumeSeq: 1,
          state: 'final',
          ts: 12_000,
          message: { role: 'assistant', content: [{ type: 'text', text: 'completed before history' }] },
        },
      });
    });
    await waitFor(() => expect(result2.current.chat.isRequesting).toBe(false));

    act(() => {
      resolveHistory({
        messages: [
          { id: 'u1', role: 'user', content: 'prompt', status: 'history', createdAt: 10_000 },
          { id: 'a-saved', role: 'assistant', content: 'completed before history', status: 'history', createdAt: 12_000 },
        ],
        total: 2,
        rawCount: 2,
      });
    });
    await waitFor(() => expect(result2.current.historyReady).toBe(true));
    expect(result2.current.chat.messages.map((m) => m.id)).toEqual(['u1', 'a-saved']);
  });

  it('stop() aborts a resumed run with the right sessionKey and exits requesting state', async () => {
    mockNextSendRequestHandler = async () => ({
      resumed: true,
      runId: 'run-abortable',
      state: 'running',
      replayCount: 0,
      lastResumeSeq: 0,
      startedAt: 10_000,
    });

    const { result } = renderHook(() => useBotChat(botA, sessionA));
    await waitFor(() => expect(result.current.chat.isRequesting).toBe(true));

    act(() => {
      result.current.stop();
    });

    await waitFor(() => expect(result.current.chat.isRequesting).toBe(false));
    expect(mockControllers[0].sentFrames).toContainEqual(
      expect.objectContaining({
        method: 'chat.abort',
        params: expect.objectContaining({ sessionKey: 'sess-shared' }),
      }),
    );
  });

  it('never sends chat.resume for non-OpenClaw engines like claude_code', async () => {
    const { result } = renderHook(() => useBotChat(claudeBot, sessionCC));
    await waitFor(() => expect(result.current.historyReady).toBe(true));
    await waitFor(() => expect(mockControllers).toHaveLength(1));
    await act(async () => Promise.resolve());

    expect(mockControllers[0].sendRequestCalls).toHaveLength(0);
    expect(result.current.chat.isRequesting).toBe(false);
  });

  it('defect 1 regression: deduplicates recently completed plain-text and tool-call turns when conversationRoundId differs from WS runId', async () => {
    const persisted = mapBotSessionMessages([
      {
        message_id: 'u-tool-1',
        session_id: 'sess-shared',
        role: 'user',
        content: 'check hostname',
        gmt_create: '2026-12-29T08:10:00.000Z',
        history_meta: { conversationRoundId: '8e04a82f-round-uuid' },
      },
      {
        message_id: 't-use-1',
        session_id: 'sess-shared',
        role: 'tool_use',
        content: '',
        gmt_create: '2026-12-29T08:10:01.000Z',
        history_meta: { conversationRoundId: '8e04a82f-round-uuid' },
        metadata: { tool_call_id: 'call_host_1', tool_name: 'exec', arguments: { command: 'hostname' } },
      },
      {
        message_id: 't-res-1',
        session_id: 'sess-shared',
        role: 'tool_result',
        content: 'sim-box',
        gmt_create: '2026-12-29T08:10:02.000Z',
        history_meta: { conversationRoundId: '8e04a82f-round-uuid' },
        metadata: { tool_call_id: 'call_host_1', tool_name: 'exec', result: 'sim-box' },
      },
      {
        message_id: 'a-tool-1',
        session_id: 'sess-shared',
        role: 'assistant',
        content: 'Hostname is sim-box.',
        gmt_create: '2026-12-29T08:10:03.000Z',
        history_meta: { conversationRoundId: '8e04a82f-round-uuid' },
      },
    ]);
    listMessagesPageSpy.mockResolvedValue({
      messages: persisted,
      total: persisted.length,
      rawCount: 4,
    });
    mockNextSendRequestHandler = async (_method, _params, controller) => {
      controller.emitFrame({
        type: 'event',
        event: 'agent',
        payload: {
          sessionKey: 'sess-shared',
          runId: 'a178f3dc-ws-run',
          resumeSeq: 1,
          stream: 'tool',
          data: { phase: 'start', toolCallId: 'call_host_1', name: 'exec', args: { command: 'hostname' } },
        },
      });
      controller.emitFrame({
        type: 'event',
        event: 'agent',
        payload: {
          sessionKey: 'sess-shared',
          runId: 'a178f3dc-ws-run',
          resumeSeq: 2,
          stream: 'tool',
          data: { phase: 'result', toolCallId: 'call_host_1', name: 'exec', result: 'sim-box', isError: false },
        },
      });
      controller.emitFrame({
        type: 'event',
        event: 'chat',
        payload: {
          sessionKey: 'sess-shared',
          runId: 'a178f3dc-ws-run',
          resumeSeq: 3,
          state: 'final',
          ts: Date.parse('2026-12-29T08:10:03.200Z'),
          message: { role: 'assistant', content: [{ type: 'text', text: 'Hostname is sim-box.' }] },
        },
      });
      return {
        resumed: true,
        runId: 'a178f3dc-ws-run',
        state: 'final',
        replayCount: 3,
        lastResumeSeq: 3,
        startedAt: Date.parse('2026-12-29T08:10:00.200Z'),
      };
    };

    const { result } = renderHook(() => useBotChat(botA, sessionA));
    await waitFor(() => expect(result.current.historyReady).toBe(true));
    await waitFor(() => expect(mockControllers[0]?.sendRequestCalls.length).toBe(1));

    expect(result.current.chat.isRequesting).toBe(false);
    expect(result.current.chat.messages.filter((m) => m.role === 'assistant')).toHaveLength(1);
    expect(result.current.chat.messages.some((m) => m.id.startsWith('resume:'))).toBe(false);
    expect(result.current.chat.messages.map((m) => m.role)).toEqual(['user', 'assistant']);
  });

  it('defect 2 regression: first-turn empty GET /messages restores user bubble and replaces synthetic resume bubble on terminal sync', async () => {
    const finalPersisted = mapBotSessionMessages([
      {
        message_id: 'u-first-1',
        session_id: 'sess-shared',
        role: 'user',
        content: 'first turn question',
        gmt_create: '2026-12-29T08:20:00.000Z',
        history_meta: { conversationRoundId: 'round-first-1' },
      },
      {
        message_id: 'a-first-1',
        session_id: 'sess-shared',
        role: 'assistant',
        content: 'first turn answer',
        gmt_create: '2026-12-29T08:20:03.000Z',
        history_meta: { conversationRoundId: 'round-first-1' },
      },
    ]);

    // First loadHistory (on immediate switch-back) returns empty; post-terminal sync returns persisted user+assistant.
    listMessagesPageSpy
      .mockResolvedValueOnce({ messages: [], total: 0, rawCount: 0 })
      .mockResolvedValue({ messages: finalPersisted, total: 2, rawCount: 2 });

    mockNextSendRequestHandler = async () => ({
      resumed: true,
      runId: 'ws-run-first-1',
      state: 'running',
      replayCount: 0,
      lastResumeSeq: 0,
      startedAt: Date.parse('2026-12-29T08:20:00.200Z'),
    });

    const { result } = renderHook(() => useBotChat(botA, sessionA));
    await waitFor(() => expect(result.current.historyReady).toBe(true));
    await waitFor(() => expect(result.current.chat.isRequesting).toBe(true));

    // Stream arrives while initial history was empty -> shows live assistant output.
    act(() => {
      mockControllers[0].emitFrame({
        type: 'event',
        event: 'agent',
        payload: {
          sessionKey: 'sess-shared',
          runId: 'ws-run-first-1',
          resumeSeq: 1,
          stream: 'assistant',
          data: { text: 'first turn answer', delta: 'first turn answer' },
        },
      });
    });
    await waitFor(() => expect(result.current.chat.messages).toHaveLength(1));

    // Run reaches final -> authoritative history sync runs and converges to [user, persistedAssistant] with zero duplicates.
    act(() => {
      mockControllers[0].emitFrame({
        type: 'event',
        event: 'chat',
        payload: {
          sessionKey: 'sess-shared',
          runId: 'ws-run-first-1',
          resumeSeq: 2,
          state: 'final',
          ts: Date.parse('2026-12-29T08:20:03.200Z'),
          message: { role: 'assistant', content: [{ type: 'text', text: 'first turn answer' }] },
        },
      });
    });

    await waitFor(() => expect(result.current.chat.isRequesting).toBe(false));
    await waitFor(() => expect(result.current.chat.messages.map((m) => m.id)).toEqual(['u-first-1', 'a-first-1']));
    expect(result.current.chat.messages[0]).toMatchObject({ role: 'user', content: 'first turn question' });
    expect(result.current.chat.messages[1]).toMatchObject({ role: 'assistant', content: 'first turn answer' });
  });

  it('defect 2 regression: keeps synthetic resume bubble while persistence lags, then converges on bounded retry', async () => {
    const finalPersisted = mapBotSessionMessages([
      {
        message_id: 'u-lag-1',
        session_id: 'sess-shared',
        role: 'user',
        content: 'lagged question',
        gmt_create: '2026-12-29T08:25:00.000Z',
        history_meta: { conversationRoundId: 'round-lag-1' },
      },
      {
        message_id: 'a-lag-1',
        session_id: 'sess-shared',
        role: 'assistant',
        content: 'lagged answer',
        gmt_create: '2026-12-29T08:25:02.000Z',
        history_meta: { conversationRoundId: 'round-lag-1' },
      },
    ]);

    // Call 1 (initial): empty; Call 2 (immediate terminal sync): still empty (lag); Call 3 (bounded retry): persisted!
    listMessagesPageSpy
      .mockResolvedValueOnce({ messages: [], total: 0, rawCount: 0 })
      .mockResolvedValueOnce({ messages: [], total: 0, rawCount: 0 })
      .mockResolvedValue({ messages: finalPersisted, total: 2, rawCount: 2 });

    mockNextSendRequestHandler = async () => ({
      resumed: true,
      runId: 'ws-run-lag-1',
      state: 'running',
      replayCount: 0,
      lastResumeSeq: 0,
      startedAt: Date.parse('2026-12-29T08:25:00.100Z'),
    });

    const { result } = renderHook(() => useBotChat(botA, sessionA));
    await waitFor(() => expect(result.current.historyReady).toBe(true));
    await waitFor(() => expect(result.current.chat.isRequesting).toBe(true));

    act(() => {
      mockControllers[0].emitFrame({
        type: 'event',
        event: 'chat',
        payload: {
          sessionKey: 'sess-shared',
          runId: 'ws-run-lag-1',
          resumeSeq: 1,
          state: 'final',
          ts: Date.parse('2026-12-29T08:25:02.200Z'),
          message: { role: 'assistant', content: [{ type: 'text', text: 'lagged answer' }] },
        },
      });
    });

    await waitFor(() => expect(result.current.chat.isRequesting).toBe(false));
    // During lag (after call 2 returned empty), resumed answer is NOT lost.
    expect(result.current.chat.messages.some((m) => m.content === 'lagged answer')).toBe(true);

    // Bounded retry (~600ms) fetches persisted user + assistant and replaces synthetic bubble cleanly.
    await waitFor(
      () => expect(result.current.chat.messages.map((m) => m.id)).toEqual(['u-lag-1', 'a-lag-1']),
      { timeout: 3000 },
    );
  });
});
