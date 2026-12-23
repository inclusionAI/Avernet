/** @jest-environment jsdom */
import { render, screen } from '@testing-library/react';
import { ConversationInitiatorBadge } from '@/pages/Workspace/Chat/components/ConversationInitiatorBadge';

// 仓库未接入 jest-dom，断言使用原生匹配器。
it('caller 会话无发起人证据时显示「身份未知」', () => {
  render(<ConversationInitiatorBadge callerMode />);
  expect(screen.getByText('身份未知')).toBeTruthy();
});

it('非 caller 会话无发起人证据时保持原有「用户」回退', () => {
  render(<ConversationInitiatorBadge />);
  expect(screen.getByText('用户')).toBeTruthy();
  expect(screen.queryByText('身份未知')).toBeNull();
});

it('caller 会话有发起人证据时照常显示发起人', () => {
  render(<ConversationInitiatorBadge callerMode initiator={{ userId: 'u1', displayName: '张三' } as never} />);
  expect(screen.getByText('张三')).toBeTruthy();
  expect(screen.queryByText('身份未知')).toBeNull();
});
