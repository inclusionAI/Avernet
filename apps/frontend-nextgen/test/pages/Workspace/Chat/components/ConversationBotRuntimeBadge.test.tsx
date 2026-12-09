/** @jest-environment jsdom */
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';
import { ConversationBotRuntimeBadge } from '@/pages/Workspace/Chat/components/ConversationBotRuntimeBadge';
import type { ChatBotView } from '@/services/workspace/botSessionService';

const botOf = (callType: string): ChatBotView => ({
  botId: 'b:1',
  realBotId: 'b',
  ownerId: '1',
  displayName: 'Bot',
  online: true,
  chatable: true,
  engine: 'openclaw',
  callType,
});

it('会话侧栏为 caller Bot 展示 Caller 徽标', () => {
  render(<ConversationBotRuntimeBadge bot={botOf('caller')} />);
  expect(screen.getByText('Caller')).toBeInTheDocument();
});

it('owner Bot 侧栏不展示 Caller 徽标', () => {
  render(<ConversationBotRuntimeBadge bot={botOf('owner')} />);
  expect(screen.queryByText('Caller')).not.toBeInTheDocument();
});
