/** @jest-environment jsdom */
import { TodoProductInteractionComposer } from '@/pages/Lab/Todos/components/TodoProductInteractionComposer';
import '@testing-library/jest-dom';
import '@testing-library/jest-dom/jest-globals';
import { act, fireEvent, render, screen } from '@testing-library/react';

function deferredBoolean() {
  let resolve!: (value: boolean) => void;
  const promise = new Promise<boolean>((promiseResolve) => {
    resolve = promiseResolve;
  });
  return { promise, resolve };
}

describe('TodoProductInteractionComposer', () => {
  it('提交后立即清空，失败时恢复原内容', async () => {
    const deferred = deferredBoolean();
    const onSubmit = jest.fn(() => deferred.promise);
    render(
      <TodoProductInteractionComposer
        todoId="todo-1"
        canSend
        todoStatus="in_progress"
        loading={false}
        onSubmit={onSubmit}
      />,
    );

    const input = screen.getByLabelText('评论，与待办助手对话');
    fireEvent.change(input, { target: { value: ' 请重新检查实现 ' } });
    fireEvent.click(screen.getByRole('button', { name: '发送评论' }));

    expect(input).toHaveValue('');
    expect(onSubmit).toHaveBeenCalledWith({ message: '请重新检查实现' });

    await act(async () => deferred.resolve(false));
    expect(input).toHaveValue('请重新检查实现');
  });

  it('失败返回时不覆盖提交后新输入的内容', async () => {
    const deferred = deferredBoolean();
    render(
      <TodoProductInteractionComposer
        todoId="todo-1"
        canSend
        todoStatus="in_progress"
        loading={false}
        onSubmit={() => deferred.promise}
      />,
    );

    const input = screen.getByLabelText('评论，与待办助手对话');
    fireEvent.change(input, { target: { value: '第一条评论' } });
    fireEvent.click(screen.getByRole('button', { name: '发送评论' }));
    fireEvent.change(input, { target: { value: '发送期间输入的新评论' } });

    await act(async () => deferred.resolve(false));
    expect(input).toHaveValue('发送期间输入的新评论');
  });
});
