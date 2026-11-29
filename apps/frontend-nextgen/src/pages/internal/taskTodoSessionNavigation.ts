/**
 * Task/Todo conversation navigation helpers.
 *
 * Keep this file internal to the MyTask and Lab/Todos pages; do not promote it
 * to a global utility until other domains need the same behavior.
 */
export function resolveSingleConversationBotTarget(
  ownerBotId: string,
  ownerBotUserIdMap: Record<string, string>,
): { botId: string; ownerId: string } | null {
  const rawBotId = ownerBotId.trim();
  if (!rawBotId) return null;

  const colonIndex = rawBotId.indexOf(':');
  const botId = colonIndex >= 0 ? rawBotId.slice(0, colonIndex).trim() : rawBotId;
  const embeddedOwnerId = colonIndex >= 0 ? rawBotId.slice(colonIndex + 1).trim() : '';
  const normalizedBotId = botId.toLowerCase();
  const normalizedFullBotId = rawBotId.toLowerCase();
  const ownerId =
    ownerBotUserIdMap[normalizedFullBotId] ??
    (normalizedBotId ? ownerBotUserIdMap[normalizedBotId] : undefined) ??
    embeddedOwnerId;

  if (!botId || !ownerId?.trim()) return null;

  return { botId, ownerId: ownerId.trim() };
}
