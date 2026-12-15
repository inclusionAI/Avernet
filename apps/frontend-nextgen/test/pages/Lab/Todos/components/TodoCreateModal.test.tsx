/** @jest-environment jsdom */
import { TodoCreateModal } from '@/pages/Lab/Todos/components/TodoCreateModal';
import '@testing-library/jest-dom';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import type { RuntimeEnvironment } from '@/capabilities/types';

let mockEnvironment: RuntimeEnvironment = 'PRE';

jest.mock('@/capabilities', () => ({
  getCapabilities: () => ({
    getRuntimeEnvironment: () => ({ status: 'available', value: mockEnvironment }),
  }),
}));

const owners = [{ userId: 'user-1', userName: '负责人' }];
const executorOptions = [{ type: 'bot_team' as const, id: 'team-1', revisionId: 'v1', name: '小队' }];
const ownerCandidates = [
  { userId: 'member-1', userName: '成员甲' },
  { userId: 'member-2', userName: '当前登录者' },
];
const currentOwner = { userId: 'member-2', userName: '当前登录者' };

beforeEach(() => {
  mockEnvironment = 'PRE';
  HTMLElement.prototype.hasPointerCapture = jest.fn(() => false);
  HTMLElement.prototype.setPointerCapture = jest.fn();
  HTMLElement.prototype.releasePointerCapture = jest.fn();
  HTMLElement.prototype.scrollIntoView = jest.fn();
});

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

it('非 PROD 环境展示执行模式卡片，并默认选择小队模式', () => {
  render(<TodoCreateModal open executorOptions={executorOptions} owners={owners} loading={false} onOpenChange={() => undefined} onSubmit={jest.fn()} />);
  expect(screen.getByText('填写待办内容，选择执行模式和人工负责人。')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: /小队模式/ })).toHaveAttribute('aria-pressed', 'true');
  expect(screen.getByRole('button', { name: /代理模式/ })).toHaveAttribute('aria-pressed', 'false');
});

it('非 PROD 环境切换代理模式后提交 platform_auto', async () => {
  const submit = jest.fn().mockResolvedValue(true);
  render(<TodoCreateModal open executorOptions={executorOptions} owners={owners} loading={false} onOpenChange={() => undefined} onSubmit={submit} />);

  expect(screen.getByRole('button', { name: /代理模式/ })).toHaveAttribute('aria-pressed', 'false');

  fireEvent.change(screen.getByPlaceholderText('一句话描述这个待办'), { target: { value: '线上任务' } });
  fireEvent.click(screen.getByRole('button', { name: /代理模式/ }));
  expect(screen.queryByRole('combobox', { name: '选择执行方' })).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: '创建待办' }));
  await waitFor(() => expect(submit).toHaveBeenCalledWith({ title: '线上任务', description: '', mode: 'platform_auto', owner: owners[0] }));
});

it.each(['DEV', 'PRE'] as const)('%s 环境展示代理模式卡片', (environment) => {
  mockEnvironment = environment;
  render(<TodoCreateModal open executorOptions={executorOptions} owners={owners} loading={false} onOpenChange={() => undefined} onSubmit={jest.fn()} />);
  expect(screen.getByRole('button', { name: /代理模式/ })).toBeInTheDocument();
});

it('PROD 环境不展示代理模式，并按小队执行提交', async () => {
  mockEnvironment = 'PROD';
  const submit = jest.fn().mockResolvedValue(true);
  render(<TodoCreateModal open executorOptions={executorOptions} owners={owners} loading={false} onOpenChange={() => undefined} onSubmit={submit} />);

  expect(screen.queryByRole('button', { name: /代理模式/ })).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: /小队模式/ })).toHaveAttribute('aria-pressed', 'true');

  fireEvent.change(screen.getByPlaceholderText('一句话描述这个待办'), { target: { value: '线上手动任务' } });
  fireEvent.click(screen.getByRole('button', { name: '创建待办' }));
  const submitted = await waitFor(() => {
    expect(submit).toHaveBeenCalledTimes(1);
    return submit.mock.calls[0][0];
  });
  expect(submitted).toEqual({
    title: '线上手动任务',
    description: '',
    executor: { type: 'bot_team', id: 'team-1', revisionId: 'v1' },
    owner: owners[0],
  });
});

it('打开时默认选中当前登录者，未改动即按当前登录者提交', async () => {
  const submit = jest.fn().mockResolvedValue(true);
  render(
    <TodoCreateModal
      open
      executorOptions={executorOptions}
      owners={ownerCandidates}
      currentOwner={currentOwner}
      loading={false}
      onOpenChange={() => undefined}
      onSubmit={submit}
    />,
  );
  expect(screen.getByRole('combobox', { name: '选择负责人' })).toHaveTextContent('当前登录者');
  fireEvent.change(screen.getByPlaceholderText('一句话描述这个待办'), { target: { value: '默认负责人任务' } });
  fireEvent.click(screen.getByRole('button', { name: '创建待办' }));
  await waitFor(() =>
    expect(submit).toHaveBeenCalledWith(
      expect.objectContaining({ owner: { userId: 'member-2', userName: '当前登录者' } }),
    ),
  );
});

it('当前登录者不在候选列表时回退首位可选负责人且仍可创建', async () => {
  const submit = jest.fn().mockResolvedValue(true);
  render(
    <TodoCreateModal
      open
      executorOptions={executorOptions}
      owners={ownerCandidates}
      currentOwner={{ userId: 'missing', userName: '不在列表' }}
      loading={false}
      onOpenChange={() => undefined}
      onSubmit={submit}
    />,
  );
  expect(screen.getByRole('combobox', { name: '选择负责人' })).toHaveTextContent('成员甲');
  fireEvent.change(screen.getByPlaceholderText('一句话描述这个待办'), { target: { value: '降级任务' } });
  fireEvent.click(screen.getByRole('button', { name: '创建待办' }));
  await waitFor(() =>
    expect(submit).toHaveBeenCalledWith(expect.objectContaining({ owner: ownerCandidates[0] })),
  );
});

it('候选列表异步到达后仍默认选中当前登录者', () => {
  const props = {
    open: true,
    executorOptions,
    currentOwner,
    loading: false,
    onOpenChange: () => undefined,
    onSubmit: jest.fn().mockResolvedValue(true),
  };
  const view = render(<TodoCreateModal {...props} owners={[]} />);
  view.rerender(<TodoCreateModal {...props} owners={ownerCandidates} />);
  expect(screen.getByRole('combobox', { name: '选择负责人' })).toHaveTextContent('当前登录者');
});

it('手动改选后按所选负责人提交，关闭重开重新默认当前登录者', async () => {
  const submit = jest.fn().mockResolvedValue(true);
  const close = jest.fn();
  const props = {
    executorOptions,
    owners: ownerCandidates,
    currentOwner,
    loading: false,
    onOpenChange: close,
    onSubmit: submit,
  };
  const view = render(<TodoCreateModal open {...props} />);
  fireEvent.click(screen.getByRole('combobox', { name: '选择负责人' }));
  fireEvent.click(screen.getByRole('option', { name: '成员甲' }));
  expect(screen.getByRole('combobox', { name: '选择负责人' })).toHaveTextContent('成员甲');
  fireEvent.change(screen.getByPlaceholderText('一句话描述这个待办'), { target: { value: '改选任务' } });
  fireEvent.click(screen.getByRole('button', { name: '创建待办' }));
  await waitFor(() =>
    expect(submit).toHaveBeenCalledWith(expect.objectContaining({ owner: ownerCandidates[0] })),
  );
  view.rerender(<TodoCreateModal open={false} {...props} />);
  view.rerender(<TodoCreateModal open {...props} />);
  expect(screen.getByRole('combobox', { name: '选择负责人' })).toHaveTextContent('当前登录者');
});
