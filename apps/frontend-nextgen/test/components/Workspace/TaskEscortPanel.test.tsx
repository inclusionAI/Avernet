/** @jest-environment jsdom */
import { Button, Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui';
import { TaskEscortPanel } from '@/components/Workspace/TaskEscortPanel';
import { useTaskEscortPanelNavigation } from '@/components/Workspace/TaskEscortPanel/useTaskEscortPanelNavigation';
import '@testing-library/jest-dom';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';

const mockMount = jest.fn();
const mockUnmount = jest.fn();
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
jest.mock('@umijs/max', () => ({ history: {} }));
jest.mock('@/pages/TaskEscort', () => {
  const React = require('react') as typeof import('react');
  const { useTaskEscortHistory } = require('@/contexts/TaskEscortNavigationContext');
  const { useEditorAuthoringNavigation } = require('@/hooks/taskEscortParity/useEditorAuthoringNavigation');
  const {
    Button,
    ConfirmDialog,
    Modal,
    ModalContent,
    ModalTitle,
    Select,
    SelectContent,
    SelectItem,
    SelectTrigger,
    SelectValue,
  } = require('@/components/ui');
  return {
    __esModule: true,
    default: function MockTaskEscortPage() {
      const history = useTaskEscortHistory();
      const [draft, setDraft] = React.useState('saved workflow');
      const [dialogOpen, setDialogOpen] = React.useState(false);
      const navigation = useEditorAuthoringNavigation(draft !== 'saved workflow');
      React.useEffect(() => {
        mockMount();
        return () => mockUnmount();
      }, []);
      return (
        <section aria-label="正式编辑器">
          <input
            aria-label="工作流草稿"
            value={draft}
            onChange={(event) => {
              history.replace('/evolution-factory/task-escort?view=editor&workflow=real');
              setDraft(event.target.value);
            }}
          />
          <Button onClick={() => setDialogOpen(true)}>新建工作流</Button>
          <Modal open={dialogOpen} onOpenChange={setDialogOpen}>
            <ModalContent aria-describedby={undefined}>
              <ModalTitle>新建工作流对话框</ModalTitle>
              <input aria-label="工作流名称" />
            </ModalContent>
          </Modal>
          <Select defaultValue="a">
            <SelectTrigger aria-label="选择工作流">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="a">流程 A</SelectItem>
              <SelectItem value="b">流程 B</SelectItem>
            </SelectContent>
          </Select>
          <ConfirmDialog
            title="放弃未保存的更改？"
            description="关闭前确认草稿处理方式。"
            open={Boolean(navigation.leave)}
            onConfirm={navigation.discardAndLeave}
            onCancel={navigation.cancelLeave}
            confirmText="放弃并关闭"
            cancelText="继续编辑"
          />
        </section>
      );
    },
  };
});

function Host({
  sessionKey = 'bot-a:session-a',
  reserveChatSpace = false,
}: {
  sessionKey?: string;
  reserveChatSpace?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const navigation = useTaskEscortPanelNavigation(sessionKey);
  const requestClose = () => navigation.requestClose(() => setOpen(false));
  return (
    <>
      <button type="button" data-task-escort-trigger onClick={() => (open ? requestClose() : setOpen(true))}>
        任务护航入口
      </button>
      <TooltipProvider delayDuration={0}>
        <Tooltip>
          <TooltipTrigger asChild>
            <Button data-workflow-run-trigger onClick={() => setOpen(true)}>
              运行卡片详情
            </Button>
          </TooltipTrigger>
          <TooltipContent>查看此运行</TooltipContent>
        </Tooltip>
      </TooltipProvider>
      <input aria-label="聊天输入" />
      <TaskEscortPanel
        key={sessionKey}
        open={open}
        history={navigation.history}
        onClose={requestClose}
        reserveChatSpace={reserveChatSpace}
      />
    </>
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  Object.defineProperty(globalThis, 'ResizeObserver', {
    configurable: true,
    value: class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  });
  HTMLElement.prototype.hasPointerCapture = jest.fn(() => false);
  HTMLElement.prototype.setPointerCapture = jest.fn();
  HTMLElement.prototype.releasePointerCapture = jest.fn();
  HTMLElement.prototype.scrollIntoView = jest.fn();
});

async function openPanel() {
  const user = userEvent.setup();
  await user.click(screen.getByRole('button', { name: '任务护航入口' }));
  await screen.findByRole('region', { name: '正式编辑器' });
  return user;
}

it('mounts only after opening; expansion/restoration never remounts the formal editor', async () => {
  render(<Host />);
  expect(mockMount).not.toHaveBeenCalled();
  const user = await openPanel();
  const drawer = screen.getByRole('dialog', { name: '任务护航' });
  expect(drawer).toHaveAttribute('id', 'task-escort-panel');
  expect(drawer).not.toHaveAttribute('aria-modal', 'true');
  expect(screen.getByRole('button', { name: '关闭任务护航' })).toHaveFocus();
  fireEvent.change(screen.getByRole('textbox', { name: '工作流草稿' }), {
    target: { value: 'draft kept during resize' },
  });
  await user.click(screen.getByRole('button', { name: '展开抽屉' }));
  expect(drawer).toHaveAttribute('data-expanded', 'true');
  await user.click(screen.getByRole('button', { name: '还原抽屉' }));
  expect(drawer).toHaveAttribute('data-expanded', 'false');
  expect(screen.getByRole('textbox', { name: '工作流草稿' })).toHaveValue('draft kept during resize');
  expect(mockMount).toHaveBeenCalledTimes(1);
  expect(mockUnmount).not.toHaveBeenCalled();
  await user.type(screen.getByRole('textbox', { name: '聊天输入' }), '聊天仍可操作');
  expect(screen.getByRole('textbox', { name: '聊天输入' })).toHaveValue('聊天仍可操作');
  expect(drawer).toBeInTheDocument();
});

it('does not silently discard a dirty draft: cancel preserves it; only committed discard unmounts', async () => {
  render(<Host />);
  const user = await openPanel();
  fireEvent.change(screen.getByRole('textbox', { name: '工作流草稿' }), { target: { value: 'unsaved draft' } });
  await user.click(screen.getByRole('button', { name: '关闭任务护航' }));
  expect(await screen.findByRole('alertdialog')).toBeInTheDocument();
  expect(mockUnmount).not.toHaveBeenCalled();
  await user.click(screen.getByRole('button', { name: '继续编辑' }));
  expect(screen.getByRole('textbox', { name: '工作流草稿' })).toHaveValue('unsaved draft');
  // Escape on the drawer, including its passive tooltip, must use the same route guard.
  act(() => screen.getByRole('button', { name: '关闭任务护航' }).focus());
  await user.keyboard('{Escape}');
  expect(await screen.findByRole('alertdialog')).toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: '继续编辑' }));
  await user.click(screen.getByRole('button', { name: '任务护航入口' }));
  expect(await screen.findByRole('alertdialog')).toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: '放弃并关闭' }));
  await waitFor(() => expect(screen.queryByRole('dialog', { name: '任务护航' })).not.toBeInTheDocument());
  expect(mockUnmount).toHaveBeenCalledTimes(1);
  expect(screen.getByRole('button', { name: '任务护航入口' })).toHaveFocus();
  await user.click(screen.getByRole('button', { name: '任务护航入口' }));
  expect(await screen.findByRole('textbox', { name: '工作流草稿' })).toHaveValue('saved workflow');
});

it('lets nested modal Escape dismiss itself, then closes from a focused close button with its tooltip topmost', async () => {
  render(<Host />);
  const user = await openPanel();
  await user.click(screen.getByRole('button', { name: '新建工作流' }));
  expect(await screen.findByRole('dialog', { name: '新建工作流对话框' })).toBeInTheDocument();
  await user.keyboard('{Escape}');
  await waitFor(() => expect(screen.queryByRole('dialog', { name: '新建工作流对话框' })).not.toBeInTheDocument());
  expect(screen.getByRole('dialog', { name: '任务护航' })).toBeInTheDocument();
  act(() => screen.getByRole('button', { name: '关闭任务护航' }).focus());
  expect(await screen.findByRole('tooltip', { name: '关闭任务护航' })).toBeInTheDocument();
  await user.keyboard('{Escape}');
  await waitFor(() => expect(screen.queryByRole('dialog', { name: '任务护航' })).not.toBeInTheDocument());
  expect(screen.getByRole('button', { name: '任务护航入口' })).toHaveFocus();
  // No hidden DismissableLayer survives to steal Escape after closing.
  await user.type(screen.getByRole('textbox', { name: '聊天输入' }), 'after close');
  await user.keyboard('{Escape}');
  expect(mockUnmount).toHaveBeenCalledTimes(1);
});

it('lets portaled Select consume Escape before the drawer', async () => {
  render(<Host />);
  const user = await openPanel();
  const select = screen.getByRole('combobox', { name: '选择工作流' });
  act(() => select.focus());
  await user.keyboard('{ArrowDown}');
  expect(await screen.findByRole('listbox')).toBeInTheDocument();
  await user.keyboard('{Escape}');
  await waitFor(() => expect(screen.queryByRole('listbox')).not.toBeInTheDocument());
  expect(screen.getByRole('dialog', { name: '任务护航' })).toBeInTheDocument();
  expect(mockUnmount).not.toHaveBeenCalled();
  await user.keyboard('{Escape}');
  await waitFor(() => expect(screen.queryByRole('dialog', { name: '任务护航' })).not.toBeInTheDocument());
});

it('closes on Escape from a repeated outside card click even with its tooltip topmost; restores card, not header', async () => {
  render(<Host />);
  const user = userEvent.setup();
  const card = screen.getByRole('button', { name: '运行卡片详情' });
  await user.click(card);
  await screen.findByRole('region', { name: '正式编辑器' });
  await user.click(card);
  expect(card).toHaveFocus();
  await user.unhover(card);
  await user.hover(card);
  expect(await screen.findByRole('tooltip', { name: '查看此运行' })).toBeInTheDocument();
  await user.keyboard('{Escape}');
  await waitFor(() => expect(screen.queryByRole('dialog', { name: '任务护航' })).not.toBeInTheDocument());
  expect(card).toHaveFocus();
});

it('reserves measured stage width only for card-open desktop layout; maximize releases it without remounting', async () => {
  const rect = jest.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
    left: 544,
    top: 0,
    width: 896,
    height: 900,
    right: 1440,
    bottom: 900,
    x: 544,
    y: 0,
    toJSON() {},
  });
  try {
    const { rerender } = render(<Host reserveChatSpace />);
    const user = await openPanel();
    const drawer = screen.getByRole('dialog', { name: '任务护航' });
    expect(drawer).toHaveAttribute('data-card-layout', 'true');
    expect(parseFloat(drawer.style.getPropertyValue('--task-escort-card-width'))).toBeCloseTo(501.76);
    expect(document.querySelector('[data-task-escort-reservation]')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: '展开抽屉' }));
    expect(document.querySelector('[data-task-escort-reservation]')).not.toBeInTheDocument();
    expect(drawer).toHaveAttribute('data-expanded', 'true');
    await user.click(screen.getByRole('button', { name: '还原抽屉' }));
    expect(document.querySelector('[data-task-escort-reservation]')).toBeInTheDocument();
    rerender(<Host reserveChatSpace={false} />);
    expect(drawer).toHaveAttribute('data-card-layout', 'false');
    expect(document.querySelector('[data-task-escort-reservation]')).not.toBeInTheDocument();
    expect(mockMount).toHaveBeenCalledTimes(1);
  } finally {
    rect.mockRestore();
  }
});
