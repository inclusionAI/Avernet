/** @jest-environment jsdom */
import { DebugChatTaskEscort } from '@/components/BotWorkshop/Editor/DebugChatTaskEscort';
import '@testing-library/jest-dom';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { History } from 'history';

const mockFormalMount = jest.fn<void, [History, () => void]>();
const mockFormalUnmount = jest.fn();
const mockBrowserNavigate = jest.fn();
// Match TaskEscortEntry: retain React.lazy/Suspense, avoiding native import() in Umi's CJS Jest transform.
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
jest.mock('@umijs/max', () => ({
  history: {
    push: (...args: unknown[]) => mockBrowserNavigate(...args),
    replace: (...args: unknown[]) => mockBrowserNavigate(...args),
  },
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
        mockFormalMount(history, navigation.discardAndLeave);
        return () => mockFormalUnmount();
      }, [history, navigation.discardAndLeave]);
      return (
        <section aria-label="正式工作流工作区">
          <input aria-label="正式编辑草稿" value={draft} onChange={(event) => setDraft(event.target.value)} />
          <ConfirmDialog
            title="放弃未保存更改？"
            description="关闭前确认草稿处理方式。"
            open={Boolean(navigation.leave)}
            onConfirm={navigation.discardAndLeave}
            onCancel={navigation.cancelLeave}
            confirmText="放弃并关闭"
            cancelText="继续编辑"
          />
          <output aria-label="护航地址">
            {location.pathname}
            {location.search}
            {location.hash}
          </output>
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

const initialScope = JSON.stringify(['viewer-a', 'bot-a', 'owner-a', 'draft', null]);
const initialProps = { scopeKey: initialScope, botName: '调试 Bot' };
const closeActions = ['X', 'Escape', 'toggle'] as const;
type CloseAction = (typeof closeActions)[number];
type User = ReturnType<typeof userEvent.setup>;

beforeEach(() => {
  jest.clearAllMocks();
  window.history.replaceState(
    {},
    '',
    '/bots/bot-a/edit?session=debug-session&view=editor&workflowId=untrusted#bot-config',
  );
});

async function openPanel(user: User) {
  await user.click(screen.getByRole('button', { name: '任务护航' }));
  await screen.findByRole('region', { name: '正式工作流工作区' });
}

async function requestClose(user: User, action: CloseAction) {
  if (action === 'Escape') {
    act(() => screen.getByRole('button', { name: '关闭任务护航' }).focus());
    await user.keyboard('{Escape}');
  } else {
    await user.click(screen.getByRole('button', { name: action === 'X' ? '关闭任务护航' : '任务护航' }));
  }
}

it('opens without a debug session and keeps same-scope navigation separate from the Bot editor URL', async () => {
  const user = userEvent.setup();
  const editorUrl = window.location.href;
  const { rerender } = render(<DebugChatTaskEscort {...initialProps} />);
  const trigger = screen.getByRole('button', { name: '任务护航' });
  expect(trigger).toHaveAttribute('aria-controls', 'task-escort-panel');
  expect(trigger).toHaveAttribute('aria-expanded', 'false');
  expect(trigger).toHaveAttribute('aria-pressed', 'false');
  expect(trigger).toHaveAttribute('data-task-escort-trigger');
  expect(trigger).toHaveAttribute('data-workspace-panel-trigger');
  expect(mockFormalMount).not.toHaveBeenCalled();
  expect(screen.queryByRole('dialog', { name: '任务护航' })).not.toBeInTheDocument();

  await openPanel(user);
  const drawer = screen.getByRole('dialog', { name: '任务护航' });
  expect(drawer).toHaveAttribute('id', 'task-escort-panel');
  expect(drawer).not.toHaveAttribute('aria-modal', 'true');
  expect(trigger).toHaveAttribute('aria-expanded', 'true');
  expect(trigger).toHaveAttribute('aria-pressed', 'true');
  expect(screen.getByRole('button', { name: '关闭任务护航' })).toHaveFocus();
  expect(screen.getByText('当前 Bot · 调试 Bot')).toBeInTheDocument();
  expect(screen.getByLabelText('护航地址')).toHaveTextContent(/^\/evolution-factory\/task-escort$/);

  await user.click(screen.getByRole('button', { name: '打开正式编辑器' }));
  rerender(<DebugChatTaskEscort {...initialProps} botName="重命名 Bot" />);
  expect(screen.getByText('当前 Bot · 重命名 Bot')).toBeInTheDocument();
  expect(screen.getByLabelText('护航地址')).toHaveTextContent(
    /^\/evolution-factory\/task-escort\?view=editor&workflowId=workflow-real#node$/,
  );
  expect(mockFormalMount).toHaveBeenCalledTimes(1);
  expect(window.location.href).toBe(editorUrl);
  expect(mockBrowserNavigate).not.toHaveBeenCalled();
});

it.each(closeActions)('closes with %s, returns focus and reopens at the bare isolated route', async (action) => {
  const user = userEvent.setup();
  const editorUrl = window.location.href;
  render(<DebugChatTaskEscort {...initialProps} />);
  await openPanel(user);
  await user.click(screen.getByRole('button', { name: '打开正式编辑器' }));
  await requestClose(user, action);
  await waitFor(() => expect(screen.queryByRole('dialog', { name: '任务护航' })).not.toBeInTheDocument());
  const trigger = screen.getByRole('button', { name: '任务护航' });
  expect(trigger).toHaveAttribute('aria-expanded', 'false');
  expect(trigger).toHaveAttribute('aria-pressed', 'false');
  expect(trigger).toHaveFocus();
  expect(mockFormalUnmount).toHaveBeenCalledTimes(1);

  await openPanel(user);
  expect(screen.getByLabelText('护航地址')).toHaveTextContent(/^\/evolution-factory\/task-escort$/);
  expect(window.location.href).toBe(editorUrl);
  expect(mockBrowserNavigate).not.toHaveBeenCalled();
});

it('expands and restores the shared panel without remounting or losing the draft', async () => {
  const user = userEvent.setup();
  render(<DebugChatTaskEscort {...initialProps} />);
  await openPanel(user);
  fireEvent.change(screen.getByRole('textbox', { name: '正式编辑草稿' }), { target: { value: '保留草稿' } });
  const drawer = screen.getByRole('dialog', { name: '任务护航' });
  await user.click(screen.getByRole('button', { name: '展开抽屉' }));
  expect(drawer).toHaveAttribute('data-expanded', 'true');
  await user.click(screen.getByRole('button', { name: '还原抽屉' }));
  expect(drawer).toHaveAttribute('data-expanded', 'false');
  expect(screen.getByRole('textbox', { name: '正式编辑草稿' })).toHaveValue('保留草稿');
  expect(mockFormalMount).toHaveBeenCalledTimes(1);
  expect(mockFormalUnmount).not.toHaveBeenCalled();
});

it('guards X, Escape and toggle: cancel retains the draft and discard alone closes', async () => {
  const user = userEvent.setup();
  render(<DebugChatTaskEscort {...initialProps} />);
  await openPanel(user);
  await user.click(screen.getByRole('button', { name: '打开正式编辑器' }));
  fireEvent.change(screen.getByRole('textbox', { name: '正式编辑草稿' }), { target: { value: '未保存草稿' } });

  for (const action of closeActions) {
    await requestClose(user, action);
    expect(await screen.findByRole('alertdialog', { name: '放弃未保存更改？' })).toBeInTheDocument();
    expect(mockFormalUnmount).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: '继续编辑' }));
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: '正式编辑草稿' })).toHaveValue('未保存草稿');
    expect(screen.getByRole('button', { name: '任务护航' })).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByLabelText('护航地址')).toHaveTextContent('?view=editor&workflowId=workflow-real#node');
  }

  await requestClose(user, 'toggle');
  await user.click(screen.getByRole('button', { name: '放弃并关闭' }));
  await waitFor(() => expect(screen.queryByRole('dialog', { name: '任务护航' })).not.toBeInTheDocument());
  expect(mockFormalUnmount).toHaveBeenCalledTimes(1);
  expect(screen.getByRole('button', { name: '任务护航' })).toHaveFocus();
  await openPanel(user);
  expect(screen.getByRole('textbox', { name: '正式编辑草稿' })).toHaveValue('');
  expect(screen.getByLabelText('护航地址')).toHaveTextContent(/^\/evolution-factory\/task-escort$/);
});

it('resets immediately on scope changes and ignores the previous scope\'s pending discard callback', async () => {
  const user = userEvent.setup();
  const editorUrl = window.location.href;
  const { rerender } = render(<DebugChatTaskEscort {...initialProps} />);
  await openPanel(user);
  await user.click(screen.getByRole('button', { name: '打开正式编辑器' }));
  await user.click(screen.getByRole('button', { name: '展开抽屉' }));
  fireEvent.change(screen.getByRole('textbox', { name: '正式编辑草稿' }), { target: { value: '旧上下文草稿' } });
  await requestClose(user, 'toggle');
  expect(await screen.findByRole('alertdialog')).toBeInTheDocument();
  const [oldHistory, staleDiscardAndLeave] = mockFormalMount.mock.calls[0];

  const sessionScope = JSON.stringify(['viewer-a', 'bot-a', 'owner-a', 'draft', 'session-b']);
  rerender(<DebugChatTaskEscort {...initialProps} scopeKey={sessionScope} />);
  expect(screen.queryByRole('dialog', { name: '任务护航' })).not.toBeInTheDocument();
  expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: '任务护航' })).toHaveAttribute('aria-expanded', 'false');
  expect(mockFormalUnmount).toHaveBeenCalledTimes(1);

  await openPanel(user);
  expect(screen.getByLabelText('护航地址')).toHaveTextContent(/^\/evolution-factory\/task-escort$/);
  expect(screen.getByRole('textbox', { name: '正式编辑草稿' })).toHaveValue('');
  expect(screen.getByRole('dialog', { name: '任务护航' })).toHaveAttribute('data-expanded', 'false');
  expect(mockFormalMount.mock.calls[1][0]).not.toBe(oldHistory);
  await user.click(screen.getByRole('button', { name: '打开正式编辑器' }));
  fireEvent.change(screen.getByRole('textbox', { name: '正式编辑草稿' }), { target: { value: '新上下文草稿' } });
  act(() => staleDiscardAndLeave());
  expect(screen.getByRole('dialog', { name: '任务护航' })).toBeInTheDocument();
  expect(screen.getByRole('textbox', { name: '正式编辑草稿' })).toHaveValue('新上下文草稿');
  expect(screen.getByLabelText('护航地址')).toHaveTextContent('?view=editor&workflowId=workflow-real#node');
  expect(mockFormalUnmount).toHaveBeenCalledTimes(1);

  rerender(<DebugChatTaskEscort {...initialProps} />);
  expect(screen.queryByRole('dialog', { name: '任务护航' })).not.toBeInTheDocument();
  await openPanel(user);
  expect(screen.getByLabelText('护航地址')).toHaveTextContent(/^\/evolution-factory\/task-escort$/);
  expect(screen.getByRole('textbox', { name: '正式编辑草稿' })).toHaveValue('');
  expect(mockFormalMount.mock.calls[2][0]).not.toBe(oldHistory);
  expect(window.location.href).toBe(editorUrl);
  expect(mockBrowserNavigate).not.toHaveBeenCalled();
});
