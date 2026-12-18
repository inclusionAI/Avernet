import {
  getCapabilities,
  type CodingBotSessionArchiveHost,
  type CodingBotSessionArchiveListResult,
} from '@/capabilities';
import { resolveBotUnavailable } from '@/domain/conversation/botAvailability';
import { visibleArchives } from '@/domain/conversation/sessionArchiveVisibility';
import { isManagedConversationSection, type ConversationBotView } from '@/domain/conversation/types';
import { resolveChatRuntimeStage } from '@/services/workspace/botSessionService';
import { useConversationStore } from '@/stores/conversationStore';
import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';

export const ARCHIVE_PAGE_SIZE = 50;
type Summary = NonNullable<Awaited<ReturnType<NonNullable<CodingBotSessionArchiveHost['summary']>>>>;
export type ArchiveShortcut = Summary & { botId: string };
type Page = Extract<CodingBotSessionArchiveListResult, { ok: true }>;

/** Keep discovery out of the ordinary session cache: an empty entry there would suppress its first fetch. */
export function useExpandedArchiveSummary(
  host: CodingBotSessionArchiveHost | null,
  userId: string | null,
  byId: Map<string, ConversationBotView>,
) {
  const expanded = useConversationStore((state) => state.expandedBotIds);
  const botId = Object.keys(expanded)[0];
  const view = byId.get(botId);
  const bot = view?.bot;
  const selected = useConversationStore(
    (state) => state.selectedBotId === botId && state.selectedSection === view?.section,
  );
  const archived = useConversationStore((state) => state.effectiveScopeByManagedBotId[botId] === 'archived');
  const deviceUuid = useConversationStore((state) => state.instanceSelectionByBotId[botId]);
  const instances = useMemo(() => (host ? getCapabilities().getConversationInstanceScope().value : null), [host]);
  const subscribe = useCallback(
    (notify: () => void) => (botId && instances ? instances.subscribe(botId, notify) : () => undefined),
    [instances, botId],
  );
  const ready = useSyncExternalStore(subscribe, () => {
    const state = bot && instances?.getState(bot);
    return !state?.service || (state.ready && (!state.multiInstance || Boolean(deviceUuid)));
  });
  const eligible =
    host &&
    view &&
    bot?.isAgentCodingBot &&
    bot.chatable &&
    isManagedConversationSection(view.section) &&
    !resolveBotUnavailable(bot, view.section).unavailable &&
    ready;
  const { realBotId, ownerId, engineOwnerId } = bot ?? {};
  const stage =
    eligible && bot && resolveChatRuntimeStage(bot) === 'online' ? ('online' as const) : ('verify' as const);
  // The expansion object identifies a single open/close cycle, even for the same Bot.
  const target = useMemo(
    () =>
      eligible && userId && realBotId
        ? {
            botId: realBotId,
            userId,
            ownerId,
            engineOwnerId,
            stage,
            deviceUuid,
            expanded,
            selected,
          }
        : null,
    [eligible, userId, realBotId, ownerId, engineOwnerId, stage, deviceUuid, expanded, selected],
  );
  const [result, setResult] = useState<{ target: typeof target; shortcut: ArchiveShortcut }>();
  const prefetched = useRef<{ target: typeof target; page: Page }>();
  const takePage = useCallback(
    (id: string) => {
      if (id !== botId || !target || prefetched.current?.target !== target) return;
      const { page } = prefetched.current;
      prefetched.current = undefined;
      return page;
    },
    [botId, target],
  );

  useEffect(() => {
    if (!host || !target || archived) {
      if (!target || prefetched.current?.target !== target) prefetched.current = undefined;
      setResult(undefined);
      return;
    }
    prefetched.current = undefined;
    const controller = new AbortController();
    const { signal } = controller;
    const discover = async (): Promise<Summary | null> => {
      const { botId: realId, ownerId, userId, stage, engineOwnerId, deviceUuid } = target;
      if (!selected)
        return host.summary?.({ botId: realId, ownerId, userId, stage, engineOwnerId, deviceUuid, signal }) ?? null;
      const page = await host.list({ botId: realId, ownerId, userId, stage, limit: ARCHIVE_PAGE_SIZE });
      if (signal.aborted || !page.ok || page.availability !== 'supported') return null;
      prefetched.current = { target, page };
      const count = (origin: 'mine' | 'others' | 'collab') => visibleArchives(page.items, [], origin).length;
      return {
        counts: { mine: count('mine'), others: count('others'), collab: count('collab') },
        hasMore: !!page.nextCursor,
      };
    };
    void discover()
      .catch(() => null)
      .then((summary) => {
        if (!signal.aborted) setResult(summary ? { target, shortcut: { botId, ...summary } } : undefined);
      });
    return () => controller.abort();
  }, [host, target, selected, botId, archived]);

  return { shortcut: result?.target === target ? result?.shortcut : undefined, takePage };
}
