import type { ChatBotView } from '@/services/workspace/botSessionService';

/**
 * Fail closed: current OpenAPI directory contracts return owner/caller. An old
 * or incomplete directory record must not accidentally make Caller interactive.
 */
export function supportsSharedRuntimeOperatorDebug(bot: ChatBotView | null): boolean {
  const botType = bot?.botType?.toLowerCase();
  return Boolean(
    bot &&
      (botType === 'service' || botType === 'personal') &&
      bot.callType?.toLowerCase() === 'owner' &&
      !bot.isFriendBot &&
      !bot.isAgentCodingBot,
  );
}
