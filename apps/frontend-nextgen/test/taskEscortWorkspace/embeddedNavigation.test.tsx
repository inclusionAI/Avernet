/** @jest-environment jsdom */
import {
  TaskEscortNavigationProvider,
  useTaskEscortHistory,
  useTaskEscortLocation,
} from '@/contexts/TaskEscortNavigationContext';
import { TASK_ESCORT_PATH } from '@/domain/taskEscortWorkspace/routes';
import { useEditorAuthoringNavigation } from '@/hooks/taskEscortParity/useEditorAuthoringNavigation';
import { useTaskEscortWorkspaceContext } from '@/hooks/taskEscortParity/useTaskEscortWorkspaceContext';
import { useTaskEscortWorkspaceEditorNavigation } from '@/hooks/taskEscortWorkspace/useTaskEscortWorkspaceEditorNavigation';
import { useTaskEscortWorkspace } from '@/hooks/useTaskEscortWorkspace';
import { readTaskEscortWorkflows } from '@/services/taskEscortParity/workspaceService';
import { act, renderHook, waitFor } from '@testing-library/react';
import { history as globalHistory } from '@umijs/max';
import type { History } from 'history';
import { createMemoryHistory } from 'history';
import type { ReactNode } from 'react';

// Deliberately no Umi useLocation: all TaskEscort consumers must use the selected history.
jest.mock('@umijs/max', () => ({ history: jest.requireActual('history').createMemoryHistory() }));
jest.mock('@/services/taskEscortParity/workspaceService', () => ({ readTaskEscortWorkflows: jest.fn() }));
jest.mock('@/services/taskEscort/taskEscortService', () => ({
  taskEscortService: { listWorkflows: jest.fn(), listFlowRuns: jest.fn(), getFlowRun: jest.fn() },
}));
jest.mock('sonner', () => ({ toast: Object.assign(jest.fn(), { success: jest.fn(), error: jest.fn() }) }));

type EditorNavigation =
  | ReturnType<typeof useEditorAuthoringNavigation>
  | ReturnType<typeof useTaskEscortWorkspaceEditorNavigation>;

const read = jest.mocked(readTaskEscortWorkflows);
const scope = { key: 'user:97', spaceId: '97', ready: true, userId: 'user' };
const rows = [
  { id: 'a', title: 'Workflow A', runCount: 1, lastStatus: 'succeeded', ownerId: 'user' },
  { id: 'b', title: 'Workflow B', runCount: null, lastStatus: null, ownerId: null },
];

function embedded(history: History) {
  return ({ children }: { children: ReactNode }) => (
    <TaskEscortNavigationProvider history={history}>{children}</TaskEscortNavigationProvider>
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  globalHistory.replace('/chat/session-a?botId=bot-a&view=messages#message-7');
  read.mockResolvedValue(rows);
});

it('subscribes only to the selected memory history and releases the subscription on unmount', () => {
  const memory = createMemoryHistory({ initialEntries: [`${TASK_ESCORT_PATH}?view=runs#run`] });
  const chatLocation = globalHistory.location;
  const globalListen = jest.spyOn(globalHistory, 'listen');
  const notify = jest.fn();
  let unsubscribe: jest.Mock | undefined;
  const listen = memory.listen;
  const memoryListen = jest.spyOn(memory, 'listen').mockImplementation((listener) => {
    const stop = listen(listener);
    unsubscribe = jest.fn(stop);
    return unsubscribe;
  });
  const { result, unmount } = renderHook(
    () => {
      notify();
      return { history: useTaskEscortHistory(), location: useTaskEscortLocation() };
    },
    { wrapper: embedded(memory) },
  );
  expect(result.current.history).toBe(memory);
  expect(result.current.location).toBe(memory.location);
  expect(memoryListen).toHaveBeenCalledTimes(1);
  expect(globalListen).not.toHaveBeenCalled();
  act(() => memory.push(`${TASK_ESCORT_PATH}?view=issues#issue`));
  expect(result.current.location.search).toBe('?view=issues');
  expect(result.current.location.hash).toBe('#issue');
  expect(globalHistory.location).toBe(chatLocation);
  const renders = notify.mock.calls.length;
  act(() => globalHistory.replace('/chat/session-b?botId=bot-b#message-9'));
  expect(notify).toHaveBeenCalledTimes(renders);
  expect(result.current.location).toBe(memory.location);
  unmount();
  expect(unsubscribe).toHaveBeenCalledTimes(1);
  globalListen.mockRestore();
  memoryListen.mockRestore();
});

it('resubscribes when the provider history changes without retaining the old location', () => {
  const first = createMemoryHistory({ initialEntries: [`${TASK_ESCORT_PATH}?view=runs`] });
  const second = createMemoryHistory({ initialEntries: [`${TASK_ESCORT_PATH}?view=settings`] });
  const chatLocation = globalHistory.location;
  let selected: History = first;
  const wrapper = ({ children }: { children: ReactNode }) => (
    <TaskEscortNavigationProvider history={selected}>{children}</TaskEscortNavigationProvider>
  );
  const { result, rerender } = renderHook(() => useTaskEscortLocation(), { wrapper });
  expect(result.current).toBe(first.location);
  selected = second;
  rerender();
  expect(result.current).toBe(second.location);
  act(() => first.push(`${TASK_ESCORT_PATH}?view=editor`));
  expect(result.current).toBe(second.location);
  act(() => second.replace(`${TASK_ESCORT_PATH}?view=experiences`));
  expect(result.current.search).toBe('?view=experiences');
  expect(globalHistory.location).toBe(chatLocation);
});

it('defaults to live Umi history without requiring a provider', () => {
  globalHistory.replace(`${TASK_ESCORT_PATH}?view=runs&workflowId=a#run`);
  const { result } = renderHook(() => ({ history: useTaskEscortHistory(), location: useTaskEscortLocation() }));
  expect(result.current.history).toBe(globalHistory);
  act(() => globalHistory.push(`${TASK_ESCORT_PATH}?view=editor&workflowId=b#node`));
  expect(result.current.location).toBe(globalHistory.location);
  expect(result.current.location.search).toBe('?view=editor&workflowId=b');
  expect(result.current.location.hash).toBe('#node');
});

it('routes sequential workflow navigation and selection through memory without touching chat or reloading the list', async () => {
  const memory = createMemoryHistory({
    initialEntries: [`${TASK_ESCORT_PATH}?view=runs&workflowId=a&host=drawer#detail`],
  });
  const chatLocation = globalHistory.location;
  const { result } = renderHook(() => useTaskEscortWorkspaceContext(scope), { wrapper: embedded(memory) });
  await waitFor(() => expect(result.current.context.ready).toBe(true));
  const { navigate } = result.current.context;
  const { selectWorkflow } = result.current;
  act(() => {
    navigate('workbench', { runId: 'old-run', analysisId: 'old-analysis' });
    selectWorkflow('b');
  });
  expect(result.current.page).toBe('workbench');
  expect(result.current.context.workflowId).toBe('b');
  const query = Object.fromEntries(new URLSearchParams(memory.location.search));
  expect(query).toMatchObject({
    view: 'workbench',
    workflowId: 'b',
    host: 'drawer',
    tab: 'workbench',
  });
  expect(query).not.toHaveProperty('evoTab');
  expect(memory.location.search).not.toMatch(/runId|analysisId/);
  expect(memory.location.hash).toBe('#detail');
  const beforeInvalidSelection = memory.location;
  act(() => result.current.selectWorkflow('inaccessible'));
  expect(memory.location).toBe(beforeInvalidSelection);
  act(() => memory.back());
  expect(result.current.context.workflowId).toBe('a');
  expect(result.current.context.query.runId).toBe('old-run');
  expect(globalHistory.location).toBe(chatLocation);
  expect(read).toHaveBeenCalledTimes(1);
});

it('keeps legacy workspace routing, periods and committed-transition filter resets in memory', () => {
  const memory = createMemoryHistory({
    initialEntries: [`${TASK_ESCORT_PATH}?view=runs&period=7d&host=drawer#detail`],
  });
  const chatLocation = globalHistory.location;
  const { result } = renderHook(() => useTaskEscortWorkspace(scope.key, { loadWorkspace: false }), {
    wrapper: embedded(memory),
  });
  act(() => result.current.setQuery('draft filter'));
  const unblock = memory.block(() => undefined);
  act(() => result.current.navigate('issues'));
  expect(result.current.page).toBe('runs');
  expect(result.current.query).toBe('draft filter');
  unblock();
  act(() => result.current.setPeriod('30d'));
  expect(result.current.period).toBe('30d');
  expect(result.current.query).toBe('draft filter');
  act(() => result.current.navigate('issues'));
  expect(result.current.page).toBe('issues');
  expect(result.current.query).toBe('');
  expect(memory.location.pathname).toBe(TASK_ESCORT_PATH);
  expect(memory.location.search).toContain('host=drawer');
  expect(memory.location.hash).toBe('#detail');
  expect(globalHistory.location).toBe(chatLocation);
  act(() => result.current.setQuery('keep across chat routing'));
  act(() => globalHistory.push('/chat/session-b?view=editor#message-8'));
  expect(result.current.page).toBe('issues');
  expect(result.current.query).toBe('keep across chat routing');
  act(() => memory.back());
  expect(result.current.page).toBe('runs');
  expect(result.current.query).toBe('');
  // Local transitions left the original host URL intact until the explicit chat transition above.
  expect(chatLocation).toMatchObject({
    pathname: '/chat/session-a',
    search: '?botId=bot-a&view=messages',
    hash: '#message-7',
  });
  expect(globalHistory.location).toMatchObject({
    pathname: '/chat/session-b',
    search: '?view=editor',
    hash: '#message-8',
  });
});

it('uses the authoring blocker for memory workflow switches and navigation, with cancel retaining the selection', async () => {
  const memory = createMemoryHistory({ initialEntries: [`${TASK_ESCORT_PATH}?view=editor&tab=editor&workflowId=a`] });
  const chatLocation = globalHistory.location;
  const { result } = renderHook(
    () => ({
      workspace: useTaskEscortWorkspaceContext(scope),
      navigation: useEditorAuthoringNavigation(true),
    }),
    { wrapper: embedded(memory) },
  );
  await waitFor(() => expect(result.current.workspace.context.ready).toBe(true));
  const editorLocation = memory.location;
  act(() => result.current.workspace.context.navigate('editor', { nodeId: 'node-b', period: 'today' }));
  expect(result.current.navigation.leave).toBeNull();
  expect(result.current.workspace.context.query.nodeId).toBe('node-b');
  act(() => result.current.workspace.selectWorkflow('b'));
  expect(result.current.navigation.leave).not.toBeNull();
  expect(result.current.workspace.context.workflowId).toBe('a');
  act(() => result.current.navigation.cancelLeave());
  expect(result.current.navigation.leave).toBeNull();
  expect(memory.location.search).toContain('nodeId=node-b');
  act(() => result.current.workspace.context.navigate('issues'));
  expect(result.current.workspace.page).toBe('editor');
  act(() => result.current.navigation.cancelLeave());
  act(() => result.current.workspace.selectWorkflow('b'));
  act(() => result.current.navigation.discardAndLeave());
  expect(result.current.workspace.context.workflowId).toBe('b');
  expect(memory.location.search).not.toContain('nodeId=');
  expect(memory.location.pathname).toBe(editorLocation.pathname);
  expect(globalHistory.location).toBe(chatLocation);
});

it.each(['authoring', 'workspace'] as const)(
  '%s blockers guard memory push, replace and POP without intercepting chat',
  (kind) => {
    const editor = `${TASK_ESCORT_PATH}?view=editor&workflowId=a&period=7d`;
    const memory = createMemoryHistory({ initialEntries: [`${TASK_ESCORT_PATH}?view=runs`, editor] });
    const restore = jest.fn();
    const useNavigation: () => EditorNavigation =
      kind === 'authoring'
        ? () => useEditorAuthoringNavigation(true)
        : () => useTaskEscortWorkspaceEditorNavigation(true, restore, 'a');
    const globalBlock = jest.spyOn(globalHistory, 'block');
    const { result, unmount } = renderHook(useNavigation, { wrapper: embedded(memory) });
    act(() => globalHistory.push('/chat/session-b?botId=bot-b#message-8'));
    expect(result.current.leave).toBeNull();
    expect(globalBlock).not.toHaveBeenCalled();
    const chatLocation = globalHistory.location;
    act(() => memory.replace(`${TASK_ESCORT_PATH}?view=editor&workflowId=a&period=today`));
    expect(result.current.leave).toBeNull();
    expect(memory.location.search).toContain('period=today');
    for (const method of ['push', 'replace'] as const) {
      const before = memory.location;
      act(() => memory[method](`${TASK_ESCORT_PATH}?view=editor&workflowId=b`));
      expect(memory.location).toBe(before);
      expect(result.current.leave).not.toBeNull();
      act(() => result.current.cancelLeave());
      expect(restore).not.toHaveBeenCalled();
    }
    act(() => memory.back());
    expect(memory.location.search).toContain('view=editor');
    expect(result.current.leave).not.toBeNull();
    act(() => result.current.discardAndLeave());
    expect(memory.location.search).toBe('?view=runs');
    expect(restore).toHaveBeenCalledTimes(kind === 'workspace' ? 1 : 0);
    expect(globalHistory.location).toBe(chatLocation);
    unmount();
    act(() => memory.push(editor));
    expect(memory.location.search).toContain('view=editor');
    globalBlock.mockRestore();
  },
);

it.each(['authoring', 'workspace'] as const)('%s blocker keeps the standalone Umi fallback', (kind) => {
  globalHistory.replace(`${TASK_ESCORT_PATH}?view=editor&workflowId=a`);
  const restore = jest.fn();
  const useNavigation: () => EditorNavigation =
    kind === 'authoring'
      ? () => useEditorAuthoringNavigation(true)
      : () => useTaskEscortWorkspaceEditorNavigation(true, restore, 'a');
  const { result } = renderHook(useNavigation);
  act(() => globalHistory.push(`${TASK_ESCORT_PATH}?view=runs&workflowId=a`));
  expect(globalHistory.location.search).toContain('view=editor');
  expect(result.current.leave).not.toBeNull();
  act(() => result.current.discardAndLeave());
  expect(globalHistory.location.search).toContain('view=runs');
});
