import { listBotPins, setBotPin, type BotPinScope } from '@/services/backendApi/bots/botPinController';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { toast } from 'sonner';

export const DEFAULT_MAX_BOT_PINS = 5;

type PinState = Record<string, string[]>;

/**
 * Put pinned items first, preserving the server's pin order inside the pinned
 * block and the caller's original order for everything else. Pure so the list
 * components and their tests share one rule.
 */
export function orderByPins<T>(
  items: T[],
  pinnedIds: readonly string[],
  getId: (item: T) => string,
): T[] {
  if (pinnedIds.length === 0) return items;
  const rank = new Map(pinnedIds.map((id, index) => [id, index]));
  return [...items].sort((left, right) => {
    const leftRank = rank.get(getId(left));
    const rightRank = rank.get(getId(right));
    if (leftRank === undefined && rightRank === undefined) return 0;
    if (leftRank === undefined) return 1;
    if (rightRank === undefined) return -1;
    return leftRank - rightRank;
  });
}

export interface BotPinsModel {
  pinnedIds(scope: string): string[];
  isPinned(scope: string, botId: string): boolean;
  isPending(scope: string, botId: string): boolean;
  togglePin(scope: string, botId: string): Promise<void>;
  loading: boolean;
}

/**
 * Load and mutate the caller's pin lists. Every scope is independent; limits
 * and errors are surfaced here so both the conversation sidebar and the Bot
 * management page behave the same way.
 */
export function useBotPins(scopes: readonly string[], enabled = true): BotPinsModel {
  const scopeKey = scopes.join('|');
  const [state, setState] = useState<PinState>({});
  const [loading, setLoading] = useState(false);
  const [pending, setPending] = useState<Record<string, boolean>>({});
  const requestSequence = useRef(0);
  const stateRef = useRef<PinState>({});
  stateRef.current = state;

  useEffect(() => {
    if (!enabled || !scopeKey) return;
    const sequence = ++requestSequence.current;
    const controller = new AbortController();
    setLoading(true);
    void Promise.all(
      scopes.map(async (scope) => {
        try {
          const response = await listBotPins(scope, controller.signal);
          return [scope, response.data?.items?.map((item) => item.bot_id) ?? []] as const;
        } catch {
          return [scope, []] as const;
        }
      }),
    )
      .then((entries) => {
        if (sequence !== requestSequence.current) return;
        setState(Object.fromEntries(entries));
      })
      .finally(() => {
        if (sequence === requestSequence.current) setLoading(false);
      });
    return () => controller.abort();
    // scopes is represented by scopeKey; callers pass a stable literal list.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [enabled, scopeKey]);

  const pinnedIds = useCallback((scope: string) => state[scope] ?? [], [state]);

  const isPinned = useCallback(
    (scope: string, botId: string) => (state[scope] ?? []).includes(botId),
    [state],
  );

  const isPending = useCallback(
    (scope: string, botId: string) => pending[`${scope}:${botId}`] === true,
    [pending],
  );

  const togglePin = useCallback(
    async (scope: string, botId: string) => {
      const key = `${scope}:${botId}`;
      if (pending[key]) return;
      const current = stateRef.current[scope] ?? [];
      const pinned = !current.includes(botId);
      if (pinned && current.length >= DEFAULT_MAX_BOT_PINS) {
        toast.error(`该列表最多置顶 ${DEFAULT_MAX_BOT_PINS} 个 Bot`);
        return;
      }
      const optimistic = pinned ? [...current, botId] : current.filter((id) => id !== botId);
      setPending((value) => ({ ...value, [key]: true }));
      setState((value) => ({ ...value, [scope]: optimistic }));
      try {
        const response = await setBotPin(scope, botId, pinned);
        // Trust the server's resulting state for the one row; the optimistic
        // list already matches its order for the common case.
        const resulting = response.data;
        if (resulting && resulting.pinned !== pinned) {
          setState((value) => ({
            ...value,
            [scope]: pinned
              ? (value[scope] ?? []).filter((id) => id !== botId)
              : [...(value[scope] ?? []), botId],
          }));
        }
      } catch (error) {
        setState((value) => ({ ...value, [scope]: current }));
        const message = error instanceof Error ? error.message : '';
        toast.error(
          message.includes('limit') || message.includes('置顶')
            ? `该列表最多置顶 ${DEFAULT_MAX_BOT_PINS} 个 Bot`
            : pinned
              ? '置顶失败，请稍后重试'
              : '取消置顶失败，请稍后重试',
        );
      } finally {
        setPending((value) => {
          const next = { ...value };
          delete next[key];
          return next;
        });
      }
    },
    [pending],
  );

  return useMemo(
    () => ({ pinnedIds, isPinned, isPending, togglePin, loading }),
    [pinnedIds, isPinned, isPending, togglePin, loading],
  );
}

/** Convenience literal for the three conversation groups. */
export const CONVERSATION_PIN_SCOPES: BotPinScope[] = [
  'conversation:managed',
  'conversation:team',
  'conversation:friend',
];
