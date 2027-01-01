/** @jest-environment jsdom */
import { DingTalkConfigPanel } from '@/pages/Workspace/components/ManagePanel/DingTalkConfigPanel';
import { useGroupManagement } from '@/pages/Workspace/hooks/useGroupManagement';
import { useErrorNotifyStore } from '@/stores/errorNotifyStore';
import '@testing-library/jest-dom';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { toast } from 'sonner';

jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
const originalFetch = globalThis.fetch;
const clipboard = Object.getOwnPropertyDescriptor(navigator, 'clipboard');
const binding = {
  id: 'binding-1',
  target: { group: { group_id: 'current' } },
  channel_type: 'dingtalk',
  account_ref: '123',
  status: 'active',
  config: { robot_code: '123', client_id: 'app' },
};
const callback = 'https://bcn.example.test/channels/dingtalk/callback';

beforeEach(() => {
  jest.clearAllMocks();
  globalThis.fetch = jest.fn();
});

afterEach(() => {
  globalThis.fetch = originalFetch;
  useErrorNotifyStore.getState().reset();
  if (clipboard) Object.defineProperty(navigator, 'clipboard', clipboard);
  else Reflect.deleteProperty(navigator, 'clipboard');
});

function reply(status: number, data: unknown, message = 'OK', code = status * 100) {
  jest.mocked(fetch).mockResolvedValueOnce({
    status,
    ok: status >= 200 && status < 300,
    headers: new Headers({ 'Content-Type': 'application/json' }),
    json: async () => ({ code, message, data }),
  } as Response);
}

function Panel() {
  const actions = useGroupManagement('current', async () => {});
  return (
    <DingTalkConfigPanel
      canManage
      binding={actions.dingTalkBinding}
      loading={actions.dingTalkLoading}
      onSave={actions.saveDingTalk}
      onToggleActive={actions.toggleDingTalkActive}
      onDelete={actions.deleteDingTalk}
    />
  );
}

async function createBinding() {
  render(<Panel />);
  await screen.findByText('未绑定');
  fireEvent.click(screen.getByRole('button', { name: '绑定钉钉机器人' }));
  for (const [field, value] of [
    ['Robot Code', '123'],
    ['app_key', 'app'],
    ['app_secret', 'dummy'],
  ]) {
    fireEvent.change(screen.getByPlaceholderText(`请输入钉钉开放平台 ${field}`), { target: { value } });
  }
  fireEvent.click(screen.getByRole('button', { name: '保存绑定' }));
}

test.each([
  [{ type: 'bot', name: '研发助手', id: 'assistant:entity' }, 'Bot「研发助手」（ID：assistant:entity）', '渠道管理'],
  [{ type: 'group', name: '原群', id: 'grp_1' }, 'BCN 协作群「原群」（ID：grp_1）', '钉钉机器人配置'],
  [undefined, '已绑定', 'Robot Code'],
] as const)('绑定冲突只在表单显示一次并保留输入 %j', async (target, expected, hint) => {
  reply(200, { items: [], callback_url: callback });
  reply(
    409,
    {
      error_code: 'channel_binding_conflict',
      details: target && { conflicting_target: target },
    },
    'active binding already exists for account_ref 123',
  );
  await createBinding();
  const alert = await screen.findByRole('alert');
  expect(alert).toHaveTextContent(expected);
  expect(alert).toHaveTextContent(hint);
  expect(alert).not.toHaveTextContent(/account_ref|dummy/);
  expect(screen.getByPlaceholderText('请输入钉钉开放平台 app_secret')).toHaveValue('dummy');
  expect(useErrorNotifyStore.getState().queue).toHaveLength(0);
  expect(toast.error).not.toHaveBeenCalled();
  expect(toast.success).not.toHaveBeenCalled();
  expect(screen.queryByText(callback)).not.toBeInTheDocument();
  fireEvent.change(screen.getByPlaceholderText('请输入钉钉开放平台 Robot Code'), { target: { value: '456' } });
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
});

test.each([409, 200])('旧版冲突消息转为中文，兼容 HTTP %i 的业务失败', async (status) => {
  reply(200, { items: [] });
  reply(status, null, 'active binding already exists for account_ref 123', 40900);
  await createBinding();
  const alert = await screen.findByRole('alert');
  expect(alert).toHaveTextContent('该钉钉机器人已绑定');
  expect(alert).not.toHaveTextContent('account_ref');
  expect(toast.success).not.toHaveBeenCalled();
  expect(useErrorNotifyStore.getState().queue).toHaveLength(0);
});

test('绑定成功后按群刷新并展示可复制的回调地址', async () => {
  const writeText = jest.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } });
  reply(200, { items: [] });
  reply(201, binding);
  reply(200, { items: [binding], callback_url: callback });
  await createBinding();
  expect(await screen.findByText(callback)).toBeInTheDocument();
  expect(screen.getByText(/请在蚂蚁钉开放平台/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '复制回调地址' }));
  expect(writeText).toHaveBeenCalledWith(callback);
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith('回调地址已复制'));
  expect(fetch).toHaveBeenCalledTimes(3);
});

test('重新打开群配置时，HTTP 环境下可通过选区复制地址', async () => {
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: undefined });
  const copy = jest.fn(() => window.getSelection()?.toString() === callback);
  const original = Object.getOwnPropertyDescriptor(document, 'execCommand');
  Object.defineProperty(document, 'execCommand', { configurable: true, value: copy });
  try {
    reply(200, { items: [binding], callback_url: callback });
    render(<Panel />);
    fireEvent.click(await screen.findByRole('button', { name: '复制回调地址' }));
    expect(copy).toHaveBeenCalledWith('copy');
    expect(toast.success).toHaveBeenCalledWith('回调地址已复制');
  } finally {
    if (original) Object.defineProperty(document, 'execCommand', original);
    else Reflect.deleteProperty(document, 'execCommand');
  }
});

test('旧版响应缺少回调地址时不猜测地址', async () => {
  reply(200, { items: [binding] });
  render(<Panel />);
  expect(await screen.findByText('已启用')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '复制回调地址' })).not.toBeInTheDocument();
});
