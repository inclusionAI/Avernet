/** @jest-environment jsdom */
import { TodoCreateModal } from '@/pages/Lab/Todos/components/TodoCreateModal';
import '@testing-library/jest-dom';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

const owners = [{ userId: 'user-1', userName: '负责人' }];
const executorOptions = [{ type: 'bot_team' as const, id: 'team-1', revisionId: 'v1', name: '小队' }];

it('默认手动；平台代理禁用选择且不提交原先选中的执行方', async () => {
  const submit = jest.fn().mockResolvedValue(true);
  const close = jest.fn();
  const props = { executorOptions, owners, loading: false, onOpenChange: close, onSubmit: submit };
  const view = render(<TodoCreateModal open {...props} />);
  expect(screen.getByRole('checkbox', { name: '平台代理' })).not.toBeChecked();
  expect(screen.getByRole('combobox', { name: '选择执行方' })).toBeEnabled();
  fireEvent.change(screen.getByPlaceholderText('一句话描述这个待办'), { target: { value: '代理任务' } });
  fireEvent.click(screen.getByRole('checkbox', { name: '平台代理' }));
  expect(screen.getByRole('combobox', { name: '选择执行方' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: '创建待办' }));
  await waitFor(() => expect(submit).toHaveBeenCalledWith({ title: '代理任务', description: '', mode: 'platform_auto', owner: owners[0] }));
  expect(close).toHaveBeenCalledWith(false);
  view.rerender(<TodoCreateModal open={false} {...props} />);
  view.rerender(<TodoCreateModal open {...props} />);
  expect(screen.getByRole('checkbox', { name: '平台代理' })).not.toBeChecked();
});

it('没有小队时仍可选择平台代理创建；取消勾选恢复手动校验', async () => {
  const submit = jest.fn().mockResolvedValue(true);
  render(<TodoCreateModal open executorOptions={[]} owners={owners} loading={false} onOpenChange={() => undefined} onSubmit={submit} />);
  fireEvent.change(screen.getByPlaceholderText('一句话描述这个待办'), { target: { value: '无小队任务' } });
  expect(screen.getByRole('button', { name: '创建待办' })).toBeDisabled();
  fireEvent.click(screen.getByRole('checkbox', { name: '平台代理' }));
  expect(screen.getByRole('button', { name: '创建待办' })).toBeEnabled();
  fireEvent.click(screen.getByRole('checkbox', { name: '平台代理' }));
  expect(screen.getByRole('button', { name: '创建待办' })).toBeDisabled();
  fireEvent.click(screen.getByRole('checkbox', { name: '平台代理' }));
  fireEvent.click(screen.getByRole('button', { name: '创建待办' }));
  await waitFor(() => expect(submit).toHaveBeenCalled());
});
