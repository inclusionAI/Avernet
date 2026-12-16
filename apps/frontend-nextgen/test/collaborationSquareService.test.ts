import type { PublicBot } from '../src/domain/collaborationSquare/types';
import type { CollaborationSquareGateway } from '../src/services/collaborationSquare/collaborationSquareGateway';
import {
  CollaborationSquareError,
  CollaborationSquareService,
} from '../src/services/collaborationSquare/collaborationSquareService';
import { MockCollaborationSquareAdapter } from '../src/services/collaborationSquare/mockCollaborationSquareAdapter';

const humanContext = { actorId: 'human_900003', userId: '900003' };

const publicBot = (id: string, name = '项目助手'): PublicBot => ({
  id,
  name,
  ownerName: 'Owner',
  description: '',
  capabilities: [],
  relationshipStatus: 'none',
});

function createGateway(overrides: Partial<CollaborationSquareGateway> = {}): CollaborationSquareGateway {
  return {
    listBotPage: jest.fn(async () => ({ items: [], nextOffset: 0, hasMore: false })),
    listBots: jest.fn(async () => []),
    discoverBots: jest.fn(async () => ({ items: [], searchMode: 'empty_query' as const })),
    getBotProfile: jest.fn(async (bot: PublicBot) => ({
      id: bot.id,
      name: '助手',
      ownerName: 'Owner',
      description: '',
      capabilities: [],
      skills: [],
    })),
    requestBotFriendship: jest.fn(async () => ({ status: 'applying' as const })),
    cancelBotFriendRequest: jest.fn(async () => undefined),
    openBotConversation: jest.fn(async () => ({ sessionId: 'bot-session' })),
    listGroupPage: jest.fn(async () => ({ items: [], total: 0 })),
    listGroups: jest.fn(async () => []),
    listGroupMembers: jest.fn(async () => ({ members: [], ownerUserName: '未公开' })),
    createGroupSession: jest.fn(async () => ({ sessionId: 's1' })),
    listPublicTasks: jest.fn(async () => ({ items: [], total: 0 })),
    getPublicTask: jest.fn(async () => ({
      id: 'task-1',
      name: '任务',
      goal: '',
      acceptanceCriteria: [],
      status: 'pending_claim' as const,
      publisherBotName: '发布者',
      publishedAt: '',
    })),
    ...overrides,
  };
}

describe('collaboration square service', () => {
  test('取消好友申请透传申请单号（重新申请自救入口第一步）', async () => {
    const cancelBotFriendRequest = jest.fn(async () => undefined);
    const service = new CollaborationSquareService(createGateway({ cancelBotFriendRequest }));

    await service.cancelBotFriendRequest('request-1', '900003');

    expect(cancelBotFriendRequest).toHaveBeenCalledWith('request-1', '900003');
  });

  test('好友申请按服务端结果更新关系且范围拒绝不伪造 applying', async () => {
    const denied = new CollaborationSquareService(
      createGateway({
        requestBotFriendship: jest.fn(async () => {
          throw new CollaborationSquareError('scope_not_matched', '当前组织不在该 Bot 的好友申请范围内');
        }),
      }),
    );
    await expect(denied.requestBotFriendship('b1', humanContext)).rejects.toMatchObject({ code: 'scope_not_matched' });

    const accepted = new CollaborationSquareService(
      createGateway({
        requestBotFriendship: jest.fn(async () => ({ status: 'friend' as const })),
      }),
    );
    await expect(accepted.requestBotFriendship('b1', humanContext)).resolves.toEqual({ status: 'friend' });
  });

  test('同目标重复好友申请被锁定', async () => {
    let resolveRequest: ((value: { status: 'applying' }) => void) | undefined;
    const gateway = createGateway({
      requestBotFriendship: jest.fn(
        () =>
          new Promise((resolve) => {
            resolveRequest = resolve;
          }),
      ),
    });
    const service = new CollaborationSquareService(gateway);
    const first = service.requestBotFriendship('b1', humanContext);
    await expect(service.requestBotFriendship('b1', humanContext)).rejects.toMatchObject({ code: 'duplicate_action' });
    resolveRequest?.({ status: 'applying' });
    await expect(first).resolves.toEqual({ status: 'applying' });
  });

  test('好友申请按 actor + target 隔离并阻止 Bot 添加自身', async () => {
    let resolveHuman: ((value: { status: 'applying' }) => void) | undefined;
    let resolveBot: ((value: { status: 'applying' }) => void) | undefined;
    const gateway = createGateway({
      requestBotFriendship: jest
        .fn()
        .mockImplementationOnce(
          () =>
            new Promise((resolve) => {
              resolveHuman = resolve;
            }),
        )
        .mockImplementationOnce(
          () =>
            new Promise((resolve) => {
              resolveBot = resolve;
            }),
        ),
    });
    const service = new CollaborationSquareService(gateway);
    const humanRequest = service.requestBotFriendship('b1', humanContext, undefined, {
      type: 'human',
      id: '900003',
    });
    const botRequest = service.requestBotFriendship('b1', humanContext, undefined, { type: 'bot', id: 'bot-viewer' });

    await expect(
      service.requestBotFriendship('bot-viewer', humanContext, undefined, { type: 'bot', id: 'bot-viewer' }),
    ).rejects.toMatchObject({ code: 'forbidden', message: '不能添加当前工作 Bot 自身为好友' });

    resolveHuman?.({ status: 'applying' });
    resolveBot?.({ status: 'applying' });
    await expect(humanRequest).resolves.toEqual({ status: 'applying' });
    await expect(botRequest).resolves.toEqual({ status: 'applying' });
    expect(gateway.requestBotFriendship).toHaveBeenCalledTimes(2);
  });

  test('重复原始 Bot ID 时按好友申请目标分别加锁', async () => {
    let resolveFirst: ((value: { status: 'applying' }) => void) | undefined;
    let resolveSecond: ((value: { status: 'applying' }) => void) | undefined;
    const gateway = createGateway({
      requestBotFriendship: jest
        .fn()
        .mockImplementationOnce(
          () =>
            new Promise((resolve) => {
              resolveFirst = resolve;
            }),
        )
        .mockImplementationOnce(
          () =>
            new Promise((resolve) => {
              resolveSecond = resolve;
            }),
        ),
    });
    const service = new CollaborationSquareService(gateway);
    const first = service.requestBotFriendship('default', humanContext, 'default:entity-a');
    const second = service.requestBotFriendship('default', humanContext, 'default:entity-b');

    resolveFirst?.({ status: 'applying' });
    resolveSecond?.({ status: 'applying' });
    await expect(first).resolves.toEqual({ status: 'applying' });
    await expect(second).resolves.toEqual({ status: 'applying' });
    expect(gateway.requestBotFriendship).toHaveBeenCalledTimes(2);
  });

  test('已是好友时只消费 Adapter 返回的唯一会话并锁定重复导航', async () => {
    let resolveConversation: ((value: { sessionId: string }) => void) | undefined;
    const gateway = createGateway({
      openBotConversation: jest.fn(
        () =>
          new Promise((resolve) => {
            resolveConversation = resolve;
          }),
      ),
    });
    const service = new CollaborationSquareService(gateway);
    const first = service.openBotConversation('b1', humanContext);
    await expect(service.openBotConversation('b1', humanContext)).rejects.toMatchObject({ code: 'duplicate_action' });
    resolveConversation?.({ sessionId: 'conversation-from-adapter' });
    await expect(first).resolves.toEqual({ sessionId: 'conversation-from-adapter' });
  });

  test('创建群会话透传 Human Bot 上下文、创建参数并返回 sessionId', async () => {
    const createGroupSession = jest.fn(async () => ({ sessionId: 'session-42' }));
    const service = new CollaborationSquareService(createGateway({ createGroupSession }));
    await expect(service.createGroupSession('g1', humanContext)).resolves.toEqual({ sessionId: 'session-42' });
    expect(createGroupSession).toHaveBeenCalledWith('g1', humanContext, undefined);

    const options = { title: '测试会话', query: '测试协作目标' };
    await expect(service.createGroupSession('g1', humanContext, options)).resolves.toEqual({ sessionId: 'session-42' });
    expect(createGroupSession).toHaveBeenLastCalledWith('g1', humanContext, options);
  });

  test('unsupported 能力显式失败', async () => {
    const service = new CollaborationSquareService(
      createGateway({
        listBots: jest.fn(async () => {
          throw new CollaborationSquareError('unsupported', '公开 Bot 服务暂不可用');
        }),
      }),
    );
    await expect(service.listBots()).rejects.toMatchObject({ code: 'unsupported' });
  });

  test('Bot 搜索查询与取消信号原样交给 Gateway', async () => {
    const listBots = jest.fn(async () => []);
    const service = new CollaborationSquareService(createGateway({ listBots }));
    const signal = new AbortController().signal;

    await service.listBots({ search: 'workflow', offset: 24, pageSize: 10 }, humanContext, signal);

    expect(listBots).toHaveBeenCalledWith({ search: 'workflow', offset: 24, pageSize: 10 }, humanContext, signal);
  });

  test('分页查询保留 Gateway 返回的 BCS 原始游标（nextOffset/hasMore）', async () => {
    const listBotPage = jest.fn(async () => ({ items: [], nextOffset: 48, hasMore: true }));
    const listGroupPage = jest.fn(async () => ({ items: [], total: 36 }));
    const service = new CollaborationSquareService(createGateway({ listBotPage, listGroupPage }));

    await expect(service.listBotPage({ offset: 24, pageSize: 24 }, humanContext)).resolves.toEqual({
      items: [],
      nextOffset: 48,
      hasMore: true,
    });
    await expect(service.listGroupPage({ offset: 0, limit: 24 })).resolves.toEqual({ items: [], total: 36 });
  });

  test('分享 Bot 用公开名称检索，并以 canonical ID 精确匹配同名结果', async () => {
    const listBotPage = jest.fn(async () => ({
      items: [publicBot('same-name-other'), publicBot('bot:target')],
      nextOffset: 2,
      hasMore: false,
    }));
    const service = new CollaborationSquareService(createGateway({ listBotPage }));
    const signal = new AbortController().signal;

    await expect(
      service.resolveSharedBot(
        'bot:target',
        '  项目助手  ',
        humanContext,
        { viewerActorType: 'human', viewerActorId: '900003' },
        signal,
      ),
    ).resolves.toEqual(expect.objectContaining({ id: 'bot:target' }));
    expect(listBotPage).toHaveBeenCalledWith(
      {
        search: '项目助手',
        offset: 0,
        pageSize: 100,
        viewerActorType: 'human',
        viewerActorId: '900003',
      },
      humanContext,
      signal,
    );
  });

  test('分享 Bot 首页（过滤后）未命中时按 nextOffset 续读第二页并命中目标', async () => {
    // 首页 24 条不含目标但 hasMore=true：续读从 BCS 原始 nextOffset（30）开始，命中第二页目标。
    const listBotPage = jest
      .fn()
      .mockResolvedValueOnce({
        items: Array.from({ length: 24 }, (_, index) => publicBot(`bot:dup-${index}`)),
        nextOffset: 30,
        hasMore: true,
      })
      .mockResolvedValueOnce({ items: [publicBot('bot:target')], nextOffset: 31, hasMore: false });
    const service = new CollaborationSquareService(createGateway({ listBotPage }));

    await expect(service.resolveSharedBot('bot:target', '项目助手', humanContext)).resolves.toEqual(
      expect.objectContaining({ id: 'bot:target' }),
    );
    expect(listBotPage).toHaveBeenNthCalledWith(
      2,
      { search: '项目助手', offset: 30, pageSize: 100 },
      humanContext,
      undefined,
    );
  });

  test('分享 Bot 名称搜索只有同名不同 ID 时返回未命中', async () => {
    const service = new CollaborationSquareService(
      createGateway({
        listBotPage: jest.fn(async () => ({ items: [publicBot('other')], nextOffset: 1, hasMore: false })),
      }),
    );

    await expect(service.resolveSharedBot('target', '项目助手', humanContext)).resolves.toBeNull();
  });

  test('老版分享链接按 canonical 复合 ID 反查公开 Bot，无名称提示亦可命中', async () => {
    const listBotPage = jest.fn(async () => ({
      items: [publicBot('other'), { ...publicBot('uuid-a'), friendRequestBotId: '20260407_jmg31orw:152819' }],
      nextOffset: 2,
      hasMore: false,
    }));
    const service = new CollaborationSquareService(createGateway({ listBotPage }));

    await expect(service.resolvePublicBotById('20260407_jmg31orw:152819', humanContext)).resolves.toEqual(
      expect.objectContaining({ friendRequestBotId: '20260407_jmg31orw:152819' }),
    );
    expect(listBotPage).toHaveBeenCalledWith({ offset: 0, pageSize: 100 }, humanContext, undefined);
  });

  test('老版分享链接反查兼容 bot_uuid 直接命中形态', async () => {
    const listBotPage = jest.fn(async () => ({
      items: [publicBot('20260407_jmg31orw:152819')],
      nextOffset: 1,
      hasMore: false,
    }));
    const service = new CollaborationSquareService(createGateway({ listBotPage }));

    await expect(service.resolvePublicBotById('20260407_jmg31orw:152819', humanContext)).resolves.toEqual(
      expect.objectContaining({ id: '20260407_jmg31orw:152819' }),
    );
  });

  test('老版分享链接反查在过滤后第二页命中目标（hasMore 游标续读）', async () => {
    // 首页经 metadata 过滤只剩 24 条且不含目标，但游标仍有下一页；目标在第二页。
    const listBotPage = jest
      .fn()
      .mockResolvedValueOnce({
        items: Array.from({ length: 24 }, (_, index) => publicBot(`bot:hidden-${index}`)),
        nextOffset: 100,
        hasMore: true,
      })
      .mockResolvedValueOnce({ items: [publicBot('20260407_jmg31orw:152819')], nextOffset: 101, hasMore: false });
    const service = new CollaborationSquareService(createGateway({ listBotPage }));

    await expect(service.resolvePublicBotById('20260407_jmg31orw:152819', humanContext)).resolves.toEqual(
      expect.objectContaining({ id: '20260407_jmg31orw:152819' }),
    );
    expect(listBotPage).toHaveBeenNthCalledWith(2, { offset: 100, pageSize: 100 }, humanContext, undefined);
  });

  test('老版分享链接反查首页未命中时按 hasMore 翻页直至耗尽', async () => {
    // total 远大于首页条数（模拟上游按 metadata 过滤后的展示页）：停止条件是 hasMore=false，
    // 不再按 page*pageSize>=total 计算。
    const listBotPage = jest
      .fn()
      .mockResolvedValueOnce({ items: [publicBot('a')], nextOffset: 100, hasMore: true })
      .mockResolvedValueOnce({ items: [publicBot('b')], nextOffset: 101, hasMore: false });
    const service = new CollaborationSquareService(createGateway({ listBotPage }));

    await expect(service.resolvePublicBotById('missing:9', humanContext)).resolves.toBeNull();
    expect(listBotPage).toHaveBeenCalledTimes(2);
  });

  test('老版分享链接反查拒绝非复合 ID，不发起请求', async () => {
    const listBotPage = jest.fn(async () => ({ items: [], nextOffset: 0, hasMore: false }));
    const service = new CollaborationSquareService(createGateway({ listBotPage }));

    await expect(service.resolvePublicBotById('not-composite', humanContext)).resolves.toBeNull();
    expect(listBotPage).not.toHaveBeenCalled();
  });

  test('Bot Discovery 与公开群查询原样交给 Gateway', async () => {
    const discoverBots = jest.fn(async () => ({ items: [publicBot('sem')], searchMode: 'semantic' as const }));
    const listGroups = jest.fn(async () => []);
    const service = new CollaborationSquareService(createGateway({ discoverBots, listGroups }));
    const signal = new AbortController().signal;

    await expect(service.discoverBots({ keyword: '会议纪要', viewerActorType: 'human', viewerActorId: '900003' }, humanContext, signal)).resolves.toEqual(
      { items: [expect.objectContaining({ id: 'sem' })], searchMode: 'semantic' },
    );
    await service.listGroups({ search: '公开', offset: 0, limit: 20 }, signal);

    expect(discoverBots).toHaveBeenCalledWith(
      { keyword: '会议纪要', viewerActorType: 'human', viewerActorId: '900003' },
      humanContext,
      signal,
    );
    expect(listGroups).toHaveBeenCalledWith({ search: '公开', offset: 0, limit: 20 }, signal);
  });

  test('画像查询以所点 PublicBot 原样交给 Gateway', async () => {
    const getBotProfile = createGateway().getBotProfile;
    const service = new CollaborationSquareService(createGateway({ getBotProfile }));
    const target = publicBot('20260413_uhup5rb8:246864');
    const signal = new AbortController().signal;

    await service.getBotProfile(target, signal);

    expect(getBotProfile).toHaveBeenCalledWith(target, signal);
  });

  test('任务广场查询与取消信号原样交给 Gateway', async () => {
    const listPublicTasks = jest.fn(async () => ({ items: [], total: 0 }));
    const service = new CollaborationSquareService(createGateway({ listPublicTasks }));
    const signal = new AbortController().signal;

    await service.listPublicTasks({ search: '路线图', status: 'pending_claim', offset: 0, limit: 10 }, signal);

    expect(listPublicTasks).toHaveBeenCalledWith(
      { search: '路线图', status: 'pending_claim', offset: 0, limit: 10 },
      signal,
    );
  });

  test('任务详情查询原样交给 Gateway', async () => {
    const getPublicTask = jest.fn(async () => ({
      id: 'task-1',
      name: '任务',
      goal: '',
      acceptanceCriteria: [],
      status: 'pending_claim' as const,
      publisherBotName: '发布者',
      publishedAt: '',
    }));
    const service = new CollaborationSquareService(createGateway({ getPublicTask }));
    const signal = new AbortController().signal;

    await service.getPublicTask('task-1', signal);

    expect(getPublicTask).toHaveBeenCalledWith('task-1', signal);
  });
});

describe('Mock Adapter 任务方法（留作 dev/测试兜底，不再被 wired service 使用）', () => {
  // 协作广场任务 Service 已切换至真实 ApiAdapter（见 collaborationSquareTaskService）；
  // Mock Adapter 保留作 dev/测试兜底，此处通过本地 Mock-backed service 验证其 task 方法仍可用。
  const mockService = new CollaborationSquareService(new MockCollaborationSquareAdapter());
  const originalFetch = global.fetch;

  afterEach(() => {
    global.fetch = originalFetch;
  });

  function jsonResponse(body: unknown): Response {
    return {
      ok: true,
      status: 200,
      headers: { get: () => 'application/json' },
      json: async () => body,
    } as unknown as Response;
  }

  function notFoundResponse(): Response {
    return {
      ok: false,
      status: 404,
      headers: { get: () => 'application/json' },
      json: async () => ({ code: 'target_invalid' }),
    } as unknown as Response;
  }

  const taskDtos = [
    {
      task_id: 'task-plaza-001',
      name: '梳理路线图',
      goal: '输出路线图',
      acceptance_criteria: ['覆盖'],
      status: 'pending_claim',
      publisher_bot_name: '产品协作助手',
      published_at: '2026-08-19T09:00:00Z',
    },
    {
      task_id: 'task-plaza-002',
      name: '竞品研究',
      goal: '输出矩阵',
      acceptance_criteria: ['对比'],
      status: 'claimed',
      publisher_bot_name: '研究分析助手',
      published_at: '2026-08-20T10:00:00Z',
    },
  ];

  it('discoverBots 本地子串过滤返回 name_fallback（不伪装成语义搜索）', async () => {
    global.fetch = () =>
      Promise.resolve(
        jsonResponse([
          { bot_id: 'bot-1', bot_name: '规划助手', owner_name: 'Owner' },
          { bot_id: 'bot-2', bot_name: '研究助手', owner_name: 'Owner' },
        ]),
      );

    const result = await mockService.discoverBots({ keyword: '规划' });

    expect(result.searchMode).toBe('name_fallback');
    expect(result.items.map((bot) => bot.id)).toEqual(['bot-1']);
  });

  it('listPublicTasks 经 Mock Adapter 返回过滤后页', async () => {
    global.fetch = () => Promise.resolve(jsonResponse(taskDtos));

    const page = await mockService.listPublicTasks({ search: '路线图' });

    expect(page.items.map((task) => task.id)).toEqual(['task-plaza-001']);
    expect(page.total).toBe(1);
  });

  it('getPublicTask 经 Mock Adapter 返回映射后的 PublicTask', async () => {
    global.fetch = () => Promise.resolve(jsonResponse(taskDtos[0]));

    const task = await mockService.getPublicTask('task-plaza-001');

    expect(task).toEqual(
      expect.objectContaining({ id: 'task-plaza-001', status: 'pending_claim', publisherBotName: '产品协作助手' }),
    );
  });

  it('getPublicTask 未命中抛 target_invalid', async () => {
    global.fetch = () => Promise.resolve(notFoundResponse());

    await expect(mockService.getPublicTask('missing')).rejects.toMatchObject({
      code: 'target_invalid',
    });
  });
});
