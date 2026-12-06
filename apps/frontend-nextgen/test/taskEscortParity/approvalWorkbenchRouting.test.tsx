/** @jest-environment jsdom */
import '@testing-library/jest-dom';
import { render, screen } from '@testing-library/react';
import TaskEscortPage from '@/pages/TaskEscort';
import { useTaskEscortWorkspaceContext } from '@/hooks/taskEscortParity/useTaskEscortWorkspaceContext';
import { useTaskEscortWorkspaceScope } from '@/hooks/taskEscortWorkspace/useTaskEscortWorkspaceScope';
import type { ApprovalScope } from '@/hooks/approvalWorkbench';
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
jest.mock('@/pages/TaskEscort/ApprovalWorkbench', () => ({
  ApprovalWorkbench: ({ scope }: { scope: ApprovalScope }) => <div data-testid="live-approval-inbox">{scope.key}:{String(scope.ready)}</div>,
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

const scope = { key: 'human:personal', userId: '123', ready: true, loading: false, error: undefined, retry: jest.fn() };
const base = {
  page: 'workbench', workflows: [], selectWorkflow: jest.fn(), setProductNavigation: jest.fn(),
  showIntroduction: false,
  context: { scopeKey: scope.key, userId: scope.userId, workflowId: '', workflow: null,
    ready: false, loading: false, query: { view: 'workbench', workflowId: 'unavailable' },
    navigate: jest.fn(), refreshWorkflows: jest.fn() },
};

beforeEach(() => {
  jest.clearAllMocks();
  history.replace('/evolution-factory/task-escort?view=workbench');
  jest.mocked(useTaskEscortWorkspaceScope).mockReturnValue(scope);
});

it.each([
  ['workflow list still loading', { loading: true }, false],
  ['workflow list failed', { error: 'workflow list unavailable' }, false],
  ['no accessible workflows', {}, true],
  ['invalid URL workflow target', { error: '所选工作流不存在或当前身份无权访问' }, false],
])('opens global approval independently when %s', (_name, context, showIntroduction) => {
  jest.mocked(useTaskEscortWorkspaceContext).mockReturnValue({
    ...base, showIntroduction, context: { ...base.context, ...context },
  } as unknown as ReturnType<typeof useTaskEscortWorkspaceContext>);
  render(<TaskEscortPage />);
  expect(screen.getByTestId('live-approval-inbox')).toHaveTextContent('human:personal:true');
  expect(screen.getByRole('tab', { name: '工作台' })).toBeEnabled();
  expect(screen.getByRole('tab', { name: '工作台' })).toHaveAttribute('aria-selected', 'true');
  expect(screen.queryByText('product introduction')).not.toBeInTheDocument();
  expect(screen.queryByText('issues')).not.toBeInTheDocument();
  expect(screen.queryByText(/DEMO|示例|真实读写能力尚未接入/i)).not.toBeInTheDocument();
});
