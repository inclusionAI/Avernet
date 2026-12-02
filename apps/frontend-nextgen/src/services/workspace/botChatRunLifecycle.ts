import type { OpenClawProvider } from '@tc-chat/adapters';
import type { ChatMessage } from '@tc-chat/core';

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
  getParseResult?: () => { content?: string; blocks?: unknown[]; sessionKey?: string };
  onComplete?: (messages: ChatMessage[]) => void;
  onError?: (error: Error) => void;
  parser?: { buildRequest?: (params: RecordValue) => Frame };
  transport?: {
    onMessage?: (frame: Frame) => void;
    onClose?: (...args: unknown[]) => void;
    connect?: () => Promise<void>;
    isConnected?: boolean;
    onReconnectFailed?: () => void;
    sendRequest?: (method: string, params: RecordValue) => Promise<unknown>;
  };
}
interface ActiveRun {
  requestId?: string;
  runId?: string;
  ticket?: string;
  lastActivity: number;
  lastResumeSeq: number;
  disconnected: boolean;
  recovering: boolean;
}
const CHECK_INTERVAL_MS = 15_000;
const REPLAY_TIMEOUT_MS = 10_000;
const terminalStates = new Set(['final', 'error', 'aborted']);
const record = (value: unknown): RecordValue | undefined =>
  value && typeof value === 'object' ? value as RecordValue : undefined;

/** WS only. Tool/lifecycle end is a step boundary, never a run terminal.
 * Recovery uses the server-issued read ticket, stays in memory and never resends chat.send.
 * A2A owns its independent cancellation/recovery state and is deliberately excluded.
 */
export function installBotChatRunLifecycle(inner: OpenClawProvider, sessionKey: string): () => void {
  const mutable = inner as unknown as MutableProvider;
  const transport = mutable.transport;
  const parser = mutable.parser;
  if (!transport?.onMessage || !parser?.buildRequest) return () => {};
  const original = {
    message: transport.onMessage, build: parser.buildRequest,
    complete: mutable.onComplete, error: mutable.onError,
    close: transport.onClose, connect: transport.connect, failed: transport.onReconnectFailed,
  };
  let active: ActiveRun | undefined;
  const settledRuns = new Set<string>();
  let disposed = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let replayTimer: ReturnType<typeof setTimeout> | undefined;
  const clearTimers = () => {
    clearTimeout(timer);
    clearTimeout(replayTimer);
    timer = replayTimer = undefined;
  };
  const current = (run: ActiveRun) => !disposed && active === run;
  const fail = (run: ActiveRun, message: string) => {
    if (current(run)) mutable.onError?.(new Error(message));
  };
  const finish = () => {
    const result = mutable.getParseResult?.();
    mutable.onComplete?.([{
      id: mutable.currentMessageId ?? '', role: 'assistant',
      content: result?.content ?? '', blocks: (result?.blocks ?? []) as ChatMessage['blocks'],
      sessionKey: result?.sessionKey ?? sessionKey, status: 'done',
    }]);
  };
  const recover = async (run: ActiveRun, reconnect: boolean) => {
    if (!current(run) || run.recovering || !run.ticket || !transport.sendRequest) return;
    run.recovering = true;
    try {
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
        replayTimer = setTimeout(() => fail(run, '执行已结束，但结果恢复未完成，请重新打开会话查看。'), REPLAY_TIMEOUT_MS);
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
  const forgetRun = () => {
    if (active?.runId) settledRuns.add(active.runId);
    if (settledRuns.size > 16) settledRuns.delete(settledRuns.values().next().value!);
    active = undefined;
  };
  const onComplete = (messages: ChatMessage[]) => {
    forgetRun();
    clearTimers();
    mutable._isRequesting = false;
    original.complete?.call(inner, messages);
  };
  const onError = (error: Error) => {
    forgetRun();
    clearTimers();
    mutable._isRequesting = false;
    original.error?.call(inner, error);
  };
  const buildRequest = (params: RecordValue) => {
    const frame = original.build.call(parser, params);
    if (frame.method === 'chat.send' && frame.params) {
      clearTimers();
      active = { requestId: frame.id, lastActivity: Date.now(), lastResumeSeq: 0, disconnected: false, recovering: false };
      // Older engines can ignore this optional field; only an issued ticket enables probes.
      frame.params.resumeEnabled = true;
      schedule(active);
    }
    return frame;
  };
  const onMessage = (frame: Frame) => {
    const run = active;
    const payload = frame.payload;
    if ((frame.event === 'chat' || frame.event === 'agent') && typeof payload?.runId === 'string'
      && settledRuns.has(payload.runId)) return;
    if (run && payload) {
      if (frame.type === 'res' && frame.id === run.requestId && frame.ok && payload.accepted === true) {
        if (typeof payload.runId === 'string') {
          run.runId = payload.runId;
          settledRuns.delete(payload.runId);
        }
        if (typeof payload.resumeTicket === 'string') run.ticket = payload.resumeTicket;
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
          run.lastActivity = Date.now();
        }
      }
    }
    original.message.call(transport, frame);
    // Some SDK versions ignore empty error/aborted frames (or final while approval is pending).
    // Reconcile only a real, matching chat terminal; never agent/item/command_output end.
    if (run && current(run) && frame.type === 'event' && frame.event === 'chat'
      && payload && payload.runId === run.runId && terminalStates.has(String(payload.state))) {
      if (payload.state === 'error') fail(run, typeof payload.errorMessage === 'string' ? payload.errorMessage : '本轮执行失败，请检查会话记录。');
      else finish();
    }
  };
  const onClose = (...args: unknown[]) => {
    original.close?.apply(transport, args);
    if (!active) return;
    active.disconnected = true;
    // SDK onClose clears only its inner flag. Keep both layers busy until replay/error/stop.
    mutable._isRequesting = true;
  };
  const connect = async () => {
    // WebSocket onOpen precedes the protocol handshake. Recover only once connect resolves.
    await original.connect?.call(transport);
    const run = active;
    if (!run?.disconnected) return;
    if (run.ticket) await recover(run, true);
    else fail(run, '连接已中断，当前运行时不支持恢复，请检查会话记录后再继续。');
  };
  const onReconnectFailed = () => {
    original.failed?.call(transport);
    if (active) fail(active, '连接恢复失败，执行结果尚未确认，请检查会话记录。');
  };
  mutable.onComplete = onComplete;
  mutable.onError = onError;
  parser.buildRequest = buildRequest;
  transport.onMessage = onMessage;
  transport.onClose = onClose;
  if (original.connect) transport.connect = connect;
  transport.onReconnectFailed = onReconnectFailed;
  return () => {
    disposed = true;
    active = undefined;
    clearTimers();
    if (parser.buildRequest === buildRequest) parser.buildRequest = original.build;
    if (transport.onMessage === onMessage) transport.onMessage = original.message;
    if (transport.onClose === onClose) transport.onClose = original.close;
    if (transport.connect === connect) transport.connect = original.connect;
    if (transport.onReconnectFailed === onReconnectFailed) transport.onReconnectFailed = original.failed;
    if (mutable.onComplete === onComplete) mutable.onComplete = original.complete;
    if (mutable.onError === onError) mutable.onError = original.error;
  };
}
