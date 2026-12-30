import { resolveBotUnavailable } from '@/domain/conversation/botAvailability';
import type { ConversationBotView } from '@/domain/conversation/types';
import { callerConversationRuntimeService } from '@/services/workspace/callerConversationRuntimeService';
import { resolveChatRuntimeStage, type ChatBotView } from '@/services/workspace/botSessionService';
import { useConversationStore } from '@/stores/conversationStore';
import { useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';

export type CallerRuntimeState = 'unprovisioned' | 'normal' | 'creating' | 'preparing' | 'abnormal' | 'restarting' | 'ready' | 'recovered';

export function isIndependentCaller(bot: ChatBotView): boolean {
  return bot.callType?.toLowerCase() === 'caller' && bot.botType === 'service'
    && Boolean(bot.engine) && bot.engine?.toLowerCase() !== 'teclaw'
    && !bot.isAgentCodingBot && resolveChatRuntimeStage(bot) === 'online';
}

export function isCallerRuntimeBlocked(state?: CallerRuntimeState): boolean {
  return state === 'creating' || state === 'preparing' || state === 'abnormal' || state === 'restarting';
}

function eligible(view: ConversationBotView): boolean {
  return isIndependentCaller(view.bot) && view.bot.chatable
    && view.bot.onlineAvailable !== false && !resolveBotUnavailable(view.bot, view.section).unavailable;
}

export interface CallerConversationRuntime {
  state(botId: string): CallerRuntimeState | undefined;
  beginCreate(view: ConversationBotView): boolean;
  preparing(botId: string): void;
  finishCreate(view: ConversationBotView, success: boolean, sessionId?: string): void;
  open(view: ConversationBotView): void;
  check(view: ConversationBotView): void;
  restart(view: ConversationBotView): Promise<void>;
}

interface RuntimeScope {
  userId: string | null;
  states: Map<string, CallerRuntimeState>;
  busy: Set<string>;
  checked: Map<string, number>;
  queue: ConversationBotView[];
  active: number;
  controller: AbortController;
}

/** Page-scoped state; background health reads are bounded and never gate directory rendering. */
export function useCallerConversationRuntime(
  userId: string | null, views: Map<string, ConversationBotView>,
): CallerConversationRuntime {
  const [, render] = useState(0);
  const scopeRef = useRef<RuntimeScope | null>(null);
  if (scopeRef.current?.userId !== userId || !scopeRef.current) {
    scopeRef.current?.controller.abort();
    scopeRef.current = { userId, states: new Map(), busy: new Set(), checked: new Map(),
      queue: [], active: 0, controller: new AbortController() };
  }
  const scope = scopeRef.current;
  useEffect(() => {
    if (scope.controller.signal.aborted) {
      scope.controller = new AbortController();
      scope.checked.clear();
      scope.queue = [];
    }
    return () => scope.controller.abort();
  }, [scope]);
  const set = (id: string, state: CallerRuntimeState | undefined) => {
    if (scopeRef.current !== scope || scope.controller.signal.aborted) return;
    if (state) scope.states.set(id, state);
    else scope.states.delete(id);
    render((value) => value + 1);
  };
  const observe = async (view: ConversationBotView) => {
    if (!userId || scopeRef.current !== scope || !eligible(view)) return;
    const id = view.bot.botId;
    if (scope.busy.has(id)) return;
    try {
      const previous = scope.states.get(id);
      const signal = scope.controller.signal;
      const response = await callerConversationRuntimeService.observe(view.bot, userId, signal);
      if (signal.aborted || scope.busy.has(id) || scope.states.get(id) !== previous
          || typeof response.data?.exists !== 'boolean' || typeof response.data.alive !== 'boolean'
          || typeof response.data.preparing !== 'boolean') return;
      set(id, !response.data.exists || response.data.preparing ? 'unprovisioned' : response.data.alive ? 'normal' : 'abnormal');
    } catch {
      // A failed health read is unknown, not evidence of a dead instance.
    }
  };
  // Shared queue across directory arrivals, with no polling for idle rows.
  const drain = () => {
    while (scope.active < 2 && scope.queue.length && !scope.controller.signal.aborted) {
      const view = scope.queue.shift()!;
      scope.active += 1;
      void observe(view).finally(() => {
        scope.active -= 1;
        drain();
      });
    }
  };
  const check = (view: ConversationBotView, priority = true) => {
    const id = view.bot.botId;
    if (!eligible(view) || scope.busy.has(id)) return;
    const queued = scope.queue.findIndex((item) => item.bot.botId === id);
    if (queued >= 0) {
      if (priority) scope.queue.unshift(...scope.queue.splice(queued, 1));
      return;
    }
    const checkedAt = scope.checked.get(id);
    if (checkedAt !== undefined && Date.now() - checkedAt < 30_000) return;
    scope.checked.set(id, Date.now());
    if (priority) scope.queue.unshift(view);
    else scope.queue.push(view);
    drain();
  };
  useEffect(() => {
    for (const view of views.values()) {
      if (!scope.checked.has(view.bot.botId)) check(view, false);
    }
  }, [views, scope]); // eslint-disable-line react-hooks/exhaustive-deps

  const open = (view: ConversationBotView) => {
    if (scopeRef.current !== scope || scope.controller.signal.aborted) return;
    const store = useConversationStore.getState();
    const id = view.bot.botId;
    store.setExpandedBot(id, true);
    store.selectConversation({ botId: id, section: view.section, origin: 'mine',
      scope: view.section === 'friend' ? 'all' : store.effectiveScopeByManagedBotId[id] ?? 'all',
      friendUserId: null, sessionId: null });
  };
  const ready = (id: string, state: 'ready' | 'recovered' = 'ready') => {
    scope.checked.set(id, Date.now());
    set(id, state);
    window.setTimeout(() => {
      if (scope.states.get(id) === state) set(id, 'normal');
    }, 3000);
  };
  return {
    state: (id) => {
      const view = views.get(id);
      return view && eligible(view) ? scope.states.get(id) : undefined;
    },
    open,
    check,
    beginCreate: (view) => {
      if (!eligible(view)) return true;
      const id = view.bot.botId;
      if (isCallerRuntimeBlocked(scope.states.get(id))) {
        open(view);
        return false;
      }
      scope.busy.add(id);
      if (!scope.states.has(id) || scope.states.get(id) === 'unprovisioned') {
        set(id, scope.states.get(id) === 'unprovisioned' ? 'preparing' : 'creating');
        open(view);
      }
      return true;
    },
    preparing: (id) => {
      if (scope.busy.has(id)) set(id, 'preparing');
    },
    finishCreate: (view, success, sessionId) => {
      const id = view.bot.botId;
      if (!scope.busy.delete(id)) return;
      if (success) {
        const state = scope.states.get(id);
        if (state === 'preparing' || state === 'creating') {
          if (scopeRef.current === scope && !scope.controller.signal.aborted) {
            const store = useConversationStore.getState();
            const list = view.section === 'friend'
              ? store.friendBotSessionsByBotId[id] : store.sessionsByBotId[id]?.sessions;
            if (!list || list.loading || !list.items.some((item) => item.sessionId === sessionId)) {
              store.invalidateBotSessionList(id);
            }
          }
          if (state === 'preparing') ready(id);
          else set(id, 'normal');
        } else set(id, 'normal');
      } else {
        set(id, undefined);
        void observe(view);
      }
    },
    restart: async (view) => {
      const id = view.bot.botId;
      if (!userId || scopeRef.current !== scope || scope.controller.signal.aborted || !eligible(view) || scope.busy.has(id) || scope.states.get(id) !== 'abnormal') return;
      scope.busy.add(id);
      set(id, 'restarting');
      const signal = scope.controller.signal;
      try {
        const started = Date.now();
        let poll = false;
        do {
          const response = await callerConversationRuntimeService.recover(view.bot, userId, poll, signal);
          if (signal.aborted) return;
          if (typeof response.data?.ready !== 'boolean') throw new Error('Invalid recovery response');
          if (response.data.ready) {
            useConversationStore.getState().invalidateBotSessionList(id);
            ready(id, 'recovered');
            return;
          }
          poll = response.data.retrySubmission !== true;
          await new Promise((resolve) => {
            window.setTimeout(resolve, 3000);
          });
        } while (!signal.aborted && Date.now() - started < 150_000);
        throw new Error('Caller recovery timed out');
      } catch {
        if (!signal.aborted) {
          set(id, 'abnormal');
          toast.error('对话服务恢复未完成，请稍后重试');
        }
      } finally {
        scope.busy.delete(id);
      }
    },
  };
}
