/** @jest-environment jsdom */
import { DebugChatPanel } from '@/components/BotWorkshop/Editor/DebugChatPanel';
import type { BotDomain } from '@/domain/botWorkshop';
import { TASK_ESCORT_PATH } from '@/domain/taskEscortWorkspace/routes';
import { useBotChat } from '@/pages/Workspace/hooks/useBotChat';
import { mapOverviewDetailedRun } from '@/services/taskEscortParity/overviewMapper';
import { overviewService } from '@/services/taskEscortParity/overviewService';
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
jest.mock('@/components/BotWorkshop/Editor/DebugChatInput', () => ({ DebugChatInput: () => null }));
jest.mock('@/services/workspace/botSessionService', () => ({
  ...jest.requireActual('@/services/workspace/botSessionService'),
  botSessionService: { listSessions: jest.fn() },
}));
jest.mock('@/services/taskEscortParity/overviewService', () => ({
  overviewService: { runDetail: jest.fn(), runSnapshot: jest.fn().mockRejectedValue(new Error('No snapshot')) },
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
const read = jest.mocked(overviewService.runDetail);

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
  read.mockResolvedValue({
    run: mapOverviewDetailedRun({ flow_id: 'run', workflow_id: 'wf', workflow_title: 'Debug workflow', status: 'succeeded' }),
    nodes: [],
  });
});

afterEach(() => jest.restoreAllMocks());

test('history renders one local card and opens the exact run in the real Task Escort drawer', async () => {
  jest.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 1000, 800));
  chat([message('first', `Workflow started\n\n${reference}`, false), message('repeat', reference)]);
  const address = window.location.href;
  const { rerender } = render(<DebugChatPanel bot={bot} authenticatedUserId={humanId} />);
  expect(await screen.findByText('Debug workflow', { exact: false })).toBeVisible();
  expect(screen.getByText('Workflow started')).toBeVisible();
  expect(screen.getAllByRole('region', { name: '工作流运行卡片' })).toHaveLength(1);
  expect(read).toHaveBeenCalledTimes(1);
  expect(read).toHaveBeenCalledWith('wf', 'run', { user_id: humanId }, expect.any(AbortSignal));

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
