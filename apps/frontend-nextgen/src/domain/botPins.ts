/** The three conversation groups and every Bot-management space are independent lists. */
export type BotPinScope =
  | 'conversation:managed'
  | 'conversation:team'
  | 'conversation:friend'
  | `space:${string}`;

/** Minimal identity a row needs to participate in a pin list. */
export interface BotPinIdentifiable {
  /** Display/addressing id; conversation rows may use the BCN composite `<bot_id>:<owner_id>`. */
  botId: string;
  /** Plain Bot id when the view already split the composite BCN address. */
  realBotId?: string;
}

/**
 * The pin contract addresses the plain Bot resource id (`bots.bot_id`), while
 * conversation rows can carry the BCN composite `<bot_id>:<owner_id>` in
 * `botId`. Persisting the composite makes writes 404 and reads never match, so
 * every pin read/write/order operation must key by this plain id.
 */
export function botPinKey(bot: BotPinIdentifiable): string {
  const plain = bot.realBotId?.trim();
  return plain ? plain : bot.botId;
}
