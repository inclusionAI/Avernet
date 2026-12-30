/** @jest-environment jsdom */
import { DebugChatPanel } from '@/components/BotWorkshop/Editor/DebugChatPanel';
import type { BotDomain } from '@/domain/botWorkshop';
import { TASK_ESCORT_PATH } from '@/domain/taskEscortWorkspace/routes';
import { DetailDebugChat } from '@/pages/BotWorkshop/Detail/DetailDebugChat';
import { useBotChat } from '@/pages/Workspace/hooks/useBotChat';
import { overviewController } from '@/services/backendApi/harnessFlow/overviewController';
import { botSessionService } from '@/services/workspace/botSessionService';
import { useSpaceContextStore } from '@/stores/spaceContextStore';
import type { ChatMessage } from '@tc-chat/core';
import '@testing-library/jest-dom';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';

jest.mock('@umijs/max', () => ({ history: { push: jest.fn(), replace: jest.fn() } }));
jest.mock('@/pages/Workspace/hooks/useBotChat');
jest.mock('@/pages/Workspace/hooks/useBotModels', () => ({
  useBotModels: () => ({ models: [], activeModelId: null, isLoadingModels: false, selectModel: jest.fn() }),
}));
jest.mock('@/components/BotWorkshop/Editor/DebugChatInput', () => ({
  DebugChatInput: () => <input aria-label="调试输入" />,
}));
jest.mock('@/services/workspace/botSessionService', () => ({
  ...jest.requireActual('@/services/workspace/botSessionService'),
  botSessionService: { listSessions: jest.fn() },
}));
jest.mock('@/services/backendApi/harnessFlow/overviewController', () => ({
  overviewController: {
    run: jest.fn(),
    nodes: jest.fn(),
    runSnapshot: jest.fn().mockRejectedValue(new Error('No snapshot')),
  },
}));
// Umi's CJS Jest transform does not rewrite import(); preserve the real Suspense timing.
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
// Probe the canonical page's route without mounting its data-heavy content.
jest.mock('@/pages/TaskEscort', () => ({
  __esModule: true,
  default: function TaskEscortPage() {
    const { useTaskEscortLocation } = jest.requireActual('@/contexts/TaskEscortNavigationContext');
    const location = useTaskEscortLocation();
    return <output aria-label="运行路由">{location.pathname + location.search}</output>;
  },
}));

const bot = { id: 'debug-bot', name: 'Debug Bot', ownerId: '842', lifecycle: 'running' } as BotDomain;
const humanId = '917';
const reference = '<AixUI component="workflow.WorkflowRunCard">{"schemaVersion":1,"kind":"workflow-run","workflowId":"wf","flowId":"run"}</AixUI>';
const message = (id: string, content: string, hasBlocks = true): ChatMessage => ({
  id, role: 'assistant', content, ...(hasBlocks ? { blocks: [{ type: 'text', content }] } : {}),
} as ChatMessage);
const { run: read, nodes, runSnapshot } = jest.mocked(overviewController);
const run = { flow_id: 'run', workflow_id: 'wf', workflow_title: 'Debug workflow', status: 'succeeded' };
const originalMatchMedia = window.matchMedia;

function chat(messages: ChatMessage[], historyReady = true, isRequesting = false) {
  jest.mocked(useBotChat).mockReturnValue({
    chat: { messages, isRequesting }, historyReady, connectionStatus: 'connected',
  } as unknown as ReturnType<typeof useBotChat>);
}

beforeEach(() => {
  jest.clearAllMocks();
  useSpaceContextStore.getState().reset();
  jest.mocked(botSessionService.listSessions).mockResolvedValue({
    ok: true, data: [{ sessionId: 'session', botId: bot.id, title: 'History', messageCount: 2, gmtCreate: '', gmtModified: '' }],
  });
  read.mockResolvedValue({ run, nodes: [] });
  nodes.mockResolvedValue([]);
});

afterEach(() => {
  window.matchMedia = originalMatchMedia;
  jest.useRealTimers();
  jest.restoreAllMocks();
});

test('detail chat only reads history cards at lg or in fullscreen, without restarting the session', async () => {
  jest.useFakeTimers();
  const lg = Object.assign(new EventTarget(), { matches: false });
  window.matchMedia = jest.fn().mockReturnValue(lg);
  const resize = (matches: boolean) => act(() => {
    lg.matches = matches;
    lg.dispatchEvent(Object.assign(new Event('change'), { matches }));
  });
  chat([message('history', `Workflow started\n\n${reference}`), message('repeat', reference)]);
  const props = { bot, authenticatedUserId: humanId };
  const { rerender } = render(<DetailDebugChat {...props} />);
  await screen.findByText('Workflow started');
  const input = screen.getByLabelText('调试输入');
  fireEvent.change(input, { target: { value: 'unsent draft' } });
  expect(read).not.toHaveBeenCalled();
  expect(nodes).not.toHaveBeenCalled();
  expect(runSnapshot).not.toHaveBeenCalled();
  expect(screen.getByLabelText('工作流运行卡片')).not.toBeVisible();
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  expect(window.matchMedia).toHaveBeenCalledWith('(min-width: 64rem)');

  // Hiding an active run must cancel its pending snapshot and the next poll.
  read.mockResolvedValueOnce({ run: { ...run, status: 'running' }, nodes: [] });
  runSnapshot.mockImplementationOnce((_id, signal) => new Promise((resolve) => {
    signal.addEventListener('abort', () => resolve({ nodes: [] }));
  }));
  resize(true);
  await screen.findByText('Debug workflow');
  expect(screen.getAllByLabelText('工作流运行卡片')).toHaveLength(1);
  expect(runSnapshot).toHaveBeenCalledTimes(1);
  const snapshotSignal = runSnapshot.mock.calls[0][1];
  expect(snapshotSignal.aborted).toBe(false);

  resize(false);
  expect(snapshotSignal.aborted).toBe(true);
  expect(screen.getByLabelText('工作流运行卡片')).not.toBeVisible();
  expect(screen.queryByText('Debug workflow')).not.toBeInTheDocument();
  act(() => jest.advanceTimersByTime(10_000));
  expect(read).toHaveBeenCalledTimes(1);
  expect(nodes).toHaveBeenCalledTimes(1);
  expect(runSnapshot).toHaveBeenCalledTimes(1);

  // Leave the node read in flight while exiting fullscreen on the narrow viewport.
  nodes.mockImplementationOnce((_id, _params, signal) => new Promise((resolve) => {
    signal?.addEventListener('abort', () => resolve([]));
  }));
  rerender(<DetailDebugChat {...props} fullscreen />);
  await waitFor(() => expect(nodes).toHaveBeenCalledTimes(2));
  const detailSignal = nodes.mock.calls[1][2];
  expect(detailSignal?.aborted).toBe(false);
  rerender(<DetailDebugChat {...props} />);
  expect(detailSignal?.aborted).toBe(true);
  expect(screen.getByLabelText('工作流运行卡片')).not.toBeVisible();
  expect(screen.queryByText('Debug workflow')).not.toBeInTheDocument();

  resize(true);
  await screen.findByText('Debug workflow');
  expect(read).toHaveBeenCalledTimes(3);
  expect(nodes).toHaveBeenCalledTimes(3);
  expect(runSnapshot).toHaveBeenCalledTimes(2);
  expect(botSessionService.listSessions).toHaveBeenCalledTimes(1);
  expect(screen.getByLabelText('调试输入')).toHaveValue('unsent draft');
  expect(screen.getByText('Workflow started')).toBeInTheDocument();
});

test('history renders one local card and opens the exact run in the real Task Escort drawer', async () => {
  jest.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 1000, 800));
  chat([message('first', `Workflow started\n\n${reference}`, false), message('repeat', reference)]);
  const address = window.location.href;
  const { rerender } = render(<DebugChatPanel bot={bot} authenticatedUserId={humanId} />);
  expect(await screen.findByText('Debug workflow', { exact: false })).toBeVisible();
  expect(screen.getByText('Workflow started')).toBeVisible();
  expect(screen.getAllByRole('region', { name: '工作流运行卡片' })).toHaveLength(1);
  expect(read).toHaveBeenCalledTimes(1);
  expect(read).toHaveBeenCalledWith('run', { user_id: humanId }, expect.any(AbortSignal));

  const details = screen.getByRole('button', { name: '查看详情' });
  expect(details).toBeDisabled(); // Avoid spending the first click on the unresolved space scope.
  act(() => useSpaceContextStore.setState({ currentSpaceId: 42, initialized: true }));
  details.focus();
  fireEvent.click(details);
  const route = await screen.findByLabelText('运行路由');
  const target = new URL(route.textContent ?? '', address);
  expect(target.pathname).toBe(TASK_ESCORT_PATH);
  expect(Object.fromEntries(target.searchParams)).toEqual({ tab: 'overview', view: 'runs', workflowId: 'wf', runId: 'run' });
  expect(window.location.href).toBe(address);
  expect(document.querySelector('[data-task-escort-reservation]')).toBeInTheDocument();

  // Narrowing the pane must not destroy the drawer's return-focus target.
  rerender(<DebugChatPanel bot={bot} authenticatedUserId={humanId} workflowRunCardsVisible={false} />);
  rerender(<DebugChatPanel bot={bot} authenticatedUserId={humanId} />);
  await screen.findByText('Debug workflow');
  fireEvent.click(screen.getByRole('button', { name: '关闭任务护航' }));
  await waitFor(() => expect(screen.queryByRole('dialog', { name: '任务护航' })).not.toBeInTheDocument());
  await waitFor(() => expect(details).toHaveFocus());
  fireEvent.click(details);
  expect(screen.getByRole('dialog', { name: '任务护航' })).toBeInTheDocument();
  // Stale history can still be present for the first render of a different chat caller.
  const readsBeforeSwitch = read.mock.calls.length;
  chat([message('first', reference)], false);
  await act(async () => {
    rerender(<DebugChatPanel bot={bot} authenticatedUserId="918" />);
  });
  expect(screen.queryByRole('dialog', { name: '任务护航' })).not.toBeInTheDocument();
  expect(read).toHaveBeenCalledTimes(readsBeforeSwitch);
});

test('retrying space initialization keeps the exact run open but switching established spaces closes it', async () => {
  useSpaceContextStore.setState({ error: 'Space initialization failed' });
  chat([message('first', reference)]);
  render(<DebugChatPanel bot={bot} authenticatedUserId={humanId} />);
  await screen.findByText('Debug workflow', { exact: false });
  fireEvent.click(screen.getByRole('button', { name: '查看详情' }));
  const route = await screen.findByLabelText('运行路由');
  expect(route).toHaveTextContent('workflowId=wf&runId=run');
  await act(async () => {
    useSpaceContextStore.setState({ error: undefined, currentSpaceId: 42, initialized: true });
  });
  expect(screen.getByLabelText('运行路由')).toBe(route);
  await act(async () => useSpaceContextStore.setState({ currentSpaceId: 43 }));
  expect(screen.queryByRole('dialog', { name: '任务护航' })).not.toBeInTheDocument();
});

test('an incomplete or rejected reserved tag does not invoke the SDK card loader; legacy cards still render', async () => {
  const sdk = jest.requireActual('@tc-chat/ui/es/MarkdownRender/plugins/components/AixUiComponent');
  const mount = jest.spyOn(sdk, 'AixUiComponent').mockImplementation(() => <div>Legacy card</div>);
  try {
    const partial = reference.replace('</AixUI>', '');
    const legacy = '<AixUI component="legacy.Result">{}</AixUI>';
    const unsupported = reference.replace('"schemaVersion":1', '"schemaVersion":2');
    const alias = reference.replace('component=', 'data-component=');
    const normalizedAlias = alias.replace('workflow.WorkflowRunCard', 'workflow&#46;WorkflowRunCard');
    chat([
      message('legacy', legacy),
      message('unsupported', unsupported),
      message('alias', alias),
      message('normalized', normalizedAlias),
      message('stream', partial),
    ], true, true);
    const { rerender } = render(<DebugChatPanel bot={bot} authenticatedUserId={humanId} />);
    await screen.findByText('Legacy card');
    await waitFor(() => expect(screen.getByText(/"schemaVersion":2/)).toBeInTheDocument());
    expect(screen.queryByRole('region', { name: '工作流运行卡片' })).not.toBeInTheDocument();
    expect(read).not.toHaveBeenCalled();

    chat([message('stream', reference)], true, true);
    rerender(<DebugChatPanel bot={bot} authenticatedUserId={humanId} />);
    await screen.findByText('Debug workflow', { exact: false });
    expect(read).toHaveBeenCalledTimes(1);
    const componentNames = mount.mock.calls.map(([props]) =>
      props && typeof props === 'object' && 'data-component' in props ? props['data-component'] : undefined,
    );
    expect(componentNames).toEqual(['legacy.Result']);
  } finally {
    mount.mockRestore();
  }
});
