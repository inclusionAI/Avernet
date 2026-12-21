/** @jest-environment jsdom */
import type { CollaborationPrivacyLoadScope } from '@/domain/collaborationPrivacy/loadScope';
import type { CollaborationBot, CollaborationPrivacyOverview } from '@/domain/collaborationPrivacy/types';
import { useCollaborationPrivacy } from '@/hooks/useCollaborationPrivacy';
import * as identityModule from '@/hooks/useHumanIdentity';
import * as riskController from '@/services/backendApi/collaboration/collaborationBotPublicRiskController';
import { collaborationPrivacyService } from '@/services/collaborationPrivacy';
import { workspaceService } from '@/services/workspace/workspaceService';
import { useCollaborationPrivacyStore } from '@/stores/collaborationPrivacyStore';
import { useWorkspaceStore } from '@/stores/workspaceStore';
import { afterAll, afterEach, describe, expect, it, jest } from '@jest/globals';
import { act, renderHook, waitFor } from '@testing-library/react';

const mockedUseHumanIdentity = jest.spyOn(identityModule, 'useHumanIdentity');

const overview = {
  currentUser: { displayName: '真实用户', employeeNumber: '900004', departmentPath: ['协作平台'] },
  organizationOptions: [],
  bots: [],
} as CollaborationPrivacyOverview;

const makeBot = (id: string, name: string): CollaborationBot => ({
  id,
  name,
  engine: 'OpenClaw',
  joinedBcn: true,
  collaborationStatus: 'online',
  profilePublic: true,
  taskClaimingEnabled: false,
  dreamModelEnabled: false,
  publication: {
    user: { scope: 'all', organizationPaths: [] },
    bot: { scope: 'none', organizationPaths: [] },
  },
  pendingPublications: {},
  friendApproval: { mode: 'all', exemptOrganizationPaths: [] },
});

const overviewWithBots: CollaborationPrivacyOverview = {
  ...overview,
  bots: [makeBot('bot-1', 'Bot A'), makeBot('bot-2', 'Bot B')],
};

afterEach(() => {
  jest.clearAllMocks();
  useCollaborationPrivacyStore.getState().reset();
  useWorkspaceStore.getState().reset();
});

afterAll(() => {
  jest.restoreAllMocks();
});

describe('useCollaborationPrivacy identity wiring', () => {
  it('waits for identity and passes the employee number to the overview service', async () => {
    mockedUseHumanIdentity.mockReturnValue({
      status: 'ready',
      identity: { userId: '900004', displayName: '真实用户', online: true },
    });
    const mockedLoadOverview = jest.spyOn(collaborationPrivacyService, 'loadOverview').mockResolvedValue(overview);

    renderHook(() => useCollaborationPrivacy());

    await waitFor(() =>
      expect(mockedLoadOverview).toHaveBeenCalledWith('900004', expect.any(AbortSignal), { target: 'currentUser' }),
    );
  });

  it('does not call the overview service while identity is loading', () => {
    mockedUseHumanIdentity.mockReturnValue({ status: 'loading', identity: null });

    renderHook(() => useCollaborationPrivacy());

    expect(collaborationPrivacyService.loadOverview).not.toHaveBeenCalled();
    expect(useCollaborationPrivacyStore.getState().loading).toBe(true);
  });

  it('用户身份只显示用户内容，不显示 Bot 管理卡片', async () => {
    mockedUseHumanIdentity.mockReturnValue({
      status: 'ready',
      identity: { userId: '900004', displayName: '真实用户', online: true },
    });
    useWorkspaceStore.setState({
      activeIdentityId: 'human-1',
      identities: [{ id: 'human-1', kind: 'user', displayName: '真实用户', online: true }],
    });
    jest.spyOn(collaborationPrivacyService, 'loadOverview').mockResolvedValue(overviewWithBots);

    const { result } = renderHook(() => useCollaborationPrivacy());

    await waitFor(() => expect(result.current.showIdentityCard).toBe(true));
    expect(result.current.visibleBots).toEqual([]);
  });

  it('Bot 身份只显示当前 Bot 的管理卡片', async () => {
    mockedUseHumanIdentity.mockReturnValue({
      status: 'ready',
      identity: { userId: '900004', displayName: '真实用户', online: true },
    });
    useWorkspaceStore.setState({
      activeIdentityId: 'bot-1:900004',
      identities: [{ id: 'bot-1:900004', kind: 'bot', displayName: 'Bot A', online: true }],
    });
    jest.spyOn(collaborationPrivacyService, 'loadOverview').mockResolvedValue(overviewWithBots);

    const { result } = renderHook(() => useCollaborationPrivacy());

    await waitFor(() => expect(result.current.visibleBots).toHaveLength(1));
    expect(result.current.showIdentityCard).toBe(false);
    expect(result.current.visibleBots[0].id).toBe('bot-1');
  });

  it('Bot 身份只按选中 Bot 请求，不携带全量范围', async () => {
    mockedUseHumanIdentity.mockReturnValue({
      status: 'ready',
      identity: { userId: '900004', displayName: '真实用户', online: true },
    });
    useWorkspaceStore.setState({
      activeIdentityId: 'bot-1:900004',
      identities: [{ id: 'bot-1:900004', kind: 'bot', displayName: 'Bot A', online: true }],
    });
    const mockedLoadOverview = jest.spyOn(collaborationPrivacyService, 'loadOverview').mockResolvedValue(overview);

    renderHook(() => useCollaborationPrivacy());

    await waitFor(() =>
      expect(mockedLoadOverview).toHaveBeenCalledWith('900004', expect.any(AbortSignal), {
        target: 'activeBot',
        botId: 'bot-1:900004',
      }),
    );
    expect(mockedLoadOverview).toHaveBeenCalledTimes(1);
  });

  it('切换工作身份时取消上一次在途请求并按新范围重取', async () => {
    mockedUseHumanIdentity.mockReturnValue({
      status: 'ready',
      identity: { userId: '900004', displayName: '真实用户', online: true },
    });
    useWorkspaceStore.setState({
      activeIdentityId: 'bot-1:900004',
      identities: [
        { id: 'bot-1:900004', kind: 'bot', displayName: 'Bot A', online: true },
        { id: 'bot-2:900004', kind: 'bot', displayName: 'Bot B', online: true },
      ],
    });
    const mockedLoadOverview = jest.spyOn(collaborationPrivacyService, 'loadOverview').mockResolvedValue(overview);

    renderHook(() => useCollaborationPrivacy());
    await waitFor(() => expect(mockedLoadOverview).toHaveBeenCalledTimes(1));

    act(() => {
      workspaceService.switchIdentity('bot-2:900004');
    });
    await waitFor(() => expect(mockedLoadOverview).toHaveBeenCalledTimes(2));

    const signals = mockedLoadOverview.mock.calls.map((call: unknown[]) => call[1] as AbortSignal);
    expect(signals[0].aborted).toBe(true);
    expect(signals[1].aborted).toBe(false);
    expect(mockedLoadOverview.mock.calls[1][2]).toEqual({ target: 'activeBot', botId: 'bot-2:900004' });
  });

  it('切换身份后仅最新请求可以更新页面状态', async () => {
    mockedUseHumanIdentity.mockReturnValue({
      status: 'ready',
      identity: { userId: '900004', displayName: '真实用户', online: true },
    });
    useWorkspaceStore.setState({
      activeIdentityId: 'bot-1:900004',
      identities: [
        { id: 'bot-1:900004', kind: 'bot', displayName: 'Bot A', online: true },
        { id: 'bot-2:900004', kind: 'bot', displayName: 'Bot B', online: true },
      ],
    });
    let resolveFirst!: (value: CollaborationPrivacyOverview) => void;
    let resolveSecond!: (value: CollaborationPrivacyOverview) => void;
    const firstOverview = { ...overview, bots: [makeBot('bot-1', 'Bot A')] };
    const secondOverview = { ...overview, bots: [makeBot('bot-2', 'Bot B')] };
    const mockedLoadOverview = jest
      .spyOn(collaborationPrivacyService, 'loadOverview')
      .mockReturnValueOnce(
        new Promise((resolve) => {
          resolveFirst = resolve;
        }),
      )
      .mockReturnValueOnce(
        new Promise((resolve) => {
          resolveSecond = resolve;
        }),
      );

    const { result } = renderHook(() => useCollaborationPrivacy());
    await waitFor(() => expect(mockedLoadOverview).toHaveBeenCalledTimes(1));
    act(() => {
      workspaceService.switchIdentity('bot-2:900004');
    });
    await waitFor(() => expect(mockedLoadOverview).toHaveBeenCalledTimes(2));

    await act(async () => {
      resolveFirst(firstOverview);
      await Promise.resolve();
    });
    expect(result.current.loading).toBe(true);
    expect(result.current.overview).toBeNull();

    await act(async () => {
      resolveSecond(secondOverview);
      await Promise.resolve();
    });
    await waitFor(() => expect(result.current.visibleBots.map((bot) => bot.id)).toEqual(['bot-2']));
    expect(result.current.loading).toBe(false);
  });

  it('守护：生产入口任何身份下都不会回落到遗留全量 hydrate', async () => {
    mockedUseHumanIdentity.mockReturnValue({
      status: 'ready',
      identity: { userId: '900004', displayName: '真实用户', online: true },
    });
    useWorkspaceStore.setState({
      activeIdentityId: 'bot-1:900004',
      identities: [
        { id: 'human-1', kind: 'user', displayName: '真实用户', online: true },
        { id: 'bot-1:900004', kind: 'bot', displayName: 'Bot A', online: true },
      ],
    });
    const mockedLoadOverview = jest.spyOn(collaborationPrivacyService, 'loadOverview').mockResolvedValue(overview);

    const { unmount } = renderHook(() => useCollaborationPrivacy());
    await waitFor(() => expect(mockedLoadOverview).toHaveBeenCalledTimes(1));
    act(() => {
      workspaceService.switchIdentity('human-1');
    });
    await waitFor(() => expect(mockedLoadOverview).toHaveBeenCalledTimes(2));
    unmount();

    // spy 的 mock.calls 在类型上退化为 any，显式声明数组类型以获得 target 判别保护。
    const loadScopes: Array<CollaborationPrivacyLoadScope | undefined> = mockedLoadOverview.mock.calls.map(
      (call: unknown[]) => call[2] as CollaborationPrivacyLoadScope | undefined,
    );
    expect(loadScopes).toHaveLength(2);
    expect(loadScopes.some((loadScope) => loadScope?.target === 'allBots')).toBe(false);
  });

  it('同一页面内切换 Human 与 Bot 身份时更新内容并关闭旧身份编辑态', async () => {
    mockedUseHumanIdentity.mockReturnValue({
      status: 'ready',
      identity: { userId: '900004', displayName: '真实用户', online: true },
    });
    useWorkspaceStore.setState({
      activeIdentityId: 'human-1',
      identities: [
        { id: 'human-1', kind: 'user', displayName: '真实用户', online: true },
        { id: 'bot-1:900004', kind: 'bot', displayName: 'Bot A', online: true },
      ],
    });
    const mockedLoadOverview = jest
      .spyOn(collaborationPrivacyService, 'loadOverview')
      .mockResolvedValue(overviewWithBots);

    const { result } = renderHook(() => useCollaborationPrivacy());

    await waitFor(() => expect(result.current.showIdentityCard).toBe(true));
    expect(result.current.visibleBots).toEqual([]);

    act(() => {
      workspaceService.switchIdentity('bot-1:900004');
    });
    await waitFor(() => expect(result.current.visibleBots.map((bot) => bot.id)).toEqual(['bot-1']));
    expect(result.current.showIdentityCard).toBe(false);

    act(() => {
      result.current.toggleDirect(overviewWithBots.bots[0], 'profilePublic', false);
      result.current.openPublicationEditor(overviewWithBots.bots[0], 'user');
      result.current.openScopeViewer(overviewWithBots.bots[0], 'bot');
      result.current.openFriendEditor(overviewWithBots.bots[0]);
    });
    expect(result.current.confirmation).not.toBeNull();
    expect(result.current.publicationEditor).not.toBeNull();
    expect(result.current.scopeViewer).not.toBeNull();
    expect(result.current.friendEditorBot).not.toBeNull();

    act(() => {
      workspaceService.switchIdentity('human-1');
    });
    await waitFor(() => expect(result.current.showIdentityCard).toBe(true));
    expect(result.current.visibleBots).toEqual([]);
    expect(result.current.confirmation).toBeNull();
    expect(result.current.publicationEditor).toBeNull();
    expect(result.current.scopeViewer).toBeNull();
    expect(result.current.friendEditorBot).toBeUndefined();
    expect(mockedLoadOverview).toHaveBeenCalledTimes(3);
    const scopes: Array<CollaborationPrivacyLoadScope | undefined> = mockedLoadOverview.mock.calls.map(
      (call: unknown[]) => call[2] as CollaborationPrivacyLoadScope | undefined,
    );
    expect(scopes).toEqual([
      { target: 'currentUser' },
      { target: 'activeBot', botId: 'bot-1:900004' },
      { target: 'currentUser' },
    ]);
  });
});

describe('useCollaborationPrivacy fixedBotId（BotWorkshop 通用配置弹窗形态）', () => {
  it('工作身份未就绪时仍按指定 Bot 以 activeBot scope 加载，并直接命中该 Bot', async () => {
    mockedUseHumanIdentity.mockReturnValue({
      status: 'ready',
      identity: { userId: '900004', displayName: '真实用户', online: true },
    });
    const mockedLoadOverview = jest
      .spyOn(collaborationPrivacyService, 'loadOverview')
      .mockResolvedValue(overviewWithBots);

    const { result } = renderHook(() => useCollaborationPrivacy({ fixedBotId: 'bot-2' }));

    await waitFor(() =>
      expect(mockedLoadOverview).toHaveBeenCalledWith('900004', expect.any(AbortSignal), {
        target: 'activeBot',
        botId: 'bot-2',
      }),
    );
    await waitFor(() => expect(result.current.visibleBots.map((bot) => bot.id)).toEqual(['bot-2']));
    expect(result.current.showIdentityCard).toBe(false);
  });

  it('指定 Bot 未命中时 visibleBots 为空（弹窗分区降级数据源）', async () => {
    mockedUseHumanIdentity.mockReturnValue({
      status: 'ready',
      identity: { userId: '900004', displayName: '真实用户', online: true },
    });
    jest.spyOn(collaborationPrivacyService, 'loadOverview').mockResolvedValue(overviewWithBots);

    const { result } = renderHook(() => useCollaborationPrivacy({ fixedBotId: 'bot-missing' }));

    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.error).toBeNull();
    expect(result.current.visibleBots).toEqual([]);
  });

  it('外部 Bot 弹窗按 external scope 加载，并把 isExternalBot 透传到提交', async () => {
    mockedUseHumanIdentity.mockReturnValue({
      status: 'ready',
      identity: { userId: '900004', displayName: '真实用户', online: true },
    });
    const mockedLoadOverview = jest
      .spyOn(collaborationPrivacyService, 'loadOverview')
      .mockResolvedValue(overviewWithBots);

    const { result } = renderHook(() => useCollaborationPrivacy({ fixedBotId: 'bot-2', isExternalBot: true }));

    await waitFor(() =>
      expect(mockedLoadOverview).toHaveBeenCalledWith('900004', expect.any(AbortSignal), {
        target: 'activeBot',
        botId: 'bot-2',
        external: true,
        exactOnly: true,
      }),
    );

    const mockedSubmitPublication = jest
      .spyOn(collaborationPrivacyService, 'submitPublication')
      .mockResolvedValue(overviewWithBots.bots[1]);
    act(() => {
      result.current.openPublicationEditor(overviewWithBots.bots[1], 'bot');
    });
    await act(async () => {
      await result.current.submitPublication({ scope: 'all', organizationPaths: [] }, [
        { deptNo: 'A4195', deptName: '蚂蚁集团-CRO线-大安全技术部' },
      ]);
    });

    expect(mockedSubmitPublication).toHaveBeenCalledWith({
      botId: 'bot-2',
      audience: 'bot',
      config: { scope: 'all', organizationPaths: [] },
      deptEntries: [{ deptNo: 'A4195', deptName: '蚂蚁集团-CRO线-大安全技术部' }],
      isExternalBot: true,
    });
    await waitFor(() => expect(result.current.publicationEditor).toBeNull());
  });
});

describe('useCollaborationPrivacy 完整 ID 解析与消歧', () => {
  const readyIdentity = () =>
    mockedUseHumanIdentity.mockReturnValue({
      status: 'ready',
      identity: { userId: '900004', displayName: '真实用户', online: true },
    });

  it('同一短 ID 的多页实体只展示完整 ID 精确命中的目标', async () => {
    readyIdentity();
    useWorkspaceStore.setState({
      activeIdentityId: 'bot-1:900004',
      identities: [{ id: 'bot-1:900004', kind: 'bot', displayName: 'Bot A', online: true }],
    });
    jest.spyOn(collaborationPrivacyService, 'loadOverview').mockResolvedValue({
      ...overview,
      bots: [makeBot('bot-1:900005', '同名其他 Bot'), makeBot('bot-1:900004', 'Bot A')],
    });

    const { result } = renderHook(() => useCollaborationPrivacy());

    await waitFor(() => expect(result.current.visibleBots.map((bot) => bot.id)).toEqual(['bot-1:900004']));
  });

  it('短 ID 不再唯一时 visibleBots 为空，不猜测任意目标', async () => {
    readyIdentity();
    useWorkspaceStore.setState({
      activeIdentityId: 'bot-1:900004',
      identities: [{ id: 'bot-1:900004', kind: 'bot', displayName: 'Bot A', online: true }],
    });
    jest.spyOn(collaborationPrivacyService, 'loadOverview').mockResolvedValue({
      ...overview,
      bots: [makeBot('bot-1', '旧平台 Bot'), makeBot('bot-1:900005', '同名其他 Bot')],
    });

    const { result } = renderHook(() => useCollaborationPrivacy());

    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.visibleBots).toEqual([]);
  });

  it('外部 Bot 固定目标按 exactOnly 解析，不被同短 ID 行干扰', async () => {
    readyIdentity();
    jest.spyOn(collaborationPrivacyService, 'loadOverview').mockResolvedValue({
      ...overview,
      bots: [makeBot('bot-2', '外部 Bot'), makeBot('bot-2:900004', '同名其他 Bot')],
    });

    const { result } = renderHook(() => useCollaborationPrivacy({ fixedBotId: 'bot-2', isExternalBot: true }));

    await waitFor(() => expect(result.current.visibleBots.map((bot) => bot.id)).toEqual(['bot-2']));
    expect(collaborationPrivacyService.loadOverview).toHaveBeenCalledWith('900004', expect.any(AbortSignal), {
      target: 'activeBot',
      botId: 'bot-2',
      external: true,
      exactOnly: true,
    });
  });

  it('读取失败只写本区域错误，不伪造目标也不影响其他状态', async () => {
    readyIdentity();
    useWorkspaceStore.setState({
      activeIdentityId: 'bot-1:900004',
      identities: [{ id: 'bot-1:900004', kind: 'bot', displayName: 'Bot A', online: true }],
    });
    jest.spyOn(collaborationPrivacyService, 'loadOverview').mockRejectedValue(new Error('读取失败'));

    const { result } = renderHook(() => useCollaborationPrivacy());

    await waitFor(() => expect(result.current.error).toBe('读取失败'));
    expect(result.current.visibleBots).toEqual([]);
    expect(result.current.loading).toBe(false);
  });
});

describe('useCollaborationPrivacy 在途读取与共享 Store 的过期隔离', () => {
  const readyIdentity = () =>
    mockedUseHumanIdentity.mockReturnValue({
      status: 'ready',
      identity: { userId: '900004', displayName: '真实用户', online: true },
    });
  const overviewA: CollaborationPrivacyOverview = { ...overview, bots: [makeBot('bot-a', 'Bot A')] };
  const overviewB: CollaborationPrivacyOverview = { ...overview, bots: [makeBot('bot-b', 'Bot B')] };

  // 只 mock service，真实 Hook 与真实共享 Store 参与，deferred Promise 故意忽略 abort。
  function mockDeferredLoads() {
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
    return { deferreds };
  }

  it('卸载后手动刷新迟到的成功与 finally 不改写已 reset 的共享 Store', async () => {
    readyIdentity();
    const { deferreds } = mockDeferredLoads();
    const { result, unmount } = renderHook(() => useCollaborationPrivacy({ fixedBotId: 'bot-a' }));
    await waitFor(() => expect(deferreds).toHaveLength(1));
    let manual!: Promise<void>;
    act(() => {
      manual = result.current.load();
    });
    await waitFor(() => expect(deferreds).toHaveLength(2));
    unmount();
    expect(useCollaborationPrivacyStore.getState().overview).toBeNull();
    expect(useCollaborationPrivacyStore.getState().loading).toBe(true);

    await act(async () => {
      deferreds[1].resolve(overviewA);
      await manual;
    });

    const state = useCollaborationPrivacyStore.getState();
    expect(state.overview).toBeNull();
    expect(state.error).toBeNull();
    expect(state.loading).toBe(true);
  });

  it('卸载后手动刷新迟到的失败不改写已 reset 的共享 Store', async () => {
    readyIdentity();
    const { deferreds } = mockDeferredLoads();
    const { result, unmount } = renderHook(() => useCollaborationPrivacy({ fixedBotId: 'bot-a' }));
    await waitFor(() => expect(deferreds).toHaveLength(1));
    let manual!: Promise<void>;
    act(() => {
      manual = result.current.load();
    });
    await waitFor(() => expect(deferreds).toHaveLength(2));
    unmount();

    await act(async () => {
      deferreds[1].reject(new Error('读取失败'));
      await manual;
    });

    const state = useCollaborationPrivacyStore.getState();
    expect(state.overview).toBeNull();
    expect(state.error).toBeNull();
    expect(state.loading).toBe(true);
  });

  it('切换固定 Bot 后旧 Bot 的迟到成功不覆盖新 Bot 的 overview', async () => {
    readyIdentity();
    const { deferreds } = mockDeferredLoads();
    const { result, rerender } = renderHook(
      ({ botId }: { botId: string }) => useCollaborationPrivacy({ fixedBotId: botId }),
      { initialProps: { botId: 'bot-a' } },
    );
    await waitFor(() => expect(deferreds).toHaveLength(1));
    rerender({ botId: 'bot-b' });
    await waitFor(() => expect(deferreds).toHaveLength(2));

    await act(async () => {
      deferreds[1].resolve(overviewB);
    });
    await waitFor(() => expect(result.current.visibleBots.map((bot) => bot.id)).toEqual(['bot-b']));
    expect(result.current.loading).toBe(false);

    await act(async () => {
      deferreds[0].resolve(overviewA);
      await Promise.resolve();
    });

    expect(result.current.overview?.bots.map((bot) => bot.id)).toEqual(['bot-b']);
    expect(result.current.error).toBeNull();
    expect(result.current.loading).toBe(false);
  });

  it('切换固定 Bot 后旧 Bot 的迟到失败不污染新 Bot 的 error/loading', async () => {
    readyIdentity();
    const { deferreds } = mockDeferredLoads();
    const { result, rerender } = renderHook(
      ({ botId }: { botId: string }) => useCollaborationPrivacy({ fixedBotId: botId }),
      { initialProps: { botId: 'bot-a' } },
    );
    await waitFor(() => expect(deferreds).toHaveLength(1));
    rerender({ botId: 'bot-b' });
    await waitFor(() => expect(deferreds).toHaveLength(2));

    await act(async () => {
      deferreds[1].resolve(overviewB);
    });
    await waitFor(() => expect(result.current.visibleBots.map((bot) => bot.id)).toEqual(['bot-b']));

    await act(async () => {
      deferreds[0].reject(new Error('旧 Bot 读取失败'));
      await Promise.resolve();
    });

    expect(result.current.overview?.bots.map((bot) => bot.id)).toEqual(['bot-b']);
    expect(result.current.error).toBeNull();
    expect(result.current.loading).toBe(false);
  });
});

describe('useCollaborationPrivacy 外部 Bot 不查询公开风险', () => {
  it.each([true, false])('通用配置打开、重载及编辑对 Bot 可见性（isExternalBot=%s）', async (isExternalBot) => {
    mockedUseHumanIdentity.mockReturnValue({
      status: 'ready',
      identity: { userId: '900004', displayName: '真实用户', online: true },
    });
    jest.spyOn(collaborationPrivacyService, 'loadOverview').mockResolvedValue(overviewWithBots);
    const currentRisk = jest
      .spyOn(riskController, 'getCurrentBotPublicRiskCheck')
      .mockResolvedValue({ code: 20000, data: null });
    const { result } = renderHook(() => useCollaborationPrivacy({ fixedBotId: 'bot-2', isExternalBot }));

    await waitFor(() => expect(result.current.loading).toBe(false));
    await waitFor(() => expect(result.current.visibleBots).toHaveLength(1));
    act(() => result.current.openPublicationEditor(overviewWithBots.bots[1], 'bot'));
    await act(async () => {
      await result.current.load();
    });

    const expectedCalls = isExternalBot ? [] : [['bot-2', '900004', { public_scope: 'user' }]];
    expect(currentRisk.mock.calls).toEqual(expectedCalls);
  });
});

describe('静默刷新（silent 选项，修复后自动刷新不闪整面板）', () => {
  const readyHuman = () =>
    mockedUseHumanIdentity.mockReturnValue({
      status: 'ready',
      identity: { userId: '900004', displayName: '真实用户', online: true },
    });

  it('silent 刷新不再进入 loading，成功后照常更新 overview', async () => {
    readyHuman();
    let finish!: (value: typeof overviewWithBots) => void;
    jest
      .spyOn(collaborationPrivacyService, 'loadOverview')
      .mockResolvedValueOnce(overviewWithBots)
      .mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
    const { result } = renderHook(() => useCollaborationPrivacy());
    await waitFor(() => expect(result.current.loading).toBe(false));

    act(() => {
      void result.current.load(undefined, { silent: true });
    });
    expect(result.current.loading).toBe(false);

    await act(async () => {
      finish(overviewWithBots);
    });
    expect(result.current.loading).toBe(false);
    expect(result.current.overview).toEqual(overviewWithBots);
  });

  it('silent 刷新失败时写 error，但不翻转 loading', async () => {
    readyHuman();
    jest
      .spyOn(collaborationPrivacyService, 'loadOverview')
      .mockResolvedValueOnce(overviewWithBots)
      .mockRejectedValueOnce(new Error('网络异常'));
    const { result } = renderHook(() => useCollaborationPrivacy());
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.error).toBeNull();

    await act(async () => {
      await result.current.load(undefined, { silent: true });
    });
    expect(result.current.loading).toBe(false);
    expect(result.current.error).toBeTruthy();
    expect(result.current.overview).toEqual(overviewWithBots);
  });

  it('silent 读取同样按 loadId 失效：卸载后迟到响应不写共享 Store', async () => {
    readyHuman();
    let late!: (value: typeof overviewWithBots) => void;
    jest
      .spyOn(collaborationPrivacyService, 'loadOverview')
      .mockResolvedValueOnce(overviewWithBots)
      .mockImplementationOnce(() => new Promise((resolve) => { late = resolve; }));
    const { result, unmount } = renderHook(() => useCollaborationPrivacy());
    await waitFor(() => expect(result.current.loading).toBe(false));

    act(() => {
      void result.current.load(undefined, { silent: true });
    });
    unmount();
    const storeAfterReset = useCollaborationPrivacyStore.getState();

    await act(async () => {
      late({ ...overviewWithBots, bots: [] as never });
    });
    const state = useCollaborationPrivacyStore.getState();
    expect(state.overview).toEqual(storeAfterReset.overview);
    expect(state.error).toEqual(storeAfterReset.error);
    expect(state.loading).toEqual(storeAfterReset.loading);
  });
});

describe('useCollaborationPrivacy 检测进入审批边沿静默刷新协作数据', () => {
  it('risk 记录进入 APPROVING 后触发一次 silent load，让 friend_ext 审批信息进入视图', async () => {
    mockedUseHumanIdentity.mockReturnValue({
      status: 'ready',
      identity: { userId: '900004', displayName: '真实用户', online: true },
    });
    const approvingOverview: CollaborationPrivacyOverview = {
      ...overviewWithBots,
      bots: [
        makeBot('bot-1', 'Bot A'),
        {
          ...makeBot('bot-2', 'Bot B'),
          pendingPublications: {
            user: {
              id: 'puid-1',
              audience: 'user',
              target: { scope: 'all', organizationPaths: [] },
              submittedAt: '2026-11-26T09:30:00.000Z',
              approvalUrl: 'https://approval.example.com/order/puid-1',
            },
          },
        },
      ],
    };
    const loadOverview = jest
      .spyOn(collaborationPrivacyService, 'loadOverview')
      .mockResolvedValue(approvingOverview);
    jest.spyOn(riskController, 'getCurrentBotPublicRiskCheck').mockResolvedValue({
      code: 20000,
      data: {
        risk_check_id: 'risk-1',
        phase: 'APPROVING',
        security_status: 'PASS',
        detail_url: null,
        auto_poll_paused: false,
        auto_poll_until: null,
        next_action_at: null,
        target: { public_scope: 'user', visibility: 'protected', view_depts: [] },
        error_reason: null,
        invalidation_reason: null,
        approval_puid: 'puid-1',
      },
    } as never);
    const { result } = renderHook(() => useCollaborationPrivacy({ fixedBotId: 'bot-1' }));

    await waitFor(() => expect(result.current.userRisk.uiState.kind).toBe('approving'));
    // 初次加载 + approving 边沿的静默刷新各一次，且静默刷新不翻转 loading。
    await waitFor(() => expect(loadOverview).toHaveBeenCalledTimes(2));
    expect(result.current.loading).toBe(false);
    expect(result.current.overview).toEqual(approvingOverview);
  });

  /** 带 friend_ext 审批投影的 approving 场景：投影 id 由 pendingId 控制，等待 risk 进入 approving。 */
  async function renderApprovingWithProjection(pendingId: string) {
    mockedUseHumanIdentity.mockReturnValue({
      status: 'ready',
      identity: { userId: '900004', displayName: '真实用户', online: true },
    });
    jest.spyOn(collaborationPrivacyService, 'loadOverview').mockResolvedValue({
      ...overviewWithBots,
      bots: [
        {
          ...makeBot('bot-1', 'Bot A'),
          pendingPublications: {
            user: {
              id: pendingId,
              audience: 'user',
              target: { scope: 'all', organizationPaths: [] },
              submittedAt: '2026-11-26T09:30:00.000Z',
              approvalUrl: `https://approval.example.com/order/${pendingId}`,
            },
          },
        },
      ],
    });
    jest.spyOn(riskController, 'getCurrentBotPublicRiskCheck').mockResolvedValue({
      code: 20000,
      data: {
        risk_check_id: 'risk-1',
        phase: 'APPROVING',
        security_status: 'PASS',
        detail_url: null,
        auto_poll_paused: false,
        auto_poll_until: null,
        next_action_at: null,
        target: { public_scope: 'user', visibility: 'protected', view_depts: [] },
        error_reason: null,
        invalidation_reason: null,
        approval_puid: 'puid-current',
      },
    } as never);
    const { result } = renderHook(() => useCollaborationPrivacy({ fixedBotId: 'bot-1' }));
    await waitFor(() => expect(result.current.userRisk.uiState.kind).toBe('approving'));
    return { result };
  }

  it('approving 时从 friend_ext 投影派生审批外链（puid 与当前审批一致）', async () => {
    const { result } = await renderApprovingWithProjection('puid-current');
    expect(result.current.userRisk.approvalUrl).toBe('https://approval.example.com/order/puid-current');
  });

  it('friend_ext 投影 puid 与当前审批不一致时不透出审批外链', async () => {
    const { result } = await renderApprovingWithProjection('puid-stale');
    expect(result.current.userRisk.approvalUrl).toBeNull();
  });
});

describe('useCollaborationPrivacy 重新申请公开', () => {
  it('复用上笔公开目标，网络失败时复用请求 ID，新终态才生成新 ID', async () => {
    mockedUseHumanIdentity.mockReturnValue({
      status: 'ready',
      identity: { userId: '900004', displayName: '真实用户', online: true },
    });
    jest.spyOn(collaborationPrivacyService, 'loadOverview').mockResolvedValue(overviewWithBots);
    const target = {
      public_scope: 'user',
      visibility: 'protected',
      view_depts: [{ deptNo: 'dept-1', deptName: '研发' }],
    };
    const blocked: riskController.BotPublicRiskCheckRecord = {
      risk_check_id: 'blocked-1',
      phase: 'NEEDS_ATTENTION',
      security_status: 'PASS',
      detail_url: null,
      auto_poll_paused: false,
      auto_poll_until: null,
      next_action_at: null,
      target,
      error_reason: 'CONFIG_CHANGED',
      invalidation_reason: null,
      approval_puid: 'approval-1',
      approval_decision: 'AGREE',
    };
    jest.spyOn(riskController, 'getCurrentBotPublicRiskCheck').mockResolvedValue({
      code: 200000,
      message: 'OK',
      data: blocked,
    });
    const create = jest
      .spyOn(riskController, 'createBotPublicRiskCheck')
      .mockRejectedValueOnce(new Error('网络响应中断'))
      .mockResolvedValueOnce({ code: 202000, message: 'OK', data: { ...blocked, risk_check_id: 'blocked-2' } })
      .mockResolvedValueOnce({
        code: 202000,
        message: 'OK',
        data: { ...blocked, risk_check_id: 'checking-3', phase: 'CHECKING', security_status: null },
      });
    const { result } = renderHook(() => useCollaborationPrivacy({ fixedBotId: 'bot-1' }));
    await waitFor(() => expect(result.current.userRisk.record?.risk_check_id).toBe('blocked-1'));

    act(() => result.current.openPublicationEditor(overviewWithBots.bots[0]!, 'user'));
    await act(async () => result.current.userRisk.retryCurrent?.());
    await act(async () => result.current.userRisk.retryCurrent?.());
    await act(async () => result.current.userRisk.retryCurrent?.());

    expect(create).toHaveBeenCalledTimes(3);
    for (const [botId, userId, request] of create.mock.calls) {
      expect([botId, userId]).toEqual(['bot-1', '900004']);
      expect(request).toEqual({ ...target, client_request_id: expect.any(String) });
    }
    expect(create.mock.calls[0]?.[2].client_request_id).toBe(create.mock.calls[1]?.[2].client_request_id);
    expect(create.mock.calls[1]?.[2].client_request_id).not.toBe(create.mock.calls[2]?.[2].client_request_id);
    expect(result.current.userRisk.uiState.kind).toBe('checking');
    expect(result.current.userRisk.retryCurrent).toBeUndefined();
  });
});
