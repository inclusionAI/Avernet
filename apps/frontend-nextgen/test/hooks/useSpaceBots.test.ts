/**
 * Which Bots the "我的 Bot" source offers.
 *
 * Every Bot the caller owns, personal or team-space. The filter is about
 * exportability, not about where the Bot lives: a pick that would fail at submit
 * must not be offered as if it were fine.
 */
import { isSelectableSpaceBot } from '@/hooks/useSpaceBots';
import type { ChatBotView } from '@/services/workspace/botSessionService';

const bot = (over: Partial<ChatBotView> = {}): ChatBotView =>
  ({
    botId: 'bot_1',
    realBotId: 'bot_1',
    ownerId: 'u1',
    displayName: '空间助手',
    status: 'ACTIVE',
    engine: 'openclaw',
    spaceId: '272',
    spaceName: '交付空间',
    spaceKind: 'team',
    online: true,
    chatable: true,
    ...over,
  }) as ChatBotView;

test('a team-space openclaw Bot in ACTIVE is selectable', () => {
  expect(isSelectableSpaceBot(bot())).toBe(true);
});

test('a personal Bot is offered: space is not a filter', () => {
  // The source is "我的 Bot" — every Bot the caller owns. Hiding the personal
  // ones made the list empty for an account whose only Bot sits in its personal
  // space, which is exactly what the tab is for.
  expect(isSelectableSpaceBot(bot({ spaceKind: 'personal', spaceId: '272' }))).toBe(true);
  expect(isSelectableSpaceBot(bot({ spaceKind: undefined }))).toBe(true);
});

test('a team Bot is offered even when the space id is absent', () => {
  // `spaceKind` is the membership fact and comes from the same resolved space
  // object the id does; requiring both let a valid Bot vanish if the id mapping
  // regressed, without protecting anything. A NULL stored space_id never reaches
  // here — the API resolves it to the caller's personal space first.
  expect(isSelectableSpaceBot(bot({ spaceId: undefined }))).toBe(true);
});

test('an engine the export surface does not support is not offered', () => {
  // Export supports openclaw only; offering a teclaw Bot would 409 at submit.
  expect(isSelectableSpaceBot(bot({ engine: 'teclaw' }))).toBe(false);
});

test('a Bot with no settled lifecycle is not offered', () => {
  for (const status of ['FAILED', 'DEPLOYING', 'UNKNOWN']) {
    expect(isSelectableSpaceBot(bot({ status }))).toBe(false);
  }
});

test('a missing engine is treated as the platform default, not as unsupported', () => {
  // The listing does not always report the engine; refusing on absence would
  // hide valid Bots rather than protect the caller.
  expect(isSelectableSpaceBot(bot({ engine: undefined }))).toBe(true);
});

test('a Bot without an identifier is not offered', () => {
  expect(isSelectableSpaceBot(bot({ realBotId: '', botId: '' }))).toBe(false);
});