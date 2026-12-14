/** @jest-environment jsdom */
import { DebugChatPanel } from '@/components/BotWorkshop/Editor/DebugChatPanel';
import type { BotDomain } from '@/domain/botWorkshop';
import { TASK_ESCORT_PATH } from '@/domain/taskEscortWorkspace/routes';
import { useBotChat } from '@/pages/Workspace/hooks/useBotChat';
import { mapOverviewDetailedRun } from '@/services/taskEscortParity/overviewMapper';
import { overviewService } from '@/services/taskEscortParity/overviewService';
import { botSessionService, type BotChatSessionView } from '@/services/workspace/botSessionService';
import { useSpaceContextStore } from '@/stores/spaceContextStore';
import type { ChatMessage } from '@tc-chat/core';
import '@testing-library/jest-dom';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { History } from 'history';
import type { ComponentProps } from 'react';

const mockFormalMount = jest.fn<void, [History, () => void]>();
const mockFormalUnmount = jest.fn();
const mockBrowserNavigate = jest.fn();

jest.mock('@umijs/max', () => ({
  history: {
    push: (...args: unknown[]) => mockBrowserNavigate(...args),
    replace: (...args: unknown[]) => mockBrowserNavigate(...args),
  },
}));
jest.mock('@/pages/Workspace/hooks/useBotChat');
jest.mock('@/pages/Workspace/hooks/useBotModels', () => ({
  useBotModels: () => ({ models: [], activeModelId: null, isLoadingModels: false, selectModel: jest.fn() }),
}));
jest.mock('@/components/BotWorkshop/Editor/DebugChatInput', () => ({ DebugChatInput: () => null }));
jest.mock('@/services/workspace/botSessionService', () => ({
  ...jest.requireActual('@/services/workspace/botSessionService'),
  botSessionService: { listSessions: jest.fn() },
}));
jest.mock('@/services/taskEscortParity/overviewService', () => ({
  overviewService: { runDetail: jest.fn(), runSnapshot: jest.fn().mockRejectedValue(new Error('No snapshot')) },
}));
// Match the other entry suites: retain real lazy/Suspense without native import() in Umi's CJS Jest transform.
jest.mock('react', () => {
  const actual = jest.requireActual('react') as typeof import('react');
  return {
    ...actual,
    lazy: (load: () => Promise<unknown>) => actual.lazy(() => {
      expect(load.toString()).toContain('@/pages/TaskEscort');
      return Promise.resolve(require('@/pages/TaskEscort'));
    }),
  };
});
// Only replace the data-heavy page. The host, card, panel, history and editor leave guard are real.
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
      const editing = new URLSearchParams(location.search).get('view') === 'editor';
      const navigation = useEditorAuthoringNavigation(editing && Boolean(draft));
      React.useEffect(() => {
        mockFormalMount(history, navigation.discardAndLeave);
        return () => mockFormalUnmount();
      }, [history, navigation.discardAndLeave]);
      return (
        <section aria-label="正式工作流工作区">
          {editing && (
            <input aria-label="正式编辑草稿" value={draft} onChange={(event) => setDraft(event.target.value)} />
          )}
          <ConfirmDialog
            title="放弃未保存更改？"
            description="离开前确认草稿处理方式。"
            open={Boolean(navigation.leave)}
            onConfirm={navigation.discardAndLeave}
            onCancel={navigation.cancelLeave}
            confirmText="放弃并导航"
            cancelText="继续编辑"
          />
          <output aria-label="护航地址">{location.pathname + location.search + location.hash}</output>
          <button
            type="button"
            onClick={() => history.push('/evolution-factory/task-escort?view=editor&workflowId=workflow-real#node')}
          >
            打开正式编辑器
          </button>
        </section>
      );
    },
  };
});

const bot = {
  id: 'debug-bot', name: 'Debug Bot', ownerId: '842', lifecycle: 'running', serviceMode: 'service',
} as BotDomain;
const initialProps: ComponentProps<typeof DebugChatPanel> = {
  bot, authenticatedUserId: '917', runtimeStage: 'draft',
};
const session: BotChatSessionView = {
  sessionId: 'debug-session', botId: bot.id, title: 'History', messageCount: 1, gmtCreate: '', gmtModified: '',
};
const messages = [{
  id: 'receipt', role: 'assistant',
  content: '<AixUI component="workflow.WorkflowRunCard">{"schemaVersion":1,"kind":"workflow-run","workflowId":"wf","flowId":"run"}</AixUI>',
}] as ChatMessage[];
const sessions = jest.mocked(botSessionService.listSessions);
const closeActions = ['X', 'Escape', 'toggle'] as const;
type CloseAction = (typeof closeActions)[number];
type User = ReturnType<typeof userEvent.setup>;

beforeEach(() => {
  jest.clearAllMocks();
  useSpaceContextStore.getState().reset();
  useSpaceContextStore.setState({ currentSpaceId: 42, initialized: true });
  sessions.mockResolvedValue({ ok: true, data: [session] });
  jest.mocked(useBotChat).mockReturnValue({
    chat: { messages, isRequesting: false }, historyReady: true, connectionStatus: 'connected',
  } as unknown as ReturnType<typeof useBotChat>);
  jest.mocked(overviewService.runDetail).mockResolvedValue({
    run: mapOverviewDetailedRun({ flow_id: 'run', workflow_id: 'wf', workflow_title: 'Debug workflow', status: 'succeeded' }),
    nodes: [],
  });
  jest.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 1000, 800));
  window.history.replaceState(
    {}, '', '/bots/debug-bot/edit?session=debug-session&view=editor&workflowId=untrusted#bot-config',
  );
});

afterEach(() => jest.restoreAllMocks());

function shield() {
  return screen.getByRole('button', { name: '任务护航' });
}

async function readyCard() {
  await screen.findByText('Debug workflow', { exact: false });
  return screen.getByRole('button', { name: '查看详情' });
}

async function openFromHeader(user: User) {
  await user.click(shield());
  await screen.findByRole('region', { name: '正式工作流工作区' });
}

function expectSinglePanel() {
  expect(screen.getAllByRole('dialog', { name: '任务护航' })).toHaveLength(1);
  expect(document.querySelectorAll('[id="task-escort-panel"]')).toHaveLength(1);
  expect(screen.getAllByRole('region', { name: '正式工作流工作区' })).toHaveLength(1);
  expect(mockFormalMount.mock.calls.length - mockFormalUnmount.mock.calls.length).toBe(1);
  expect(shield()).toHaveAttribute('aria-expanded', 'true');
  expect(shield()).toHaveAttribute('aria-pressed', 'true');
}

function expectDashboard() {
  expect(screen.getByLabelText('护航地址')).toHaveTextContent(/^\/evolution-factory\/task-escort$/);
}

function expectExactRun() {
  const target = new URL(screen.getByLabelText('护航地址').textContent ?? '', window.location.href);
  expect(target.pathname).toBe(TASK_ESCORT_PATH);
  expect(Object.fromEntries(target.searchParams)).toEqual({
    tab: 'overview', view: 'runs', workflowId: 'wf', runId: 'run',
  });
  expect(target.hash).toBe('');
}

async function editDraft(user: User, draft = '未保存草稿') {
  await user.click(screen.getByRole('button', { name: '打开正式编辑器' }));
  fireEvent.change(screen.getByRole('textbox', { name: '正式编辑草稿' }), { target: { value: draft } });
}

async function requestClose(user: User, action: CloseAction) {
  if (action === 'Escape') {
    act(() => screen.getByRole('button', { name: '关闭任务护航' }).focus());
    await user.keyboard('{Escape}');
  } else {
    await user.click(screen.getByRole('button', { name: action === 'X' ? '关闭任务护航' : '任务护航' }));
  }
}

async function expectClosed() {
  await waitFor(() => expect(screen.queryByRole('dialog', { name: '任务护航' })).not.toBeInTheDocument());
  expect(shield()).toHaveAttribute('aria-expanded', 'false');
  expect(shield()).toHaveAttribute('aria-pressed', 'false');
  expect(document.querySelector('[data-task-escort-reservation]')).not.toBeInTheDocument();
}

it('opens the isolated dashboard without a debug session and retains same-scope navigation and expansion', async () => {
  sessions.mockResolvedValue({ ok: true, data: [] });
  const user = userEvent.setup();
  const editorUrl = window.location.href;
  const { rerender } = render(<DebugChatPanel {...initialProps} />);
  await screen.findByText('暂无调试会话');
  expect(mockFormalMount).not.toHaveBeenCalled();
  expect(shield()).toHaveAttribute('aria-controls', 'task-escort-panel');

  await openFromHeader(user);
  expectDashboard();
  expectSinglePanel();
  const drawer = screen.getByRole('dialog', { name: '任务护航' });
  expect(drawer).not.toHaveAttribute('aria-modal', 'true');
  expect(screen.getByRole('button', { name: '关闭任务护航' })).toHaveFocus();
  await editDraft(user);
  await user.click(screen.getByRole('button', { name: '展开抽屉' }));
  expect(drawer).toHaveAttribute('data-expanded', 'true');
  await user.click(screen.getByRole('button', { name: '还原抽屉' }));
  expect(drawer).toHaveAttribute('data-expanded', 'false');
  rerender(<DebugChatPanel {...initialProps} bot={{ ...bot, name: 'Renamed Bot' }} />);
  expect(screen.getByText('当前 Bot · Renamed Bot')).toBeInTheDocument();
  expect(screen.getByRole('textbox', { name: '正式编辑草稿' })).toHaveValue('未保存草稿');
  expect(screen.getByLabelText('护航地址')).toHaveTextContent('?view=editor&workflowId=workflow-real#node');
  expect(mockFormalMount).toHaveBeenCalledTimes(1);
  expect(mockFormalUnmount).not.toHaveBeenCalled();
  expect(window.location.href).toBe(editorUrl);
  expect(mockBrowserNavigate).not.toHaveBeenCalled();
});

it('card → shield toggles the existing run drawer closed, then header reopens only the dashboard', async () => {
  const user = userEvent.setup();
  const editorUrl = window.location.href;
  render(<DebugChatPanel {...initialProps} />);
  const details = await readyCard();
  await user.click(details);
  await screen.findByLabelText('护航地址');
  expectExactRun();
  expectSinglePanel();
  expect(document.querySelectorAll('[data-task-escort-reservation]')).toHaveLength(1);

  await user.click(shield());
  await expectClosed();
  await waitFor(() => expect(details).toHaveFocus());
  expect(mockFormalMount).toHaveBeenCalledTimes(1);
  expect(mockFormalUnmount).toHaveBeenCalledTimes(1);

  // Deliberately do not focus the shield first: pointer focus is not consistent across browsers.
  fireEvent.click(shield());
  await screen.findByLabelText('护航地址');
  expectDashboard();
  expectSinglePanel();
  await requestClose(user, 'X');
  await expectClosed();
  await waitFor(() => expect(shield()).toHaveFocus());
  expect(window.location.href).toBe(editorUrl);
  expect(mockBrowserNavigate).not.toHaveBeenCalled();
});

it('shield → card keeps one mounted panel/history, preserves reserved layout and returns focus to the card', async () => {
  const user = userEvent.setup();
  const editorUrl = window.location.href;
  render(<DebugChatPanel {...initialProps} />);
  const details = await readyCard();
  await openFromHeader(user);
  expectDashboard();
  const content = screen.getByRole('region', { name: '正式工作流工作区' });
  const history = mockFormalMount.mock.calls[0][0];

  await user.click(details);
  expectExactRun();
  expectSinglePanel();
  expect(screen.getByRole('region', { name: '正式工作流工作区' })).toBe(content);
  expect(mockFormalMount).toHaveBeenCalledTimes(1);
  expect(history.createHref(history.location)).toBe(screen.getByLabelText('护航地址').textContent);
  expect(document.querySelectorAll('[data-task-escort-reservation]')).toHaveLength(1);
  await user.click(details);
  expectSinglePanel();
  expect(mockFormalMount).toHaveBeenCalledTimes(1);
  expect(mockFormalUnmount).not.toHaveBeenCalled();

  await requestClose(user, 'X');
  await expectClosed();
  await waitFor(() => expect(details).toHaveFocus());
  expect(window.location.href).toBe(editorUrl);
  expect(mockBrowserNavigate).not.toHaveBeenCalled();
});

it('guards shield-editor → card navigation: cancel keeps the draft and discard alone commits the exact run', async () => {
  const user = userEvent.setup();
  const editorUrl = window.location.href;
  render(<DebugChatPanel {...initialProps} />);
  const details = await readyCard();
  await openFromHeader(user);
  await editDraft(user);
  const content = screen.getByRole('region', { name: '正式工作流工作区' });

  await user.click(details);
  expect(await screen.findByRole('alertdialog', { name: '放弃未保存更改？' })).toBeInTheDocument();
  expect(document.querySelectorAll('[id="task-escort-panel"]')).toHaveLength(1);
  expect(mockFormalMount).toHaveBeenCalledTimes(1);
  expect(mockFormalUnmount).not.toHaveBeenCalled();
  await user.click(screen.getByRole('button', { name: '继续编辑' }));
  expectSinglePanel();
  expect(screen.getByRole('textbox', { name: '正式编辑草稿' })).toHaveValue('未保存草稿');
  expect(screen.getByLabelText('护航地址')).toHaveTextContent('?view=editor&workflowId=workflow-real#node');

  await user.click(details);
  await user.click(await screen.findByRole('button', { name: '放弃并导航' }));
  expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
  expectExactRun();
  expectSinglePanel();
  expect(screen.getByRole('region', { name: '正式工作流工作区' })).toBe(content);
  expect(mockFormalMount).toHaveBeenCalledTimes(1);
  expect(mockFormalUnmount).not.toHaveBeenCalled();
  await requestClose(user, 'X');
  await expectClosed();
  await waitFor(() => expect(details).toHaveFocus());
  expect(window.location.href).toBe(editorUrl);
  expect(mockBrowserNavigate).not.toHaveBeenCalled();
});

it.each(closeActions)('guards %s after card entry: cancel retains the shared editor, discard closes and restores card focus', async (action) => {
  const user = userEvent.setup();
  render(<DebugChatPanel {...initialProps} />);
  const details = await readyCard();
  await user.click(details);
  await screen.findByLabelText('护航地址');
  await editDraft(user);

  await requestClose(user, action);
  expect(await screen.findByRole('alertdialog', { name: '放弃未保存更改？' })).toBeInTheDocument();
  expect(mockFormalUnmount).not.toHaveBeenCalled();
  await user.click(screen.getByRole('button', { name: '继续编辑' }));
  expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
  expectSinglePanel();
  expect(screen.getByRole('textbox', { name: '正式编辑草稿' })).toHaveValue('未保存草稿');
  expect(screen.getByLabelText('护航地址')).toHaveTextContent('?view=editor&workflowId=workflow-real#node');

  await requestClose(user, action);
  await user.click(await screen.findByRole('button', { name: '放弃并导航' }));
  await expectClosed();
  await waitFor(() => expect(details).toHaveFocus());
  expect(mockFormalUnmount).toHaveBeenCalledTimes(1);
  await openFromHeader(user);
  expectDashboard();
  expectSinglePanel();
});

it.each(['viewer', 'bot', 'caller owner', 'engine owner', 'stage', 'session', 'space'] as const)(
  'resets both entries on %s change, rejects stale discard and never revives the previous scope', async (change) => {
    const user = userEvent.setup();
    const editorUrl = window.location.href;
    const { rerender } = render(<DebugChatPanel {...initialProps} />);
    await readyCard();
    await openFromHeader(user);
    await editDraft(user, '旧上下文草稿');
    await user.click(screen.getByRole('button', { name: '展开抽屉' }));
    // A refresh may resolve after confirmation opens; do not click through a modal to change sessions.
    let resolveSessions!: (result: Awaited<ReturnType<typeof botSessionService.listSessions>>) => void;
    if (change === 'session') {
      sessions.mockReturnValueOnce(new Promise((resolve) => { resolveSessions = resolve; }));
      await user.click(screen.getByRole('button', { name: '刷新调试会话' }));
    }
    await requestClose(user, 'toggle');
    await screen.findByRole('alertdialog');
    const [oldHistory, staleDiscardAndLeave] = mockFormalMount.mock.calls[0];

    if (change === 'session') {
      await act(async () => resolveSessions({ ok: true, data: [{ ...session, sessionId: 'session-b' }] }));
    } else if (change === 'space') {
      await act(async () => useSpaceContextStore.setState({ currentSpaceId: 43 }));
    } else {
      await act(async () => rerender(<DebugChatPanel
        {...initialProps}
        bot={{
          ...bot,
          id: change === 'bot' ? 'other-bot' : bot.id,
          ownerId: change === 'engine owner' ? 'other-engine-owner' : bot.ownerId,
        }}
        authenticatedUserId={change === 'viewer' ? '918' : initialProps.authenticatedUserId}
        ownerId={change === 'caller owner' ? 'other-caller-owner' : undefined}
        runtimeStage={change === 'stage' ? 'verify' : 'draft'}
      />));
    }
    await expectClosed();
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    expect(mockFormalUnmount).toHaveBeenCalledTimes(1);

    await openFromHeader(user);
    expectDashboard();
    expectSinglePanel();
    expect(screen.getByRole('dialog', { name: '任务护航' })).toHaveAttribute('data-expanded', 'false');
    expect(mockFormalMount.mock.calls[1][0]).not.toBe(oldHistory);
    await editDraft(user, '新上下文草稿');
    act(() => staleDiscardAndLeave());
    expectSinglePanel();
    expect(screen.getByRole('textbox', { name: '正式编辑草稿' })).toHaveValue('新上下文草稿');
    expect(screen.getByLabelText('护航地址')).toHaveTextContent('?view=editor&workflowId=workflow-real#node');
    expect(mockFormalUnmount).toHaveBeenCalledTimes(1);

    if (change === 'session') {
      sessions.mockResolvedValueOnce({ ok: true, data: [session] });
      await user.click(screen.getByRole('button', { name: '刷新调试会话' }));
    } else if (change === 'space') {
      await act(async () => useSpaceContextStore.setState({ currentSpaceId: 42 }));
    } else {
      await act(async () => rerender(<DebugChatPanel {...initialProps} />));
    }
    await expectClosed();
    await openFromHeader(user);
    expectDashboard();
    expectSinglePanel();
    expect(mockFormalMount.mock.calls[2][0]).not.toBe(oldHistory);
    expect(window.location.href).toBe(editorUrl);
    expect(mockBrowserNavigate).not.toHaveBeenCalled();
  },
);
