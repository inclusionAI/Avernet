/** @jest-environment jsdom */
import { ReadOnlyConversationPanel } from '@/pages/Workspace/components/ReadOnlyConversationPanel';
import { beforeEach, describe, expect, it, jest } from '@jest/globals';
import type { ChatMessage, TextBlock } from '@tc-chat/core';
import '@testing-library/jest-dom';
import '@testing-library/jest-dom/jest-globals';
import { fireEvent, render, screen } from '@testing-library/react';
import React from 'react';
import { useSessionInitiators } from '@/pages/Workspace/Chat/hooks/useSessionInitiators';

jest.mock('@/pages/Workspace/Chat/hooks/useSessionInitiators', () => {
  const { jest: mockJest } = require('@jest/globals');
  return { useSessionInitiators: mockJest.fn(() => () => undefined) };
});

jest.mock('@tc-chat/ui/es/Bubble', () => ({
  Bubble: ({ blocks }: { blocks?: Array<{ content?: string }> }) => (
    <div data-testid="bubble">{blocks?.map((block) => block.content).join('')}</div>
  ),
}));
jest.mock('@tc-chat/ui/es/ChatLayout', () => {
  const { createElement, Fragment } = require('react');
  const ChatLayout = ({ children }: { children?: unknown }) =>
    createElement('div', { 'data-testid': 'chat-layout' }, children);
  ChatLayout.Header = ({ slotLeft, slotRight }: { slotLeft?: unknown; slotRight?: unknown }) =>
    createElement('div', null, slotLeft, slotRight);
  ChatLayout.List = ({ messages = [], renderItem, emptyPlaceholder }: any) =>
    createElement(
      'div',
      null,
      messages.length
        ? messages.map((item: unknown, index: number) =>
            createElement(Fragment, { key: index }, renderItem(item, index)),
          )
        : emptyPlaceholder,
    );
  return { ChatLayout };
});
jest.mock('@tc-chat/ui/es/MarkdownRender', () => ({ aixUiPlugin: () => ({}), fileRefPlugin: () => ({}) }));
jest.mock('@tc-chat/ui/es/SystemNotice', () => ({
  SystemNotice: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
}));

beforeEach(() => {
  jest.mocked(useSessionInitiators).mockReturnValue(() => undefined);
  Object.defineProperty(globalThis, 'ResizeObserver', {
    configurable: true,
    value: class ResizeObserverMock {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  });
});

const bot = { displayName: '皮皮虾', avatarUrl: undefined };
const friend = { userId: '447147', displayName: '风太' };
const session = {
  sessionId: 'session-1',
  botId: '327325',
  title: '历史会话',
  messageCount: 2,
  gmtCreate: '2026-09-15T10:00:00Z',
  gmtModified: '2026-09-16T10:00:00Z',
};
const messages: ChatMessage[] = [
  {
    id: 'a1',
    role: 'assistant',
    content: 'Bot 回复',
    status: 'history',
    blocks: [{ type: 'text', content: 'Bot 回复' }] as TextBlock[],
  },
  {
    id: 'u1',
    role: 'user',
    content: '用户消息',
    status: 'history',
    blocks: [{ type: 'text', content: '用户消息' }] as TextBlock[],
  },
];
const baseProps = {
  bot,
  friend,
  session,
  messages,
  loading: false,
  error: null,
  hasMore: false,
  isLoadingMore: false,
  loadMoreError: null,
  onRetry: jest.fn(),
  onLoadMore: jest.fn(),
  onOpenSessionList: jest.fn(),
};

describe('ReadOnlyConversationPanel', () => {
  it('renders history senders without composer or connection state', () => {
    render(<ReadOnlyConversationPanel {...baseProps} />);

    expect(screen.getByRole('heading', { name: '历史会话' })).toBeInTheDocument();
    expect(screen.getByText('皮皮虾')).toBeInTheDocument();
    // 发起人不可识别（默认 mock 返回 undefined）：不再回退好友名，改「身份未知」占位（遗留问题）。
    expect(screen.getByText('身份未知')).toBeInTheDocument();
    expect(screen.queryByText('风太')).not.toBeInTheDocument();
    expect(screen.getByText('Bot 回复')).toBeInTheDocument();
    expect(screen.getByText('用户消息')).toBeInTheDocument();
    expect(screen.queryByPlaceholderText(/发送消息/)).not.toBeInTheDocument();
    expect(screen.queryByText(/已连接|连接中|已断开|重连/)).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /编辑消息|追问选文本|解释选中文本/ })).not.toBeInTheDocument();
  });

  it('shows the session ID pill in the header for read-only others sessions', () => {
    render(<ReadOnlyConversationPanel {...baseProps} />);
    // 他人发起(origin=others)只读会话与交互式面板同口径:顶栏展示会话 ID 胶囊,点按复制
    // (2026-10-14 修复:装配 ChatPanelHeader 此前漏传 sessionCode,胶囊不渲染)。
    expect(screen.getByRole('button', { name: '复制会话 ID session-1' })).toBeInTheDocument();
  });

  it('shows an empty selection state before a Session is selected', () => {
    render(<ReadOnlyConversationPanel {...baseProps} friend={null} session={null} messages={[]} />);
    expect(screen.getByText('请选择一个他人发起的会话')).toBeInTheDocument();
  });

  it('renders flat operator history without requiring a friend profile', () => {
    render(<ReadOnlyConversationPanel {...baseProps} friend={null} />);
    expect(screen.getByText('Bot 回复')).toBeInTheDocument();
    // 发起人不可识别：占位从「用户」改为「身份未知」（遗留问题：需明确告知不可识别）。
    expect(screen.getByText('身份未知')).toBeInTheDocument();
    expect(screen.queryByPlaceholderText(/发送消息/)).not.toBeInTheDocument();
  });

  it('shows an explicit notice when the initiator cannot be identified (遗留问题)', () => {
    // 默认 mock：useSessionInitiators 恒返回 undefined（会话 ID 无发起人证据段）。
    const unknown = render(<ReadOnlyConversationPanel {...baseProps} />);
    // 头部提示条显性告知不可识别，且不再以好友名/「用户」冒充已知身份。
    expect(
      screen.getByText('无法识别该会话的发起人身份：历史消息仅按角色展示，用户侧消息不代表实际发言者。'),
    ).toBeInTheDocument();
    expect(screen.getByText('身份未知')).toBeInTheDocument();
    expect(screen.queryByText('风太')).not.toBeInTheDocument();
    unknown.unmount();
    // 会话发起人已知时不渲染提示条。
    jest.mocked(useSessionInitiators).mockReturnValue(() => ({ userId: '123', displayName: '张三' }));
    render(<ReadOnlyConversationPanel {...baseProps} />);
    expect(screen.queryByText('无法识别该会话的发起人身份：历史消息仅按角色展示，用户侧消息不代表实际发言者。')).not.toBeInTheDocument();
  });

  it('labels user messages with the matched initiator while preserving the Bot and read-only mode', () => {
    jest.mocked(useSessionInitiators).mockReturnValue(() => ({ userId: '123', displayName: '张三', avatarUrl: '/human.png' }));
    render(<ReadOnlyConversationPanel {...baseProps} friend={null} />);
    expect(screen.getByText('张三')).toBeInTheDocument();
    expect(screen.getByRole('img', { name: '张三' })).toHaveAttribute('src', '/human.png');
    expect(screen.getByText('皮皮虾')).toBeInTheDocument();
    expect(screen.queryByPlaceholderText(/发送消息/)).not.toBeInTheDocument();
  });

  it('uses 用户 rather than an ID or unrelated friend name when no profile matches', () => {
    jest.mocked(useSessionInitiators).mockReturnValue(() => ({ userId: '123' }));
    render(<ReadOnlyConversationPanel {...baseProps} />);
    expect(screen.getByText('用户')).toBeInTheDocument();
    expect(screen.queryByText('风太')).not.toBeInTheDocument();
  });

  it('shows a retry action when initial history fails', () => {
    const onRetry = jest.fn();
    render(<ReadOnlyConversationPanel {...baseProps} messages={[]} error="历史消息加载失败" onRetry={onRetry} />);
    expect(screen.getByText('历史消息加载失败')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '重试' }));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it('shows a load-more retry action when loading earlier pages fails', () => {
    const onLoadMore = jest.fn();
    render(<ReadOnlyConversationPanel {...baseProps} loadMoreError="加载更早消息失败" onLoadMore={onLoadMore} />);
    expect(screen.getByText('加载更早消息失败')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '重试' }));
    expect(onLoadMore).toHaveBeenCalledTimes(1);
  });
});
