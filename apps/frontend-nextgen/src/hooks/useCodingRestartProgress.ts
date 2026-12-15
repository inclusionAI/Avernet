import type { BotDomain } from '@/domain/botWorkshop';
import { refreshCodingRestartProgress } from '@/services/botWorkshop/codingRestartProgress';
import { saveRestartObservation } from '@/services/botWorkshop/restartProgressStorage';
import { useBotWorkshopStore } from '@/stores/botWorkshopStore';
import { useEffect } from 'react';

/** One bounded polling loop for tracked operations, not one request per inventory Bot. */
export function useCodingRestartProgress(
  items: BotDomain[],
  currentUserId: string | undefined,
  enabled: boolean,
): void {
  const targets = JSON.stringify(
    items
      .filter((bot) => bot.pendingRestart && bot.pendingRestart.status !== 'FAILED')
      .map((bot) => [bot.ownerId, bot.id, bot.pendingRestart?.operationId]),
  );
  useEffect(() => {
    if (!enabled || !currentUserId || targets === '[]') return;
    const ids: string[][] = JSON.parse(targets);
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let busy = false;
    const isHidden = () => document.visibilityState === 'hidden';
    const poll = async () => {
      if (busy || controller.signal.aborted || isHidden() || useBotWorkshopStore.getState().loading) return;
      busy = true;
      try {
        for (const [ownerId, id, operationId] of ids) {
          if (controller.signal.aborted) return;
          const bot = useBotWorkshopStore
            .getState()
            .items.find(
              (item) => item.id === id && item.ownerId === ownerId && item.pendingRestart?.operationId === operationId,
            );
          if (!bot) continue;
          const next = await refreshCodingRestartProgress(bot, currentUserId, controller.signal);
          if (controller.signal.aborted) return;
          useBotWorkshopStore.setState((state) => ({
            items: state.items.map((item) => {
              if (item.id !== id || item.ownerId !== ownerId || item.pendingRestart?.operationId !== operationId)
                return item;
              saveRestartObservation(next, next.pendingRestart);
              return next;
            }),
          }));
        }
      } finally {
        busy = false;
        if (!controller.signal.aborted && !isHidden()) timer = setTimeout(() => void poll(), 5000);
      }
    };
    const onVisibility = () => {
      if (timer) clearTimeout(timer);
      if (!isHidden()) void poll();
    };
    void poll();
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      controller.abort();
      if (timer) clearTimeout(timer);
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [currentUserId, enabled, targets]);
}
