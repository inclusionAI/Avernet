/** @jest-environment jsdom */
import BotHealthCheckPage from '@/pages/BotWorkshop/HealthCheck';
import '@testing-library/jest-dom';
import { render, screen } from '@testing-library/react';

jest.mock('@umijs/max', () => ({
  useLocation: () => ({ search: '?id=bot-1' }),
  history: { push: jest.fn() },
}));

jest.mock('@/hooks/useBotWorkshopEditorIdentity', () => ({
  useBotWorkshopRequestIdentity: () => ({ ready: true, loading: false, error: undefined, userId: 'u1' }),
}));

jest.mock('@/hooks/useBotWorkshopDetail', () => ({
  useBotWorkshopDetail: () => ({
    bot: {
      id: 'bot-1',
      name: '测试 Bot',
      runtime: { engine: 'openclaw', visibleInOpenCore: true },
      deployment: 'cloud',
    },
    loading: false,
    error: undefined,
    capability: {
      dimensions: ['configuration'],
      showRadar: false,
      showLogDetails: false,
      showRawSnapshot: false,
    },
  }),
}));

jest.mock('@/hooks/useBotHealthCheck', () => ({
  useBotHealthCheck: () => ({
    summary: undefined,
    loading: false,
    checking: false,
    error: undefined,
    refresh: jest.fn(),
    openHealthCheck: jest.fn(),
    target: undefined,
  }),
}));

jest.mock('@/services/botHealthCheck', () => ({
  botHealthCheckService: {
    toTarget: () => ({ botId: 'bot-1', userId: 'u1', context: {} }),
  },
}));

it('以编辑页一致的头像、名称、返回按钮渲染健康检查页', () => {
  render(<BotHealthCheckPage />);

  expect(screen.getByLabelText('返回 Bot 管理')).toBeInTheDocument();
  expect(screen.getByText('测试 Bot')).toBeInTheDocument();
});

// 需求 2026120100121120499：「健康检查」升级为「智能进化」的常驻迁移通告横幅。
it('顶部常驻展示升级为「智能进化」的下线通告横幅', () => {
  render(<BotHealthCheckPage />);

  expect(
    screen.getByText(/「健康检查」已升级为/u, { exact: false }),
  ).toBeInTheDocument();
  expect(
    screen.getByText(/原「健康检查」功能将于 12 月 10 日下线，如有特殊需求，请联系平台方沟通。/u),
  ).toBeInTheDocument();
  expect(screen.getByRole('link', { name: '「智能进化」' })).toHaveAttribute(
    'href',
    '/evolution-factory',
  );
});
