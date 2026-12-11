/** @jest-environment jsdom */
import { TodoCreateModal } from '@/pages/Lab/Todos/components/TodoCreateModal';
import '@testing-library/jest-dom';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

const owners = [{ userId: 'user-1', userName: '负责人' }];
const executorOptions = [{ type: 'bot_team' as const, id: 'team-1', revisionId: 'v1', name: '小队' }];

it('默认小队模式；代理模式隐藏执行方且不提交原先选中的执行方', async () => {
  const submit = jest.fn().mockResolvedValue(true);
  const close = jest.fn();
  const props = { executorOptions, owners, loading: false, onOpenChange: close, onSubmit: submit };
  const view = render(<TodoCreateModal open {...props} />);

  const teamMode = screen.getByRole('button', { name: /小队模式/ });
  const agentMode = screen.getByRole('button', { name: /代理模式/ });
  expect(teamMode).toHaveAttribute('aria-pressed', 'true');
  expect(agentMode).toHaveAttribute('aria-pressed', 'false');
  expect(screen.getByRole('combobox', { name: '选择执行方' })).toBeEnabled();

  fireEvent.change(screen.getByPlaceholderText('一句话描述这个待办'), { target: { value: '代理任务' } });
  fireEvent.click(agentMode);
  expect(teamMode).toHaveAttribute('aria-pressed', 'false');
  expect(agentMode).toHaveAttribute('aria-pressed', 'true');
  expect(screen.queryByRole('combobox', { name: '选择执行方' })).toBeNull();

  fireEvent.click(screen.getByRole('button', { name: '创建待办' }));
  await waitFor(() => expect(submit).toHaveBeenCalledWith({ title: '代理任务', description: '', mode: 'platform_auto', owner: owners[0] }));
  expect(close).toHaveBeenCalledWith(false);

  view.rerender(<TodoCreateModal open={false} {...props} />);
  view.rerender(<TodoCreateModal open {...props} />);
  expect(screen.getByRole('button', { name: /小队模式/ })).toHaveAttribute('aria-pressed', 'true');
  expect(screen.getByRole('button', { name: /代理模式/ })).toHaveAttribute('aria-pressed', 'false');
});

it('没有小队时仍可选择代理模式创建；切回小队模式恢复执行方校验', async () => {
  const submit = jest.fn().mockResolvedValue(true);
  render(<TodoCreateModal open executorOptions={[]} owners={owners} loading={false} onOpenChange={() => undefined} onSubmit={submit} />);
  fireEvent.change(screen.getByPlaceholderText('一句话描述这个待办'), { target: { value: '无小队任务' } });
  expect(screen.getByRole('button', { name: '创建待办' })).toBeDisabled();

  const agentMode = screen.getByRole('button', { name: /代理模式/ });
  fireEvent.click(agentMode);
  expect(screen.getByRole('button', { name: '创建待办' })).toBeEnabled();

  fireEvent.click(screen.getByRole('button', { name: /小队模式/ }));
  expect(screen.getByRole('button', { name: '创建待办' })).toBeDisabled();

  fireEvent.click(agentMode);
  fireEvent.click(screen.getByRole('button', { name: '创建待办' }));
  await waitFor(() => expect(submit).toHaveBeenCalled());
});

it('各环境统一展示执行模式卡片，并默认选择小队模式', () => {
  render(<TodoCreateModal open executorOptions={executorOptions} owners={owners} loading={false} onOpenChange={() => undefined} onSubmit={jest.fn()} />);
  expect(screen.getByText('填写待办内容，选择执行模式和人工负责人。')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: /小队模式/ })).toHaveAttribute('aria-pressed', 'true');
  expect(screen.getByRole('button', { name: /代理模式/ })).toHaveAttribute('aria-pressed', 'false');
});

it('各环境统一切换代理模式后提交 platform_auto', async () => {
  const submit = jest.fn().mockResolvedValue(true);
  render(<TodoCreateModal open executorOptions={executorOptions} owners={owners} loading={false} onOpenChange={() => undefined} onSubmit={submit} />);

  expect(screen.getByRole('button', { name: /代理模式/ })).toHaveAttribute('aria-pressed', 'false');

  fireEvent.change(screen.getByPlaceholderText('一句话描述这个待办'), { target: { value: '线上任务' } });
  fireEvent.click(screen.getByRole('button', { name: /代理模式/ }));
  expect(screen.queryByRole('combobox', { name: '选择执行方' })).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: '创建待办' }));
  await waitFor(() => expect(submit).toHaveBeenCalledWith({ title: '线上任务', description: '', mode: 'platform_auto', owner: owners[0] }));
});
