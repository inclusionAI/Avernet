/** @jest-environment jsdom */
import '@testing-library/jest-dom';
import { act, render, screen } from '@testing-library/react';
import TaskEscortPage from '@/pages/TaskEscort';
import { useTaskEscortWorkspaceContext } from '@/hooks/taskEscortParity/useTaskEscortWorkspaceContext';
import { useTaskEscortWorkspaceScope } from '@/hooks/taskEscortWorkspace/useTaskEscortWorkspaceScope';
import { approvalWorkbenchController } from '@/services/backendApi/approval/approvalWorkbenchController';
import { history } from '@umijs/max';

// Explicitly isolate routing from Umi's Node-only build/runtime entry point.
jest.mock('@umijs/max', () => {
  const router = require('history').createMemoryHistory();
  const React = require('react');
  return {
    history: router,
    useLocation: () =>
      React.useSyncExternalStore(
        (notify: () => void) => router.listen(notify),
        () => router.location,
      ),
  };
});

jest.mock('@/hooks/taskEscortParity/useTaskEscortWorkspaceContext', () => ({ useTaskEscortWorkspaceContext: jest.fn() }));
jest.mock('@/hooks/taskEscortWorkspace/useTaskEscortWorkspaceScope', () => ({ useTaskEscortWorkspaceScope: jest.fn() }));
jest.mock('@/hooks/useTaskEscortWorkspace', () => ({ useTaskEscortWorkspace: () => ({}) }));
jest.mock('@/pages/TaskEscort/Dashboard', () => ({ Dashboard: () => <div>dashboard</div> }));
jest.mock('@/pages/TaskEscort/WorkspaceHeader', () => ({ WorkspaceHeader: () => <header>task escort</header> }));
jest.mock('@/pages/TaskEscort/WorkspaceIntroduction', () => ({ WorkspaceIntroduction: () => <div>product introduction</div> }));
jest.mock('@/services/backendApi/approval/approvalWorkbenchController', () => ({
  approvalWorkbenchController: { principal: jest.fn(), search: jest.fn(), detail: jest.fn(), resolve: jest.fn() },
}));
// Match taskEscortWorkspace/page.test.tsx's leaf IDs and virtual strategy in combined runs.
jest.mock('../../src/pages/TaskEscort/parity/editor/WorkflowEditorPage', () => ({ WorkflowEditorPage: () => null }), {
  virtual: true,
});
jest.mock('../../src/pages/TaskEscort/parity/evolution/ExperiencePage', () => ({ ExperiencePage: () => null }), {
  virtual: true,
});
jest.mock('../../src/pages/TaskEscort/parity/evolution/IssuePage', () => ({ IssuePage: () => <div>issues</div> }), {
  virtual: true,
});
jest.mock('../../src/pages/TaskEscort/parity/management/ManagementPage', () => ({ ManagementPage: () => null }), {
  virtual: true,
});
jest.mock('../../src/pages/TaskEscort/parity/overview/OverviewPage', () => ({ OverviewPage: () => null }), {
  virtual: true,
});

const scope = { key: 'human:97', spaceId: '97', userId: '123', ready: true, loading: false, error: undefined, retry: jest.fn() };
const base = {
  page: 'workbench', workflows: [], selectWorkflow: jest.fn(), setProductNavigation: jest.fn(),
  showIntroduction: false,
  context: { scopeKey: scope.key, userId: scope.userId, workflowId: '', workflow: null,
    ready: false, loading: false, query: { view: 'workbench' },
    navigate: jest.fn(), refreshWorkflows: jest.fn() },
};

beforeEach(() => {
  jest.clearAllMocks();
  jest.mocked(approvalWorkbenchController.principal).mockResolvedValue({ userId: scope.userId, isAdmin: false });
  jest.mocked(useTaskEscortWorkspaceScope).mockReturnValue(scope);
});

it.each([
  ['workflow list still loading', { loading: true }, false],
  ['workflow list failed', { error: 'workflow list unavailable' }, false],
  ['no accessible workflows', {}, true],
  ['invalid URL workflow target', { error: '所选工作流不存在或当前身份无权访问' }, false],
])('does not read an approval list or linked detail when %s', async (_name, context, showIntroduction) => {
  const query = { view: 'workbench', approvalId: '41', ...(showIntroduction ? {} : { workflowId: 'unavailable' }) };
  history.replace(`/evolution-factory/task-escort?${new URLSearchParams(query)}`);
  jest.mocked(useTaskEscortWorkspaceContext).mockReturnValue({
    ...base, showIntroduction, context: { ...base.context, ...context, query },
  } as unknown as ReturnType<typeof useTaskEscortWorkspaceContext>);
  await act(async () => { render(<TaskEscortPage />); });
  expect(screen.queryByRole('region', { name: '审批列表' })).not.toBeInTheDocument();
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(approvalWorkbenchController.search).not.toHaveBeenCalled();
  expect(approvalWorkbenchController.detail).not.toHaveBeenCalled();
  expect(approvalWorkbenchController.resolve).not.toHaveBeenCalled();
  const visibleView = showIntroduction ? screen.getByText('product introduction') : screen.getByRole('tab', { name: '工作台', selected: true });
  expect(visibleView).toBeVisible();
  expect(screen.queryByText('issues')).not.toBeInTheDocument();
  expect(screen.queryByText(/DEMO|示例|真实读写能力尚未接入/i)).not.toBeInTheDocument();
});
