/** @jest-environment jsdom */
import type { WorkflowRunReference } from '@/domain/workflowRunCard';
import { TaskEscortDemoPage } from '@/pages/Demo/TaskEscort';
import { ChatHeaderActions, type ChatHeaderActionsProps } from '@/pages/Workspace/Chat/components/ChatHeaderActions';
import { ConversationHeaderPanels } from '@/pages/Workspace/Chat/components/ConversationHeaderPanels';
import { useChatHeaderPanels, type UseChatHeaderPanelsOptions } from '@/pages/Workspace/Chat/hooks/useChatHeaderPanels';
import type { ConversationSessionsModel } from '@/pages/Workspace/Chat/hooks/useConversationSessions.types';
import { StandardConversationStageContainer } from '@/pages/Workspace/Chat/StandardConversationStageContainer';
import type { BotChatSessionView, ChatBotView } from '@/services/workspace/botSessionService';
import type { PanelHandle } from '@tc-chat/core';
import '@testing-library/jest-dom';
import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { routes } from '../../../../config/routes';

const mockFormalMount = jest.fn();
const mockBrowserNavigate = jest.fn();
let mockOpenWorkflowRun: ((reference: WorkflowRunReference) => void) | undefined;
// Umi's CJS Jest transform leaves import() native. Keep real React.lazy/Suspense timing,
// but resolve the explicitly mocked formal page without Node's VM-module loader.
jest.mock('react', () => {
  const actual = jest.requireActual('react') as typeof import('react');
  return {
    ...actual,
    lazy: (load: () => Promise<unknown>) =>
      actual.lazy(() => {
        expect(load.toString()).toContain('@/pages/TaskEscort');
        return Promise.resolve(require('@/pages/TaskEscort'));
      }),
  };
});
jest.mock('@umijs/max', () => ({ history: { push: (...args: unknown[]) => mockBrowserNavigate(...args) } }));
jest.mock('@/domain/conversation/featureFlags', () => ({ HISTORY_SEARCH_ENABLED: true }));
jest.mock('@/hooks/useSessionTaskPanelBootstrap', () => ({
  useSessionTaskPanelBootstrap: () => ({ status: 'complete' }),
}));
jest.mock('@/hooks/useSessionTaskPanelTab', () => ({ useSessionTaskPanelTab: () => null }));
jest.mock('@/services/tasks/panel/taskPanelHistoryAdapter', () => ({ createBotTaskHistoryReader: () => null }));
jest.mock('@/services/tasks/taskConversationNavigation', () => ({
  markTaskNavigationRouteHydrated: jest.fn(),
  shouldPreserveTaskPanelForSession: () => false,
}));
jest.mock('@/hooks/singleChatBridgeRequest', () => ({ buildSingleChatBridgeRequest: jest.fn() }));
jest.mock('@/hooks/workspaceIdentityMapper', () => ({ buildBotChatTarget: () => ({ id: 'bot-a' }) }));
jest.mock('@/pages/Workspace/hooks/useBotChat', () => ({
  useBotChat: () => ({ chat: { messages: [], isRequesting: false }, historyReady: true }),
}));
jest.mock('@tc-chat/adapters', () => ({ useChatBridge: jest.fn() }));
jest.mock('@/services/workspace/chatBridge', () => ({ chatBridge: {} }));
jest.mock('@/pages/Workspace/Chat/hooks/useConversationViewer', () => ({ useConversationViewer: () => ({}) }));
jest.mock('@/pages/Workspace/Chat/hooks/useChatEngineVersionNotice', () => ({
  useChatEngineVersionNotice: () => ({}),
}));
jest.mock('@/pages/Workspace/Chat/hooks/useConversationSessionEdits', () => ({
  useConversationSessionEdits: () => ({}),
}));
jest.mock('@/pages/Workspace/Chat/hooks/useSessionSwitchReset', () => ({ useSessionSwitchReset: jest.fn() }));
jest.mock('@/pages/Workspace/Chat/conversationPresentation', () => ({
  resolveConversationPresentation: () => ({ resourceManager: true, sidePane: true }),
}));
jest.mock('@/pages/Workspace/Chat/hooks/useConversationInteractiveChat', () => {
  const React = require('react') as typeof import('react');
  return {
    useConversationInteractiveChat: ({ selectedSession }: { selectedSession: BotChatSessionView }) => {
      const [fileDrawerOpen, setFileDrawerOpen] = React.useState(false);
      return {
        selectedSession,
        fileFeature: {
          fileDrawerOpen,
          openFileDrawer: () => setFileDrawerOpen(true),
          closeFileDrawer: () => setFileDrawerOpen(false),
        },
      };
    },
  };
});
jest.mock('@/pages/Workspace/Chat/ConversationInteractiveStage', () => ({
  ConversationInteractiveStage: ({ headerActions, headerRightPanels, model, onOpenWorkflowRun }: any) => {
    mockOpenWorkflowRun = onOpenWorkflowRun;
    return (
      <>
        <button
          type="button"
          data-workflow-run-trigger
          onClick={() => onOpenWorkflowRun?.({ workflowId: 'workflow-a', runId: 'run-a' })}
        >
          卡片 A 详情
        </button>
        <button
          type="button"
          data-workflow-run-trigger
          onClick={() => onOpenWorkflowRun?.({ workflowId: 'workflow-b', runId: 'run-b' })}
        >
          卡片 B 详情
        </button>
        {headerActions}
        <input aria-label="聊天输入" />
        {headerRightPanels}
        {model.fileFeature.fileDrawerOpen && <aside aria-label="会话资源" />}
      </>
    );
  },
}));
jest.mock('@/pages/Workspace/Chat/components/SessionHistorySearchPanel', () => ({
  SessionHistorySearchPanel: () => <p>历史搜索</p>,
}));
jest.mock('@/pages/TaskEscort', () => {
  const React = require('react') as typeof import('react');
  const { useTaskEscortHistory, useTaskEscortLocation } = require('@/contexts/TaskEscortNavigationContext');
  const { useEditorAuthoringNavigation } = require('@/hooks/taskEscortParity/useEditorAuthoringNavigation');
  const { ConfirmDialog } = require('@/components/ui');
  return {
    __esModule: true,
    default: function MockTaskEscortPage() {
      const history = useTaskEscortHistory();
      const location = useTaskEscortLocation();
      const [draft, setDraft] = React.useState('');
      const navigation = useEditorAuthoringNavigation(Boolean(draft));
      React.useEffect(() => {
        mockFormalMount();
      }, []);
      return (
        <section aria-label="正式工作流工作区">
          <input aria-label="正式编辑草稿" value={draft} onChange={(event) => setDraft(event.target.value)} />
          <ConfirmDialog
            title="放弃未保存更改？"
            open={Boolean(navigation.leave)}
            onConfirm={navigation.discardAndLeave}
            onCancel={navigation.cancelLeave}
            confirmText="放弃并导航"
            cancelText="继续编辑"
          />
          <output aria-label="护航地址">
            {location.pathname}
            {location.search}
          </output>
          <button
            type="button"
            onClick={() => history.push('/evolution-factory/task-escort?view=editor&workflow=workflow-real')}
          >
            打开正式编辑器
          </button>
        </section>
      );
    },
  };
});

jest.mock('@/components/Workspace/TaskEscortDemo', () => {
  const React = require('react') as typeof import('react');
  return {
    TaskEscortDemoPanel: function MockTaskEscortDemoPanel({
      open,
      onOpenChange,
    }: {
      open: boolean;
      onOpenChange: (open: boolean) => void;
    }) {
      const [draft, setDraft] = React.useState('初始演示草稿');
      return open ? (
        <section id="task-escort-demo-panel" aria-label="护航演示面板">
          <input aria-label="演示草稿" value={draft} onChange={(event) => setDraft(event.target.value)} />
          <button type="button" onClick={() => onOpenChange(false)}>
            关闭护航示例
          </button>
        </section>
      ) : null;
    },
  };
});

function makeSession(overrides: Partial<BotChatSessionView> = {}): BotChatSessionView {
  return {
    sessionId: 'session-a',
    botId: 'bot-a',
    title: '会话',
    messageCount: 0,
    gmtModified: '',
    gmtCreate: '',
    ...overrides,
  };
}
function makeOptions() {
  const closePanel = jest.fn();
  const openPanel = jest.fn();
  const closePanelForce = jest.fn();
  const openTab = jest.fn();
  const options: UseChatHeaderPanelsOptions = {
    session: makeSession(),
    messages: [],
    userId: null,
    section: 'managed',
    botId: 'bot-a',
    panelRef: { current: { closePanel, openPanel, closePanelForce, openTab } as unknown as PanelHandle },
    toggleFavorite: jest.fn(async () => true),
    favoritePending: () => false,
    openFileDrawer: jest.fn(),
    closeFileDrawer: jest.fn(),
    fileDrawerOpen: false,
  };
  return { options, closePanel, openPanel, closePanelForce, openTab };
}
const bot: ChatBotView = {
  botId: 'bot-a',
  realBotId: 'bot-a',
  displayName: '当前聊天 Bot',
  online: true,
  chatable: true,
};
const sessions = {
  favorites: { toggleFavorite: jest.fn(), isPending: () => false },
} as unknown as ConversationSessionsModel;
const stageProps = {
  bot,
  session: makeSession(),
  human: null,
  section: 'managed' as const,
  chatBots: [bot],
  sessions,
  onOpenSessionList: jest.fn(),
};

beforeEach(() => {
  jest.clearAllMocks();
  (
    jest.requireMock('@/domain/conversation/featureFlags') as { HISTORY_SEARCH_ENABLED: boolean }
  ).HISTORY_SEARCH_ENABLED = true;
  Object.defineProperty(globalThis, 'ResizeObserver', {
    configurable: true,
    value: class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  });
  window.history.replaceState(
    {},
    '',
    '/workspace/chat?bot=chat-bot&session=chat-session&view=editor&workflow=untrusted',
  );
});

it('keeps resources → escort → monitor order and exposes the formal panel state', () => {
  const props: ChatHeaderActionsProps = {
    favorites: { favorite: false, disabled: false, onToggle: jest.fn() },
    openPanel: null,
    onTogglePanel: jest.fn(),
    fileDrawerOpen: false,
    onToggleFileDrawer: jest.fn(),
    sidePaneOpen: false,
    onToggleSidePane: jest.fn(),
  };
  const { rerender } = render(<ChatHeaderActions {...props} />);
  expect(screen.getAllByRole('button').map((button) => button.getAttribute('aria-label'))).toEqual([
    '收藏当前会话',
    '会话管理',
    '历史消息',
    '资源管理',
    '任务护航',
    '副屏',
  ]);
  const trigger = screen.getByRole('button', { name: '任务护航' });
  expect(trigger).toHaveAttribute('aria-controls', 'task-escort-panel');
  expect(trigger).toHaveAttribute('aria-expanded', 'false');
  fireEvent.click(trigger);
  expect(props.onTogglePanel).toHaveBeenCalledWith('escort');
  rerender(<ChatHeaderActions {...props} openPanel="escort" />);
  expect(trigger).toHaveAttribute('aria-pressed', 'true');
  expect(trigger).toHaveAttribute('aria-expanded', 'true');
});

it('wires the live stage to the lazy formal page, never the demo or chat URL', async () => {
  const user = userEvent.setup();
  const chatUrl = window.location.href;
  const { rerender } = render(<StandardConversationStageContainer {...stageProps} />);
  expect(mockFormalMount).not.toHaveBeenCalled();
  expect(screen.queryByRole('dialog', { name: '任务护航' })).not.toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: '任务护航' }));
  expect(await screen.findByRole('region', { name: '正式工作流工作区' })).toBeInTheDocument();
  expect(screen.getByLabelText('会话详情面板')).toHaveStyle({ width: '0px' });
  expect(screen.getByLabelText('护航地址')).toHaveTextContent(/^\/evolution-factory\/task-escort$/);
  expect(screen.getByText('当前 Bot · 当前聊天 Bot')).toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: '打开正式编辑器' }));
  rerender(<StandardConversationStageContainer {...stageProps} />);
  expect(screen.getByLabelText('护航地址')).toHaveTextContent('?view=editor&workflow=workflow-real');
  await user.type(screen.getByRole('textbox', { name: '聊天输入' }), '仍可聊天');
  expect(screen.getByRole('textbox', { name: '聊天输入' })).toHaveValue('仍可聊天');
  expect(screen.getByRole('dialog', { name: '任务护航' })).toBeInTheDocument();
  expect(window.location.href).toBe(chatUrl);
  expect(mockBrowserNavigate).not.toHaveBeenCalled();
  await user.click(screen.getByRole('button', { name: '资源管理' }));
  await waitFor(() => expect(screen.queryByRole('dialog', { name: '任务护航' })).not.toBeInTheDocument());
  expect(screen.getByRole('complementary', { name: '会话资源' })).toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: '任务护航' }));
  expect(await screen.findByRole('region', { name: '正式工作流工作区' })).toBeInTheDocument();
  expect(screen.queryByRole('complementary', { name: '会话资源' })).not.toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: '会话管理' }));
  expect(screen.getByLabelText('会话详情面板')).not.toHaveStyle({ width: '0px' });
  expect(screen.queryByRole('dialog', { name: '任务护航' })).not.toBeInTheDocument();
});

it('closes and resets the live drawer when Bot/session changes', async () => {
  const { rerender } = render(<StandardConversationStageContainer {...stageProps} />);
  fireEvent.click(screen.getByRole('button', { name: '任务护航' }));
  await screen.findByRole('region', { name: '正式工作流工作区' });
  fireEvent.click(screen.getByRole('button', { name: '打开正式编辑器' }));
  rerender(<StandardConversationStageContainer {...stageProps} session={makeSession({ sessionId: 'session-b' })} />);
  expect(screen.queryByRole('dialog', { name: '任务护航' })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '任务护航' }));
  await screen.findByRole('region', { name: '正式工作流工作区' });
  expect(screen.getByLabelText('护航地址')).toHaveTextContent(/^\/evolution-factory\/task-escort$/);
  rerender(
    <StandardConversationStageContainer
      {...stageProps}
      bot={{ ...bot, botId: 'bot-b' }}
      session={makeSession({ botId: 'bot-b', sessionId: 'session-b' })}
    />,
  );
  expect(screen.queryByRole('dialog', { name: '任务护航' })).not.toBeInTheDocument();
});

it('uses the current mutex for all header panels: yield with tabs retained and restore only after all close', () => {
  const { options, closePanel, openPanel, closePanelForce } = makeOptions();
  const { result } = renderHook(() => useChatHeaderPanels(options));
  for (const kind of ['detail', 'history', 'escort'] as const) {
    act(() => result.current.onSidePaneIsOpenChange(true));
    act(() => result.current.togglePanel(kind));
    expect(result.current.openPanel).toBe(kind);
    act(() => result.current.onSidePaneIsOpenChange(false));
    act(() => result.current.closePanel());
  }
  expect(closePanel).toHaveBeenCalledTimes(3);
  expect(openPanel).toHaveBeenCalledTimes(3);
  expect(closePanelForce).not.toHaveBeenCalled();
});

it('keeps panels mutually exclusive, handles SDK automatic open, and resets Bot/session exclusion', () => {
  const { options, openPanel } = makeOptions();
  const { result, rerender } = renderHook(({ session, botId }) => useChatHeaderPanels({ ...options, session, botId }), {
    initialProps: { session: makeSession(), botId: 'bot-a' },
  });
  for (const kind of ['escort', 'detail', 'history', 'escort'] as const) {
    act(() => result.current.togglePanel(kind));
    expect(result.current.openPanel).toBe(kind);
  }
  act(() => result.current.togglePanel('escort'));
  expect(result.current.openPanel).toBeNull();
  act(() => result.current.togglePanel('escort'));
  act(() => result.current.onSidePaneIsOpenChange(true));
  expect(result.current.openPanel).toBeNull();
  act(() => result.current.togglePanel('escort'));
  act(() => result.current.onSidePaneIsOpenChange(false));
  rerender({ session: makeSession({ sessionId: 'session-b' }), botId: 'bot-a' });
  expect(result.current.openPanel).toBeNull();
  expect(openPanel).not.toHaveBeenCalled();
  act(() => result.current.togglePanel('escort'));
  rerender({ session: makeSession({ sessionId: 'session-b', botId: 'bot-b' }), botId: 'bot-b' });
  expect(result.current.openPanel).toBeNull();
});

it('defers explicit and automatic closes for editor confirmation; cancelled SDK open yields instead of dropping drafts', () => {
  const { options, closePanel, openPanel } = makeOptions();
  const beforeEscortClose = jest.fn<void, [() => void]>();
  const { result } = renderHook(() => useChatHeaderPanels({ ...options, beforeEscortClose }));
  act(() => result.current.togglePanel('escort'));
  act(() => result.current.closePanel());
  expect(result.current.openPanel).toBe('escort');
  act(() => result.current.togglePanel('detail'));
  expect(result.current.openPanel).toBe('escort');
  act(() => result.current.onSidePaneIsOpenChange(true));
  expect(closePanel).toHaveBeenCalledTimes(1);
  expect(result.current.sidePaneOpen).toBe(false);
  expect(result.current.openPanel).toBe('escort');
  act(() => beforeEscortClose.mock.calls[2][0]());
  expect(result.current.openPanel).toBeNull();
  expect(result.current.sidePaneOpen).toBe(true);
  expect(openPanel).toHaveBeenCalledTimes(1);
});

it('保留 dev 展示 flags，隐藏历史、资源和副屏时不恢复被禁用的入口', () => {
  (
    jest.requireMock('@/domain/conversation/featureFlags') as { HISTORY_SEARCH_ENABLED: boolean }
  ).HISTORY_SEARCH_ENABLED = false;
  render(
    <ChatHeaderActions
      favorites={{ favorite: false, disabled: false, onToggle: jest.fn() }}
      openPanel={null}
      onTogglePanel={jest.fn()}
      fileDrawerOpen={false}
      onToggleFileDrawer={jest.fn()}
      sidePaneOpen={false}
      onToggleSidePane={jest.fn()}
      showResourceManager={false}
      showSidePane={false}
    />,
  );
  expect(screen.getAllByRole('button').map((button) => button.getAttribute('aria-label'))).toEqual([
    '收藏当前会话',
    '会话管理',
    '任务护航',
  ]);
  expect(screen.queryByRole('button', { name: '历史消息' })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '资源管理' })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '副屏' })).not.toBeInTheDocument();
});

it('独立公开 demo 路由位于 AppLayout 外，不覆盖真实任务护航入口', () => {
  expect(routes).toContainEqual({ path: '/demo/task-escort', component: '@/pages/Demo/TaskEscort' });
  const appRoutes = routes.flatMap((route) => ('routes' in route ? route.routes ?? [] : []));
  expect(appRoutes).not.toContainEqual(expect.objectContaining({ path: '/demo/task-escort' }));
  expect(appRoutes).toContainEqual({ path: '/evolution-factory/task-escort', component: '@/pages/TaskEscort' });
});

it('护航打开后 Monitor 成功重建副屏即关闭护航，保留 SDK tabs', () => {
  const { options, closePanelForce } = makeOptions();
  const openTab = jest.fn();
  const { result } = renderHook(() =>
    useChatHeaderPanels({
      ...options,
      messages: [
        {
          id: 'demo-panel-message',
          role: 'assistant',
          status: 'history',
          content: `<AixUI type="panel" cardId="demo-card" tab='{"id":"demo-task","title":"演示任务","closable":true}' params="{}"></AixUI>`,
        } as never,
      ],
      panelRef: { current: { ...options.panelRef.current, openTab } as unknown as PanelHandle },
    }),
  );
  act(() => result.current.togglePanel('escort'));
  act(() => result.current.toggleSidePane());
  expect(openTab).toHaveBeenCalledTimes(1);
  expect(openTab).toHaveBeenCalledWith(expect.objectContaining({ id: 'demo-task', type: 'aix-card-panel' }));
  // 互斥以 SDK 的真实开态为准，而不是仅依赖 Monitor 乐观镜像。
  act(() => result.current.onSidePaneIsOpenChange(true));
  expect(result.current.sidePaneOpen).toBe(true);
  expect(result.current.openPanel).toBeNull();
  expect(closePanelForce).not.toHaveBeenCalled();
});

it('SDK 自动展开时对护航、detail、history 统一应用 dev 互斥语义', () => {
  const { options } = makeOptions();
  const { result } = renderHook(() => useChatHeaderPanels(options));
  act(() => result.current.togglePanel('escort'));
  act(() => result.current.onSidePaneIsOpenChange(true));
  expect(result.current.openPanel).toBeNull();
  expect(result.current.sidePaneOpen).toBe(true);
  for (const kind of ['detail', 'history'] as const) {
    act(() => result.current.togglePanel(kind));
    act(() => result.current.onSidePaneIsOpenChange(true));
    expect(result.current.openPanel).toBeNull();
    expect(options.closeFileDrawer).toHaveBeenCalled();
  }
});

it('SDK 容器尚未挂载时打开护航也复位副屏镜像', () => {
  const { options } = makeOptions();
  const { result } = renderHook(() => useChatHeaderPanels({ ...options, panelRef: { current: null } }));
  act(() => result.current.onSidePaneIsOpenChange(true));
  act(() => result.current.togglePanel('escort'));
  expect(result.current.sidePaneOpen).toBe(false);
  expect(result.current.openPanel).toBe('escort');
});

it('护航不展开内联侧栏，详情/历史收起时保留最近内容以完成 dev 过渡', () => {
  const { options } = makeOptions();
  const { result } = renderHook(() => useChatHeaderPanels(options));
  const base = result.current;
  const session = makeSession();
  const { rerender } = render(
    <ConversationHeaderPanels headerPanels={{ ...base, openPanel: 'history' }} session={session} />,
  );
  const sidebar = screen.getByLabelText('历史消息面板');
  expect(sidebar).not.toHaveStyle({ width: '0px' });
  rerender(<ConversationHeaderPanels headerPanels={{ ...base, openPanel: 'escort' }} session={session} />);
  expect(screen.getByLabelText('历史消息面板')).toBe(sidebar);
  expect(sidebar).toHaveStyle({ width: '0px' });
  expect(screen.queryByLabelText('会话详情面板')).not.toBeInTheDocument();
  expect(screen.queryByRole('region', { name: '护航演示面板' })).not.toBeInTheDocument();
  expect(screen.queryByRole('dialog', { name: '任务护航' })).not.toBeInTheDocument();
  rerender(<ConversationHeaderPanels headerPanels={{ ...base, openPanel: 'detail' }} session={session} />);
  expect(screen.getByLabelText('会话详情面板')).not.toHaveStyle({ width: '0px' });
  expect(screen.queryByRole('region', { name: '护航演示面板' })).not.toBeInTheDocument();
});

it('独立宿主支持品牌注入，复用同一入口并保留本地草稿与只读聊天', () => {
  render(<TaskEscortDemoPage brandName="TeamClaw" />);
  expect(screen.getByText('TeamClaw')).toBeInTheDocument();
  expect(screen.getByRole('textbox', { name: '示例消息（只读，不会发送）' })).toHaveAttribute('readonly');
  expect(screen.getByRole('button', { name: '发送已禁用（仅演示）' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: '收藏当前会话' }));
  expect(screen.getByRole('button', { name: '取消收藏当前会话' })).toHaveAttribute('aria-pressed', 'true');
  const trigger = screen.getByRole('button', { name: '任务护航' });
  fireEvent.click(trigger);
  expect(screen.getByRole('region', { name: '护航演示面板' })).toBeInTheDocument();
  expect(document.querySelector('[data-demo="task-escort"]')).toHaveAttribute('data-escort-open', 'true');
  fireEvent.change(screen.getByRole('textbox', { name: '演示草稿' }), { target: { value: '宿主演示草稿' } });
  fireEvent.click(trigger);
  expect(screen.queryByRole('region', { name: '护航演示面板' })).not.toBeInTheDocument();
  fireEvent.click(trigger);
  expect(screen.getByRole('textbox', { name: '演示草稿' })).toHaveValue('宿主演示草稿');
  fireEvent.click(screen.getByRole('button', { name: '资源管理' }));
  expect(trigger).toHaveAttribute('aria-expanded', 'false');
  expect(screen.getByRole('complementary', { name: '会话资源（示例）' })).toBeInTheDocument();
});

it('opens explicit card destinations idempotently, switches workflow/run, and restores the exact card trigger', async () => {
  const user = userEvent.setup();
  const chatUrl = window.location.href;
  render(<StandardConversationStageContainer {...stageProps} />);
  await user.click(screen.getByRole('button', { name: '资源管理' }));
  const first = screen.getByRole('button', { name: '卡片 A 详情' });
  await user.click(first);
  await screen.findByRole('region', { name: '正式工作流工作区' });
  const address = () => new URL(screen.getByLabelText('护航地址').textContent!, window.location.origin);
  expect(address().searchParams.get('view')).toBe('runs');
  expect(address().searchParams.get('workflowId')).toBe('workflow-a');
  expect(address().searchParams.get('runId')).toBe('run-a');
  expect(screen.queryByRole('complementary', { name: '会话资源' })).not.toBeInTheDocument();
  await user.click(first);
  expect(screen.getByRole('dialog', { name: '任务护航' })).toBeInTheDocument();
  expect(mockFormalMount).toHaveBeenCalledTimes(1);
  const second = screen.getByRole('button', { name: '卡片 B 详情' });
  await user.click(second);
  expect(address().searchParams.get('workflowId')).toBe('workflow-b');
  expect(address().searchParams.get('runId')).toBe('run-b');
  await user.keyboard('{Escape}');
  await waitFor(() => expect(screen.queryByRole('dialog', { name: '任务护航' })).not.toBeInTheDocument());
  expect(second).toHaveFocus();
  expect(window.location.href).toBe(chatUrl);
  expect(mockBrowserNavigate).not.toHaveBeenCalled();
});

async function attemptCardNavigationFromDirtyEditor() {
  const user = userEvent.setup();
  render(<StandardConversationStageContainer {...stageProps} />);
  const header = screen.getByRole('button', { name: '任务护航' });
  const card = screen.getByRole('button', { name: '卡片 B 详情' });
  const layout = card.closest('[data-workflow-run-layout]');
  await user.click(header);
  await user.click(await screen.findByRole('button', { name: '打开正式编辑器' }));
  const address = screen.getByLabelText('护航地址');
  const draft = screen.getByLabelText('正式编辑草稿');
  fireEvent.change(draft, { target: { value: 'keep me' } });

  await user.click(card);
  await screen.findByRole('alertdialog');
  expect(layout).toHaveAttribute('data-workflow-run-layout', 'false');
  expect(address).toHaveTextContent('view=editor');
  return { user, header, card, layout, address, draft };
}

it('keeps the draft, header layout and return focus when card navigation is cancelled', async () => {
  const { user, header, layout, address, draft } = await attemptCardNavigationFromDirtyEditor();
  await user.click(screen.getByRole('button', { name: '继续编辑' }));
  expect(draft).toHaveValue('keep me');
  expect(address).toHaveTextContent('view=editor');
  expect(layout).toHaveAttribute('data-workflow-run-layout', 'false');

  // Close the still-dirty editor separately to observe the original return-focus target.
  await user.click(screen.getByRole('button', { name: '关闭任务护航' }));
  await user.click(await screen.findByRole('button', { name: '放弃并导航' }));
  await waitFor(() => expect(screen.queryByRole('dialog', { name: '任务护航' })).not.toBeInTheDocument());
  await waitFor(() => expect(header).toHaveFocus());
});

it('switches to the requested run, card layout and return focus only after confirmation', async () => {
  const { user, card, layout, address } = await attemptCardNavigationFromDirtyEditor();
  await user.click(screen.getByRole('button', { name: '放弃并导航' }));
  expect(address).toHaveTextContent('workflowId=workflow-b');
  expect(address).toHaveTextContent('runId=run-b');
  expect(layout).toHaveAttribute('data-workflow-run-layout', 'true');

  await user.click(screen.getByRole('button', { name: '关闭任务护航' }));
  await waitFor(() => expect(screen.queryByRole('dialog', { name: '任务护航' })).not.toBeInTheDocument());
  await waitFor(() => expect(card).toHaveFocus());
});

it.each(['human', 'bot', 'session'] as const)(
  'isolates card navigation on %s changes and rejects old card callbacks',
  async (boundary) => {
    const user = userEvent.setup();
    const { rerender } = render(<StandardConversationStageContainer {...stageProps} />);
    await user.click(screen.getByRole('button', { name: '卡片 A 详情' }));
    await screen.findByRole('region', { name: '正式工作流工作区' });
    const staleOpen = mockOpenWorkflowRun!;
    const next = {
      ...stageProps,
      ...(boundary === 'human' ? { human: { userId: 'human-b', displayName: 'Human B' } as any } : {}),
      ...(boundary === 'bot' ? { bot: { ...bot, botId: 'bot-b' } } : {}),
      ...(boundary === 'session' ? { session: makeSession({ sessionId: 'session-b' }) } : {}),
    };
    rerender(<StandardConversationStageContainer {...next} />);
    expect(screen.queryByRole('dialog', { name: '任务护航' })).not.toBeInTheDocument();
    act(() => staleOpen({ workflowId: 'old-workflow', runId: 'old-run' }));
    expect(screen.queryByRole('dialog', { name: '任务护航' })).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: '任务护航' }));
    await screen.findByRole('region', { name: '正式工作流工作区' });
    expect(screen.getByLabelText('护航地址')).toHaveTextContent(/^\/evolution-factory\/task-escort$/);
  },
);

it('showPanel is idempotent and deferred editor actions cannot affect a replacement identity', () => {
  const { options } = makeOptions();
  const beforeEscortClose = jest.fn<void, [() => void]>();
  const { result, rerender } = renderHook(
    ({ userId }) => useChatHeaderPanels({ ...options, userId, beforeEscortClose }),
    {
      initialProps: { userId: 'human-a' },
    },
  );
  act(() => result.current.showPanel('escort'));
  act(() => result.current.showPanel('escort'));
  expect(result.current.openPanel).toBe('escort');
  expect(beforeEscortClose).not.toHaveBeenCalled();
  act(() => result.current.showPanel('history'));
  const staleShow = result.current.showPanel;
  rerender({ userId: 'human-b' });
  act(() => beforeEscortClose.mock.calls[0][0]());
  act(() => staleShow('escort'));
  expect(result.current.openPanel).toBeNull();
});
