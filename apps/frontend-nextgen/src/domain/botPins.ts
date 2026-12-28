/** The three conversation groups and every Bot-management space are independent lists. */
export type BotPinScope =
  | 'conversation:managed'
  | 'conversation:team'
  | 'conversation:friend'
  | `space:${string}`;
