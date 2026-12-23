/** @jest-environment jsdom */
import { render, screen } from '@testing-library/react';
import { BotItem } from '@/pages/Workspace/components/BotSessionSidebar/BotItem';
import type { ChatBotView } from '@/services/workspace/botSessionService';

// 仓库未接入全局 jest-dom，断言使用原生匹配器。
const botOf = (callType?: string): ChatBotView => ({
  botId: 'bot-a:2088',
  realBotId: 'bot-a',
  ownerId: '2088',
  displayName: '管理 Bot A',
  online: true,
  chatable: true,
  callType,
});

const renderBotItem = (bot: ChatBotView) =>
  render(
    <BotItem
      bot={bot}
      expanded={false}
      sessions={[]}
      selectedBotSessionId={null}
      onToggleBotExpanded={jest.fn()}
      onSelectBot={jest.fn()}
      onSelectSession={jest.fn()}
      onCreateSession={jest.fn()}
      onDeleteSession={jest.fn(async () => true)}
      onRenameSession={jest.fn(async () => true)}
      onClearSessionContext={jest.fn(async () => true)}
      onToggleFavorite={jest.fn(async () => true)}
      onLoadFavorites={jest.fn()}
    />,
  );

it('目录标记为 caller 的 Bot 在侧栏行显示 Caller 徽标', () => {
  renderBotItem(botOf('caller'));
  expect(screen.getByText('Caller')).toBeTruthy();
});

it('owner 或未下发 call_type 的 Bot 不显示 Caller 徽标', () => {
  const { unmount } = renderBotItem(botOf('owner'));
  expect(screen.queryByText('Caller')).toBeNull();
  unmount();
  renderBotItem(botOf());
  expect(screen.queryByText('Caller')).toBeNull();
});
