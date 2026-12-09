/** @jest-environment jsdom */
/**
 * 我的 Bot pages like 我的 Agent 库 does.
 *
 * The two sources are one modal with a shared body height; a list that scrolled
 * without a pager ended at a different height from the one beside it, so the
 * dialog changed size with the tab.
 */
import '@testing-library/jest-dom';
import { fireEvent, render, screen } from '@testing-library/react';

import { DefinitionPicker } from '@/components/agentswarm/DefinitionPicker';
import type { ChatBotView } from '@/services/workspace/botSessionService';

const bots = (count: number): ChatBotView[] =>
  Array.from({ length: count }, (_, i) =>
    ({
      botId: `bot_${i}`,
      realBotId: `bot_${i}`,
      ownerId: 'u1',
      displayName: `助手 ${i}`,
      status: 'ACTIVE',
      engine: 'openclaw',
      online: true,
      chatable: true,
    }) as ChatBotView,
  );

let mockBots: ChatBotView[] = [];
jest.mock('@/hooks/useSpaceBots', () => ({
  useSpaceBots: () => ({ bots: mockBots, loading: false, error: null, reload: () => {} }),
  isSelectableSpaceBot: () => true,
}));
jest.mock('@/hooks/useDefinitions', () => ({
  useDefinitions: () => ({ definitions: [], total: 0, loading: false, error: null }),
}));
jest.mock('@/stores/workspaceStore', () => ({
  useWorkspaceStore: (select: (s: { activeIdentityId: string }) => unknown) =>
    select({ activeIdentityId: 'u1' }),
}));

const renderPicker = () =>
  render(
    <DefinitionPicker
      tenant="t"
      open
      initialSource="space"
      onOpenChange={() => {}}
      onAdd={() => {}}
    />,
  );

test('the first page shows ten Bots', () => {
  mockBots = bots(12);
  renderPicker();
  // Ten rows, and the eleventh Bot is not among them.
  expect(screen.getByText('助手 0')).toBeInTheDocument();
  expect(screen.getByText('助手 9')).toBeInTheDocument();
  expect(screen.queryByText('助手 10')).not.toBeInTheDocument();
});

test('the pager reports the whole list and moves to the next page', () => {
  mockBots = bots(12);
  renderPicker();
  expect(screen.getByText(/共 12 条/)).toBeInTheDocument();

  fireEvent.click(screen.getByRole('button', { name: '第 2 页' }));
  expect(screen.getByText('助手 10')).toBeInTheDocument();
  expect(screen.queryByText('助手 0')).not.toBeInTheDocument();
});

test('a single page still renders the pager row, so the panel keeps its height', () => {
  // The library renders its pager whenever it has rows; 我的 Bot must too, or
  // the two sources end at different heights.
  mockBots = bots(3);
  renderPicker();
  expect(screen.getByText(/共 3 条/)).toBeInTheDocument();
});

test('an empty list renders the empty state and no pager', () => {
  mockBots = [];
  renderPicker();
  expect(screen.getByText('没有可选的我的 Bot')).toBeInTheDocument();
  expect(screen.queryByText(/共 \d+ 条/)).not.toBeInTheDocument();
});