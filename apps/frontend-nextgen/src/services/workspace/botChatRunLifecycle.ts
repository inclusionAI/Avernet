import type { OpenClawProvider } from '@tc-chat/adapters';
import type { ChatMessage, TextBlock } from '@tc-chat/core';
import {
  buildResumeMessageId,
  type ResumedRunIdentity,
} from './botChatResumeReconcile';
import {
  clearPersistedBotChatRun,
  readPersistedBotChatRun,
  savePersistedBotChatRun,
  type BotChatResumeScope,
} from './botChatRunResumeStorage';

type RecordValue = Record<string, unknown>;
interface Frame {
  type?: string;
  id?: string;
  method?: string;
  ok?: boolean;
  params?: RecordValue;
  event?: string;
  payload?: RecordValue;
}
interface MutableProvider {
  _isRequesting?: boolean;
  currentMessageId?: string;
  currentSessionKey?: string;
  getParseResult?: () => { content?: string; blocks?: unknown[]; sessionKey?: string };
  onMessage?: (message: ChatMessage) => void;
  onComplete?: (messages: ChatMessage[]) => void;
  onError?: (error: Error) => void;
  parser?: {
    buildRequest?: (params: RecordValue) => Frame;
    reset?: () => void;
    setSessionKey?: (sessionKey: string) => void;
  };
  transport?: {
    onMessage?: (frame: Frame) => void;
    onClose?: (...args: unknown[]) => void;
    connect?: () => Promise<void>;
    isConnected?: boolean;
    onReconnectFailed?: () => void;
    send?: (frame: Frame) => Promise<void>;
    sendRequest?: (method: string, params: RecordValue) => Promise<unknown>;
  };
}
interface ActiveRun {
  requestId?: string;
  runId?: string;
  ticket?: string;
  startedAt?: number;
  finalTs?: number;
  messageId?: string;
  resumed?: boolean;
  resumedWithoutTicket?: boolean;
  silentTerminalReplay?: boolean;
  silentReplayMessage?: ChatMessage;
  lastActivity: number;
  lastResumeSeq: number;
  disconnected: boolean;
  recovering: boolean;
}

export interface BotChatRunResumeState {
  active: boolean;
  settled?: boolean;
  runId?: string;
  messageId?: string;
  startedAt?: number;
  finalTs?: number;
  resumed?: boolean;
}

export interface BotChatRunLifecycleOptions {
  /** Isolated scope for tab-level sessionStorage ticket persistence. */
  resumeScope?: BotChatResumeScope;
  /**
   * Controls session-entry chat.resume eligibility:
   * - true: OpenClaw engine (attempt resume unless hello-ok explicitly omits chat.resume)
   * - false: non-OpenClaw engine (never attempt OpenClaw session resume)
   * - undefined: attempt only when hello-ok explicitly advertises chat.resume
   */
  sessionResumeEnabled?: boolean;
  /** Synchronous notification when a resumed live run enters or leaves requesting state. */
  onResumeStateChange?: (state: BotChatRunResumeState) => void;
  /** Synchronous notification when an already-terminal resumed run completes replay. */
  onResumedTerminalMessage?: (message: ChatMessage, run: ResumedRunIdentity) => void;
}

const CHECK_INTERVAL_MS = 15_000;
const REPLAY_TIMEOUT_MS = 10_000;
const INITIAL_RESUME_TIMEOUT_MS = 8_000;
const MAX_BUFFERED_RESUME_FRAMES = 5_000;
const INTERNAL_RPC_METHODS = new Set(['chat.status', 'chat.resume']);
const terminalStates = new Set(['final', 'error', 'aborted']);
const record = (value: unknown): RecordValue | undefined =>
  value && typeof value === 'object' ? (value as RecordValue) : undefined;

function isMethodUnsupportedError(error: unknown): boolean {
  if (!error || typeof error !== 'object') return false;
  const code = String((error as { code?: unknown }).code ?? '').toUpperCase();
  if (code === 'METHOD_NOT_FOUND' || code === 'UNKNOWN_METHOD' || code === 'UNSUPPORTED_ENGINE') {
    return true;
  }
  const message = String((error as { message?: unknown }).message ?? '').toLowerCase();
  return message.includes('unknown method') || message.includes('method not found');
}

/** WS only. Tool/lifecycle end is a step boundary, never a run terminal.
 * Recovery uses the server-issued read ticket (persisted in tab-scoped sessionStorage
 * across Bot/session switches) with automatic ticketless chat.resume({ sessionKey })
 * fallback on session re-entry, and never resends chat.send.
 * A2A owns its independent cancellation/recovery state and is deliberately excluded.
 */
export function installBotChatRunLifecycle(
  inner: OpenClawProvider,
  sessionKey: string,
  options?: BotChatRunLifecycleOptions,
): () => void {
  const mutable = inner as unknown as MutableProvider;
  const transport = mutable.transport;
  const parser = mutable.parser;
  if (!transport?.onMessage || !parser?.buildRequest) return () => {};
  const resumeScope = options?.resumeScope;
  const original = {
    message: transport.onMessage,
    send: transport.send,
    build: parser.buildRequest,
    onMessage: mutable.onMessage,
    complete: mutable.onComplete,
    error: mutable.onError,
    close: transport.onClose,
    connect: transport.connect,
    failed: transport.onReconnectFailed,
  };
  let active: ActiveRun | undefined;
  const settledRuns = new Set<string>();
  const internalRpcIds = new Set<string>();
  let serverAdvertisedResume: boolean | undefined;
  let initialResuming = false;
  let bufferingInitialResume = false;
  let bufferedFrames: Frame[] = [];
  let resumeAttemptEpoch = 0;
  let disposed = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let replayTimer: ReturnType<typeof setTimeout> | undefined;

  const clearTimers = () => {
    clearTimeout(timer);
    clearTimeout(replayTimer);
    timer = replayTimer = undefined;
  };
  const current = (run: ActiveRun) => !disposed && active === run;

  const canAttemptSessionResume = (): boolean => {
    if (options?.sessionResumeEnabled === false) return false;
    if (serverAdvertisedResume !== undefined) return serverAdvertisedResume;
    return options?.sessionResumeEnabled === true;
  };

  const decorateResumedMessage = (run: ActiveRun, message: ChatMessage): ChatMessage => {
    if (!run.resumed) return message;
    if (run.messageId && message.id !== run.messageId) return message;
    return {
      ...message,
      extra: {
        ...(message.extra ?? {}),
        ...(run.runId ? { runId: run.runId } : {}),
        resumedRun: true,
        ...(run.startedAt !== undefined ? { resumeStartedAt: run.startedAt } : {}),
        ...(run.finalTs !== undefined ? { resumeFinalTs: run.finalTs } : {}),
      },
    };
  };

  const fail = (run: ActiveRun, message: string) => {
    if (current(run)) mutable.onError?.(new Error(message));
  };
  const finish = () => {
    const result = mutable.getParseResult?.();
    mutable.onComplete?.([{
      id: mutable.currentMessageId ?? '',
      role: 'assistant',
      content: result?.content ?? '',
      blocks: (result?.blocks ?? []) as ChatMessage['blocks'],
      sessionKey: result?.sessionKey ?? sessionKey,
      status: 'done',
    }]);
  };

  const forgetRun = (clearStorage = true) => {
    const prev = active;
    if (prev?.runId) settledRuns.add(prev.runId);
    if (settledRuns.size > 16) settledRuns.delete(settledRuns.values().next().value!);
    if (clearStorage && resumeScope) clearPersistedBotChatRun(resumeScope, prev?.runId);
    active = undefined;
    if (prev?.resumed && !prev.silentTerminalReplay) {
      options?.onResumeStateChange?.({
        active: false,
        settled: true,
        runId: prev.runId,
        messageId: prev.messageId,
        startedAt: prev.startedAt,
        finalTs: prev.finalTs,
      });
    }
  };

  const recover = async (run: ActiveRun, reconnect: boolean) => {
    if (!current(run) || run.recovering || !transport.sendRequest) return;
    if (!run.ticket && !(reconnect && run.resumedWithoutTicket)) return;
    run.recovering = true;
    try {
      if (run.ticket) {
        const params = { sessionKey, resumeTicket: run.ticket };
        const status = record(await transport.sendRequest('chat.status', { ...params }));
        if (!current(run)) return;
        if (!status?.found || status.resumable === false || status.runId !== run.runId) {
          fail(run, '无法恢复本轮执行结果，请检查会话记录后再继续。');
          return;
        }
        if (!reconnect && !terminalStates.has(String(status.state))) return;
        // Keep the existing parser and message ID; resumeSeq deduplicates replayed events.
        mutable._isRequesting = true;
        const response = record(await transport.sendRequest('chat.resume', { ...params }));
        if (!current(run)) return;
        if (!response?.resumed || response.runId !== run.runId) {
          fail(run, '恢复对话失败，请检查会话记录后再继续。');
          return;
        }
        run.disconnected = false;
        if (terminalStates.has(String(status.state))) {
          replayTimer = setTimeout(
            () => fail(run, '执行已结束，但结果恢复未完成，请重新打开会话查看。'),
            REPLAY_TIMEOUT_MS,
          );
        }
        return;
      }

      // Ticketless mid-stream reconnect for a run originally attached via sessionKey.
      mutable._isRequesting = true;
      const response = record(await transport.sendRequest('chat.resume', { sessionKey }));
      if (!current(run)) return;
      if (!response?.resumed || response.runId !== run.runId) {
        fail(run, '恢复对话失败，请检查会话记录后再继续。');
        return;
      }
      run.disconnected = false;
      if (terminalStates.has(String(response.state))) {
        replayTimer = setTimeout(
          () => fail(run, '执行已结束，但结果恢复未完成，请重新打开会话查看。'),
          REPLAY_TIMEOUT_MS,
        );
      }
    } catch {
      if (reconnect) fail(run, '连接恢复失败，执行结果尚未确认，请检查会话记录。');
      // A transient status failure during a healthy stream must not terminate the run.
    } finally {
      run.recovering = false;
      if (!reconnect && current(run) && run.disconnected && transport.isConnected) void recover(run, true);
    }
  };

  const schedule = (run: ActiveRun) => {
    timer = setTimeout(() => {
      if (!current(run)) return;
      if (!run.disconnected && Date.now() - run.lastActivity >= CHECK_INTERVAL_MS) void recover(run, false);
      schedule(run);
    }, CHECK_INTERVAL_MS);
  };

  type ResumeRpcOutcome =
    | { ok: true; payload?: RecordValue }
    | { ok: false; timedOut: true }
    | { ok: false; timedOut: false; error: unknown };

  const sendInitialResumeRpc = async (params: RecordValue): Promise<ResumeRpcOutcome> => {
    if (!transport.sendRequest) return { ok: false, timedOut: false, error: new Error('No sendRequest') };
    let timeoutId: ReturnType<typeof setTimeout> | undefined;
    try {
      const result = await Promise.race<
        | { kind: 'res'; value: unknown }
        | { kind: 'timeout' }
      >([
        transport.sendRequest('chat.resume', params).then((value) => ({ kind: 'res' as const, value })),
        new Promise<{ kind: 'timeout' }>((resolve) => {
          timeoutId = setTimeout(() => resolve({ kind: 'timeout' }), INITIAL_RESUME_TIMEOUT_MS);
        }),
      ]);
      if (result.kind === 'timeout') return { ok: false, timedOut: true };
      return { ok: true, payload: record(result.value) };
    } catch (error) {
      return { ok: false, timedOut: false, error };
    } finally {
      if (timeoutId !== undefined) clearTimeout(timeoutId);
    }
  };

  const onMessageCallback = (message: ChatMessage) => {
    const run = active;
    if (run?.silentTerminalReplay) {
      if (!run.messageId || message.id === run.messageId) {
        run.silentReplayMessage = decorateResumedMessage(run, message);
        return;
      }
    }
    const next = run ? decorateResumedMessage(run, message) : message;
    original.onMessage?.call(inner, next);
  };

  const onComplete = (messages: ChatMessage[]) => {
    const run = active;
    if (run?.silentTerminalReplay) {
      const raw = messages[messages.length - 1] ?? run.silentReplayMessage;
      const finalMessage = raw ? decorateResumedMessage(run, { ...raw, status: 'done' }) : undefined;
      const identity: ResumedRunIdentity = {
        runId: run.runId ?? '',
        messageId: run.messageId ?? raw?.id ?? '',
        startedAt: run.startedAt,
        finalTs: run.finalTs,
        terminal: true,
      };
      forgetRun(true);
      clearTimers();
      mutable._isRequesting = false;
      if (finalMessage) options?.onResumedTerminalMessage?.(finalMessage, identity);
      return;
    }
    const decorated = run?.resumed ? messages.map((message) => decorateResumedMessage(run, message)) : messages;
    forgetRun(true);
    clearTimers();
    mutable._isRequesting = false;
    original.complete?.call(inner, decorated);
  };

  const onError = (error: Error) => {
    const run = active;
    if (run?.silentTerminalReplay) {
      const fallbackText = error.message || '执行失败';
      const raw: ChatMessage = run.silentReplayMessage ?? {
        id: run.messageId ?? mutable.currentMessageId ?? '',
        role: 'assistant',
        content: fallbackText,
        status: 'error',
        blocks: [{ type: 'text', content: fallbackText } as TextBlock],
        sessionKey,
      };
      const finalMessage = decorateResumedMessage(run, { ...raw, status: 'error' });
      const identity: ResumedRunIdentity = {
        runId: run.runId ?? '',
        messageId: run.messageId ?? finalMessage.id,
        startedAt: run.startedAt,
        finalTs: run.finalTs,
        terminal: true,
      };
      forgetRun(true);
      clearTimers();
      mutable._isRequesting = false;
      options?.onResumedTerminalMessage?.(finalMessage, identity);
      return;
    }
    forgetRun(true);
    clearTimers();
    mutable._isRequesting = false;
    original.error?.call(inner, error);
  };

  const send = original.send
    ? (frame: Frame) => {
        if (
          frame?.type === 'req' &&
          typeof frame.id === 'string' &&
          typeof frame.method === 'string' &&
          INTERNAL_RPC_METHODS.has(frame.method)
        ) {
          internalRpcIds.add(frame.id);
          if (internalRpcIds.size > 64) {
            internalRpcIds.delete(internalRpcIds.values().next().value!);
          }
        }
        return original.send!.call(transport, frame);
      }
    : undefined;

  const buildRequest = (params: RecordValue) => {
    const frame = original.build.call(parser, params);
    if (frame.method === 'chat.send' && frame.params) {
      resumeAttemptEpoch += 1;
      bufferingInitialResume = false;
      bufferedFrames = [];
      clearTimers();
      if (resumeScope) clearPersistedBotChatRun(resumeScope);
      const now = Date.now();
      active = {
        requestId: frame.id,
        startedAt: now,
        lastActivity: now,
        lastResumeSeq: 0,
        disconnected: false,
        recovering: false,
      };
      // Older engines can ignore this optional field; only an issued ticket enables probes.
      frame.params.resumeEnabled = true;
      schedule(active);
    }
    return frame;
  };

  const onMessage = (frame: Frame) => {
    const payload = frame.payload;
    if (frame.type === 'res' && frame.ok && payload?.type === 'hello-ok') {
      const methods = record(payload.features)?.methods;
      if (Array.isArray(methods)) {
        serverAdvertisedResume = methods.includes('chat.resume');
      }
    }
    if (frame.type === 'res' && typeof frame.id === 'string' && internalRpcIds.has(frame.id)) {
      internalRpcIds.delete(frame.id);
      return;
    }
    if (bufferingInitialResume) {
      if (frame.type === 'event' && (frame.event === 'agent' || frame.event === 'chat')) {
        const inject = typeof payload?.runId === 'string' && payload.runId.startsWith('inject-');
        if (!inject) {
          if (payload?.sessionKey && payload.sessionKey !== sessionKey) return;
          if (bufferedFrames.length < MAX_BUFFERED_RESUME_FRAMES) {
            bufferedFrames.push(frame);
          }
          return;
        }
      }
    }

    const run = active;
    if (
      (frame.event === 'chat' || frame.event === 'agent') &&
      typeof payload?.runId === 'string' &&
      settledRuns.has(payload.runId)
    ) {
      return;
    }
    if (run && payload) {
      if (frame.type === 'res' && frame.id === run.requestId && frame.ok && payload.accepted === true) {
        if (typeof payload.runId === 'string') {
          run.runId = payload.runId;
          settledRuns.delete(payload.runId);
        }
        if (typeof payload.resumeTicket === 'string') run.ticket = payload.resumeTicket;
        if (typeof payload.startedAt === 'number' && Number.isFinite(payload.startedAt)) {
          run.startedAt = payload.startedAt;
        }
        if (resumeScope && run.runId && run.ticket && payload.status !== 'ok') {
          savePersistedBotChatRun(resumeScope, {
            runId: run.runId,
            resumeTicket: run.ticket,
            startedAt: run.startedAt,
            updatedAt: Date.now(),
          });
        }
      }
      if (frame.type === 'event' && (frame.event === 'agent' || frame.event === 'chat')) {
        const inject = typeof payload.runId === 'string' && payload.runId.startsWith('inject-');
        if (!inject) {
          if (payload.sessionKey && payload.sessionKey !== sessionKey) return;
          if (run.runId && payload.runId && payload.runId !== run.runId) {
            // Child/injected agent steps may have their own run IDs; preserve their SDK delivery.
            if (frame.event === 'agent') original.message.call(transport, frame);
            return;
          }
          if (!run.runId && typeof payload.runId === 'string') run.runId = payload.runId;
          if (typeof payload.resumeSeq === 'number') {
            if (payload.resumeSeq <= run.lastResumeSeq) return;
            run.lastResumeSeq = payload.resumeSeq;
          }
          if (frame.event === 'chat' && terminalStates.has(String(payload.state)) && typeof payload.ts === 'number') {
            run.finalTs = payload.ts;
          }
          run.lastActivity = Date.now();
        }
      }
    }
    original.message.call(transport, frame);
    // Some SDK versions ignore empty error/aborted frames (or final while approval is pending).
    // Reconcile only a real, matching chat terminal; never agent/item/command_output end.
    if (
      run &&
      current(run) &&
      frame.type === 'event' &&
      frame.event === 'chat' &&
      payload &&
      payload.runId === run.runId &&
      terminalStates.has(String(payload.state))
    ) {
      if (payload.state === 'error') {
        fail(run, typeof payload.errorMessage === 'string' ? payload.errorMessage : '本轮执行失败，请检查会话记录。');
      } else {
        finish();
      }
    }
  };

  const attachResumedRun = (
    response: RecordValue,
    ticket: string | undefined,
    storedStartedAt: number | undefined,
  ) => {
    const runId = typeof response.runId === 'string' ? response.runId : '';
    if (!runId) return;
    const state = String(response.state ?? 'running');
    const replayCount = typeof response.replayCount === 'number' && Number.isFinite(response.replayCount)
      ? response.replayCount
      : 0;
    const startedAt =
      typeof response.startedAt === 'number' && Number.isFinite(response.startedAt)
        ? response.startedAt
        : storedStartedAt;
    const isTerminal = terminalStates.has(state);
    const pendingFrames = bufferedFrames;
    bufferingInitialResume = false;
    bufferedFrames = [];

    if (isTerminal) {
      if (resumeScope) clearPersistedBotChatRun(resumeScope, runId);
      if (replayCount <= 0 && pendingFrames.length === 0) {
        return;
      }
      const messageId = buildResumeMessageId(runId);
      parser.reset?.();
      parser.setSessionKey?.(sessionKey);
      mutable.currentMessageId = messageId;
      mutable.currentSessionKey = sessionKey;
      const run: ActiveRun = {
        runId,
        ticket,
        startedAt,
        messageId,
        resumed: true,
        resumedWithoutTicket: !ticket,
        silentTerminalReplay: true,
        lastActivity: Date.now(),
        lastResumeSeq: 0,
        disconnected: false,
        recovering: false,
      };
      active = run;
      settledRuns.delete(runId);
      for (const frame of pendingFrames) {
        if (!current(run)) break;
        onMessage(frame);
      }
      if (current(run)) {
        replayTimer = setTimeout(() => {
          if (current(run)) {
            forgetRun(true);
            clearTimers();
          }
        }, REPLAY_TIMEOUT_MS);
      }
      return;
    }

    // Active unfinished run: rebuild from a fresh parser and stream live updates.
    const messageId = buildResumeMessageId(runId);
    parser.reset?.();
    parser.setSessionKey?.(sessionKey);
    mutable.currentMessageId = messageId;
    mutable.currentSessionKey = sessionKey;
    mutable._isRequesting = true;
    const run: ActiveRun = {
      runId,
      ticket,
      startedAt,
      messageId,
      resumed: true,
      resumedWithoutTicket: !ticket,
      lastActivity: Date.now(),
      lastResumeSeq: 0,
      disconnected: false,
      recovering: false,
    };
    active = run;
    settledRuns.delete(runId);
    if (resumeScope && ticket) {
      savePersistedBotChatRun(resumeScope, {
        runId,
        resumeTicket: ticket,
        startedAt,
        updatedAt: Date.now(),
      });
    }
    options?.onResumeStateChange?.({
      active: true,
      runId,
      messageId,
      startedAt,
      resumed: true,
    });
    schedule(run);
    for (const frame of pendingFrames) {
      if (!current(run)) break;
      onMessage(frame);
    }
  };

  const attemptInitialResume = async () => {
    if (disposed || active || initialResuming || !transport.sendRequest || !canAttemptSessionResume()) return;
    initialResuming = true;
    const attemptEpoch = ++resumeAttemptEpoch;
    bufferingInitialResume = true;
    bufferedFrames = [];
    try {
      const stored = resumeScope ? readPersistedBotChatRun(resumeScope) : undefined;
      if (stored) {
        const ticketResult = await sendInitialResumeRpc({
          sessionKey,
          resumeTicket: stored.resumeTicket,
        });
        if (disposed || attemptEpoch !== resumeAttemptEpoch || active) return;
        if (ticketResult.ok && ticketResult.payload?.resumed === true && typeof ticketResult.payload.runId === 'string') {
          attachResumedRun(ticketResult.payload, stored.resumeTicket, stored.startedAt);
          return;
        }
        // Ticket no longer valid or run missing/overflowed: clear stale record.
        if (resumeScope) clearPersistedBotChatRun(resumeScope, stored.runId);
        if (!ticketResult.ok && (ticketResult.timedOut || isMethodUnsupportedError(ticketResult.error))) {
          return;
        }
        const reason = ticketResult.ok && typeof ticketResult.payload?.reason === 'string'
          ? ticketResult.payload.reason
          : undefined;
        if (reason === 'CACHE_LIMIT') return;
        // Fall through to ticketless sessionKey lookup when stored ticket was stale/mismatched.
        bufferedFrames = [];
      }

      const sessionResult = await sendInitialResumeRpc({ sessionKey });
      if (disposed || attemptEpoch !== resumeAttemptEpoch || active) return;
      if (sessionResult.ok && sessionResult.payload?.resumed === true && typeof sessionResult.payload.runId === 'string') {
        attachResumedRun(sessionResult.payload, undefined, undefined);
      }
    } finally {
      bufferingInitialResume = false;
      bufferedFrames = [];
      initialResuming = false;
    }
  };

  const onClose = (...args: unknown[]) => {
    original.close?.apply(transport, args);
    internalRpcIds.clear();
    if (!active) return;
    if (active.silentTerminalReplay) {
      forgetRun(true);
      clearTimers();
      return;
    }
    active.disconnected = true;
    // SDK onClose clears only its inner flag. Keep both layers busy until replay/error/stop.
    mutable._isRequesting = true;
  };

  const connect = async () => {
    // WebSocket onOpen precedes the protocol handshake. Recover only once connect resolves.
    await original.connect?.call(transport);
    if (disposed) return;
    const run = active;
    if (run) {
      if (!run.disconnected) return;
      if (run.ticket || run.resumedWithoutTicket) await recover(run, true);
      else fail(run, '连接已中断，当前运行时不支持恢复，请检查会话记录后再继续。');
      return;
    }
    await attemptInitialResume();
  };

  const onReconnectFailed = () => {
    original.failed?.call(transport);
    if (!active) return;
    if (active.silentTerminalReplay) {
      forgetRun(true);
      clearTimers();
      return;
    }
    fail(active, '连接恢复失败，执行结果尚未确认，请检查会话记录。');
  };

  mutable.onMessage = onMessageCallback;
  mutable.onComplete = onComplete;
  mutable.onError = onError;
  parser.buildRequest = buildRequest;
  transport.onMessage = onMessage;
  if (send) transport.send = send;
  transport.onClose = onClose;
  if (original.connect) transport.connect = connect;
  transport.onReconnectFailed = onReconnectFailed;

  return () => {
    disposed = true;
    resumeAttemptEpoch += 1;
    bufferingInitialResume = false;
    bufferedFrames = [];
    const wasResumedActive = Boolean(active?.resumed && !active.silentTerminalReplay);
    // Preserve persisted ticket in sessionStorage when switching away; only clear in-memory state.
    active = undefined;
    clearTimers();
    internalRpcIds.clear();
    if (parser.buildRequest === buildRequest) parser.buildRequest = original.build;
    if (transport.onMessage === onMessage) transport.onMessage = original.message;
    if (send && transport.send === send) transport.send = original.send;
    if (transport.onClose === onClose) transport.onClose = original.close;
    if (transport.connect === connect) transport.connect = original.connect;
    if (transport.onReconnectFailed === onReconnectFailed) transport.onReconnectFailed = original.failed;
    if (mutable.onMessage === onMessageCallback) mutable.onMessage = original.onMessage;
    if (mutable.onComplete === onComplete) mutable.onComplete = original.complete;
    if (mutable.onError === onError) mutable.onError = original.error;
    if (wasResumedActive) {
      options?.onResumeStateChange?.({ active: false });
    }
  };
}
