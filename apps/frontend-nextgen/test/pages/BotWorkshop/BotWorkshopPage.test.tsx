/** @jest-environment jsdom */
// bot-workshop 一级页挂载边界测试:
// - 骨架屏只接管「无可展示列表」的首次加载;已有数据的后台刷新(身份/空间初始化级联
//   触发的二次非静默 load)必须保持 BotTable 连续挂载,避免表格被骨架屏替换导致卸载
//   —— 卸载会中断行内引擎版本探测等请求(表现为 engine-version GET 被取消后重发)。
// - 首次加载(无数据)仍显示骨架屏,不渲染表格。
import BotWorkshopPage from '@/pages/BotWorkshop';
import type { BotDomain } from '@/services/botWorkshop';
import { describe, expect, it, jest } from '@jest/globals';
import '@testing-library/jest-dom';
import '@testing-library/jest-dom/jest-globals';
import { render, screen } from '@testing-library/react';

// jest 工厂引用外部变量必须 mock 前缀(见 jest.mock hoisting 限制)。
const mockWorkshop = { value: undefined as unknown as Record<string, unknown> };

// 每次 BotTable 真正挂载时 +1;断言「后台刷新不重挂载」用(非重渲染计数)。
const mockTableMountCounter = jest.fn();

// 页面及其传递依赖经 @umijs/max 取 history;测试内不需要真实路由栈。
// 工厂在 import 阶段求值,@jest/globals 的 jest 绑定尚未初始化 → 只能用普通 no-op 函数。
jest.mock('@umijs/max', () => ({ history: { push: () => undefined, replace: () => undefined } }));

jest.mock('@/hooks/useBotWorkshop', () => ({
  // eslint-disable-next-line @typescript-eslint/no-explicit-any -- 页面只消费字段,以 any 塑形降低样板
  useBotWorkshop: () => (mockWorkshop.value as any),
}));

jest.mock('@/hooks/useServiceBotEvalMenuVisibility', () => ({
  useServiceBotEvalMenuVisibility: (bots: unknown) => bots,
}));

// 重型子组件以标记桩替换:测试只关心骨架屏/表格的挂载切换,不关心子组件内部。
jest.mock('@/components/BotWorkshop/BotCard', () => {
  const React = require('react');
  const BotTableStub = function BotTableStub() {
    React.useEffect(mockTableMountCounter, []);
    return React.createElement('div', { 'data-testid': 'bot-table' });
  };
  return { __esModule: true, default: BotTableStub };
});

jest.mock('@/components/BotWorkshop/BotCard/BotTableSkeleton', () => {
  const React = require('react');
  return {
    __esModule: true,
    default: () => React.createElement('div', { 'data-testid': 'bot-table-skeleton' }),
  };
});

jest.mock('@/components/BotWorkshop/BotWorkshopToolbar', () => {
  const React = require('react');
  return {
    __esModule: true,
    default: () => React.createElement('div', { 'data-testid': 'bot-workshop-toolbar' }),
  };
});

jest.mock('@/components/BotWorkshop/CreateBotModal', () => {
  const React = require('react');
  return {
    __esModule: true,
    default: () => React.createElement('div', { 'data-testid': 'create-bot-modal' }),
  };
});

jest.mock('@/components/BotWorkshop/CopyBotModal', () => {
  const React = require('react');
  return {
    __esModule: true,
    default: () => React.createElement('div', { 'data-testid': 'copy-bot-modal' }),
  };
});

jest.mock('@/components/BotWorkshop/BotAccessModal', () => {
  const React = require('react');
  const stub = () => React.createElement('div', { 'data-testid': 'BotAccessModal' });
  return { __esModule: true, BotAccessModal: stub, default: stub };
});

jest.mock('@/components/BotWorkshop/ContainerInstancesModal', () => {
  const React = require('react');
  const stub = () => React.createElement('div', { 'data-testid': 'ContainerInstancesModal' });
  return { __esModule: true, ContainerInstancesModal: stub, default: stub };
});

jest.mock('@/components/BotWorkshop/ExternalBotPanel', () => {
  const React = require('react');
  const stub = () => React.createElement('div', { 'data-testid': 'ExternalBotPanel' });
  return { __esModule: true, ExternalBotPanel: stub, default: stub };
});


jest.mock('@/components/BotWorkshop/BotBasicInfoDrawer', () => {
  const React = require('react');
  const stub = () => React.createElement('div', { 'data-testid': 'bot-basic-info-drawer' });
  return { __esModule: true, BotBasicInfoDrawer: stub, default: stub };
});

jest.mock('@/components/BotWorkshop/ServiceBotEvaluation/ServiceBotEvalGateBlockedModal', () => {
  const React = require('react');
  const stub = () => React.createElement('div', { 'data-testid': 'service-bot-eval-gate-blocked-modal' });
  return { __esModule: true, ServiceBotEvalGateBlockedModal: stub, default: stub };
});

jest.mock('@/components/CollaborationPrivacy/BotGeneralConfigDialog', () => {
  const React = require('react');
  const stub = () => React.createElement('div', { 'data-testid': 'bot-general-config-dialog' });
  return { __esModule: true, BotGeneralConfigDialog: stub, default: stub };
});

jest.mock('@/components/BotWorkshop/BotManagementTabs', () => {
  const React = require('react');
  const stub = () => React.createElement('div', { 'data-testid': 'bot-management-tabs' });
  return { __esModule: true, BotManagementTabs: stub, default: stub };
});

const noop = () => undefined;
const baseBot = {
  id: 'default',
  name: '默认 Bot',
  ownerId: '435979',
} as unknown as BotDomain;

function buildWorkshop(overrides: Record<string, unknown>) {
  return {
    items: [],
    total: undefined,
    page: 1,
    pageSize: 20,
    keyword: '',
    engine: '',
    deployment: undefined,
    serviceMode: undefined,
    loading: false,
    error: undefined,
    currentSpaceKind: 'personal',
    currentUserId: '435979',
    containerUserId: '435979',
    copyBot: undefined,
    copying: false,
    awaitingDetail: false,
    copyAuthorization: undefined,
    createScenario: undefined,
    creating: false,
    authorization: undefined,
    createSpaces: [],
    access: { mode: undefined, bot: undefined, spaces: [], members: [], loading: false },
    collaborators: [],
    setKeyword: noop,
    setEngine: noop,
    setDeployment: noop,
    setServiceMode: noop,
    setPage: noop,
    setPageSize: noop,
    openCreateCloud: noop,
    openCreateLocal: noop,
    closeCreate: noop,
    submitCreate: jest.fn(),
    closeCopy: noop,
    submitCopy: jest.fn(),
    closeAccess: noop,
    retry: jest.fn(),
    openDetail: noop,
    openConversation: noop,
    openLogs: noop,
    openTaskInstances: noop,
    openAuthorize: noop,
    openCopy: noop,
    retryCopy: jest.fn(),
    claimLock: noop,
    releaseLock: noop,
    openHealthCheck: noop,
    openSpaceChange: noop,
    canEnterDetail: () => true,
    canOpenConversation: () => true,
    canOpenTaskInstances: () => true,
    canViewContainers: () => true,
    canChangeSpace: () => false,
    canRestartContainer: () => false,
    getCopyAvailability: () => undefined,
    getHealthCheckAvailability: () => undefined,
    inventoryActionFor: () => undefined,
    collaborationModeFor: () => undefined,
    logActionFor: () => undefined,
    ...overrides,
  };
}

describe('BotWorkshop 一级页表格挂载策略', () => {
  it('首次加载(无列表数据)时显示骨架屏,不渲染表格', () => {
    mockWorkshop.value = buildWorkshop({ loading: true, items: [] });
    render(<BotWorkshopPage />);
    expect(screen.getByTestId('bot-table-skeleton')).toBeInTheDocument();
    expect(screen.queryByTestId('bot-table')).not.toBeInTheDocument();
  });

  it('已有数据时的后台刷新保持表格连续挂载,不再被骨架屏替换', () => {
    mockWorkshop.value = buildWorkshop({ loading: false, items: [baseBot] });
    const { rerender } = render(<BotWorkshopPage />);
    expect(mockTableMountCounter).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId('bot-table-skeleton')).not.toBeInTheDocument();

    // 模拟身份/空间初始化级联触发的二次非静默 load:loading 翻真但数据仍在 → 表格不得被替换。
    mockWorkshop.value = buildWorkshop({ loading: true, items: [baseBot] });
    rerender(<BotWorkshopPage />);
    expect(screen.getByTestId('bot-table')).toBeInTheDocument();
    expect(screen.queryByTestId('bot-table-skeleton')).not.toBeInTheDocument();
    expect(mockTableMountCounter).toHaveBeenCalledTimes(1);
  });
});
