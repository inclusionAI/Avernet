/** Opt-in host admission for isolated benchmark profiles; never cancels an admitted running turn. */
import { readFileSync } from 'node:fs';
import { performance } from 'node:perf_hooks';

type Context = { url: string; token: string };
type Rpc = (operation: string, body: Record<string, unknown>) => Promise<any>;
type Lease = { runId: string; started: boolean; expired: boolean; ended: boolean;
  deadline: number; controller: AbortController; pendingTimer?: ReturnType<typeof setTimeout> };

export function withBcsTurnWindow<T extends { channel?: any; events?: any }>(
  runtime: T,
  options: { context?: Context; rpc?: Rpc; now?: () => number } = {},
): T {
  const path = process.env.BCN_TURN_WINDOW_CONTEXT;
  if (!options.context && !path) return runtime;
  const context: Context = options.context ?? JSON.parse(readFileSync(path!, 'utf8'));
  const url = new URL(context.url);
  if (url.protocol !== 'http:' || url.hostname !== '127.0.0.1' || !context.token) {
    throw new Error('Invalid local native-turn admission context');
  }
  const dispatch = runtime.channel?.reply?.dispatchReplyWithBufferedBlockDispatcher;
  const subscribe = runtime.events?.onAgentEvent;
  if (typeof dispatch !== 'function' || typeof subscribe !== 'function') {
    throw new Error('Host runtime lacks native-turn admission capabilities');
  }
  const now = options.now ?? (() => performance.now());
  const rpc: Rpc = options.rpc ?? (async (operation, body) => {
    const response = await fetch(`${url.origin}/turn/${operation}`, {
      method: 'POST', headers: { Authorization: `Bearer ${context.token}`, 'Content-Type': 'application/json' },
      body: JSON.stringify(body), signal: AbortSignal.timeout(5000),
    });
    if (!response.ok) throw new Error('Native turn admission service unavailable');
    return response.json();
  });
  const ready = rpc('register', {});
  // Startup is checked independently by the host; retain rejection for each dispatch as well.
  void ready.catch(() => {});
  const leases = new Map<string, Lease>();
  const finish = async (lease: Lease, outcome: string) => {
    if (lease.ended) return;
    lease.ended = true;
    clearTimeout(lease.pendingTimer);
    try {
      await rpc('finish', { run_id: lease.runId, outcome });
    } catch (error) {
      // Stop this run without retrying or treating the host receipt as confirmed.
      lease.controller.abort();
      throw error;
    }
    for (const [ key, value ] of leases) if (value === lease) leases.delete(key);
  };
  const expirePending = (lease: Lease) => {
    if (lease.started || lease.ended) return;
    lease.expired = true;
    // Claim the terminal outcome before abort can emit an SDK error event.
    void finish(lease, 'window_closed').catch(() => {});
    lease.controller.abort();
  };
  const guardStart = (lease: Lease, agentRunId: string) => {
    if (!lease.started && now() >= lease.deadline) expirePending(lease);
    if (lease.expired) throw new Error('BCN_TURN_WINDOW_CLOSED');
    if (lease.ended) throw new Error('Native turn admission already ended');
    lease.started = true;
    clearTimeout(lease.pendingTimer);
    leases.set(agentRunId, lease);
  };
  const events = Object.create(runtime.events, {
    onAgentEvent: { value: (callback: (event: any) => unknown) => subscribe.call(runtime.events, (event: any) => {
      const lease = leases.get(event.runId);
      const phase = event.data?.phase?.toLowerCase();
      const terminal = event.stream === 'error' || (event.stream === 'lifecycle'
        && [ 'end', 'complete', 'completed', 'final', 'finish', 'finished', 'error', 'failed', 'aborted' ].includes(phase));
      try {
        const result = callback(event);
        if (lease && terminal) {
          void finish(lease,
            event.stream === 'error' || [ 'error', 'failed', 'aborted' ].includes(phase) ? 'error' : 'completed').catch(() => {});
        }
        return result;
      } catch (error) {
        if (lease && terminal) void finish(lease, 'error').catch(() => {});
        throw error;
      }
    }) },
  });
  const reply = Object.create(runtime.channel.reply, {
    dispatchReplyWithBufferedBlockDispatcher: { value: async (args: any) => {
      if (args.ctx?.Provider !== 'bcs' || !args.ctx?.ConversationLabel?.startsWith('BCS Group ')) {
        return dispatch.call(runtime.channel.reply, args);
      }
      await ready;
      const runId = args.replyOptions?.runId;
      if (typeof runId !== 'string' || !runId) throw new Error('Native admission requires a run id');
      const requestedAt = now();
      const receipt = await rpc('admit', { run_id: runId });
      if (receipt.ok !== true) throw new Error('BCN_TURN_WINDOW_CLOSED');
      if (!Number.isFinite(receipt.seconds_left) || receipt.seconds_left <= 0) {
        throw new Error('Invalid native turn admission receipt');
      }
      const lease: Lease = { runId, started: false, expired: false, ended: false,
        // Conservative local guard: IPC latency must not extend the host's window.
        deadline: requestedAt + receipt.seconds_left * 1000, controller: new AbortController() };
      leases.set(runId, lease);
      // A queued dispatch may never emit a start or terminal event.
      lease.pendingTimer = setTimeout(() => expirePending(lease), Math.ceil(Math.max(0, lease.deadline - now())));
      lease.pendingTimer.unref?.();
      let finalDelivered = false;
      const original = args.replyOptions ?? {};
      const dispatcher = args.dispatcherOptions ?? {};
      const guarded = { ...args,
        replyOptions: { ...original,
          abortSignal: original.abortSignal
            ? AbortSignal.any([ original.abortSignal, lease.controller.signal ]) : lease.controller.signal,
          onPreparedAgentRunStart: (event: any) => {
            guardStart(lease, event.runId);
            return original.onPreparedAgentRunStart
              ? original.onPreparedAgentRunStart(event) : original.onAgentRunStart?.(event.runId);
          },
          onAgentRunStart: (agentRunId: string, ...rest: unknown[]) => {
            guardStart(lease, agentRunId);
            return original.onAgentRunStart?.(agentRunId, ...rest);
          },
        },
        dispatcherOptions: { ...dispatcher, deliver: async (payload: any, info: any) => {
          if ((info?.kind ?? 'final') === 'final') finalDelivered = true;
          return dispatcher.deliver?.(payload, info);
        } },
      };
      try {
        const result = await dispatch.call(runtime.channel.reply, guarded);
        if (!lease.started && finalDelivered) await finish(lease, 'completed');
        // A queued dispatcher may settle before the model starts. Keep its lease until start/terminal.
        return result;
      } catch (error) {
        await finish(lease, lease.expired ? 'window_closed' : 'error');
        throw error;
      }
    } },
  });
  return Object.create(runtime, { channel: { value: Object.create(runtime.channel, { reply: { value: reply } }) },
    events: { value: events } });
}
