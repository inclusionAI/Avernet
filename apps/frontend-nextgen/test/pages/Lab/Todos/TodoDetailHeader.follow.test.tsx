/** @jest-environment jsdom */
import type { TodoRecord } from '@/domain/todos/models';
import { TodoDetailHeader } from '@/pages/Lab/Todos/components/TodoDetailHeader';
import '@testing-library/jest-dom';
import '@testing-library/jest-dom/jest-globals';
import { fireEvent, render, screen, within } from '@testing-library/react';

jest.mock('@umijs/max', () => ({
  history: { push: jest.fn() },
}));

const todo: TodoRecord = {
  todoId: 'todo-1',
  spaceId: 10,
  title: '关注测试',
  description: 'body',
  botId: 'bot-1',
  status: 'in_progress',
  createdAt: '2026-12-23T00:00:00Z',
  updatedAt: '2026-12-23T00:00:00Z',
};

describe('TodoDetailHeader follow action', () => {
  it('keeps follow and cancel together in one right-aligned action group', () => {
    render(<TodoDetailHeader todo={todo} canCancel onToggleFollow={jest.fn()} />);

    const actions = screen.getByRole('group', { name: '待办操作' });
    expect(actions).toHaveClass('ml-auto', 'flex', 'gap-3');
    for (const name of ['关注', '取消待办']) {
      expect(within(actions).getByRole('button', { name })).not.toHaveClass('ml-auto');
    }
  });

  it('shows 关注 when not following and calls the toggle handler', () => {
    const onToggleFollow = jest.fn();
    render(
      <TodoDetailHeader
        todo={todo}
        isFollowing={false}
        onToggleFollow={onToggleFollow}
      />,
    );

    const button = screen.getByRole('button', { name: '关注' });
    fireEvent.click(button);

    expect(onToggleFollow).toHaveBeenCalledTimes(1);
  });

  it('shows 取消关注 when already following', () => {
    render(
      <TodoDetailHeader todo={todo} isFollowing onToggleFollow={jest.fn()} />,
    );

    expect(screen.getByRole('button', { name: '取消关注' })).toBeInTheDocument();
  });

  it('disables the action and shows progress while the request is pending', () => {
    render(
      <TodoDetailHeader
        todo={todo}
        isFollowing
        followLoading
        onToggleFollow={jest.fn()}
      />,
    );

    const button = screen.getByRole('button', { name: '处理中…' });
    expect(button).toBeDisabled();
  });
});
