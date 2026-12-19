import type { CodingBotSessionArchiveItem, ConversationOrigin, ConversationSessionArchiveListState } from './types';

export function restoredDetail(
  item: CodingBotSessionArchiveItem,
  restored: ConversationSessionArchiveListState['restoredItems'],
) {
  return restored.find(
    (entry) =>
      entry.archiveId === item.archiveId &&
      entry.sessionKey === item.sessionKey &&
      entry.sessionSource === item.sessionSource,
  );
}

/** Only pending restored conversations belong beside archived rows. */
export function visibleArchives(
  items: CodingBotSessionArchiveItem[],
  restored: ConversationSessionArchiveListState['restoredItems'],
  origin: ConversationOrigin,
) {
  return items.filter(
    (item) =>
      item.sessionSource === origin &&
      (item.restoreStatus !== 'succeeded' || item.restoredAt || restoredDetail(item, restored)),
  );
}

export function archiveCountLabel(count: number, hasMore: boolean) {
  if (!hasMore) return String(count);
  return count ? `${count}+` : '';
}

export function archiveShortcutCount(state: ConversationSessionArchiveListState, origin: ConversationOrigin) {
  if (state.availability !== 'supported' || state.error || state.loading) return undefined;
  return archiveCountLabel(visibleArchives(state.items, state.restoredItems, origin).length, Boolean(state.nextCursor));
}
