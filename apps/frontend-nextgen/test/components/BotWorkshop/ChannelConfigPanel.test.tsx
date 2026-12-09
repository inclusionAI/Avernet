/** @jest-environment jsdom */

import { ChannelConfigPanel } from '@/components/BotWorkshop/Editor/ChannelConfigPanel';
import { useBotBcnChannels } from '@/hooks/useBotBcnChannels';
import '@testing-library/jest-dom';
import { fireEvent, render, screen } from '@testing-library/react';

const mockBcnQuery = {
  data: {
    target_id: 'bot:owner',
    callback_url: 'https://example.test/channels/dingtalk/callback',
    items: [
      {
        id: 'binding-2',
        target_id: 'bot:owner',
        account_ref: 'robot-2',
        env: 'pre',
        status: 'active',
        created_at: null,
        managed_channel_id: null,
        config: {
          robot_code: 'robot-2',
          client_id: 'ding-app-2',
          forward_sender_identity: true,
          final_display: 'final_only',
          send_mode: { mode: 'normal' },
        },
      },
    ],
  },
  loading: false,
  pending: false,
  error: '',
  reload: jest.fn(),
  create: jest.fn(),
  remove: jest.fn(),
};
jest.mock('@/hooks/useBotBcnChannels', () => ({ useBotBcnChannels: jest.fn(() => mockBcnQuery) }));

beforeEach(() => {
  jest.clearAllMocks();
  HTMLElement.prototype.hasPointerCapture = jest.fn(() => false);
  HTMLElement.prototype.setPointerCapture = jest.fn();
  HTMLElement.prototype.releasePointerCapture = jest.fn();
  HTMLElement.prototype.scrollIntoView = jest.fn();
});

const engineProps = {
  botId: 'bot',
  ownerId: 'owner',
  editable: true,
  channels: [],
  onCreate: jest.fn(),
  onUpdate: jest.fn(),
  onToggle: jest.fn(),
  onDelete: jest.fn(),
};

test.each(['openclaw', 'aicoding', 'hermes'])('引擎 %s 保持现有 BCN 入口和按需加载', (engine) => {
  render(<ChannelConfigPanel {...engineProps} engine={engine} />);
  expect(useBotBcnChannels).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('tab', { name: '基于BCN' }));
  expect(useBotBcnChannels).toHaveBeenCalledWith('bot', 'owner');
});

test.each(['teclaw', ' TEClaw '])('引擎 %s 保留普通渠道，不展示或加载 BCN', (engine) => {
  render(<ChannelConfigPanel {...engineProps} engine={engine} />);
  expect(screen.queryByRole('tablist')).not.toBeInTheDocument();
  expect(screen.queryByText('基于BCN')).not.toBeInTheDocument();
  expect(useBotBcnChannels).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: '新建配置' }));
  expect(screen.getByRole('dialog')).toHaveTextContent('基于开源插件');
  expect(screen.getByText('场景描述')).toBeInTheDocument();
  expect(screen.queryByText('Robot Code')).not.toBeInTheDocument();
});

test('已选 BCN 时切换到 TeClaw 也立即卸载 BCN，普通渠道继续可用', () => {
  const { rerender } = render(<ChannelConfigPanel {...engineProps} engine="openclaw" />);
  fireEvent.click(screen.getByRole('tab', { name: '基于BCN' }));
  expect(useBotBcnChannels).toHaveBeenCalledWith('bot', 'owner');
  jest.mocked(useBotBcnChannels).mockClear();
  rerender(<ChannelConfigPanel {...engineProps} engine="teclaw" />);
  expect(screen.queryByRole('tablist')).not.toBeInTheDocument();
  expect(screen.queryByText('查看钉钉机器人绑定')).not.toBeInTheDocument();
  expect(screen.queryByText(mockBcnQuery.data.callback_url)).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: '新建配置' })).toBeEnabled();
  expect(useBotBcnChannels).not.toHaveBeenCalled();
});

test('已有渠道可进入编辑并回显后端配置', () => {
  render(
    <ChannelConfigPanel
      editable
      channels={[
        {
          id: 1,
          type: 'dingding',
          bindingMode: 'plugin',
          description: '研发群',
          status: 'active',
          clientId: 'ding-app-1',
          hasSecret: true,
          enableStreamingCards: true,
          cardTemplateId: 'tpl-1',
          dmPolicy: 'open',
          allowlist: ['1001'],
          replyToMessage: true,
          aixEnable: true,
          includeSenderName: true,
        },
      ]}
      onCreate={jest.fn()}
      onUpdate={jest.fn()}
      onToggle={jest.fn()}
      onDelete={jest.fn()}
    />,
  );

  fireEvent.click(screen.getByRole('button', { name: '编辑研发群' }));
  expect(screen.getByRole('dialog')).toHaveTextContent('编辑钉钉渠道');
  expect(screen.getByDisplayValue('ding-app-1')).toBeInTheDocument();
  expect(screen.getByDisplayValue('tpl-1')).toBeInTheDocument();
  expect(screen.getByPlaceholderText('留空则保持原 app_secret')).toBeInTheDocument();
});

test('BCN 独立展示绑定、回调和只读详情，不复用插件启停和编辑', () => {
  render(
    <ChannelConfigPanel
      editable
      botId="bot"
      ownerId="owner"
      channels={[
        {
          id: 2,
          type: 'dingding',
          bindingMode: 'bcn_gateway',
          description: '协作群',
          status: 'inactive',
          clientId: 'ding-app-2',
          hasSecret: true,
          robotCode: 'robot-2',
          enableStreamingCards: false,
          dmPolicy: 'open',
          allowlist: ['*'],
          replyToMessage: true,
          aixEnable: true,
          includeSenderName: true,
          groupChatScope: 'conversation_shared',
          outboundVisibility: 'lead_only',
        },
      ]}
      onCreate={jest.fn()}
      onUpdate={jest.fn()}
      onToggle={jest.fn()}
      onDelete={jest.fn()}
    />,
  );

  expect(screen.getByRole('tab', { name: '基于开源插件' })).toBeInTheDocument();
  fireEvent.click(screen.getByRole('tab', { name: '基于BCN' }));
  expect(screen.getByText('https://example.test/channels/dingtalk/callback')).toBeInTheDocument();
  expect(screen.getByText('pre')).toBeInTheDocument();
  expect(screen.queryByRole('switch')).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '编辑协作群' })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '查看' }));
  expect(screen.getByRole('dialog')).toHaveTextContent('查看钉钉机器人绑定');
  expect(screen.getByText('透传钉钉发送人身份')).toBeInTheDocument();
  expect(screen.queryByText('群聊会话模式')).not.toBeInTheDocument();
});

test('服务 Bot 新建开源插件渠道使用旧版字段集', () => {
  render(
    <ChannelConfigPanel
      editable
      serviceBot
      channels={[]}
      onCreate={jest.fn()}
      onUpdate={jest.fn()}
      onToggle={jest.fn()}
      onDelete={jest.fn()}
    />,
  );

  fireEvent.click(screen.getByRole('button', { name: '新建配置' }));

  expect(screen.getByText('场景描述')).toBeInTheDocument();
  expect(screen.getByText('生效环境')).toBeInTheDocument();
  expect(screen.getByText('app_key')).toBeInTheDocument();
  expect(screen.getByText('app_secret')).toBeInTheDocument();
  expect(screen.getByText('启用钉钉端流式输出')).toBeInTheDocument();
  expect(screen.queryByText('私聊策略')).not.toBeInTheDocument();
  expect(screen.queryByText('用户白名单')).not.toBeInTheDocument();
});

test('新建 BCN 渠道使用旧版字段集', () => {
  render(
    <ChannelConfigPanel
      editable
      botId="bot"
      ownerId="owner"
      channels={[]}
      onCreate={jest.fn()}
      onUpdate={jest.fn()}
      onToggle={jest.fn()}
      onDelete={jest.fn()}
    />,
  );

  fireEvent.click(screen.getByRole('tab', { name: '基于BCN' }));
  fireEvent.click(screen.getByRole('button', { name: '新建配置' }));

  expect(screen.getByText('Robot Code')).toBeInTheDocument();
  expect(screen.getByText('透传钉钉发送人身份')).toBeInTheDocument();
  expect(screen.getByText('仅输出最终消息')).toBeInTheDocument();
  expect(screen.getByText('app_key')).toBeInTheDocument();
  expect(screen.getByText('app_secret')).toBeInTheDocument();
  expect(screen.queryByText('群聊会话模式')).not.toBeInTheDocument();
  expect(screen.queryByText('主动消息可见范围')).not.toBeInTheDocument();
});

test('按老版渠道表格展示草稿环境、机器人标识、状态和操作', () => {
  render(
    <ChannelConfigPanel
      editable
      channels={[
        {
          id: 3,
          type: 'dingding',
          bindingMode: 'plugin',
          description: '发布通知群',
          status: 'active',
          clientId: 'ding-app-3',
          hasSecret: true,
          enableStreamingCards: false,
          dmPolicy: 'open',
          allowlist: ['*'],
          replyToMessage: true,
          aixEnable: true,
          includeSenderName: true,
          createdAt: '2026-09-10T08:00:00Z',
        },
      ]}
      onCreate={jest.fn()}
      onUpdate={jest.fn()}
      onToggle={jest.fn()}
      onDelete={jest.fn()}
    />,
  );

  expect(screen.getByText('场景描述')).toBeInTheDocument();
  expect(screen.getByText('绑定环境')).toBeInTheDocument();
  expect(screen.getByText('机器人 ID')).toBeInTheDocument();
  expect(screen.getByText('草稿态')).toBeInTheDocument();
  expect(screen.getByText('ding-app-3')).toBeInTheDocument();
});
