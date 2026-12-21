/** @jest-environment jsdom */
import { TodoDimaImportModal } from '@/pages/Lab/Todos/components/TodoDimaImportModal';
import * as todoService from '@/services/todos/todoService';
import '@testing-library/jest-dom';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

const mockDraft = {
  sourceType: 'dima' as const,
  projectId: 'project-1',
  workItemId: 'item-1',
  category: 'task' as const,
  title: 'Dima 需求',
  description: '导入任务',
  metadata: {},
};

const workItem = {
  id: 'item-1',
  projectId: 'project-1',
  category: 'task' as const,
  title: 'Dima 需求',
  alreadyImported: false,
};

const executorOptions = [
  { type: 'bot_team' as const, id: 'team-1', revisionId: 'revision-1', name: '小队' },
];
const owners = [{ userId: 'user-1', userName: '负责人' }];

jest.mock('@/components/ui/Modal', () => ({
  Modal: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  ModalContent: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  ModalHeader: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  ModalTitle: ({ children }: { children: React.ReactNode }) => <h2>{children}</h2>,
  ModalDescription: ({ children }: { children: React.ReactNode }) => <p>{children}</p>,
}));
jest.mock('@/components/ui/notify', () => ({
  notifySuccess: jest.fn(),
  notifyWarning: jest.fn(),
}));
jest.mock('@/utils/errorToast', () => ({ safeReportError: jest.fn() }));
jest.mock('@/services/todos/todoService', () => ({
  importTodoDimaItems: jest.fn(),
  loadTodoSourceProjects: jest.fn(),
  loadTodoSourceWorkItems: jest.fn(),
  reportTodoUserActionInBackground: jest.fn(),
}));
jest.mock('@/pages/Lab/Todos/components/useTodoDimaDrafts', () => ({
  useTodoDimaDrafts: () => ({
    loadDraft: jest.fn(async () => mockDraft),
    resetDrafts: jest.fn(),
  }),
}));
jest.mock('@/pages/Lab/Todos/components/TodoDimaImportFilters', () => ({
  TodoDimaImportFilters: (props: {
    onProjectChange: (value: string) => void;
  }) => <button type="button" onClick={() => props.onProjectChange('project-1')}>选择项目</button>,
}));
jest.mock('@/pages/Lab/Todos/components/TodoDimaImportSelection', () => ({
  TodoDimaImportSelection: (props: {
    items: Array<{ id: string }>;
    onToggleItem: (item: { id: string }, checked: boolean) => void;
  }) => (
    <div>
      {props.items.length === 0 ? (
        <span>暂无工作项</span>
      ) : (
        <button type="button" onClick={() => props.onToggleItem(props.items[0], true)}>选择工作项</button>
      )}
    </div>
  ),
}));
jest.mock('@/pages/Lab/Todos/components/TodoDimaImportActions', () => ({
  TodoDimaImportActions: (props: {
    onSubmit: () => void;
  }) => <button type="button" onClick={props.onSubmit}>确认导入</button>,
}));

const mockedService = jest.mocked(todoService);

beforeEach(() => {
  jest.clearAllMocks();
  mockedService.loadTodoSourceProjects.mockResolvedValue([
    { id: 'project-1', name: 'Dima 项目', kind: 'project' },
  ]);
  mockedService.loadTodoSourceWorkItems.mockResolvedValue([workItem]);
  mockedService.importTodoDimaItems.mockResolvedValue([
    {
      sourceWorkItemId: 'item-1',
      status: 'imported',
      todoId: 'todo-dima-1',
      productRuntimeStatus: 'ready',
      retryable: false,
    },
  ]);
  mockedService.reportTodoUserActionInBackground.mockImplementation(() => undefined);
});

it('一次成功的 Dima 批量导入只记录一次导入动作', async () => {
  render(
    <TodoDimaImportModal
      open
      spaceId={10}
      executorOptions={executorOptions}
      owners={owners}
      currentOwner={owners[0]}
      onOpenChange={jest.fn()}
      onImported={jest.fn()}
    />,
  );

  await waitFor(() => expect(screen.getByText('选择项目')).toBeInTheDocument());
  fireEvent.click(screen.getByText('选择项目'));
  const selectItem = await screen.findByText('选择工作项');
  fireEvent.click(selectItem);
  fireEvent.click(screen.getByText('确认导入'));

  await waitFor(() => expect(mockedService.importTodoDimaItems).toHaveBeenCalledTimes(1));
  expect(mockedService.reportTodoUserActionInBackground).toHaveBeenCalledTimes(1);
  expect(mockedService.reportTodoUserActionInBackground).toHaveBeenCalledWith({
    eventName: 'todo_create_from_dima',
    spaceId: 10,
  });
});
