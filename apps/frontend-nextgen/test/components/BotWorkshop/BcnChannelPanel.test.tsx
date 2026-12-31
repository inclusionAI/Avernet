/** @jest-environment jsdom */
import { BcnChannelPanel } from '@/components/BotWorkshop/Editor/BcnChannelPanel';
import { botBcnChannelService, type BcnBotBindingsDto } from '@/services/botWorkshop/botBcnChannelService';
import { useErrorNotifyStore } from '@/stores/errorNotifyStore';
import { useLoginRedirectStore } from '@/stores/loginRedirectStore';
import '@testing-library/jest-dom';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { toast } from 'sonner';

jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
const originalFetch = globalThis.fetch;
const data: BcnBotBindingsDto = {
  target_id: 'bot:owner',
  callback_url: 'https://example.test/channels/dingtalk/callback',
  items: [
    {
      id: 'binding',
      target_id: 'bot:owner',
      account_ref: 'robot',
      env: 'pre',
      status: 'active',
      created_at: null,
      managed_channel_id: null,
      config: {
        client_id: 'app',
        forward_sender_identity: true,
        final_display: 'final_only',
        send_mode: { mode: 'streaming_card', card_template_id: 'card' },
      },
    },
  ],
};
beforeEach(() => {
  jest.clearAllMocks();
  jest.spyOn(botBcnChannelService, 'list').mockResolvedValue(data);
  jest.spyOn(botBcnChannelService, 'remove').mockResolvedValue(undefined);
  globalThis.fetch = jest.fn();
});

afterEach(() => {
  jest.restoreAllMocks();
  globalThis.fetch = originalFetch;
  useErrorNotifyStore.getState().reset();
  useLoginRedirectStore.getState().reset();
});

test('只读模式仍可查看真实绑定信息，但不能新建删除或切换状态', async () => {
  render(<BcnChannelPanel botId="bot" ownerId="owner" editable={false} />);
  expect(await screen.findByText('robot')).toBeInTheDocument();
  expect(screen.getByText(data.callback_url)).toBeInTheDocument();
  expect(screen.getByText('pre')).toBeInTheDocument();
  expect(screen.queryByRole('switch')).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: '新建配置' })).toBeDisabled();
  expect(screen.queryByRole('button', { name: '删除' })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '查看' }));
  expect(screen.getByRole('dialog')).toHaveTextContent('app_key');
  expect(screen.getByRole('dialog')).toHaveTextContent('card');
  expect(screen.queryByRole('button', { name: '保存' })).not.toBeInTheDocument();
});

test('加载失败明确提供重试，不能显示为暂无绑定', async () => {
  jest.mocked(botBcnChannelService.list).mockRejectedValueOnce(new Error('upstream failed'));
  render(<BcnChannelPanel botId="bot" ownerId="owner" editable />);
  expect(await screen.findByText('BCN 渠道加载失败')).toBeInTheDocument();
  expect(screen.queryByText('暂无机器人绑定')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '重试' }));
  expect(await screen.findByText('robot')).toBeInTheDocument();
});

test('删除使用字符串 BCN ID，成功后重新查询', async () => {
  render(<BcnChannelPanel botId="bot" ownerId="owner" editable />);
  fireEvent.click(await screen.findByRole('button', { name: '删除' }));
  fireEvent.click(screen.getByRole('button', { name: '确定' }));
  await waitFor(() => expect(botBcnChannelService.remove).toHaveBeenCalledWith('bot', 'owner', 'binding'));
  await waitFor(() => expect(botBcnChannelService.list).toHaveBeenCalledTimes(2));
});

function reply(status: number, body: unknown) {
  jest.mocked(fetch).mockResolvedValueOnce({
    status,
    ok: status >= 200 && status < 300,
    headers: new Headers({ 'Content-Type': 'application/json' }),
    json: async () => body,
  } as Response);
}

async function submitBinding() {
  render(<BcnChannelPanel botId="bot" ownerId="owner" editable />);
  await screen.findByText('robot');
  fireEvent.click(screen.getByRole('button', { name: '新建配置' }));
  fireEvent.change(screen.getByPlaceholderText('钉钉开放平台 Robot Code'), { target: { value: 'robot' } });
  fireEvent.change(screen.getByPlaceholderText('请输入 app_key'), { target: { value: 'app' } });
  fireEvent.change(screen.getByPlaceholderText('请输入 app_secret'), { target: { value: 'test-secret' } });
  fireEvent.click(screen.getByRole('button', { name: '保存' }));
}

test('Robot Code 已绑定时在表单内给出解绑指引，保留输入，改正后可重新提交', async () => {
  reply(409, { code: 409000, message: 'Channel binding conflict', data: null });
  await submitBinding();
  const alert = await screen.findByRole('alert');
  expect(alert).toHaveTextContent('Robot Code');
  expect(alert).toHaveTextContent('已绑定');
  expect(alert).toHaveTextContent('解绑');
  expect(screen.getByPlaceholderText('请输入 app_secret')).toHaveValue('test-secret');
  expect(useErrorNotifyStore.getState().queue).toHaveLength(0);
  expect(toast.success).not.toHaveBeenCalled();
  expect(botBcnChannelService.list).toHaveBeenCalledTimes(1);

  fireEvent.change(screen.getByPlaceholderText('钉钉开放平台 Robot Code'), { target: { value: 'new-robot' } });
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  reply(201, { code: 201000, data: { id: 'new-binding' } });
  fireEvent.click(screen.getByRole('button', { name: '保存' }));
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  expect(toast.success).toHaveBeenCalledTimes(1);
  expect(botBcnChannelService.list).toHaveBeenCalledTimes(2);
});

test.each([
  ['bot', '研发助手', 'bot:entity-1', 'Bot「研发助手」'],
  ['group', '研发协作群', 'grp_7', 'BCN 协作群「研发协作群」'],
  ['group', null, 'grp_8', 'BCN 协作群「未命名」'],
] as const)('冲突时显示原 %s 的名称和完整 ID', async (type, name, id, expected) => {
  reply(409, {
    code: 409000,
    message: 'Channel binding conflict',
    data: { error_code: 'channel_binding_conflict', conflicting_target: { type, name, id } },
  });
  await submitBinding();
  const alert = await screen.findByRole('alert');
  expect(alert).toHaveTextContent(`${expected}（ID：${id}）`);
  expect(alert).toHaveTextContent(type === 'bot' ? '渠道管理' : '钉钉机器人配置');
  expect(alert).toHaveTextContent('解绑');
  expect(alert).not.toHaveTextContent('test-secret');
  expect(useErrorNotifyStore.getState().queue).toHaveLength(0);
  expect(fetch).toHaveBeenCalledTimes(1);
});

test('无法识别原绑定目标时只显示解绑指引', async () => {
  reply(409, {
    message: 'Channel binding conflict',
    data: { conflicting_target: { type: 'unknown', name: 'Private', id: 'hidden' } },
  });
  await submitBinding();
  const alert = await screen.findByRole('alert');
  expect(alert).toHaveTextContent('已绑定');
  expect(alert).not.toHaveTextContent(/Private|hidden/);
});

test.each([
  [409, { message: '绑定渠道失败', data: { error_code: 'channel_binding_conflict' } }, '已绑定'],
  [200, { code: 409000, message: 'Channel binding conflict' }, '已绑定'],
  [200, { code: 409000, message: '绑定渠道失败' }, '绑定冲突'],
  [409, { message: 'Conflict' }, '绑定冲突'],
  [409, { detail: '当前 Bot 暂不可编辑' }, '当前 Bot 暂不可编辑'],
  [409, { message: 'Bot ID is ambiguous; provide entity_id' }, '无法确定要绑定的 Bot'],
  [403, { message: 'Forbidden' }, '权限'],
  [422, { message: 'Invalid request' }, '绑定参数有误'],
  [422, { message: '卡片模板不存在' }, '卡片模板不存在'],
  [423, { message: 'Edit lock required', data: { holder_name: '小明' } }, '小明'],
  [502, { message: 'Channel synchronization failed' }, '同步'],
] as const)('创建失败只显示相应原因（%i %j）', async (status, body, message) => {
  reply(status, body);
  await submitBinding();
  expect(await screen.findByRole('alert')).toHaveTextContent(message);
  expect(useErrorNotifyStore.getState().queue).toHaveLength(0);
  expect(toast.success).not.toHaveBeenCalled();
});

test('登录失效时保留表单并交由全局登录流程处理', async () => {
  reply(401, { code: 401000, message: 'Unauthorized' });
  await submitBinding();
  await waitFor(() => expect(useLoginRedirectStore.getState().pendingLogin).toBeDefined());
  expect(screen.getByRole('button', { name: '保存' })).toBeEnabled();
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  expect(useErrorNotifyStore.getState().queue).toHaveLength(0);
});
