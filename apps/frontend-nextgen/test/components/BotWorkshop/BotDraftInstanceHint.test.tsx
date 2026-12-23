/** @jest-environment jsdom */
import BotStatusCell from '@/components/BotWorkshop/BotCard/BotStatusCell';
import { mapBotDto } from '@/services/botWorkshop/botMapper';
import '@testing-library/jest-dom';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

// 纯草稿服务 Bot 的实例异常子标：reset 退回草稿后源实例残留 FAILED（OpenSpec
// fix-draft-reset-lifecycle-precedence）。保留可编辑的草稿生命周期，明确提示容器失败。
jest.mock('@/hooks/useBotWorkshopCopyHost', () => ({
  ...jest.requireActual('@/hooks/useBotWorkshopCopyHost'),
  BOT_COPY_FEATURE_ENABLED: false,
  useBotWorkshopCopyHost: () => ({ copyState: undefined }),
}));

const pureDraft = mapBotDto({
  bot_id: 'service-20260528',
  bot_name: '纯草稿 Bot',
  engine: 'openclaw',
  bot_type: 'service',
  kind: 'service',
  status: 'FAILED',
  display_state: 'service_draft',
  owner_entity_id: '149608',
  live_version: null,
  publish: { id: 3276, status: 'draft', version: 3 },
  actions: ['view', 'edit', 'publish_staging', 'restart', 'delete'],
}).item;

test('纯草稿 + 源实例残留 FAILED：草稿仍可编辑，状态明确显示容器失败并提示恢复方式', async () => {
  expect(pureDraft.lifecycle).toBe('draft');
  render(<BotStatusCell bot={pureDraft} />);
  expect(screen.getByText('草稿容器部署失败')).toBeInTheDocument();
  expect(screen.queryByText('部署失败')).not.toBeInTheDocument();

  fireEvent.focus(screen.getByText('草稿容器部署失败'));
  await waitFor(() => {
    expect(screen.getByText('草稿实例异常，可通过操作菜单「重启」恢复')).toBeInTheDocument();
  });
});

test('纯草稿 + 实例健康（ACTIVE）：无实例异常 Tooltip', () => {
  const item = mapBotDto({
    bot_id: 'service-active', bot_name: '健康草稿', engine: 'openclaw',
    bot_type: 'service', kind: 'service', status: 'ACTIVE',
    display_state: 'service_draft', owner_entity_id: '149608',
    live_version: null, publish: { id: 3, status: 'draft', version: 1 },
    actions: ['view', 'edit'],
  }).item;
  expect(item.lifecycle).toBe('draft');
  render(<BotStatusCell bot={item} />);
  expect(screen.getByText('草稿')).toBeInTheDocument();
});
