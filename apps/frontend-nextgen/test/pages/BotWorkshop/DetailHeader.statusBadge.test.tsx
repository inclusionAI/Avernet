/** @jest-environment jsdom */

import { DetailHeader } from '@/pages/BotWorkshop/Detail/DetailHeader';
import type { BotDomain, BotRuntimeStage } from '@/domain/botWorkshop';
import '@testing-library/jest-dom';
import { render, screen } from '@testing-library/react';

jest.mock('@/services/botWorkshop/botAvatarGenerator', () => ({
  generateBotAvatar: () => 'data:image/svg+xml,avatar',
}));

const makeBot = (overrides: Partial<BotDomain>): BotDomain =>
  ({
    id: 'bot-1',
    name: '测试 Bot',
    ownership: 'personal',
    spaceKind: 'personal',
    deployment: 'cloud',
    serviceMode: 'single',
    canUpgradeToService: false,
    lifecycle: 'draft',
    runtime: { engine: 'openclaw', visibleInOpenCore: true },
    completeness: { ratio: 1, missing: [] },
    warnings: [],
    actions: [],
    disabledActions: {},
    ...overrides,
  }) as BotDomain;

const renderHeader = (bot: BotDomain, runtimeStage?: BotRuntimeStage) =>
  render(
    <DetailHeader
      bot={bot}
      runtimeStage={runtimeStage}
      editable={false}
      isOwner={false}
      debugOpen={false}
      saving={false}
      onBack={jest.fn()}
      onOpenDebug={jest.fn()}
      onSaveBasic={jest.fn()}
      onReload={jest.fn()}
    />,
  );

// 需求 2026120100121120499：bot 名称右侧标识当前打开 Bot 的运行状态（草稿/试运行/正式运行）。
test('草稿 Bot 在名称右侧展示「草稿」状态徽标', () => {
  renderHeader(makeBot({ lifecycle: 'draft' }));
  expect(screen.getByText('草稿')).toBeInTheDocument();
  expect(screen.getByText('测试 Bot')).toBeInTheDocument();
});

test('正式运行 Bot 展示「正式运行」状态徽标', () => {
  renderHeader(makeBot({ lifecycle: 'running' }));
  expect(screen.getByText('正式运行')).toBeInTheDocument();
});

test('服务 Bot 试运行阶段展示「试运行」状态徽标', () => {
  renderHeader(makeBot({ serviceMode: 'service', lifecycle: 'draft' }), 'verify');
  expect(screen.getByText('试运行')).toBeInTheDocument();
  expect(screen.queryByText('草稿')).not.toBeInTheDocument();
});

test('服务 Bot 正式运行阶段优先于详情接口的草稿生命周期展示', () => {
  renderHeader(makeBot({ serviceMode: 'service', lifecycle: 'draft' }), 'online');
  expect(screen.getByText('正式运行')).toBeInTheDocument();
  expect(screen.queryByText('草稿')).not.toBeInTheDocument();
});

test('非服务 Bot 不受路由运行阶段影响，继续展示自身生命周期', () => {
  renderHeader(makeBot({ serviceMode: 'non-service', lifecycle: 'draft' }), 'online');
  expect(screen.getByText('草稿')).toBeInTheDocument();
  expect(screen.queryByText('正式运行')).not.toBeInTheDocument();
});
