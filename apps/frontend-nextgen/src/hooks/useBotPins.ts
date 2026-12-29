import type { BotPinScope } from '@/domain/botPins';
import { botPinService } from '@/services/botWorkshop/botPinService';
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
  /** True once the requested scopes' lists have settled; pin writes must wait for this. */
  ready: boolean;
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
  const [loadedKey, setLoadedKey] = useState('');
  const [pending, setPending] = useState<Record<string, boolean>>({});
  const requestSequence = useRef(0);
  const stateRef = useRef<PinState>({});
  const limitsRef = useRef<Record<string, number>>({});

  /** Apply one scope's list synchronously so rapid clicks read the latest order. */
  const applyScope = useCallback((scope: string, nextList: string[]) => {
    const next = { ...stateRef.current, [scope]: nextList };
    stateRef.current = next;
    setState(next);
  }, []);

  useEffect(() => {
    if (!enabled || !scopeKey) return;
    const sequence = ++requestSequence.current;
    const controller = new AbortController();
    setLoading(true);
    void Promise.all(
      scopes.map(async (scope) => {
        try {
          const result = await botPinService.list(scope, controller.signal);
          return {
            scope,
            ids: result?.items?.map((item) => item.bot_id) ?? [],
            maxPins: result?.max_pins ?? DEFAULT_MAX_BOT_PINS,
          };
        } catch {
          return { scope, ids: [], maxPins: DEFAULT_MAX_BOT_PINS };
        }
      }),
    )
      .then((entries) => {
        if (sequence !== requestSequence.current) return;
        const next = Object.fromEntries(entries.map((entry) => [entry.scope, entry.ids]));
        limitsRef.current = Object.fromEntries(
          entries.map((entry) => [entry.scope, entry.maxPins]),
        );
        stateRef.current = next;
        setState(next);
      })
      .finally(() => {
        if (sequence === requestSequence.current) {
          setLoading(false);
          setLoadedKey(scopeKey);
        }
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
      const maxPins = limitsRef.current[scope] ?? DEFAULT_MAX_BOT_PINS;
      if (pinned && current.length >= maxPins) {
        toast.error(`该列表最多置顶 ${maxPins} 个 Bot`);
        return;
      }
      const previousIndex = current.indexOf(botId);
      const optimistic = pinned ? [...current, botId] : current.filter((id) => id !== botId);
      setPending((value) => ({ ...value, [key]: true }));
      applyScope(scope, optimistic);
      try {
        const resulting = await botPinService.set(scope, botId, pinned);
        // Adjust only this Bot if the server's answer differs; never overwrite
        // another row another click already changed.
        if (resulting && resulting.pinned !== pinned) {
          const latest = stateRef.current[scope] ?? [];
          applyScope(
            scope,
            pinned
              ? latest.filter((id) => id !== botId)
              : latest.includes(botId)
                ? latest
                : [...latest, botId],
          );
        }
      } catch (error) {
        // Roll back only this Bot, restoring its previous position when possible.
        const latest = stateRef.current[scope] ?? [];
        const rolledBack = pinned
          ? latest.filter((id) => id !== botId)
          : latest.includes(botId)
            ? latest
            : [
                ...latest.slice(0, Math.max(previousIndex, 0)),
                botId,
                ...latest.slice(Math.max(previousIndex, 0)),
              ];
        applyScope(scope, rolledBack);
        // The server's 409 is the authoritative "list is full" signal; message
        // substrings are locale-dependent and must not decide the UX.
        const status = (error as { status?: unknown } | undefined)?.status;
        toast.error(
          status === 409
            ? `该列表最多置顶 ${maxPins} 个 Bot`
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
    [applyScope, pending],
  );

  // Pin lists settle before the consumer issues its first page request, so a
  // page rendered without pins can never race an in-flight optimistic write.
  const ready = enabled && scopes.length > 0 && loadedKey === scopeKey && !loading;

  return useMemo(
    () => ({ pinnedIds, isPinned, isPending, togglePin, loading, ready }),
    [pinnedIds, isPinned, isPending, togglePin, loading, ready],
  );
}

/** Convenience literal for the three conversation groups. */
export const CONVERSATION_PIN_SCOPES: BotPinScope[] = [
  'conversation:managed',
  'conversation:team',
  'conversation:friend',
];
