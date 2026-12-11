/** @jest-environment jsdom */
// Task 7 抽取回归测试:交互式(ChatPanel)主舞台从旧混合 Workspace 页迁出后,
// 既有能力仍齐备 —— 选中「我发起的」会话贯通 session ID、任务上下文用登录 Human ID、
// 文件/模型/任务控件保持可用;页面分支契约固化 origin=others 不渲染交互舞台。
import type { ComposerCapabilitiesMenuProps } from '@/components/Workspace/TaskComposerMenu';
import { useAgentComputePanelStore } from '@/stores/agentComputePanelStore';
import { useRsiPanelStore } from '@/stores/rsiPanelStore';
import type { IdentityView } from '@/domain/collaboration/types';
import type { ConversationOrigin } from '@/domain/conversation/types';
import { ConversationInteractiveStage } from '@/pages/Workspace/Chat/ConversationInteractiveStage';
import { resolveConversationPresentation } from '@/pages/Workspace/Chat/conversationPresentation';
import type { UseConversationInteractiveChatOptions } from '@/pages/Workspace/Chat/hooks/useConversationInteractiveChat';
import { useConversationInteractiveChat } from '@/pages/Workspace/Chat/hooks/useConversationInteractiveChat';
import type { UseBotSessionFilesFeatureResult } from '@/pages/Workspace/hooks/useBotSessionFilesFeature';
import type { BotChatSessionView, ChatBotView } from '@/services/workspace/botSessionService';
import type { ConversationTarget } from '@/services/workspace/workspaceModel';
import { afterEach, beforeEach, describe, expect, it, jest } from '@jest/globals';
import type { SubmitContext } from '@tc-chat/ui/es/Sender';
import '@testing-library/jest-dom';
import '@testing-library/jest-dom/jest-globals';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import type React from 'react';

// ─── 接收端探针(只替换叶子组件,不替换舞台/Hook 的真实装配逻辑) ───

interface StubBaseProps {
  authenticatedUserId?: string | null;
  authenticatedUserName?: string | null;
  onOpenWorkflowRun?: (reference: { workflowId: string; runId: string }) => void;
  userAvatarUrl?: string;
  sessionTitle?: string;
  viewer?: unknown;
  target?: { id?: string } | null;
  mode?: string;
  interactive?: boolean;
  draft?: string;
  inputRef?: unknown;
  panelRef?: unknown;
  chatBridge?: unknown;
  historyPagination?: { hasMore: boolean; isLoading: boolean; onLoadMore: () => void };
  fileChip?: unknown;
  command?: unknown;
  fileToolbar?: unknown;
  senderRef?: unknown;
  onManageFiles?: () => void;
  onSend?: (content: string, context?: SubmitContext) => void;
  onDraftChange?: (draft: string) => void;
  onPanelAction?: (action: { type: string; content?: string }) => void;
  modelSelector?: React.ReactElement;
  taskComposer?: React.ReactElement;
  composerPlaceholder?: string;
  sidePaneEnabled?: boolean;
}

let mockChatPanelProps: StubBaseProps | null = null;
let mockModelSelectorProps: {
  session?: { sessionId?: string };
  activeIdentityId?: string | null;
  chatBots?: ChatBotView[];
} | null = null;
let mockComposerMenuProps: ComposerCapabilitiesMenuProps | null = null;

const mockFileFeature: UseBotSessionFilesFeatureResult = {
  filesSupported: true,
  senderRef: { current: null },
  fileChip: { label: '文件', onPick: () => {}, onRemove: () => {} },
  command: { categories: [], onSelect: () => {}, format: () => '' },
  fileToolbar: null,
  featureNode: <div data-testid="file-feature-node" />,
  openFileDrawer: () => {},
  closeFileDrawer: () => {},
  fileDrawerOpen: false,
  openUpload: () => {},
  cancelUploads: () => {},
  capabilitySets: null,
  // 「Bot 资源目录」只读 Tab（openspec add-chat-drawer-bot-resource-tab）：装配 mock 补缺省场
  botResources: {
    resources: [], loadingPaths: [], loadedPaths: [], errors: {}, rootReady: false, hidden: false,
    loadDirectory: () => Promise.resolve(), retry: () => Promise.resolve(),
    preview: () => Promise.reject(new Error('not configured')),
    download: () => Promise.resolve(), copyPath: () => Promise.resolve(),
  },
  botResourceTabEnabled: false,
};

const mockUseTaskExecution = jest.fn(
  (): Record<string, unknown> => ({
    submitting: false,
    error: null,
    lastTaskId: null,
    workflows: [],
    workflowsLoading: false,
    loadWorkflows: () => Promise.resolve(),
    selections: [] as never[],
    selectWorkflow: () => {},
    selectDynamic: () => {},
    removeSelection: () => {},
    clearSelection: () => {},
    submit: () => Promise.resolve({ ok: false, reason: '' }),
    validate: () => null,
  }),
);

const mockUseTaskExecuteFromCard = jest.fn((): void => undefined);

let mockUseBotSessionFilesFeatureArgs: unknown[] = [];

jest.mock('@/hooks/useTaskExecution', () => ({
  useTaskExecution: (...args: unknown[]) => mockUseTaskExecution(...(args as [])),
}));
jest.mock('@/hooks/useTaskExecuteFromCard', () => ({
  useTaskExecuteFromCard: (...args: unknown[]) => mockUseTaskExecuteFromCard(...(args as [])),
}));
jest.mock('@/pages/Workspace/hooks/useBotSessionFilesFeature', () => ({
  useBotSessionFilesFeature: (...args: unknown[]) => {
    mockUseBotSessionFilesFeatureArgs = args;
    return mockFileFeature;
  },
}));
jest.mock('@/components/Workspace/ChatPanel', () => ({
  ChatPanel: (props: StubBaseProps) => {
    mockChatPanelProps = props;
    return (
      <div data-testid="chat-panel-stub" data-mode={props.mode} data-draft={props.draft ?? ''}>
        <button type="button" data-testid="stub-send" onClick={() => props.onSend?.('第一条消息')} />
        <button
          type="button"
          data-testid="stub-send-with-files"
          onClick={() =>
            props.onSend?.('带文件消息', {
              fileRefs: [{ resource_id: 'res-1', insert_id: 'ins-1', display_name: '报告.docx' }],
              resolvedContent: '带文件消息<file-ref insert_id="ins-1"/>',
            } as unknown as SubmitContext)
          }
        />
        <button type="button" data-testid="stub-draft" onClick={() => props.onDraftChange?.('草稿内容')} />
        <button
          type="button"
          data-testid="stub-panel-fill"
          onClick={() => props.onPanelAction?.({ type: 'fill_input', content: '填充草稿' })}
        />
        {props.modelSelector}
        {props.taskComposer}
      </div>
    );
  },
}));
jest.mock('@/components/Workspace/ChatPanel/BotModelSelector', () => ({
  BotModelSelectorContainer: (props: {
    session?: { sessionId?: string };
    activeIdentityId?: string | null;
    chatBots?: ChatBotView[];
  }) => {
    mockModelSelectorProps = props;
    return <div data-testid="model-selector" data-active-identity={props.activeIdentityId ?? ''} />;
  },
}));
jest.mock('@/components/Workspace/TaskComposerMenu', () => ({
  ComposerCapabilitiesMenu: (props: ComposerCapabilitiesMenuProps) => {
    mockComposerMenuProps = props;
    return <div data-testid="composer-menu" data-disabled={String(Boolean(props.disabled))} />;
  },
}));
jest.mock('@/components/rsi/RsiPanel', () => ({ RsiPanel: () => null }));
jest.mock('@/pages/Workspace/components/ReadOnlyConversationPanel', () => ({
  ReadOnlyConversationPanel: () => <div data-testid="read-only-panel" />,
}));

// ─── 测试数据 ───

const chatBotOf = (overrides: Partial<ChatBotView> = {}): ChatBotView =>
  ({
    botId: 'bot-a:327325',
    realBotId: 'bot-a',
    ownerId: '327325',
    displayName: '皮皮虾',
    online: true,
    chatable: true,
    ...overrides,
  } as ChatBotView);

const sessionOf = (sessionId: string, botId = 'bot-a:327325'): BotChatSessionView =>
  ({
    sessionId,
    botId,
    title: `会话 ${sessionId}`,
    messageCount: 3,
    gmtCreate: '',
    gmtModified: '',
  } as BotChatSessionView);

const viewer: IdentityView = { id: 'human_user-101', kind: 'user', displayName: '旧身份名称', online: true };

const targetOf = (botId: string): ConversationTarget => ({
  id: botId,
  name: '皮皮虾',
  avatar: '皮',
  engine: 'OpenClaw',
  status: 'available',
  summary: '与 皮皮虾 单聊 · 3 条消息',
  kind: 'single',
});

const buildBotChatMock = () =>
  ({
    chat: {
      messages: [],
      isRequesting: false,
      isDefaultMessagesRequesting: false,
      retryCount: 0,
      setMessages: jest.fn(),
      setMessage: jest.fn(),
      onRequest: jest.fn(),
    },
    supportState: { phase: 'idle', error: null },
    connectionStatus: 'connected',
    send: jest.fn(),
    stop: jest.fn(),
    reconnect: jest.fn(() => Promise.resolve()),
    reloadHistory: jest.fn(() => Promise.resolve()),
    hasMoreHistory: true,
    isLoadingMoreHistory: false,
    loadMoreHistory: jest.fn(() => Promise.resolve()),
  } as unknown as ReturnType<typeof import('@/pages/Workspace/hooks/useBotChat').useBotChat>);

const buildOptions = (
  overrides: Partial<UseConversationInteractiveChatOptions> = {},
): UseConversationInteractiveChatOptions => {
  const defaultBot = chatBotOf();
  const bot = overrides.chatBots?.[0] ?? defaultBot;
  const session = 'selectedSession' in overrides && overrides.selectedSession === null ? null : sessionOf('session-1');
  return {
    target: targetOf(bot.botId),
    viewer,
    authenticatedUserId: 'user-101',
    authenticatedUserName: '认证用户',
    authenticatedUserAvatarUrl: 'https://example.test/avatar.png',
    requesterIdentityId: 'human_user-101',
    chatBots: [bot],
    selectedSession: session,
    botChat: buildBotChatMock(),
    panelRef: { current: null },
    inputRef: { current: null },
    sessions: {
      renameSessionOnFirstMessage: jest.fn(() => Promise.resolve(true)),
      clearContext: jest.fn(() => Promise.resolve(true)),
      updateSessionModel: jest.fn(),
    },
    ...overrides,
    presentation: overrides.presentation ?? resolveConversationPresentation(bot),
  };
};

function InteractiveStageHarness(props: { options: UseConversationInteractiveChatOptions; onOpenWorkflowRun?: StubBaseProps['onOpenWorkflowRun'] }) {
  const model = useConversationInteractiveChat(props.options);
  return (
    <ConversationInteractiveStage
      model={model}
      onOpenWorkflowRun={props.onOpenWorkflowRun}
      onOpenSessionList={() => {}}
      headerRightPanels={<div data-testid="header-right-panel" />}
    />
  );
}

function ReadOnlyConversationPanelStub() {
  return <div data-testid="read-only-panel" />;
}

/** 页面分支契约骨架(plan Task 7 Step 4):origin=others → 只读面板,永不进交互舞台。 */
function PageBranchHarness(props: {
  selectionOrigin: ConversationOrigin;
  options: UseConversationInteractiveChatOptions;
}) {
  const model = useConversationInteractiveChat(props.options);
  return props.selectionOrigin === 'others' ? (
    <div data-testid="read-only-branch">
      <ReadOnlyConversationPanelStub />
    </div>
  ) : (
    <ConversationInteractiveStage model={model} onOpenSessionList={() => {}} />
  );
}

const runtimeWindow = window as { AVERNET_RUNTIME_CONFIG?: { RSI_ENABLED?: boolean } };
const originalConfig = runtimeWindow.AVERNET_RUNTIME_CONFIG;

beforeEach(() => {
  runtimeWindow.AVERNET_RUNTIME_CONFIG = { ...originalConfig, RSI_ENABLED: true };
  useAgentComputePanelStore.getState().reset();
  useRsiPanelStore.setState({ scope: undefined, attempts: {} });
  mockUseTaskExecution.mockClear();
  mockUseTaskExecuteFromCard.mockClear();
  mockUseBotSessionFilesFeatureArgs = [];
  mockChatPanelProps = null;
  mockModelSelectorProps = null;
  mockComposerMenuProps = null;
});

afterEach(() => {
  if (originalConfig === undefined) delete runtimeWindow.AVERNET_RUNTIME_CONFIG;
  else runtimeWindow.AVERNET_RUNTIME_CONFIG = originalConfig;
  jest.restoreAllMocks();
});

describe('交互式主舞台(mine / 好友 Bot 单聊)', () => {
  it('RSI 打开受管 Bot 范围并收起旧计算副屏，不再向聊天菜单装配计算任务', () => {
    render(<InteractiveStageHarness options={buildOptions()} />);
    expect(mockComposerMenuProps).not.toHaveProperty('onAgentCompute');
    expect(mockComposerMenuProps?.onEvolution).toEqual(expect.any(Function));

    act(() => {
      useAgentComputePanelStore.getState().openDetail('session-1', 'run-previous');
      mockComposerMenuProps?.onEvolution?.();
    });
    expect(useAgentComputePanelStore.getState().sessionId).toBeUndefined();
    expect(useRsiPanelStore.getState().scope).toEqual({
      botId: 'bot-a', ownerId: '327325', actorId: 'human_user-101',
    });
  });

  it('未启用 RSI 时不装配入口', () => {
    runtimeWindow.AVERNET_RUNTIME_CONFIG = {};
    render(<InteractiveStageHarness options={buildOptions()} />);
    expect(mockComposerMenuProps?.onEvolution).toBeUndefined();
  });

  it.each([
    { isFriendBot: true },
    { realBotId: undefined },
    { ownerId: undefined },
  ])('好友 Bot 或缺少受管 Bot 身份时不装配 RSI：%o', (overrides) => {
    render(<InteractiveStageHarness options={buildOptions({ chatBots: [chatBotOf(overrides)] })} />);
    expect(mockComposerMenuProps?.onEvolution).toBeUndefined();
  });

  it('选中管理的「我发起」会话:session ID 贯通任务上下文,任务上下文使用登录 Human ID', () => {
    const options = buildOptions();
    render(<InteractiveStageHarness options={options} />);

    expect(screen.getByTestId('chat-panel-stub')).toHaveAttribute('data-mode', 'bot');
    const conversation = screen.getByTestId('chat-panel-stub').closest('[data-workspace-conversation]');
    expect(conversation).toHaveClass('relative', 'isolate', 'min-w-0');
    expect(conversation).toContainElement(screen.getByTestId('header-right-panel'));
    const executionOptions = mockUseTaskExecution.mock.calls.at(-1)?.[0] as {
      context: { ownerUserId: string; ownerBotId: string; mainSessionId: string | null } | null;
    };
    expect(executionOptions.context).toEqual(
      expect.objectContaining({
        sourceType: 'bot',
        ownerUserId: 'user-101',
        ownerBotId: 'bot-a:327325',
        mainSessionId: 'session-1',
      }),
    );
    const fromCardOptions = mockUseTaskExecuteFromCard.mock.calls.at(-1)?.[0] as {
      context: { mainSessionId: string | null } | null;
    };
    expect(fromCardOptions.context?.mainSessionId).toBe('session-1');
    expect(mockModelSelectorProps?.session?.sessionId).toBe('session-1');
    expect(mockModelSelectorProps?.activeIdentityId).toBe('human_user-101');
    expect(mockUseBotSessionFilesFeatureArgs[2]).toBe('human_user-101');
  });

  it('文件/模型/任务/分页控件保持可用并接回既有回调', async () => {
    const options = buildOptions();
    render(<InteractiveStageHarness options={options} />);

    expect(mockChatPanelProps?.fileChip).toBe(mockFileFeature.fileChip);
    expect(mockChatPanelProps?.command).toBe(mockFileFeature.command);
    expect(mockChatPanelProps?.fileToolbar).toBe(mockFileFeature.fileToolbar);
    expect(mockChatPanelProps?.senderRef).toBe(mockFileFeature.senderRef);
    // chat-header-panels（Batch 4）：原「会话文件」头部图标收敛，入口由五图标列的「资源管理」承接
    //（onManageFiles 不再透传，headerActions 插槽替代）。
    expect(mockChatPanelProps?.onManageFiles).toBeUndefined();
    expect(screen.getByTestId('file-feature-node')).toBeInTheDocument();
    expect(screen.getByTestId('composer-menu')).toBeInTheDocument();
    expect(screen.getByTestId('composer-menu')).toHaveAttribute('data-disabled', 'false');
    expect(screen.getByTestId('model-selector')).toBeInTheDocument();
    expect(mockChatPanelProps?.historyPagination).toEqual(expect.objectContaining({ hasMore: true, isLoading: false }));
    mockChatPanelProps?.historyPagination?.onLoadMore();
    expect(options.botChat.loadMoreHistory).toHaveBeenCalledTimes(1);
    const onClear = mockUseBotSessionFilesFeatureArgs[3] as () => Promise<void>;
    void onClear();
    await waitFor(() => {
      expect(options.sessions.clearContext).toHaveBeenCalledWith(options.chatBots[0], 'session-1');
      expect(options.botChat.reloadHistory).toHaveBeenCalledTimes(1);
    });
  });

  it('好友 Coding Bot 兼容模式只保留基础文本聊天能力', () => {
    const bot = chatBotOf({ isFriendBot: true, engine: 'aicoding' });
    const options = buildOptions({
      chatBots: [bot],
      presentation: resolveConversationPresentation(bot),
    });
    render(<InteractiveStageHarness options={options} />);

    const executionOptions = mockUseTaskExecution.mock.calls.at(-1)?.[0] as { context: unknown };
    expect(executionOptions.context).toBeNull();
    const fromCardOptions = mockUseTaskExecuteFromCard.mock.calls.at(-1)?.[0] as { context: unknown };
    expect(fromCardOptions.context).toBeNull();
    expect(mockUseBotSessionFilesFeatureArgs.slice(0, 3)).toEqual([null, null, null]);

    expect(screen.queryByTestId('composer-menu')).not.toBeInTheDocument();
    expect(screen.queryByTestId('model-selector')).not.toBeInTheDocument();
    expect(screen.queryByTestId('file-feature-node')).not.toBeInTheDocument();
    expect(mockChatPanelProps?.taskComposer).toBeUndefined();
    expect(mockChatPanelProps?.modelSelector).toBeUndefined();
    expect(mockChatPanelProps?.fileChip).toBeUndefined();
    expect(mockChatPanelProps?.command).toBeUndefined();
    expect(mockChatPanelProps?.fileToolbar).toBeUndefined();
    expect(mockChatPanelProps?.composerPlaceholder).toBe('请输入你的问题或任务');
    expect(mockChatPanelProps?.sidePaneEnabled).toBe(false);
  });

  it('发送沿用既有链路:首条消息自动重命名 + 文件引用透传', async () => {
    const options = buildOptions();
    render(<InteractiveStageHarness options={options} />);

    fireEvent.click(screen.getByTestId('stub-send'));
    await waitFor(() => {
      expect(options.botChat.send).toHaveBeenCalledTimes(1);
    });
    expect(options.botChat.send).toHaveBeenCalledWith('第一条消息');
    const sendSession = options.selectedSession as BotChatSessionView;
    expect(options.sessions.renameSessionOnFirstMessage).toHaveBeenCalledWith(
      options.chatBots[0],
      sendSession,
      '第一条消息',
    );

    fireEvent.click(screen.getByTestId('stub-send-with-files'));
    await waitFor(() => {
      expect(options.botChat.send).toHaveBeenCalledTimes(2);
    });
    const sendCalls = (options.botChat.send as jest.Mock).mock.calls as unknown as Array<
      [string, { resourceReferences: unknown[]; promptFileRefs: unknown[]; fileRefDisplay: unknown[] }]
    >;
    const sendOptions = sendCalls[1]?.[1];
    expect(sendOptions.resourceReferences).toEqual([{ type: 'file', resource_id: 'res-1', insert_id: 'ins-1' }]);
    expect(sendOptions.promptFileRefs).toEqual([{ resource_id: 'res-1', insert_id: 'ins-1' }]);
    expect(sendOptions.fileRefDisplay).toEqual([{ insert_id: 'ins-1', name: '报告.docx' }]);
  });

  it('草稿与主→副面板 fill_input 动作回写输入框', () => {
    const options = buildOptions();
    render(<InteractiveStageHarness options={options} />);

    fireEvent.click(screen.getByTestId('stub-draft'));
    expect(screen.getByTestId('chat-panel-stub')).toHaveAttribute('data-draft', '草稿内容');

    fireEvent.click(screen.getByTestId('stub-panel-fill'));
    expect(screen.getByTestId('chat-panel-stub')).toHaveAttribute('data-draft', '填充草稿');
    expect(options.botChat.send).not.toHaveBeenCalled();
  });

  it('URL prompt 种子在目标就绪后写入草稿并只消费一次', () => {
    const onInitialPromptConsumed = jest.fn();
    const options = buildOptions({ initialPrompt: '请分析下面的报错日志', onInitialPromptConsumed });
    render(<InteractiveStageHarness options={options} />);

    expect(screen.getByTestId('chat-panel-stub')).toHaveAttribute('data-draft', '请分析下面的报错日志');
    expect(onInitialPromptConsumed).toHaveBeenCalledTimes(1);
    expect(options.botChat.send).not.toHaveBeenCalled();

    // 用户仍可继续编辑,草稿是受控值。
    fireEvent.click(screen.getByTestId('stub-draft'));
    expect(screen.getByTestId('chat-panel-stub')).toHaveAttribute('data-draft', '草稿内容');
    expect(onInitialPromptConsumed).toHaveBeenCalledTimes(1);
  });

  it('目标未就绪时暂存 prompt,目标出现后再写入草稿', () => {
    const onInitialPromptConsumed = jest.fn();
    const { rerender } = render(
      <InteractiveStageHarness options={buildOptions({ target: null, initialPrompt: '等待目标的 prompt', onInitialPromptConsumed })} />,
    );
    expect(screen.getByTestId('chat-panel-stub')).toHaveAttribute('data-draft', '');
    expect(onInitialPromptConsumed).not.toHaveBeenCalled();

    rerender(
      <InteractiveStageHarness options={buildOptions({ initialPrompt: '等待目标的 prompt', onInitialPromptConsumed })} />,
    );
    expect(screen.getByTestId('chat-panel-stub')).toHaveAttribute('data-draft', '等待目标的 prompt');
    expect(onInitialPromptConsumed).toHaveBeenCalledTimes(1);
  });

  it('认证用户信息与查看者身份透传 ChatPanel', () => {
    const options = buildOptions();
    render(<InteractiveStageHarness options={options} />);

    expect(mockChatPanelProps?.target?.id).toBe('bot-a:327325');
    expect(mockChatPanelProps?.authenticatedUserId).toBe('user-101');
    expect(mockChatPanelProps?.authenticatedUserName).toBe('认证用户');
    expect(mockChatPanelProps?.viewer).toEqual(viewer);
    expect(mockChatPanelProps?.sessionTitle).toBe('会话 session-1');
    expect(mockChatPanelProps?.interactive).toBe(true);
    expect(mockChatPanelProps?.inputRef).toBe(options.inputRef);
    expect(mockChatPanelProps?.panelRef).toBe(options.panelRef);
  });

  it('交互舞台不再提供 Coding Bot 专属引导分支', () => {
    render(<InteractiveStageHarness options={buildOptions()} />);

    expect(screen.getByTestId('chat-panel-stub')).toBeInTheDocument();
    expect(screen.queryByTestId('agent-coding-guide')).not.toBeInTheDocument();
  });

  it('无会话时任务菜单降级禁用', () => {
    const options = buildOptions({ selectedSession: null, target: null });
    render(<InteractiveStageHarness options={options} />);

    expect(screen.getByTestId('composer-menu')).toHaveAttribute('data-disabled', 'true');
    expect(mockComposerMenuProps?.disabledReason).toBe('请先选择一个 Bot 会话');
    expect(mockChatPanelProps?.sessionTitle).toBeUndefined();
  });
});

describe('页面分支契约(origin)', () => {
  it('origin=others 只渲染只读面板,不渲染交互舞台', () => {
    render(<PageBranchHarness selectionOrigin="others" options={buildOptions()} />);

    expect(screen.getByTestId('read-only-panel')).toBeInTheDocument();
    expect(screen.queryByTestId('chat-panel-stub')).not.toBeInTheDocument();
    expect(screen.queryByTestId('composer-menu')).not.toBeInTheDocument();
    expect(screen.queryByTestId('model-selector')).not.toBeInTheDocument();
  });

  it('origin=mine(缺省归属)渲染交互舞台', () => {
    render(<PageBranchHarness selectionOrigin="mine" options={buildOptions()} />);

    expect(screen.getByTestId('chat-panel-stub')).toBeInTheDocument();
    expect(screen.queryByTestId('read-only-panel')).not.toBeInTheDocument();
  });
});


it('passes onOpenWorkflowRun from ConversationInteractiveStage to ChatPanel unchanged', () => {
  const onOpenWorkflowRun = jest.fn();
  render(<InteractiveStageHarness options={buildOptions()} onOpenWorkflowRun={onOpenWorkflowRun} />);
  const reference = { workflowId: 'wf', runId: 'run' };
  mockChatPanelProps?.onOpenWorkflowRun?.(reference);
  expect(onOpenWorkflowRun).toHaveBeenCalledWith(reference);
});
