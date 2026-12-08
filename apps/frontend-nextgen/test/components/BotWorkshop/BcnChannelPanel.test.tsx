/** @jest-environment jsdom */
import { BcnChannelPanel } from '@/components/BotWorkshop/Editor/BcnChannelPanel';
import { botBcnChannelService, type BcnBotBindingsDto } from '@/services/botWorkshop/botBcnChannelService';
import '@testing-library/jest-dom';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

jest.mock('@/services/botWorkshop/botBcnChannelService', () => ({
  botBcnChannelService: { list: jest.fn(), create: jest.fn(), remove: jest.fn() },
}));
jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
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
  jest.mocked(botBcnChannelService.list).mockResolvedValue(data);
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
