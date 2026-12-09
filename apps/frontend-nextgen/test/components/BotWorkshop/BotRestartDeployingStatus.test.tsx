/** @jest-environment jsdom */
import BotStatusCell from '@/components/BotWorkshop/BotCard/BotStatusCell';
import { mapBotDto } from '@/services/botWorkshop/botMapper';
import '@testing-library/jest-dom';
import { render, screen } from '@testing-library/react';

// 与既有 BotStatusCell 测试同口径：状态格不依赖复制态开关。
jest.mock('@/hooks/useBotWorkshopCopyHost', () => ({
  ...jest.requireActual('@/hooks/useBotWorkshopCopyHost'),
  BOT_COPY_FEATURE_ENABLED: false,
  useBotWorkshopCopyHost: () => ({ copyState: undefined }),
}));

function serviceBot(publishStatus: string) {
  return mapBotDto({
    bot_id: `service-${publishStatus.toLowerCase()}`,
    bot_name: `服务 Bot ${publishStatus}`,
    engine: 'openclaw',
    bot_type: 'service',
    kind: 'service',
    status: 'ACTIVE',
    owner_entity_id: '149608',
    publish: { id: 42, status: publishStatus, version: 7 },
    actions: ['view', 'restart_publish'],
  }).item;
}

// AC1/AC2 的可观察面：后端把记录停泊到 online_pub/validate_pub 后，列表状态格
// 必须真实渲染「部署中」。resolver 映射与列表刷新各有测试；这里固定状态格本身
// 的渲染结果，避免只验证映射而漏掉 UI 展示层回归。
describe('重启发布停泊态在列表状态格显示「部署中」', () => {
  test.each(['ONLINE_PUB', 'VALIDATE_PUB'])(
    'publish_status=%s 时 BotStatusCell 渲染「部署中」',
    (status) => {
      const item = serviceBot(status);
      expect(item.lifecycle).toBe('deploying');
      render(<BotStatusCell bot={item} />);
      expect(screen.getByText('部署中')).toBeInTheDocument();
    },
  );

  test('稳定态仍显示正式运行/试运行，停泊不回归', () => {
    const online = serviceBot('SUCCESS');
    expect(online.lifecycle).toBe('running');
    render(<BotStatusCell bot={online} />);
    expect(screen.getByText('正式运行')).toBeInTheDocument();
  });
});
