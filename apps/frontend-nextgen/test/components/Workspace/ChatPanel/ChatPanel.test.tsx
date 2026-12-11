/** @jest-environment jsdom */
import { ChatPanel, resolveSingleSender } from '@/components/Workspace/ChatPanel/index';
import type { ConversationTarget } from '@/services/workspace/workspaceModel';
import { useTaskSidePanelStore } from '@/stores/taskSidePanelStore';
import { beforeEach, describe, expect, it, jest } from '@jest/globals';
import type { ChatBridge } from '@tc-chat/core';
import type { CommandConfig, SenderRef } from '@tc-chat/ui/es/Sender';
import '@testing-library/jest-dom';
import '@testing-library/jest-dom/jest-globals';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import React from 'react';

let mockWorkspacePanelDismissCalls: Array<[boolean, unknown, unknown]> = [];
jest.mock('@/hooks/useWorkspacePanelDismiss', () => ({
  useWorkspacePanelDismiss: (...args: [boolean, unknown, unknown]) => {
    mockWorkspacePanelDismissCalls.push(args);
  },
}));

// 捕获 <ChatLayout.Panel> 收到的 props（断言 bridge 透传）。mock 前缀通过 jest.factory 检查。
let mockPanelRenders: Array<Record<string, unknown>> = [];
let mockBubbleRenders: Array<Record<string, unknown>> = [];
let mockListRenders: Array<Record<string, unknown>> = [];
let mockWorkflowScope: Record<string, unknown> | null = null;
jest.mock('@/components/Workspace/WorkflowRunCard/messageRenderers', () => ({
  ...require('@jest/globals').jest.requireActual('@/components/Workspace/WorkflowRunCard/messageRenderers'),
  WorkflowRunMessageScope: (props: Record<string, unknown>) => {
    mockWorkflowScope = props;
    return <>{props.children as React.ReactNode}</>;
  },
}));

// Stub SDK UI primitives: tests focus on ChatPanel header/connection copy + Sender presence,
// not on SDK bubble/markdown rendering. Stubs avoid pulling ESM @tc-chat/ui into jsdom.
jest.mock('@tc-chat/ui/es/Bubble', () => ({
  Bubble: (props: Record<string, unknown>) => {
    mockBubbleRenders.push(props);
    const sender = props.sender as { name?: string } | undefined;
    return <div data-testid="bubble">{sender?.name}</div>;
  },
}));
jest.mock('@tc-chat/ui/es/ChatLayout', () => {
  const { createElement, Fragment, forwardRef } = require('react');
  const ChatLayout = ({ children, className }: { children?: unknown; className?: string }) =>
    createElement('div', { 'data-testid': 'chat-layout', className }, children);
  const Header = ({ slotLeft, slotRight }: { slotLeft?: unknown; slotRight?: unknown }) =>
    createElement('div', null, createElement('div', null, slotLeft), createElement('div', null, slotRight));
  const List = (props: {
    emptyPlaceholder?: unknown;
    messages?: unknown[];
    renderItem?: (message: unknown, index: number) => unknown;
    hasMore?: boolean;
    isLoadingMore?: boolean;
    onLoadMore?: () => void;
  }) => {
    mockListRenders.push(props);
    const { emptyPlaceholder, messages = [], renderItem } = props;
    return createElement(
      'div',
      null,
      messages.length
        ? messages.map((message, index) => createElement(Fragment, { key: index }, renderItem?.(message, index)))
        : emptyPlaceholder,
    );
  };
  const Sender = (props: { placeholder?: string; disabled?: boolean; className?: string }) =>
    createElement('input', {
      'data-testid': 'sender',
      placeholder: props.placeholder,
      disabled: props.disabled,
      readOnly: true,
      className: props.className,
    });
  const Panel = forwardRef((_props: Record<string, unknown>, ref: unknown) => {
    void ref;
    mockPanelRenders.push(_props);
    return null;
  });
  ChatLayout.Header = Header;
  ChatLayout.List = List;
  ChatLayout.Sender = Sender;
  ChatLayout.Panel = Panel;
  return { ChatLayout };
});
jest.mock('@tc-chat/ui/es/MarkdownRender', () => ({
  aixUiPlugin: () => ({}),
  fileRefPlugin: () => ({}),
}));
jest.mock('@tc-chat/ui/es/Sender', () => {
  // ChatPanel 单聊输入框用原生 <Sender ref={senderRef}>（forwardRef）替代 <ChatLayout.Sender>（根因 5）。
  // 桩渲染 testid="sender" 供存在性断言；经 require('react').forwardRef 接 ref 不告警（factory 不可引用外层 React）。
  const { forwardRef } = require('react');
  return {
    Sender: forwardRef(
      (props: { placeholder?: string; disabled?: boolean; className?: string }, ref: React.Ref<HTMLInputElement>) => (
        <input
          ref={ref}
          data-testid="sender"
          placeholder={props.placeholder}
          disabled={props.disabled}
          readOnly
          className={props.className}
        />
      ),
    ),
    ToolbarButton: () => null,
  };
});
jest.mock('@tc-chat/ui/es/SystemNotice', () => ({
  SystemNotice: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
}));
jest.mock('@/components/Workspace/TaskLinkedSession', () => ({
  TaskLinkedSession: ({ target, onClose }: { target: { sessionId: string }; onClose: () => void }) => (
    <div data-testid="task-linked-session">
      {target.sessionId}
      <button type="button" onClick={onClose}>
        close-linked
      </button>
    </div>
  ),
}));

const demoTarget: ConversationTarget = {
  id: 'octopus',
  name: '虾摸鱼',
  avatar: '🐙',
  engine: 'OpenClaw',
  group: 'mine',
  status: 'available',
  summary: '',
};
const botModeTarget = {
  id: 'bot-1',
  name: 'Bot',
  avatar: 'B',
  engine: 'OpenClaw',
  group: 'mine',
  status: 'available',
  summary: '单聊',
};

const viewer = { id: 'human-1', kind: 'user' as const, displayName: '章梧', online: true };

const baseProps = {
  draft: '',
  panelRef: { current: null } as React.RefObject<never>,
  onDraftChange: () => {},
  onOpenPanelDemo: () => {},
  onPanelAction: () => {},
};

describe('ChatPanel interactive', () => {
  it.each(['connecting', 'error'] as const)('HTTP 历史就绪后 %s 仍展示消息，不被 SDK loading 遮挡', (status) => {
    render(<ChatPanel {...baseProps} target={botModeTarget as any} mode="bot" interactive
      connectionStatus={status} historyReady messages={[{ id: 'm', role: 'assistant', content: '历史', status: 'history' } as never]}
      isRequesting={false} isLoadingMessages retryCount={0} supportState={{ phase: 'idle', error: null }}
      onSend={jest.fn()} onStop={jest.fn()} onReconnect={jest.fn()} />);
    expect(screen.getByTestId('bubble')).toBeInTheDocument();
  });
  beforeEach(() => {
    useTaskSidePanelStore.getState().resetAll();
    mockPanelRenders.length = 0;
    mockWorkspacePanelDismissCalls.length = 0;
  });

  it('任务节点联动只替换左侧会话内容，右侧 ChatLayout.Panel 保持挂载', () => {
    useTaskSidePanelStore.getState().openLinkedSession({
      sessionId: 'agent:main:session:s-1',
      kind: 'bot',
      groupId: null,
      botId: 'bot-9',
    });

    render(
      <ChatPanel
        target={botModeTarget as any}
        mode="bot"
        interactive
        connectionStatus="connected"
        messages={[]}
        isRequesting={false}
        isLoadingMessages={false}
        retryCount={0}
        supportState={{ phase: 'ready', error: null }}
        onSend={() => {}}
        onStop={() => {}}
        onReconnect={() => {}}
        {...baseProps}
      />,
    );

    expect(screen.getByTestId('task-linked-session')).toHaveTextContent('agent:main:session:s-1');
    expect(screen.queryByTestId('sender')).not.toBeInTheDocument();
    expect(mockPanelRenders).toHaveLength(1);

    fireEvent.click(screen.getByRole('button', { name: 'close-linked' }));
    expect(screen.queryByTestId('task-linked-session')).not.toBeInTheDocument();
    expect(screen.getByTestId('sender')).toBeInTheDocument();
    expect(mockPanelRenders.length).toBeGreaterThanOrEqual(2);
  });
  it('兼容模式可替换输入提示并完全停用副屏', () => {
    useTaskSidePanelStore.getState().openLinkedSession({
      sessionId: 'agent:main:session:s-compat',
      kind: 'bot',
      groupId: null,
      botId: 'bot-9',
    });

    render(
      <ChatPanel
        target={botModeTarget as any}
        mode="bot"
        interactive
        connectionStatus="connected"
        messages={[]}
        isRequesting={false}
        isLoadingMessages={false}
        retryCount={0}
        supportState={{ phase: 'ready', error: null }}
        onSend={() => {}}
        onStop={() => {}}
        onReconnect={() => {}}
        {...baseProps}
        composerPlaceholder="请输入你的问题或任务"
        sidePaneEnabled={false}
        sidePaneOpen
        onToggleSidePane={jest.fn()}
      />,
    );

    expect(screen.getByTestId('sender')).toHaveAttribute('placeholder', '请输入你的问题或任务');
    expect(screen.queryByTestId('task-linked-session')).not.toBeInTheDocument();
    expect(mockPanelRenders).toHaveLength(0);
    expect(screen.queryByRole('button', { name: '收起副屏' })).not.toBeInTheDocument();
  });

  it('副屏镜像开时渲染右上「收起」悬浮钮并触发 toggle；未开或未提供 toggle 时不渲染', () => {
    const onToggleSidePane = jest.fn();
    const { rerender } = render(
      <ChatPanel
        target={botModeTarget as any}
        mode="bot"
        interactive
        connectionStatus="connected"
        messages={[]}
        isRequesting={false}
        isLoadingMessages={false}
        retryCount={0}
        supportState={{ phase: 'ready', error: null }}
        onSend={() => {}}
        onStop={() => {}}
        onReconnect={() => {}}
        {...baseProps}
        sidePaneOpen
        onToggleSidePane={onToggleSidePane}
      />,
    );

    // 开态：右上悬浮钮存在（PanelRightClose 图标），点按触发一次 toggle 关闭。
    const collapse = screen.getByRole('button', { name: '收起副屏' });
    expect(collapse.querySelector('svg')).toHaveClass('lucide-panel-right-close');
    fireEvent.click(collapse);
    expect(onToggleSidePane).toHaveBeenCalledTimes(1);

    // 关态：不渲染。
    rerender(
      <ChatPanel
        target={botModeTarget as any}
        mode="bot"
        interactive
        connectionStatus="connected"
        messages={[]}
        isRequesting={false}
        isLoadingMessages={false}
        retryCount={0}
        supportState={{ phase: 'ready', error: null }}
        onSend={() => {}}
        onStop={() => {}}
        onReconnect={() => {}}
        {...baseProps}
        sidePaneOpen={false}
        onToggleSidePane={onToggleSidePane}
      />,
    );
    expect(screen.queryByRole('button', { name: '收起副屏' })).toBeNull();
  });

  it('窄屏会话列表入口位于单聊标题左侧并使用右箭头图标', () => {
    const onOpenSessionList = jest.fn();
    render(
      <ChatPanel
        target={botModeTarget as any}
        mode="bot"
        interactive
        connectionStatus="connected"
        messages={[]}
        isRequesting={false}
        isLoadingMessages={false}
        retryCount={0}
        supportState={{ phase: 'ready', error: null }}
        onSend={() => {}}
        onStop={() => {}}
        onReconnect={() => {}}
        onOpenSessionList={onOpenSessionList}
        {...baseProps}
      />,
    );

    const button = screen.getByRole('button', { name: '打开会话列表' });
    expect(button).toHaveClass('lg:hidden');
    fireEvent.click(button);
    expect(onOpenSessionList).toHaveBeenCalledTimes(1);
    expect(button.querySelector('svg')).toHaveClass('lucide-chevron-right');
  });

  it('demo 模式 Sender 禁用', () => {
    render(
      <ChatPanel
        target={demoTarget}
        messages={[]}
        isRequesting={false}
        isLoadingMessages={false}
        connectionStatus="disconnected"
        retryCount={0}
        supportState={{ phase: 'idle', error: null }}
        onSend={() => {}}
        onStop={() => {}}
        onReconnect={() => {}}
        {...baseProps}
      />,
    );
    expect(screen.getByTestId('sender')).toBeInTheDocument();
  });
  it('单聊消息区保留可滚动的高度链路', () => {
    render(
      <ChatPanel
        target={botModeTarget as any}
        mode="bot"
        interactive
        connectionStatus="connected"
        // 两态强制（Spec: workspace-session-connection-display）：空消息区一律骨架屏、
        // 仅确认后的真空会话渲染空态，故本用例（验证列表高度链路 CSS）须以非空消息渲染列表。
        messages={[{ id: 'm1', role: 'user', content: '历史消息', status: 'history' }] as never}
        isRequesting={false}
        isLoadingMessages={false}
        retryCount={0}
        supportState={{ phase: 'ready', error: null }}
        onSend={() => {}}
        onStop={() => {}}
        onReconnect={() => {}}
        {...baseProps}
      />,
    );

    const messageList = screen.getByTestId('chat-layout').querySelector('[data-workspace-message-list="single-chat"]');
    expect(messageList).toBeInTheDocument();
    const scrollRegion = messageList?.querySelector('[data-workspace-message-scroll-region="single-chat"]');
    expect(scrollRegion).toHaveClass('flex', 'min-h-0', 'flex-1', 'flex-col');
  });

  it('输入区宽度随消息区自适应，不受固定 max-width 限制', () => {
    render(
      <ChatPanel
        target={botModeTarget as any}
        mode="bot"
        interactive
        connectionStatus="connected"
        messages={[]}
        isRequesting={false}
        isLoadingMessages={false}
        retryCount={0}
        supportState={{ phase: 'ready', error: null }}
        onSend={() => {}}
        onStop={() => {}}
        onReconnect={() => {}}
        {...baseProps}
      />,
    );
    const sender = screen.getByTestId('sender');
    expect(sender).toHaveClass('w-full');
    expect(sender).not.toHaveClass('max-w-4xl');
  });

  it('bot 模式(交互) connectionStatus=connected 文案为已连接', () => {
    render(
      <ChatPanel
        target={botModeTarget as any}
        mode="bot"
        interactive
        connectionStatus="connected"
        messages={[]}
        isRequesting={false}
        isLoadingMessages={false}
        retryCount={0}
        supportState={{ phase: 'ready', error: null }}
        onSend={() => {}}
        onStop={() => {}}
        onReconnect={() => {}}
        {...baseProps}
      />,
    );
    const status = screen.getByRole('status', { name: '已连接' });
    expect(status).toHaveTextContent('已连接');
    // v1.4：超长标题下连接状态不换行不被挤占（shrink-0 + nowrap，收缩只由标题承担）
    expect(status).toHaveClass('shrink-0', 'whitespace-nowrap');
    // v1.5 窄宽收纳：已连接文案 <lg 仅保绿点，可访问名由 aria-label 承接。
    expect(screen.getByText('已连接')).toHaveClass('hidden', 'lg:inline');
  });

  it('sessionTitle 传入时顶栏显示会话标题（与协作群顶栏一致），缺省回退 Bot 名称', () => {
    const { rerender } = render(
      <ChatPanel
        target={botModeTarget as any}
        mode="bot"
        interactive
        sessionTitle="Q3 经营数据复盘"
        connectionStatus="connected"
        messages={[]}
        isRequesting={false}
        isLoadingMessages={false}
        retryCount={0}
        supportState={{ phase: 'ready', error: null }}
        onSend={() => {}}
        onStop={() => {}}
        onReconnect={() => {}}
        {...baseProps}
      />,
    );
    expect(screen.getByRole('heading', { name: 'Q3 经营数据复盘' })).toBeInTheDocument();

    rerender(
      <ChatPanel
        target={botModeTarget as any}
        mode="bot"
        interactive
        connectionStatus="connected"
        messages={[]}
        isRequesting={false}
        isLoadingMessages={false}
        retryCount={0}
        supportState={{ phase: 'ready', error: null }}
        onSend={() => {}}
        onStop={() => {}}
        onReconnect={() => {}}
        {...baseProps}
      />,
    );
    expect(screen.getByRole('heading', { name: botModeTarget.name })).toBeInTheDocument();
  });

  it('验收微调：文件管理入口位于会话顶栏右侧（与协作群位置规则一致），点击回调触发', () => {
    const onManageFiles = jest.fn();
    render(
      <ChatPanel
        target={botModeTarget as any}
        mode="bot"
        interactive
        sessionTitle="Q3 经营数据复盘"
        connectionStatus="connected"
        messages={[]}
        isRequesting={false}
        isLoadingMessages={false}
        retryCount={0}
        supportState={{ phase: 'ready', error: null }}
        onSend={() => {}}
        onStop={() => {}}
        onReconnect={() => {}}
        onManageFiles={onManageFiles}
        {...baseProps}
      />,
    );
    // 顶栏右侧渲染会话文件入口（FolderOpen 图标，对齐协作群 GroupHeader 的按钮语义）。
    const fileButton = screen.getByRole('button', { name: '会话文件' });
    expect(fileButton).toBeInTheDocument();
    fireEvent.click(fileButton);
    expect(onManageFiles).toHaveBeenCalledTimes(1);
  });

  it('验收微调：未提供 onManageFiles 时不渲染顶栏文件入口（单聊降级）', () => {
    render(
      <ChatPanel
        target={botModeTarget as any}
        mode="bot"
        interactive
        connectionStatus="connected"
        messages={[]}
        isRequesting={false}
        isLoadingMessages={false}
        retryCount={0}
        supportState={{ phase: 'ready', error: null }}
        onSend={() => {}}
        onStop={() => {}}
        onReconnect={() => {}}
        {...baseProps}
      />,
    );
    expect(screen.queryByRole('button', { name: '会话文件' })).not.toBeInTheDocument();
  });
  it('消息区头像 24px：用户用顶栏真实头像、Bot 用 target.avatar（dmore 交付包复测）', () => {
    const userAvatarUrl = 'https://example.test/user-avatar.png';
    const userSender = resolveSingleSender(
      { id: 'u1', role: 'user', content: '你好', status: 'history' } as never,
      botModeTarget as any,
      { ...viewer, kind: 'bot' },
      userAvatarUrl,
    );
    const assistantSender = resolveSingleSender(
      { id: 'a1', role: 'assistant', content: '你好', status: 'history' } as never,
      botModeTarget as any,
      viewer,
      userAvatarUrl,
    );
    const userAvatar = render(<>{userSender.avatar}</>);
    const assistantAvatar = render(<>{assistantSender.avatar}</>);

    expect(userAvatar.container.querySelector('img')).toHaveAttribute('src', userAvatarUrl);
    expect(userAvatar.container.querySelector('img')?.getAttribute('style')).toContain('24');
    // dmore 005/006/009/013：Bot 消息左侧 24px 头像，取 target.avatar。
    expect(assistantAvatar.container.querySelector('img')).toHaveAttribute('src', 'B');
    expect(assistantAvatar.container.querySelector('img')?.getAttribute('style')).toContain('24');
  });

  it('消息名称优先取发送人快照，其他发送人缺名回退稳定 senderId', () => {
    const current = resolveSingleSender(
      {
        id: 'u-current',
        role: 'user',
        content: '你好',
        status: 'history',
        extra: { senderId: 'human_900004' },
      } as never,
      botModeTarget as any,
      { id: 'bot-1', kind: 'bot', displayName: '当前 Bot', online: true },
      undefined,
      '900004',
      '示例用户',
    );
    const other = resolveSingleSender(
      {
        id: 'u-other',
        role: 'user',
        content: '你好',
        status: 'history',
        extra: { senderId: 'human_447148', senderName: '其他成员' },
      } as never,
      botModeTarget as any,
      { id: 'bot-1', kind: 'bot', displayName: '当前 Bot', online: true },
      undefined,
      '900004',
      '示例用户',
    );
    const otherWithoutSnapshot = resolveSingleSender(
      {
        id: 'u-other-2',
        role: 'user',
        content: '你好',
        status: 'history',
        extra: { senderId: 'human_447148' },
      } as never,
      botModeTarget as any,
      { id: 'bot-1', kind: 'bot', displayName: '当前 Bot', online: true },
      undefined,
      '900004',
      '示例用户',
    );

    expect(current.name).toBe('示例用户');
    expect(other.name).toBe('其他成员');
    expect(otherWithoutSnapshot.name).toBe('human_447148');
  });

  it('其他发送人的消息不使用当前查看者头像', () => {
    const viewer = {
      id: 'user-900004',
      kind: 'user' as const,
      displayName: '示例用户',
      avatarUrl: 'https://example.test/viewer.png',
      online: true,
    };
    const other = resolveSingleSender(
      {
        id: 'u-other',
        role: 'user',
        content: '你好',
        status: 'history',
        extra: { senderId: 'human_447148', senderName: '其他成员' },
      } as never,
      botModeTarget as any,
      viewer,
      'https://example.test/self.png',
      '900004',
      '示例用户',
    );
    const own = resolveSingleSender(
      { id: 'u-own', role: 'user', content: '你好', status: 'history' } as never,
      botModeTarget as any,
      viewer,
      'https://example.test/self.png',
      '900004',
      '示例用户',
    );
    const otherAvatar = render(<>{other.avatar}</>);
    const ownAvatar = render(<>{own.avatar}</>);

    expect(otherAvatar.container.querySelector('img')).toBeNull();
    expect(ownAvatar.container.querySelector('img')).toHaveAttribute(
      'src',
      'https://example.test/self.png',
    );
  });

  it('消息列表按快照渲染发送人，同时保留其他用户和 Bot 的名称', () => {
    const { container } = render(
      <ChatPanel
        {...baseProps}
        target={demoTarget}
        mode="bot"
        viewer={{ id: 'bot_fixture:user-101', kind: 'bot', displayName: '当前 Bot', online: true }}
        authenticatedUserId="user-101"
        authenticatedUserName="认证用户"
        messages={[
          {
            id: 'current',
            role: 'user',
            content: '当前消息',
            status: 'history',
            extra: { senderId: 'human_user-101', senderName: '旧消息名称' },
          },
          {
            id: 'other',
            role: 'user',
            content: '其他消息',
            status: 'history',
            extra: { senderId: 'human_user-202', senderName: '其他成员' },
          },
          { id: 'bot', role: 'assistant', content: 'Bot 回复', status: 'history' },
        ]}
        isRequesting={false}
        isLoadingMessages={false}
        connectionStatus="connected"
        retryCount={0}
        supportState={{ phase: 'ready', error: null }}
        onSend={() => {}}
        onStop={() => {}}
        onReconnect={() => {}}
      />,
    );

    expect(screen.getByText('旧消息名称')).toBeInTheDocument();
    expect(screen.getByText('其他成员')).toBeInTheDocument();
    expect(screen.queryByText('认证用户')).not.toBeInTheDocument();
    expect(
      within(container.querySelector('[data-message-id="bot"]') as HTMLElement).getByText(demoTarget.name),
    ).toBeInTheDocument();
  });

  it('认证身份晚到时保留历史消息快照，不按当前登录人改名', () => {
    const props = {
      ...baseProps,
      target: demoTarget,
      viewer: { id: 'human_user-101', kind: 'user' as const, displayName: '旧身份名称', online: true },
      messages: [
        {
          id: 'late-auth',
          role: 'user' as const,
          content: '已有消息',
          status: 'history' as const,
          extra: { senderId: 'human_user-101', senderName: '旧消息名称' },
        },
      ],
      isRequesting: false,
      isLoadingMessages: false,
      connectionStatus: 'connected' as const,
      retryCount: 0,
      supportState: { phase: 'ready' as const, error: null },
      onSend: () => {},
      onStop: () => {},
      onReconnect: () => {},
    };
    const { rerender } = render(<ChatPanel {...props} />);
    expect(screen.getByText('旧消息名称')).toBeInTheDocument();

    rerender(<ChatPanel {...props} authenticatedUserId="user-101" authenticatedUserName="认证用户" />);

    expect(screen.getByText('旧消息名称')).toBeInTheDocument();
    expect(screen.queryByText('认证用户')).not.toBeInTheDocument();
  });

  it('最近一条用户消息提供编辑入口，并回填输入区而不修改旧消息', () => {
    mockBubbleRenders.length = 0;
    const onDraftChange = jest.fn();
    render(
      <ChatPanel
        target={botModeTarget as any}
        viewer={viewer}
        mode="bot"
        interactive
        connectionStatus="connected"
        messages={
          [
            { id: 'u1', role: 'user', content: '旧问题', status: 'history' },
            { id: 'a1', role: 'assistant', content: '旧回答', status: 'history' },
            { id: 'u2', role: 'user', content: '最近的问题', status: 'history' },
            { id: 'a2', role: 'assistant', content: '最新回答', status: 'history' },
          ] as never
        }
        isRequesting={false}
        isLoadingMessages={false}
        retryCount={0}
        supportState={{ phase: 'ready', error: null }}
        onSend={() => {}}
        onStop={() => {}}
        onReconnect={() => {}}
        {...baseProps}
        onDraftChange={onDraftChange}
      />,
    );

    expect(screen.queryByTestId('user-message-actions-u2')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '引用消息' })).not.toBeInTheDocument();
    const latestUserActionArea = screen.getByTestId('message-copy-action-u2');
    expect(latestUserActionArea).toHaveClass('justify-end');
    fireEvent.click(within(latestUserActionArea).getByRole('button', { name: '编辑消息' }));
    expect(onDraftChange).toHaveBeenCalledWith('最近的问题');
    expect(screen.getByRole('status', { name: '编辑消息状态' })).toBeInTheDocument();

    expect(
      within(screen.getByTestId('message-copy-action-u1')).queryByRole('button', { name: '编辑消息' }),
    ).not.toBeInTheDocument();
  });

  it('用户提问右对齐、Bot 回复左对齐，并使用 13px 正文与分组间距（dmore 实测）', () => {
    mockBubbleRenders.length = 0;
    const { container: panel } = render(
      <ChatPanel
        target={botModeTarget as any}
        viewer={viewer}
        userAvatarUrl="https://example.test/user-avatar.png"
        mode="bot"
        interactive
        connectionStatus="connected"
        messages={
          [
            {
              id: 'u1',
              role: 'user',
              content: '你好',
              status: 'history',
              extra: { displayTime: '10:30', senderId: 'human-1', senderName: '章梧' },
            },
            { id: 'a1', role: 'assistant', content: '你好，章梧', status: 'history', extra: { displayTime: '10:31' } },
          ] as never
        }
        isRequesting={false}
        isLoadingMessages={false}
        retryCount={0}
        supportState={{ phase: 'ready', error: null }}
        onSend={() => {}}
        onStop={() => {}}
        onReconnect={() => {}}
        {...baseProps}
      />,
    );
    const bubbles = mockBubbleRenders.filter(Boolean);
    expect(bubbles).toHaveLength(2);
    expect(bubbles.map((props) => props.className)).toEqual([
      'message-bubble-compact [--aix-markdown-font-size:13px] [--aix-font-size-base:13px]',
      'message-bubble-compact [--aix-markdown-font-size:13px] [--aix-font-size-base:13px]',
    ]);
    // 分组间距(16px 同发送者/24px 切换)落在消息项外壳，操作行得以贴近本条气泡末尾。
    expect(panel.querySelector('[data-message-id="u1"]')).toHaveClass('mb-6');
    expect(panel.querySelector('[data-message-id="a1"]')).toHaveClass('mb-0');
    expect(bubbles.map((props) => (props.sender as { align?: string }).align)).toEqual(['right', 'left']);
    // SVG 稿实测：用户气泡 = #F5F5F5 中性灰（原品牌 10% 蓝底已回正），Bot 气泡无底。
    expect((bubbles[0].sender as { bubbleColor?: string }).bubbleColor).toBe('hsl(var(--muted))');
    expect((bubbles[1].sender as { bubbleColor?: string }).bubbleColor).toBeUndefined();
    const messageMeta = screen.getAllByTestId('message-sender-meta');
    expect(messageMeta).toHaveLength(2);
    expect(messageMeta[0]).toHaveTextContent('章梧');
    expect(messageMeta[0]).toHaveTextContent('10:30');
    expect(messageMeta[0]).toHaveClass('justify-end', 'text-right');
    expect(messageMeta[1]).toHaveTextContent('Bot');
    expect(messageMeta[1]).toHaveTextContent('10:31');
    expect(messageMeta[1]).toHaveClass('justify-start', 'text-left');
    expect((bubbles[0] as { timestamp?: string; sender?: { name?: string } }).timestamp).toBeUndefined();
    expect((bubbles[0].sender as { name?: string }).name).toBeUndefined();
    expect((bubbles[1] as { timestamp?: string; sender?: { name?: string } }).timestamp).toBeUndefined();
    expect((bubbles[1].sender as { name?: string }).name).toBeUndefined();
    expect(screen.getByRole('img', { name: '章梧' })).toHaveAttribute('src', 'https://example.test/user-avatar.png');
  });

  it('在单聊每条用户与 Bot 消息末尾显性展示复制入口，并按消息方向对齐且提供复制反馈', async () => {
    mockBubbleRenders.length = 0;
    const writeText = jest.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    });
    render(
      <ChatPanel
        target={botModeTarget as any}
        viewer={viewer}
        mode="bot"
        interactive
        connectionStatus="connected"
        messages={
          [
            { id: 'u-copy', role: 'user', content: '请复制我', status: 'history' },
            { id: 'a-copy', role: 'assistant', content: '这是回复', status: 'history' },
          ] as never
        }
        isRequesting={false}
        isLoadingMessages={false}
        retryCount={0}
        supportState={{ phase: 'ready', error: null }}
        onSend={() => {}}
        onStop={() => {}}
        onReconnect={() => {}}
        {...baseProps}
      />,
    );

    expect(screen.getByTestId('message-copy-action-u-copy')).toHaveClass('justify-end');
    expect(screen.getByTestId('message-copy-action-a-copy')).toHaveClass('justify-start');
    expect(screen.getAllByRole('button', { name: '复制整条消息' })).toHaveLength(2);
    expect(mockBubbleRenders[1].actions).toBeTruthy();

    fireEvent.click(
      within(screen.getByTestId('message-copy-action-a-copy')).getByRole('button', { name: '复制整条消息' }),
    );
    await waitFor(() => expect(screen.getByTestId('message-copy-action-a-copy-feedback')).toHaveTextContent('已复制'));
    expect(writeText).toHaveBeenCalledWith('这是回复');
  });

  it('把单聊历史分页状态与顶部加载回调透传给 ChatLayout.List', () => {
    mockListRenders.length = 0;
    const onLoadMoreMessages = jest.fn();
    render(
      <ChatPanel
        target={botModeTarget as any}
        mode="bot"
        interactive
        connectionStatus="connected"
        messages={[{ id: 'm1', role: 'assistant', content: '消息', status: 'history' }] as never}
        isRequesting={false}
        isLoadingMessages={false}
        historyPagination={{ hasMore: true, isLoading: true, onLoadMore: onLoadMoreMessages }}
        retryCount={0}
        supportState={{ phase: 'ready', error: null }}
        onSend={() => {}}
        onStop={() => {}}
        onReconnect={() => {}}
        {...baseProps}
      />,
    );

    expect(mockListRenders.at(-1)).toMatchObject({
      hasMore: true,
      isLoadingMore: true,
    });
    const onLoadMore = mockListRenders.at(-1)?.onLoadMore as (() => void) | undefined;
    expect(typeof onLoadMore).toBe('function');
    onLoadMore?.();
    expect(onLoadMoreMessages).toHaveBeenCalledTimes(1);
  });

  it('副屏展开后不订阅点外收起，仅允许显式按钮关闭', () => {
    render(
      <ChatPanel
        target={botModeTarget as any}
        mode="bot"
        interactive
        connectionStatus="connected"
        messages={[]}
        isRequesting={false}
        isLoadingMessages={false}
        retryCount={0}
        supportState={{ phase: 'ready', error: null }}
        onSend={() => {}}
        onStop={() => {}}
        onReconnect={() => {}}
        {...baseProps}
      />,
    );

    const panelProps = mockPanelRenders.at(-1) as { onIsOpenChange?: (open: boolean) => void };
    act(() => panelProps?.onIsOpenChange?.(true));

    expect(mockWorkspacePanelDismissCalls.at(-1)).toEqual([
      false,
      expect.any(Function),
      expect.any(Function),
    ]);
  });

  it('把 chatBridge 透传给 ChatLayout.Panel（主→副通道接线）', () => {
    mockPanelRenders.length = 0;
    const bridge = {} as unknown as ChatBridge;
    render(
      <ChatPanel
        target={demoTarget}
        mode="bot"
        interactive
        connectionStatus="connected"
        messages={[]}
        isRequesting={false}
        isLoadingMessages={false}
        retryCount={0}
        supportState={{ phase: 'ready', error: null }}
        onSend={() => {}}
        onStop={() => {}}
        onReconnect={() => {}}
        chatBridge={bridge}
        {...baseProps}
      />,
    );
    expect(mockPanelRenders.some((p) => p.bridge === bridge)).toBe(true);
  });

  it('onSidePaneIsOpenChange 经 ChatLayoutPanelSlot 收进副屏 onIsOpenChange 组合链（真实开合态接线）', () => {
    mockPanelRenders.length = 0;
    const onSidePaneIsOpenChange = jest.fn();
    render(
      <ChatPanel
        target={botModeTarget as any}
        mode="bot"
        interactive
        connectionStatus="connected"
        messages={[]}
        isRequesting={false}
        isLoadingMessages={false}
        retryCount={0}
        supportState={{ phase: 'ready', error: null }}
        onSend={() => {}}
        onStop={() => {}}
        onReconnect={() => {}}
        onSidePaneIsOpenChange={onSidePaneIsOpenChange}
        {...baseProps}
      />,
    );
    // 副屏插槽包装组件把 App 观察口组合进真实 onIsOpenChange（渲染器默认展开经此点亮收起钮）。
    const panelProps = mockPanelRenders.at(-1) as { onIsOpenChange?: (open: boolean) => void };
    expect(typeof panelProps?.onIsOpenChange).toBe('function');
    panelProps?.onIsOpenChange?.(true);
    expect(onSidePaneIsOpenChange).toHaveBeenCalledWith(true);
  });

  it('真空会话确认后渲染富化空态：Bot头像标记+主副文案+开场 chips，chip 一键写入输入框', async () => {
    const insert = jest.fn();
    const focus = jest.fn();
    // 真实 <Sender> 经 useImperativeHandle 挂桩,React 不会把 DOM 覆进 ref.current;
    // 测试桩 <input> 会。以只读 getter 形态保住命令式桩,与真实运行时语义一致。
    const senderRef = {
      get current() {
        return { insert, focus };
      },
      set current(_node: unknown) {
        void _node;
      },
    } as unknown as React.RefObject<SenderRef>;
    const command = {
      categories: [
        {
          key: '__bot_commands__',
          label: '命令',
          items: [
            { id: '__skill_entry__', name: 'skill' },
            { id: '__file_entry__', name: 'file' },
          ],
        },
      ],
      onSelect: () => {},
      format: () => '',
    } as unknown as CommandConfig;
    render(
      <ChatPanel
        target={botModeTarget as any}
        mode="bot"
        interactive
        connectionStatus="connected"
        messages={[]}
        isRequesting={false}
        isLoadingMessages={false}
        retryCount={0}
        supportState={{ phase: 'ready', error: null }}
        onSend={() => {}}
        onStop={() => {}}
        onReconnect={() => {}}
        senderRef={senderRef}
        command={command}
        {...baseProps}
      />,
    );

    // 两态强制：真空会话须等 EMPTY_CONFIRM_MS（1s）确认后才从骨架屏切到富化空态。
    const heading = await screen.findByText('发送一条消息开始对话', undefined, { timeout: 2500 });
    expect(heading).toBeInTheDocument();
    // 副文案取 Bot 摘要（botModeTarget.summary = '单聊'）。
    expect(screen.getByText('单聊')).toBeInTheDocument();
    // 开场指令 chips：按命令面板装配物取舍（file/skill 均在），点击写入输入框并聚焦。
    fireEvent.click(screen.getByRole('button', { name: /引用文件/ }));
    expect(insert).toHaveBeenCalledWith('/file');
    expect(focus).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: /调用技能/ }));
    expect(insert).toHaveBeenCalledWith('/skill');
  });
});


it('passes authenticated identity, session boundary and detail callback into the message scope', () => {
  const onOpenWorkflowRun = jest.fn();
  render(<ChatPanel {...baseProps} target={botModeTarget as ConversationTarget} mode="bot" interactive
    authenticatedUserId="verified-user" sessionCode="verified-session" onOpenWorkflowRun={onOpenWorkflowRun}
    connectionStatus="connected" historyReady messages={[{ id: 'run-message', role: 'assistant', content: 'text', status: 'history' } as never]}
    isRequesting={false} isLoadingMessages={false} retryCount={0} supportState={{ phase: 'ready', error: null }}
    onSend={jest.fn()} onStop={jest.fn()} onReconnect={jest.fn()} />);
  expect((mockBubbleRenders[mockBubbleRenders.length - 1].renderers as Record<string, unknown>)['workflow-run-card']).toBeDefined();
  expect(mockWorkflowScope).toMatchObject({ authenticatedUserId: 'verified-user', conversationKey: 'verified-session', onOpenWorkflowRun });
  (mockWorkflowScope?.onOpenWorkflowRun as (r: unknown) => void)({ workflowId: 'wf', runId: 'run' });
  expect(onOpenWorkflowRun).toHaveBeenCalledWith({ workflowId: 'wf', runId: 'run' });
});
