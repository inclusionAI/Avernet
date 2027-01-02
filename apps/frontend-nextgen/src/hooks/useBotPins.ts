import type { BotPinScope } from '@/domain/botPins';
import { botPinService } from '@/services/botWorkshop/botPinService';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { toast } from 'sonner';

export const DEFAULT_MAX_BOT_PINS = 5;

type PinState = Record<string, string[]>;

interface ScopeLoad {
  scope: string;
  ok: boolean;
  aborted: boolean;
  ids: string[];
  maxPins: number;
}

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
  /** Every requested list loaded successfully; pin reads and writes are safe. */
  ready: boolean;
  /** Every requested list settled, success or failure; gate page loads on this. */
  settled: boolean;
  /** Last load failure; null when the lists are known-good. */
  error: string | null;
  /** Re-run a failed read (cold-start identity, transient 422, network). */
  retry(): void;
}

/**
 * Load and mutate the caller's pin lists. Every scope is independent; limits
 * and errors are surfaced here so both the conversation sidebar and the Bot
 * management page behave the same way.
 *
 * `enabled` must only be true once the end-user identity is resolved: the pin
 * read is user-scoped and a request sent before identity lands is rejected
 * with 422 by the verified-principal guard. `subjectKey` (the resolved user id)
 * is part of the effect key so an identity switch refetches instead of reusing
 * the previous account's lists.
 */
export function useBotPins(
  scopes: readonly string[],
  enabled = true,
  subjectKey = '',
): BotPinsModel {
  const scopeKey = scopes.join('|');
  const loadKey = `${subjectKey}\u0000${scopeKey}`;
  const [state, setState] = useState<PinState>({});
  const [loading, setLoading] = useState(false);
  const [loadedKey, setLoadedKey] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [retryNonce, setRetryNonce] = useState(0);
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
    if (!enabled || !scopeKey) {
      // Identity not resolved yet (or the consumer disabled this list): do not
      // issue a request whose user_id would be missing, and keep ready/settled
      // false so no page load can mistake "never loaded" for "empty".
      setLoading(false);
      setError(null);
      setLoadedKey('');
      return;
    }
    const sequence = ++requestSequence.current;
    const controller = new AbortController();
    let cancelled = false;
    setLoading(true);
    setError(null);
    void Promise.all(
      scopes.map(async (scope): Promise<ScopeLoad> => {
        try {
          const result = await botPinService.list(scope, controller.signal);
          return {
            scope,
            ok: true,
            aborted: false,
            ids: result?.items?.map((item) => item.bot_id) ?? [],
            maxPins: result?.max_pins ?? DEFAULT_MAX_BOT_PINS,
          };
        } catch {
          return {
            scope,
            ok: false,
            aborted: controller.signal.aborted,
            ids: [],
            maxPins: DEFAULT_MAX_BOT_PINS,
          };
        }
      }),
    )
      .then((entries) => {
        if (cancelled || sequence !== requestSequence.current) return;
        const live = entries.filter((entry) => !entry.aborted);
        if (live.length === 0) return;
        const failed = live.filter((entry) => !entry.ok);
        // Only successful scopes replace their list; a failed read must not be
        // mistaken for an empty list and wipe what the caller already knows.
        const next = { ...stateRef.current };
        for (const entry of live) {
          if (!entry.ok) continue;
          next[entry.scope] = entry.ids;
          limitsRef.current[entry.scope] = entry.maxPins;
        }
        stateRef.current = next;
        setState(next);
        setError(failed.length > 0 ? '置顶列表加载失败，请稍后重试' : null);
      })
      .finally(() => {
        if (cancelled || sequence !== requestSequence.current) return;
        setLoading(false);
        setLoadedKey(loadKey);
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
    // scopes is represented by scopeKey; callers pass a stable literal list.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [enabled, scopeKey, subjectKey, retryNonce]);

  const retry = useCallback(() => setRetryNonce((value) => value + 1), []);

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
      // Newest pin goes to the top (LIFO), matching the server's list order.
      const optimistic = pinned ? [botId, ...current] : current.filter((id) => id !== botId);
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
                : [botId, ...latest],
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

  const settled =
    enabled && scopeKey !== '' && loadedKey === loadKey && !loading;
  // "Settled" is not "ready": a failed read leaves the UI on the failure path
  // (no pin actions, retry available) instead of pretending the list is empty.
  const ready = settled && error === null;

  return useMemo(
    () => ({
      pinnedIds,
      isPinned,
      isPending,
      togglePin,
      loading,
      ready,
      settled,
      error,
      retry,
    }),
    [pinnedIds, isPinned, isPending, togglePin, loading, ready, settled, error, retry],
  );
}

/** Convenience literal for the three conversation groups. */
export const CONVERSATION_PIN_SCOPES: BotPinScope[] = [
  'conversation:managed',
  'conversation:team',
  'conversation:friend',
];
