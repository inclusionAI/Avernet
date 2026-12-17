/** @jest-environment jsdom */
import { BotGeneralConfigDialog } from '@/components/CollaborationPrivacy/BotGeneralConfigDialog';
import type { CollaborationBot, CollaborationPrivacyOverview } from '@/domain/collaborationPrivacy/types';
import * as identityModule from '@/hooks/useHumanIdentity';
import {
  getCurrentBotPublicRiskCheck,
  refreshBotPublicRiskCheck,
} from '@/services/backendApi/collaboration/collaborationBotPublicRiskController';
import {
  botCollaborationRepairService,
  type CollaborationRepairReport,
} from '@/services/botWorkshop/botCollaborationRepairService';
import { botEditorService } from '@/services/botWorkshop/botEditorService';
import { mapBotDto } from '@/services/botWorkshop/botMapper';
import { collaborationPrivacyService } from '@/services/collaborationPrivacy';
import * as botPolicy from '@/services/collaborationPrivacy/botPolicy';
import { useCollaborationPrivacyStore } from '@/stores/collaborationPrivacyStore';
import '@testing-library/jest-dom';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { toast } from 'sonner';

jest.mock('@umijs/max', () => ({ history: { push: jest.fn() } }));
// 避免通过 useHumanIdentity 透传加载 node_modules 中的 ESM 聊天适配器。
jest.mock('@tc-chat/adapters', () => ({}));
jest.mock('sonner', () => ({ toast: { success: jest.fn(), warning: jest.fn(), error: jest.fn() } }));
// 网络边界 mock，Hook 与共享 Store 使用真实实现（AC-34 竞态集成用例）。
jest.mock('@/services/botWorkshop/botCollaborationRepairService', () => ({
  botCollaborationRepairService: { repair: jest.fn(), pending: jest.fn() },
}));
// 风险动线网络边界与修复层同法：Hook/Store 走真实现，Controller 一律 mock。
jest.mock('@/services/backendApi/collaboration/collaborationBotPublicRiskController', () => ({
  createBotPublicRiskCheck: jest.fn(),
  getCurrentBotPublicRiskCheck: jest.fn(),
  getBotPublicRiskCheck: jest.fn(),
  refreshBotPublicRiskCheck: jest.fn(),
}));
// 好友名单(bot-friend-roster)分区已进 Owner 弹窗:本套件不断言其行为,
// 只需把它的网络边缘封成空名单,避免真实的分页/详情请求。
jest.mock('@/services/backendApi/collaboration/collaborationFriendConnectionController', () => ({
  listFriendConnections: jest.fn(async () => ({
    code: 20000,
    message: 'OK',
    data: { items: [], total: 0, page: 1, page_size: 100 },
    request_id: 'relations',
  })),
}));
jest.mock('@/services/backendApi/collaboration/collaborationBotController', () => ({
  queryCollaborationBots: jest.fn(async () => ({
    code: 20000,
    message: 'OK',
    data: { items: [] },
    request_id: 'details',
  })),
}));

const mockCapabilities = jest.fn();
jest.mock('@/capabilities', () => ({ getCapabilities: () => mockCapabilities() }));

const mockedUseHumanIdentity = jest.spyOn(identityModule, 'useHumanIdentity');
const mockRepair = jest.mocked(botCollaborationRepairService.repair);
const mockPending = jest.mocked(botCollaborationRepairService.pending);

const successReport: CollaborationRepairReport = {
  bot_id: 'bot-1',
  status: 'succeeded',
  items: [
    { component: 'ownership', status: 'succeeded', error_code: null },
    { component: 'profile', status: 'succeeded', error_code: null },
    { component: 'managers', status: 'succeeded', error_code: null },
  ],
};

const partialReport: CollaborationRepairReport = {
  ...successReport,
  status: 'partial_failed',
  items: [
    { component: 'ownership', status: 'succeeded', error_code: null },
    { component: 'profile', status: 'succeeded', error_code: null },
    { component: 'managers', status: 'unknown', error_code: 'delivery_timeout' },
  ],
};

const makeBot = (id: string, joinedBcn = true): CollaborationBot => ({
  id,
  name: '通用配置助手',
  engine: 'OpenClaw',
  joinedBcn,
  collaborationStatus: 'online',
  profilePublic: false,
  taskClaimingEnabled: false,
  dreamModelEnabled: false,
  publication: {
    user: { scope: 'all', organizationPaths: [] },
    bot: { scope: 'none', organizationPaths: [] },
  },
  pendingPublications: {},
  friendApproval: { mode: 'all', exemptOrganizationPaths: [] },
});

const overviewWithBot = (bot: CollaborationBot): CollaborationPrivacyOverview => ({
  currentUser: { displayName: '真实用户', employeeNumber: '900004', departmentPath: [] },
  organizationOptions: [],
  bots: [bot],
});

const rowBot = (spaceKind: 'personal' | 'team' = 'personal', overrides: Record<string, unknown> = {}) =>
  mapBotDto({
    bot_id: 'bot-1',
    bot_name: '通用配置助手',
    engine: 'openclaw',
    status: 'ACTIVE',
    owner_id: '900004',
    // 完整 BCS Bot ID 的创建锚点（与协作域 `bot-1:900004` 对齐）。
    entity_id: '900004',
    ...overrides,
    ...(spaceKind === 'team' ? { space: { space_id: '12', kind: 'team' } } : {}),
  }).item;

beforeEach(() => {
  Object.defineProperty(globalThis, 'ResizeObserver', {
    configurable: true,
    value: class ResizeObserverMock {
      observe() {}

      unobserve() {}

      disconnect() {}
    },
  });
  HTMLElement.prototype.hasPointerCapture = jest.fn(() => false);
  HTMLElement.prototype.setPointerCapture = jest.fn();
  HTMLElement.prototype.releasePointerCapture = jest.fn();
  HTMLElement.prototype.scrollIntoView = jest.fn();
  useCollaborationPrivacyStore.getState().reset();
  // 默认 Open Core 形态：发布审批组隐藏；internal 用例内显式覆盖 capability。
  // getPublicBotBackendEnabled 默认全栈开启：好友审批入口深链保持通知中心断言不变。
  mockCapabilities.mockReturnValue({
    getGeneralConfigPublishApprovalEnabled: () => ({ status: 'available', value: false }),
    getPublicBotBackendEnabled: () => true,
    getRestrictedPublicationScopeEnabled: () => ({ value: false }),
  });
  mockedUseHumanIdentity.mockReturnValue({
    status: 'ready',
    identity: { userId: '900004', displayName: '真实用户', online: true },
  });
  jest.spyOn(botEditorService, 'loadApproval').mockResolvedValue(false);
  jest.spyOn(botEditorService, 'saveApproval').mockResolvedValue({ data: { should_approval: false } } as never);
  // 独立 Policy 资源走网络边界默认成功（false），各用例可再覆盖。
  jest.spyOn(botPolicy, 'getBotPolicy').mockResolvedValue(false);
  jest.spyOn(botPolicy, 'patchBotPolicy').mockResolvedValue(false);
  mockPending.mockReturnValue(undefined);
  mockRepair.mockResolvedValue(successReport);
});

afterEach(() => {
  jest.clearAllMocks();
  useCollaborationPrivacyStore.getState().reset();
});

afterAll(() => {
  jest.restoreAllMocks();
});

describe('BotGeneralConfigDialog 公开设置弹窗（collab-permission-entry-migration AC-04~05/09~11）', () => {
  it('弹窗展示标题、副标题与 Bot 基础信息头，并渲染三组配置分区', async () => {
    jest.spyOn(collaborationPrivacyService, 'loadOverview').mockResolvedValue(overviewWithBot(makeBot('bot-1:900004')));

    render(<BotGeneralConfigDialog bot={rowBot()} onClose={jest.fn()} />);

    await waitFor(() => expect(screen.getByText('参与协作群聊')).toBeInTheDocument());

    expect(screen.getByRole('dialog')).toBeInTheDocument();
    expect(screen.getByText('公开设置')).toBeInTheDocument();
    expect(screen.getByText('管理该 Bot 在 BCN 网络中的协作状态及好友审批策略。')).toBeInTheDocument();
    expect(screen.getByText('通用配置助手')).toBeInTheDocument();
    expect(screen.getByText('openclaw')).toBeInTheDocument();
    expect(screen.getByText('Bot UUID')).toBeInTheDocument();
    // 验收修正：ID 显示协作域完整 UUID（含 :port 后缀），而非行数据 Bot ID。
    expect(screen.getByText('bot-1:900004')).toBeInTheDocument();
    expect(screen.queryByText('bot-1')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '复制 通用配置助手 的 Bot UUID' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 4, name: 'Bot 可见性' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 4, name: 'Bot 好友审批' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 4, name: '协作能力' })).toBeInTheDocument();
    expect(screen.getByText('公开 Bot 画像')).toBeInTheDocument();
    expect(screen.queryByText('任务认领')).not.toBeInTheDocument();
    expect(screen.queryByText('Dream Mode')).not.toBeInTheDocument();
  });

  it('加载中展示骨架占位（无障碍标签：正在加载公开设置）', async () => {
    jest.spyOn(collaborationPrivacyService, 'loadOverview').mockImplementation(() => new Promise(() => {}) as never);

    render(<BotGeneralConfigDialog bot={rowBot()} onClose={jest.fn()} />);

    expect(screen.getByLabelText('正在加载公开设置')).toBeInTheDocument();
  });

  it('主接口失败时展示整窗错误态与重试入口', async () => {
    jest.spyOn(collaborationPrivacyService, 'loadOverview').mockRejectedValue(new Error('网络异常'));

    render(<BotGeneralConfigDialog bot={rowBot()} onClose={jest.fn()} />);

    await waitFor(() => expect(screen.getByText('公开设置加载失败')).toBeInTheDocument());
    expect(screen.getByRole('button', { name: '重试' })).toBeInTheDocument();
  });

  it('协作数据未命中该 Bot 时分区降级提示，不整窗报错', async () => {
    jest.spyOn(collaborationPrivacyService, 'loadOverview').mockResolvedValue(overviewWithBot(makeBot('another-bot')));

    render(<BotGeneralConfigDialog bot={rowBot()} onClose={jest.fn()} />);

    await waitFor(() => expect(screen.getByText('未获取到该 Bot 的协作配置')).toBeInTheDocument());
    expect(screen.getByText('该 Bot 可能尚未加入 BCN 协作网络；可稍后重试。')).toBeInTheDocument();
    expect(screen.queryByText('公开设置加载失败')).not.toBeInTheDocument();
  });

  it('未加入 BCN 的 Bot 展示只读横幅', async () => {
    jest
      .spyOn(collaborationPrivacyService, 'loadOverview')
      .mockResolvedValue(overviewWithBot(makeBot('bot-1:900004', false)));

    render(<BotGeneralConfigDialog bot={rowBot()} onClose={jest.fn()} />);

    await waitFor(() => expect(screen.getAllByText('加入 BCN 后才能修改协作权限')).toHaveLength(2));
    const dialog = within(screen.getByRole('dialog'));
    expect(dialog.getAllByRole('switch')).toHaveLength(2);
    dialog.getAllByRole('switch').forEach((control) => expect(control).toBeDisabled());
  });

  it('桌面 Bot 隐藏面向用户的可见性、好友审批和好友名单，保留 Bot 协作配置', async () => {
    jest.spyOn(collaborationPrivacyService, 'loadOverview').mockResolvedValue(overviewWithBot(makeBot('bot-1:900004')));

    render(<BotGeneralConfigDialog bot={rowBot('personal', { bot_type: 'desktop' })} onClose={jest.fn()} />);

    await waitFor(() => expect(screen.getByText('参与协作群聊')).toBeInTheDocument());

    expect(screen.getByText('管理该 Bot 在 BCN 网络中的协作状态。')).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 4, name: 'Bot 可见性' })).toBeInTheDocument();
    expect(screen.queryByText('对用户可见性')).not.toBeInTheDocument();
    expect(screen.getByText('对 Bot 可见性')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { level: 4, name: 'Bot 好友审批' })).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { level: 4, name: '好友名单' })).not.toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 4, name: '协作能力' })).toBeInTheDocument();
  });
});

describe('BotGeneralConfigDialog Coding Bot 协作能力裁剪', () => {
  const codingBotRow = (capabilities: Record<string, unknown>) =>
    rowBot('personal', {
      engine: 'claude_code',
      template_type: 'generalCC',
      engine_properties: {
        template_config: { capabilities },
      },
    });

  it('模板未声明 BCN 时隐藏整个协作能力分组', async () => {
    jest.spyOn(collaborationPrivacyService, 'loadOverview').mockResolvedValue(overviewWithBot(makeBot('bot-1:900004')));

    const bot = codingBotRow({ member_management: true });
    expect(bot.runtime.isAgentCodingBot).toBe(true);
    expect(bot.runtime.bcnEnabled).toBe(false);

    render(<BotGeneralConfigDialog bot={bot} onClose={jest.fn()} />);

    await waitFor(() => expect(screen.getByText('Bot 可见性')).toBeInTheDocument());
    expect(screen.queryByRole('heading', { level: 4, name: '协作能力' })).not.toBeInTheDocument();
    expect(
      screen.queryByRole('switch', { name: /参与协作群聊|公开 Bot 画像|任务认领|Dream Mode/ }),
    ).not.toBeInTheDocument();
  });

  it('模板声明 BCN 时仅展示参与协作群聊', async () => {
    jest.spyOn(collaborationPrivacyService, 'loadOverview').mockResolvedValue(overviewWithBot(makeBot('bot-1:900004')));

    const bot = codingBotRow({ enable_bcn_network: true });
    expect(bot.runtime.bcnEnabled).toBe(true);

    render(<BotGeneralConfigDialog bot={bot} onClose={jest.fn()} />);

    await waitFor(() => expect(screen.getByText('参与协作群聊')).toBeInTheDocument());
    expect(screen.getByRole('heading', { level: 4, name: '协作能力' })).toBeInTheDocument();
    expect(screen.queryByText('公开 Bot 画像')).not.toBeInTheDocument();
    expect(screen.queryByText('任务认领')).not.toBeInTheDocument();
    expect(screen.queryByText('Dream Mode')).not.toBeInTheDocument();
  });
});

describe('发布审批组（collab-permission-entry-migration AC-06~08，SHAPE:INTERNAL × 团队空间）', () => {
  const internalCapabilities = {
    getGeneralConfigPublishApprovalEnabled: () => ({ status: 'available', value: true }),
    getPublicBotBackendEnabled: () => true,
  };

  it('internal × 团队空间 Bot：发布审批读取真实配置并可持久化切换（AC-06/07）', async () => {
    mockCapabilities.mockReturnValue(internalCapabilities);
    jest.spyOn(collaborationPrivacyService, 'loadOverview').mockResolvedValue(overviewWithBot(makeBot('bot-1:900004')));
    jest.mocked(botEditorService.loadApproval).mockResolvedValue(true);

    render(<BotGeneralConfigDialog bot={rowBot('team', { bot_type: 'service' })} onClose={jest.fn()} />);

    await waitFor(() => expect(screen.getByText('参与协作群聊')).toBeInTheDocument());

    // 组序：发布审批为首组，其后 Bot 可见性 / Bot 好友审批 / 好友名单（bot-friend-roster，Owner 可见）/ 协作能力。
    const sectionTitles = screen.getAllByRole('heading', { level: 4 }).map((heading) => heading.textContent);
    expect(sectionTitles).toEqual(['发布审批', 'Bot 可见性', 'Bot 好友审批', '好友名单', '协作能力']);

    const approvalSwitch = await screen.findByRole('switch', { name: '关闭共同编辑者发布需 Owner 审批' });
    fireEvent.click(approvalSwitch);
    await waitFor(() => expect(botEditorService.saveApproval).toHaveBeenCalledWith('bot-1', false, '900004'));
    expect(screen.getByRole('switch', { name: '开启共同编辑者发布需 Owner 审批' })).toBeInTheDocument();
  });

  it('internal × 个人空间 Bot：不渲染发布审批，Bot 可见性成为首组（AC-06 边界）', async () => {
    mockCapabilities.mockReturnValue(internalCapabilities);
    jest.spyOn(collaborationPrivacyService, 'loadOverview').mockResolvedValue(overviewWithBot(makeBot('bot-1:900004')));

    render(<BotGeneralConfigDialog bot={rowBot('personal')} onClose={jest.fn()} />);

    await waitFor(() => expect(screen.getByText('参与协作群聊')).toBeInTheDocument());

    expect(screen.queryByText('发布审批')).not.toBeInTheDocument();
    expect(screen.getAllByRole('heading', { level: 4 })[0].textContent).toBe('Bot 可见性');
  });

  it('internal × 团队空间个人 Bot：分区渲染但开关禁用置关并提示，不发审批配置请求', async () => {
    mockCapabilities.mockReturnValue(internalCapabilities);
    jest.spyOn(collaborationPrivacyService, 'loadOverview').mockResolvedValue(overviewWithBot(makeBot('bot-1:900004')));

    render(<BotGeneralConfigDialog bot={rowBot('team')} onClose={jest.fn()} />);

    await waitFor(() => expect(screen.getByText('参与协作群聊')).toBeInTheDocument());

    expect(screen.getByText('发布审批')).toBeInTheDocument();
    expect(screen.getByText('发布审批仅服务 Bot 可配置')).toBeInTheDocument();
    const approvalSwitch = screen.getByRole('switch', { name: '开启共同编辑者发布需 Owner 审批' });
    expect(approvalSwitch).toBeDisabled();
    expect(botEditorService.loadApproval).not.toHaveBeenCalled();
  });

  it('Open Core × 团队空间 Bot：不渲染发布审批（SHAPE:INTERNAL，AC-06）', async () => {
    // beforeEach 默认 Open Core 形态（capability value: false），无需覆盖。
    jest.spyOn(collaborationPrivacyService, 'loadOverview').mockResolvedValue(overviewWithBot(makeBot('bot-1:900004')));

    render(<BotGeneralConfigDialog bot={rowBot('team')} onClose={jest.fn()} />);

    await waitFor(() => expect(screen.getByText('参与协作群聊')).toBeInTheDocument());

    expect(screen.queryByText('发布审批')).not.toBeInTheDocument();
  });

  it('未加入 BCN 时发布审批开关仍可切换，不跟随只读（AC-08）', async () => {
    mockCapabilities.mockReturnValue(internalCapabilities);
    jest
      .spyOn(collaborationPrivacyService, 'loadOverview')
      .mockResolvedValue(overviewWithBot(makeBot('bot-1:900004', false)));

    render(<BotGeneralConfigDialog bot={rowBot('team', { bot_type: 'service' })} onClose={jest.fn()} />);

    await waitFor(() => expect(screen.getAllByText('加入 BCN 后才能修改协作权限')).toHaveLength(2));

    const approvalSwitch = screen.getByRole('switch', { name: '开启共同编辑者发布需 Owner 审批' });
    expect(approvalSwitch).toBeEnabled();
    fireEvent.click(approvalSwitch);
    await waitFor(() =>
      expect(screen.getByRole('switch', { name: '关闭共同编辑者发布需 Owner 审批' })).toBeInTheDocument(),
    );
    // 协作能力开关仍全部只读（排除发布审批开关）。
    const dialog = within(screen.getByRole('dialog'));
    const collaborationSwitches = dialog
      .getAllByRole('switch')
      .filter((control) => !control.getAttribute('aria-label')?.includes('共同编辑者发布'));
    expect(collaborationSwitches).toHaveLength(2);
    collaborationSwitches.forEach((control) => expect(control).toBeDisabled());
  });

  it('协作数据未命中该 Bot 时发布审批照常渲染（分区降级原则）', async () => {
    mockCapabilities.mockReturnValue(internalCapabilities);
    jest.spyOn(collaborationPrivacyService, 'loadOverview').mockResolvedValue(overviewWithBot(makeBot('another-bot')));

    render(<BotGeneralConfigDialog bot={rowBot('team')} onClose={jest.fn()} />);

    await waitFor(() => expect(screen.getByText('未获取到该 Bot 的协作配置')).toBeInTheDocument());
    expect(screen.getByText('发布审批')).toBeInTheDocument();
    expect(screen.getByRole('switch', { name: '开启共同编辑者发布需 Owner 审批' })).toBeInTheDocument();
  });

  it('关闭弹窗重新打开后重新读取持久化发布审批配置', async () => {
    mockCapabilities.mockReturnValue(internalCapabilities);
    jest.spyOn(collaborationPrivacyService, 'loadOverview').mockResolvedValue(overviewWithBot(makeBot('bot-1:900004')));

    const first = render(<BotGeneralConfigDialog bot={rowBot('team', { bot_type: 'service' })} onClose={jest.fn()} />);
    await waitFor(() => expect(screen.getByText('参与协作群聊')).toBeInTheDocument());
    fireEvent.click(screen.getByRole('switch', { name: '开启共同编辑者发布需 Owner 审批' }));
    await waitFor(() =>
      expect(screen.getByRole('switch', { name: '关闭共同编辑者发布需 Owner 审批' })).toBeInTheDocument(),
    );
    first.unmount();

    render(<BotGeneralConfigDialog bot={rowBot('team', { bot_type: 'service' })} onClose={jest.fn()} />);
    await waitFor(() => expect(screen.getByText('参与协作群聊')).toBeInTheDocument());
    expect(screen.getByRole('switch', { name: '开启共同编辑者发布需 Owner 审批' })).toBeInTheDocument();
    expect(botEditorService.loadApproval).toHaveBeenCalledTimes(2);
  });
});

describe('内部 Bot 协作能力修复行（AC-23/24/27/28/34）', () => {
  const codingBotRow = (capabilities: Record<string, unknown>) =>
    rowBot('personal', {
      engine: 'claude_code',
      template_type: 'generalCC',
      engine_properties: { template_config: { capabilities } },
    });

  it('Owner 点击「修复信息」按 Backend bot.id 与认证 Human 发起一次修复，在途禁用', async () => {
    let finish!: (report: CollaborationRepairReport) => void;
    mockRepair.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
    jest
      .spyOn(collaborationPrivacyService, 'loadOverview')
      .mockResolvedValue(overviewWithBot(makeBot('bot-1:900004')));

    render(<BotGeneralConfigDialog bot={rowBot()} onClose={jest.fn()} />);

    await waitFor(() => expect(screen.getByRole('button', { name: '修复信息' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: '修复信息' }));

    expect(mockRepair).toHaveBeenCalledTimes(1);
    expect(mockRepair).toHaveBeenCalledWith('bot-1', '900004');
    expect(screen.getByRole('button', { name: '修复中…' })).toBeDisabled();

    await act(async () => {
      finish(partialReport);
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(screen.getByText('归属：已修复')).toBeInTheDocument();
    expect(screen.getByText('基本资料：已修复')).toBeInTheDocument();
    expect(screen.getByText('协作者：结果未确认')).toBeInTheDocument();
    // 修复分项固定三项（backend 移出 caller_config），不再出现「调用配置」。
    expect(screen.queryByText(/调用配置：/)).not.toBeInTheDocument();
    // 分项结果已由列表承载，不再额外弹出错误提示。
    expect(toast.warning).toHaveBeenCalledTimes(1);
    expect(toast.error).not.toHaveBeenCalled();
  });

  it('修复成功后配置静默刷新，面板不切入加载骨架', async () => {
    let finish!: (report: CollaborationRepairReport) => void;
    mockRepair.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
    let refreshInFlight!: (value: ReturnType<typeof overviewWithBot>) => void;
    jest
      .spyOn(collaborationPrivacyService, 'loadOverview')
      .mockResolvedValueOnce(overviewWithBot(makeBot('bot-1:900004')))
      .mockImplementation(() => new Promise((resolve) => { refreshInFlight = resolve; }));

    render(<BotGeneralConfigDialog bot={rowBot()} onClose={jest.fn()} />);

    await waitFor(() => expect(screen.getByRole('button', { name: '修复信息' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: '修复信息' }));

    await act(async () => {
      finish(successReport);
      await Promise.resolve();
      await Promise.resolve();
    });

    // 刷新在途期间：内容保持展示，不出现整面板加载骨架。
    expect(screen.queryByLabelText('正在加载公开设置')).not.toBeInTheDocument();
    expect(screen.getByLabelText('修复 Bot 信息')).toBeInTheDocument();
    expect(refreshInFlight).toBeDefined();
  });

  it('请求失败只走全局错误提示一次，行内展示错误文案', async () => {
    mockRepair.mockRejectedValue(new Error('后端超时'));
    jest
      .spyOn(collaborationPrivacyService, 'loadOverview')
      .mockResolvedValue(overviewWithBot(makeBot('bot-1:900004')));

    render(<BotGeneralConfigDialog bot={rowBot()} onClose={jest.fn()} />);

    await waitFor(() => expect(screen.getByRole('button', { name: '修复信息' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: '修复信息' }));

    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('未能确认修复结果，请稍后重试'));
    expect(toast.error).toHaveBeenCalledTimes(1);
  });

  it.each([
    ['非 Owner', rowBot('personal', { owner_id: 'someone-else' })],
    ['锁被他人持有', rowBot('personal', { lock: { locked: true, holder_user_id: 'other-user' } })],
  ])('%s 时修复按钮禁用且不能提交', async (_case, bot) => {
    jest
      .spyOn(collaborationPrivacyService, 'loadOverview')
      .mockResolvedValue(overviewWithBot(makeBot('bot-1:900004')));

    render(<BotGeneralConfigDialog bot={bot} onClose={jest.fn()} />);

    await waitFor(() => expect(screen.getByText('参与协作群聊')).toBeInTheDocument());
    const button = screen.getByRole('button', { name: '修复信息' });
    expect(button).toBeDisabled();
    fireEvent.click(button);
    expect(mockRepair).not.toHaveBeenCalled();
  });

  it.each(['hidden', 'offline'] as const)('协作状态 %s 仍保留 Owner 修复入口', async (status) => {
    jest
      .spyOn(collaborationPrivacyService, 'loadOverview')
      .mockResolvedValue(
        overviewWithBot({ ...makeBot('bot-1:900004'), collaborationStatus: status }),
      );

    render(<BotGeneralConfigDialog bot={rowBot()} onClose={jest.fn()} />);

    await waitFor(() => expect(screen.getByRole('button', { name: '修复信息' })).toBeEnabled());
  });

  it('privacy 加载中仍独立展示可用修复行，不被骨架覆盖', async () => {
    jest.spyOn(collaborationPrivacyService, 'loadOverview').mockImplementation(() => new Promise(() => {}) as never);

    render(<BotGeneralConfigDialog bot={rowBot()} onClose={jest.fn()} />);

    expect(screen.getByLabelText('正在加载公开设置')).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 4, name: '协作能力' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '修复信息' })).toBeEnabled();
  });

  it('privacy 读取失败仍独立展示可用修复行', async () => {
    jest.spyOn(collaborationPrivacyService, 'loadOverview').mockRejectedValue(new Error('网络异常'));

    render(<BotGeneralConfigDialog bot={rowBot()} onClose={jest.fn()} />);

    await waitFor(() => expect(screen.getByText('公开设置加载失败')).toBeInTheDocument());
    expect(screen.getByRole('heading', { level: 4, name: '协作能力' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '修复信息' })).toBeEnabled();
  });

  it('privacy 空结果仍独立展示可用修复行', async () => {
    jest
      .spyOn(collaborationPrivacyService, 'loadOverview')
      .mockResolvedValue(overviewWithBot(makeBot('another-bot')));

    render(<BotGeneralConfigDialog bot={rowBot()} onClose={jest.fn()} />);

    await waitFor(() => expect(screen.getByText('未获取到该 Bot 的协作配置')).toBeInTheDocument());
    expect(screen.getByRole('button', { name: '修复信息' })).toBeEnabled();
  });

  it('未声明 BCN 的 Coding Bot 不出现修复入口', async () => {
    jest
      .spyOn(collaborationPrivacyService, 'loadOverview')
      .mockResolvedValue(overviewWithBot(makeBot('bot-1:900004')));

    const bot = codingBotRow({ member_management: true });
    expect(bot.runtime.isAgentCodingBot).toBe(true);
    expect(bot.runtime.bcnEnabled).toBe(false);

    render(<BotGeneralConfigDialog bot={bot} onClose={jest.fn()} />);

    await waitFor(() => expect(screen.getByText('Bot 可见性')).toBeInTheDocument());
    expect(screen.queryByRole('button', { name: '修复信息' })).not.toBeInTheDocument();
  });

  // AC-34：真实 repair Hook + 真实 privacy Hook/共享 Store，仅 mock 网络 service；
  // POST 已结束、A 的自动配置刷新仍在途时切换到 B，A 的迟到结果不得改写 B。
  function mockDeferredOverviewLoads() {
    const deferreds: Array<{
      resolve: (value: CollaborationPrivacyOverview) => void;
      reject: (reason: unknown) => void;
    }> = [];
    jest.spyOn(collaborationPrivacyService, 'loadOverview').mockImplementation(
      () =>
        new Promise((resolve, reject) => {
          deferreds.push({ resolve, reject });
        }),
    );
    return deferreds;
  }

  async function switchDuringAReconfiguration(
    settleStaleRefresh: (deferreds: ReturnType<typeof mockDeferredOverviewLoads>) => Promise<void>,
  ) {
    const deferreds = mockDeferredOverviewLoads();
    mockRepair.mockResolvedValue(successReport);
    const onClose = jest.fn();
    const view = render(<BotGeneralConfigDialog bot={rowBot()} onClose={onClose} />);
    await waitFor(() => expect(deferreds).toHaveLength(1));
    await act(async () => {
      deferreds[0].resolve(overviewWithBot(makeBot('bot-1:900004')));
      await Promise.resolve();
    });
    await waitFor(() => expect(screen.getByRole('button', { name: '修复信息' })).toBeEnabled());

    fireEvent.click(screen.getByRole('button', { name: '修复信息' }));
    // POST 已完成，A 的自动配置刷新（第二次 loadOverview）仍在途。
    await waitFor(() => expect(deferreds).toHaveLength(2));

    view.rerender(
      <BotGeneralConfigDialog
        bot={rowBot('personal', { bot_id: 'bot-2', bot_name: 'Bot B' })}
        onClose={onClose}
      />,
    );
    await waitFor(() => expect(deferreds).toHaveLength(3));
    await act(async () => {
      deferreds[2].resolve(overviewWithBot(makeBot('bot-2:900004')));
      await Promise.resolve();
    });
    await waitFor(() => expect(screen.getByText('bot-2:900004')).toBeInTheDocument());
    const before = useCollaborationPrivacyStore.getState();

    await settleStaleRefresh(deferreds);

    const after = useCollaborationPrivacyStore.getState();
    expect(after.overview).toBe(before.overview);
    expect(after.error).toBe(before.error);
    expect(after.loading).toBe(before.loading);
    expect(screen.getByText('bot-2:900004')).toBeInTheDocument();
    expect(screen.queryByText('bot-1:900004')).not.toBeInTheDocument();
    // 切 Bot 后不得重发修复 POST。
    expect(mockRepair).toHaveBeenCalledTimes(1);
    expect(mockRepair).toHaveBeenCalledWith('bot-1', '900004');
  }

  it('切 Bot 后 A 迟到的配置刷新成功不覆盖 B', async () => {
    await switchDuringAReconfiguration(async (deferreds) => {
      await act(async () => {
        deferreds[1].resolve(overviewWithBot(makeBot('bot-1:900004')));
        await Promise.resolve();
        await Promise.resolve();
      });
    });
  });

  it('切 Bot 后 A 迟到的配置刷新失败不覆盖 B', async () => {
    await switchDuringAReconfiguration(async (deferreds) => {
      await act(async () => {
        deferreds[1].reject(new Error('A 的刷新失败'));
        await Promise.resolve();
        await Promise.resolve();
      });
    });
  });

  it('审批中行级提供「刷新状态」入口，点击后经 refresh 端点重读最新记录（bot-public-risk-check）', async () => {
    jest.spyOn(collaborationPrivacyService, 'loadOverview').mockResolvedValue(overviewWithBot(makeBot('bot-1:900004')));
    // approving 起钩子不再自动轮询（审批终态由后端工单回调推进），current 仅弹窗打开恢复时查一次。
    const approvingRecord = {
      risk_check_id: 'rk-1',
      phase: 'APPROVING',
      security_status: 'PASS',
      detail_url: null,
      auto_poll_paused: false,
      auto_poll_until: null,
      next_action_at: null,
      target: { public_scope: 'user', visibility: 'PUBLIC', view_depts: [] },
      error_reason: null,
      invalidation_reason: null,
      approval_puid: 'WO-1',
    };
    const mockRiskCurrent = jest.mocked(getCurrentBotPublicRiskCheck);
    const mockRiskRefresh = jest.mocked(refreshBotPublicRiskCheck);
    mockRiskCurrent.mockResolvedValue({ code: 200000, message: 'OK', data: approvingRecord });
    mockRiskRefresh.mockResolvedValue({ code: 200000, message: 'OK', data: { outcome: 'NOT_QUERIED', record: approvingRecord } });

    render(<BotGeneralConfigDialog bot={rowBot()} onClose={jest.fn()} />);

    const refreshButton = await screen.findByRole('button', { name: '刷新状态' });
    expect(screen.getByRole('button', { name: '审批中' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '查看审批进度' })).toBeInTheDocument();
    expect(mockRiskCurrent).toHaveBeenCalledWith('bot-1:900004', '900004', { public_scope: 'user' });

    fireEvent.click(refreshButton);

    await waitFor(() => expect(mockRiskRefresh).toHaveBeenCalledWith('bot-1:900004', '900004', 'rk-1'));
  });

  it('配置变更时说明公开未生效，并从外层提示进入重申编辑器', async () => {
    mockCapabilities.mockReturnValue({
      ...mockCapabilities(),
      getRestrictedPublicationScopeEnabled: () => ({ value: false }),
    });
    const pendingBot = makeBot('bot-1:900004');
    pendingBot.pendingPublications.user = {
      id: 'WO-1',
      audience: 'user',
      target: { scope: 'all', organizationPaths: [] },
      submittedAt: '',
      approvalUrl: 'https://approval.example.test/ticket/WO-1',
    };
    jest.spyOn(collaborationPrivacyService, 'loadOverview').mockResolvedValue(overviewWithBot(pendingBot));
    jest.mocked(getCurrentBotPublicRiskCheck).mockResolvedValue({
      code: 200000,
      message: 'OK',
      data: {
        risk_check_id: 'rk-blocked',
        phase: 'NEEDS_ATTENTION',
        security_status: 'PASS',
        detail_url: null,
        auto_poll_paused: false,
        auto_poll_until: null,
        next_action_at: null,
        target: { public_scope: 'user', visibility: 'public', view_depts: [] },
        error_reason: 'CONFIG_CHANGED',
        invalidation_reason: null,
        approval_puid: 'WO-1',
        approval_decision: 'AGREE',
      },
    });

    render(<BotGeneralConfigDialog bot={rowBot()} onClose={jest.fn()} />);

    const action = await screen.findByRole('button', { name: '查看并重新申请' });
    const summary = screen.getByText('本次公开未生效').closest('[role="status"]');
    expect(summary).toHaveTextContent('Bot 配置已变更，请按当前配置重新申请。');
    expect(screen.queryByText('待审批')).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: '查看审批进度' })).not.toBeInTheDocument();
    fireEvent.click(action);

    const editor = await screen.findByRole('dialog', { name: 'Bot 可见性：对用户' });
    expect(within(editor).getByText('配置已变更，本次公开未生效')).toBeInTheDocument();
    expect(within(editor).getByRole('button', { name: '重新申请' })).toBeEnabled();
    expect(within(editor).queryByRole('button', { name: '刷新状态' })).not.toBeInTheDocument();
  });

  it('开关只展示独立 GET 值，false 可编辑', async () => {
    const bot = makeBot('bot-1:900004');
    jest.spyOn(collaborationPrivacyService,'loadOverview').mockResolvedValue(overviewWithBot(bot));
    const get = jest.spyOn(botPolicy,'getBotPolicy').mockResolvedValue(false);
    render(<BotGeneralConfigDialog bot={rowBot('personal',{entity_id:'900004'})} onClose={jest.fn()} />);
    const control = await screen.findByRole('switch',{name:'允许在公开群中使用'});
    await waitFor(() => expect(control).toBeEnabled());
    expect(control).not.toBeChecked();
    expect(get).toHaveBeenCalledWith('bot-1:900004',expect.anything());
  });

  it('审批期行带 pending 投影时「刷新状态」仍可见，双刷后行回正常态（bot-public-risk-check）', async () => {
    // 复刻线上场景：APPROVING 时后端把同一申请写进 BCS friend_ext（status=PROCESSING），
    // 前端即出现 pendingPublications 投影；行级刷新入口不得因此隐藏。
    const approvingRecord = {
      risk_check_id: 'rk-1',
      phase: 'APPROVING',
      security_status: 'PASS',
      detail_url: 'https://example.test/risk/rk-1',
      auto_poll_paused: false,
      auto_poll_until: null,
      next_action_at: null,
      target: { public_scope: 'user', visibility: 'public', view_depts: [] },
      error_reason: null,
      invalidation_reason: null,
      approval_puid: 'WO-1',
    };
    const publishedRecord = { ...approvingRecord, phase: 'PUBLISHED' };
    const pendingBot = makeBot('bot-1:900004');
    pendingBot.pendingPublications = {
      user: {
        id: 'WO-1',
        audience: 'user',
        target: { scope: 'all', organizationPaths: [] },
        submittedAt: '',
        approvalUrl: 'https://approval.example.test/ticket/WO-1',
      },
    };
    const loadSpy = jest.spyOn(collaborationPrivacyService, 'loadOverview');
    let overview = overviewWithBot(pendingBot);
    loadSpy.mockImplementation(async () => overview);
    const mockRiskCurrent = jest.mocked(getCurrentBotPublicRiskCheck);
    const mockRiskRefresh = jest.mocked(refreshBotPublicRiskCheck);
    mockRiskCurrent.mockResolvedValue({ code: 200000, message: 'OK', data: approvingRecord });
    // refresh 端点对非 CHECKING phase 无副作用地透传最新记录；审批完成后后端已翻成 PUBLISHED。
    // 翻转时点挂在 refresh 上：进入 approving 边沿的自动静默重载（useCollaborationPrivacy）
    // 仍读到 pending——审批回调前 friend_ext 一直为 PROCESSING，与线上一致。
    mockRiskRefresh.mockImplementation(async () => {
      overview = overviewWithBot(makeBot('bot-1:900004'));
      return { code: 200000, message: 'OK', data: { outcome: 'NOT_QUERIED', record: publishedRecord } };
    });

    render(<BotGeneralConfigDialog bot={rowBot()} onClose={jest.fn()} />);

    const refreshButton = await screen.findByRole('button', { name: '刷新状态' });
    expect(screen.getByText('待审批')).toBeInTheDocument();

    fireEvent.click(refreshButton);

    await waitFor(() => expect(mockRiskRefresh).toHaveBeenCalledWith('bot-1:900004', '900004', 'rk-1'));
    // 双刷第二条：refresh 后静默重载总览，行级「待审批」随 friend_ext 终态同步清除。
    await waitFor(() => {
      const editButtons = screen.getAllByRole('button', { name: '修改可见性' });
      expect(editButtons.length).toBeGreaterThan(0);
      editButtons.forEach((button) => expect(button).toBeEnabled());
    });
    expect(screen.queryByText('待审批')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '刷新状态' })).not.toBeInTheDocument();
  });
});

describe('Owner 公开群使用授权开关（spec §3）', () => {
  const enableNotice =
    '开启后，包含该 Bot 的群可以设为公开，其他人也可能通过公开群使用它。即使 Bot 仅部分可见或不可见，这项授权仍然有效。好友审批和私聊权限不变。';
  const disableNotice =
    '关闭后，即使 Bot 已公开，也不能再凭公开身份加入新的公开群。已加入的公开群仍可使用它，包括创建新会话。';

  const renderWith = (bot: CollaborationBot, row = rowBot()) => {
    jest.spyOn(collaborationPrivacyService, 'loadOverview').mockResolvedValue(overviewWithBot(bot));
    return render(<BotGeneralConfigDialog bot={row} onClose={jest.fn()} />);
  };

  it('public 可见性 + 独立值为 false：开关不勾选且可编辑', async () => {
    const get = jest.spyOn(botPolicy, 'getBotPolicy').mockResolvedValue(false);
    renderWith(makeBot('bot-1:900004'));

    const control = await screen.findByRole('switch', { name: '允许在公开群中使用' });
    await waitFor(() => expect(control).toBeEnabled());
    expect(control).not.toBeChecked();
    expect(get).toHaveBeenCalledWith('bot-1:900004', expect.anything());
  });

  it('private 可见性 + 独立值为 true：开关勾选，不从可见性推断', async () => {
    const bot = makeBot('bot-1:900004');
    bot.publication = {
      user: { scope: 'none', organizationPaths: [] },
      bot: { scope: 'none', organizationPaths: [] },
    };
    jest.spyOn(botPolicy, 'getBotPolicy').mockResolvedValue(true);
    renderWith(bot);

    const control = await screen.findByRole('switch', { name: '允许在公开群中使用' });
    await waitFor(() => expect(control).toBeEnabled());
    expect(control).toBeChecked();
  });

  it('非 Owner（Owner 转交 Manager）不挂载专属行，也不请求 Policy', async () => {
    const get = jest.spyOn(botPolicy, 'getBotPolicy');
    renderWith(makeBot('bot-1:900004'), rowBot('personal', { owner_id: 'someone-else' }));

    await screen.findByText('参与协作群聊');
    expect(screen.queryByRole('switch', { name: '允许在公开群中使用' })).not.toBeInTheDocument();
    expect(get).not.toHaveBeenCalled();
  });

  it('读取 403：只禁用入口并提供仅 GET 的重试', async () => {
    const get = jest.spyOn(botPolicy, 'getBotPolicy').mockRejectedValue({ status: 403 });
    const patch = jest.spyOn(botPolicy, 'patchBotPolicy');
    renderWith(makeBot('bot-1:900004'));

    const retry = await screen.findByRole('button', { name: '重新加载授权' });
    expect(screen.queryByRole('switch', { name: '允许在公开群中使用' })).not.toBeInTheDocument();

    fireEvent.click(retry);
    await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
    expect(patch).not.toHaveBeenCalled();
  });

  it('配置缺失（未解析到唯一目标）时不挂载开关，也不请求 Policy', async () => {
    const get = jest.spyOn(botPolicy, 'getBotPolicy');
    renderWith(makeBot('another-bot'));

    await screen.findByText('未获取到该 Bot 的协作配置');
    expect(screen.queryByRole('switch', { name: '允许在公开群中使用' })).not.toBeInTheDocument();
    expect(get).not.toHaveBeenCalled();
  });

  it('开启方向展示 spec §3 确认文案，确认后按 PATCH 返回更新', async () => {
    jest.spyOn(botPolicy, 'getBotPolicy').mockResolvedValue(false);
    const patch = jest.spyOn(botPolicy, 'patchBotPolicy').mockResolvedValue(true);
    renderWith(makeBot('bot-1:900004'));

    const control = await screen.findByRole('switch', { name: '允许在公开群中使用' });
    await waitFor(() => expect(control).toBeEnabled());
    fireEvent.click(control);

    expect(await screen.findByText('确认开启？')).toBeInTheDocument();
    expect(screen.getByText(enableNotice)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '确定' }));

    await waitFor(() => expect(patch).toHaveBeenCalledWith('bot-1:900004', true));
    await waitFor(() => expect(control).toBeChecked());
    expect(patch).toHaveBeenCalledTimes(1);
  });

  it('关闭方向展示 spec §3 确认文案，确认后按 PATCH 返回更新', async () => {
    jest.spyOn(botPolicy, 'getBotPolicy').mockResolvedValue(true);
    const patch = jest.spyOn(botPolicy, 'patchBotPolicy').mockResolvedValue(false);
    renderWith(makeBot('bot-1:900004'));

    const control = await screen.findByRole('switch', { name: '允许在公开群中使用' });
    await waitFor(() => expect(control).toBeEnabled());
    expect(control).toBeChecked();
    fireEvent.click(control);

    expect(await screen.findByText('确认关闭？')).toBeInTheDocument();
    expect(screen.getByText(disableNotice)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '确定' }));

    await waitFor(() => expect(patch).toHaveBeenCalledWith('bot-1:900004', false));
    await waitFor(() => expect(control).not.toBeChecked());
  });

  it('取消确认不触发 PATCH，保留原值', async () => {
    jest.spyOn(botPolicy, 'getBotPolicy').mockResolvedValue(false);
    const patch = jest.spyOn(botPolicy, 'patchBotPolicy');
    renderWith(makeBot('bot-1:900004'));

    const control = await screen.findByRole('switch', { name: '允许在公开群中使用' });
    await waitFor(() => expect(control).toBeEnabled());
    fireEvent.click(control);
    expect(await screen.findByText('确认开启？')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '取消' }));

    await waitFor(() => expect(screen.queryByText('确认开启？')).not.toBeInTheDocument());
    expect(patch).not.toHaveBeenCalled();
    expect(control).not.toBeChecked();
  });

  it('重复点击确认只发一次 PATCH', async () => {
    jest.spyOn(botPolicy, 'getBotPolicy').mockResolvedValue(false);
    let finish!: (value: boolean) => void;
    const patch = jest
      .spyOn(botPolicy, 'patchBotPolicy')
      .mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
    renderWith(makeBot('bot-1:900004'));

    const control = await screen.findByRole('switch', { name: '允许在公开群中使用' });
    await waitFor(() => expect(control).toBeEnabled());
    fireEvent.click(control);
    const confirm = await screen.findByRole('button', { name: '确定' });
    fireEvent.click(confirm);
    fireEvent.click(confirm);

    expect(patch).toHaveBeenCalledTimes(1);
    await act(async () => {
      finish(true);
      await Promise.resolve();
    });
  });

  it('修改可见性不会触发 Policy PATCH', async () => {
    jest.spyOn(botPolicy, 'getBotPolicy').mockResolvedValue(false);
    const patch = jest.spyOn(botPolicy, 'patchBotPolicy');
    renderWith(makeBot('bot-1:900004'));

    await screen.findByRole('switch', { name: '允许在公开群中使用' });
    fireEvent.click(screen.getAllByRole('button', { name: '修改可见性' })[0]);

    expect(await screen.findByRole('dialog', { name: /Bot 可见性/ })).toBeInTheDocument();
    expect(patch).not.toHaveBeenCalled();
  });

  it('PATCH 403 使旧值失效并禁用入口', async () => {
    jest.spyOn(botPolicy, 'getBotPolicy').mockResolvedValue(false);
    const patch = jest.spyOn(botPolicy, 'patchBotPolicy').mockRejectedValue({ status: 403 });
    renderWith(makeBot('bot-1:900004'));

    const control = await screen.findByRole('switch', { name: '允许在公开群中使用' });
    await waitFor(() => expect(control).toBeEnabled());
    fireEvent.click(control);
    fireEvent.click(await screen.findByRole('button', { name: '确定' }));

    await waitFor(() => expect(patch).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.getByRole('button', { name: '重新加载授权' })).toBeInTheDocument());
    expect(screen.queryByRole('switch', { name: '允许在公开群中使用' })).not.toBeInTheDocument();
  });

  it('首次 GET 完成前不渲染开关（不显示假值）', async () => {
    let finish!: (value: boolean) => void;
    const pending = new Promise<boolean>((resolve) => {
      finish = resolve;
    });
    jest.spyOn(botPolicy, 'getBotPolicy').mockReturnValue(pending);
    renderWith(makeBot('bot-1:900004'));

    await screen.findByText('参与协作群聊');
    expect(screen.queryByRole('switch', { name: '允许在公开群中使用' })).not.toBeInTheDocument();

    await act(async () => {
      finish(false);
      await pending;
    });
    expect(await screen.findByRole('switch', { name: '允许在公开群中使用' })).not.toBeChecked();
  });

  it('切换身份卸载待确认态，不触发额外 PATCH', async () => {
    jest.spyOn(botPolicy, 'getBotPolicy').mockResolvedValue(false);
    const patch = jest.spyOn(botPolicy, 'patchBotPolicy');
    const { rerender } = renderWith(makeBot('bot-1:900004'));

    const control = await screen.findByRole('switch', { name: '允许在公开群中使用' });
    await waitFor(() => expect(control).toBeEnabled());
    fireEvent.click(control);
    expect(await screen.findByText('确认开启？')).toBeInTheDocument();

    // 认证 Human 变化会通过弹窗 key 整体重挂载，旧确认态与在途读取一并丢弃。
    mockedUseHumanIdentity.mockReturnValue({
      status: 'ready',
      identity: { userId: '900005', displayName: '另一位用户', online: true },
    });
    rerender(<BotGeneralConfigDialog bot={rowBot()} onClose={jest.fn()} />);

    await waitFor(() => expect(screen.queryByText('确认开启？')).not.toBeInTheDocument());
    expect(patch).not.toHaveBeenCalled();
  });

  it('mine 列表中的其他 Bot 不会各自触发 Policy GET', async () => {
    const target = makeBot('bot-1:900004');
    const get = jest.spyOn(botPolicy, 'getBotPolicy').mockResolvedValue(false);
    jest.spyOn(collaborationPrivacyService, 'loadOverview').mockResolvedValue({
      currentUser: { displayName: '真实用户', employeeNumber: '900004', departmentPath: [] },
      organizationOptions: [],
      bots: [makeBot('bot-2:900004'), makeBot('bot-3:900004'), target, makeBot('bot-4:900004')],
    });

    render(<BotGeneralConfigDialog bot={rowBot()} onClose={jest.fn()} />);

    await screen.findByRole('switch', { name: '允许在公开群中使用' });
    await waitFor(() =>
      expect(get).toHaveBeenCalledWith('bot-1:900004', expect.anything()),
    );
    expect(get).toHaveBeenCalledTimes(1);
  });
});
