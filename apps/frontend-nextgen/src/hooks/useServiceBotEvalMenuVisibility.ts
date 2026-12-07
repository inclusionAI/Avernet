import {
  canOpenServiceBotEvalHistory,
  canOpenServiceBotEvaluation,
  type BotDomain,
} from '@/services/botWorkshop';
import { useMemo } from 'react';

/**
 * Derive service-Bot evaluation menu availability entirely from inventory data.
 * The evaluation detail endpoint is fetched only after the user opens the page;
 * release gate checks stay on the publication/precheck flow.
 */
export function useServiceBotEvalMenuVisibility(bots: BotDomain[], currentUserId?: string) {
  return useMemo(
    () =>
      bots.map((bot) => ({
        ...bot,
        canOpenServiceBotEvaluation: canOpenServiceBotEvaluation(bot, currentUserId),
        canOpenEvalHistory: canOpenServiceBotEvalHistory(bot, currentUserId),
      })),
    [bots, currentUserId],
  );
}
