/** @jest-environment jsdom */
import { render, screen } from '@testing-library/react';
import { ConversationSidebar } from '@/pages/Workspace/Chat/components/ConversationSidebar';
import { seedStore, sidebarProps } from './ConversationSidebar.testUtils';
import { useConversationStore } from '@/stores/conversationStore';
import type { ConversationBotView } from '@/domain/conversation/types';

// 仓库未接入全局 jest-dom，断言使用原生匹配器。
const botOf = (callType?: string): ConversationBotView => ({
  bot: {
    botId: 'bot-a:2088',
    realBotId: 'bot-a',
    ownerId: '2088',
    displayName: '管理 Bot A',
    online: true,
    chatable: true,
    callType,
  },
  section: 'managed',
});

const emptyList = () => ({
  items: [],
  page: 1,
  total: 0,
  hasMore: false,
  loading: false,
  error: null,
});

/** 渲染侧栏并把目标 Bot 预置为「已展开 + 空会话列表」，使会话区（含 Caller 引导条）可见。 */
function renderExpandedBot(callType?: string) {
  const view = botOf(callType);
  const base = sidebarProps({ managedBots: [view] });
  seedStore((store) => {
    store.sessionsByBotId[view.bot.botId] = emptyList() as never;
    store.expandedBotIds = { ...store.expandedBotIds, [view.bot.botId]: true };
  });
  return render(
    <ConversationSidebar
      {...base}
      directory={{ ...base.directory, managedBots: [view] }}
      store={useConversationStore.getState()}
    />,
  );
}

it('caller Bot 展开后在会话区显示 Caller 模式引导条', () => {
  renderExpandedBot('caller');
  expect(screen.getByText(/只显示你本人发起的会话/)).toBeTruthy();
});

it('非 caller Bot 展开后不显示 Caller 引导条', () => {
  renderExpandedBot('owner');
  expect(screen.queryByText(/只显示你本人发起的会话/)).toBeNull();
});
