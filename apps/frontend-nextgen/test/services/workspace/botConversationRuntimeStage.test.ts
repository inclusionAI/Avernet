/** @jest-environment jsdom */
import { backendRequest } from '@/services/backendApi/httpClient';
import {
  botSessionService,
  buildConversationSessionRequestRange,
  resolveChatRuntimeStage,
  supportsConversationInstanceScope,
  withConversationSubjectParams,
  type ChatBotView,
} from '@/services/workspace/botSessionService';

jest.mock('@/services/backendApi/httpClient', () => ({ backendRequest: jest.fn() }));
const request = jest.mocked(backendRequest);
const base: ChatBotView = {
  botId: 'service:entity',
  realBotId: 'service',
  ownerId: 'entity',
  displayName: 'Service',
  online: true,
  chatable: true,
  botType: 'service',
  runtimeStage: 'draft',
};
const cases: [string, Partial<ChatBotView>, 'draft' | 'verify' | 'online'][] = [
  ['team service', { isTeamBot: true }, 'online'],
  ['friend service', { isFriendBot: true }, 'online'],
  ['team personal', { isTeamBot: true, botType: 'personal' }, 'draft'],
  ['friend personal', { isFriendBot: true, botType: 'personal' }, 'draft'],
  ['friend without type', { isFriendBot: true, botType: undefined }, 'draft'],
  ['my service online', { runtimeStage: 'online' }, 'online'],
  ['my personal', { botType: 'personal', runtimeStage: 'online' }, 'draft'],
  ['my service draft', {}, 'draft'],
  ['my service verify', { runtimeStage: 'verify' }, 'verify'],
];

beforeEach(() => {
  request.mockReset();
  request.mockResolvedValue({
    code: 200000,
    data: { items: [], total: 0, session_id: 's1', title: 'Session', message_count: 0 },
  });
});

test.each(cases)('%s resolves the correct runtime', (_name, override, stage) => {
  const bot = { ...base, ...override };
  expect(resolveChatRuntimeStage(bot)).toBe(stage);
  const params = withConversationSubjectParams(bot, 'human_viewer', { user_id: 'viewer' });
  expect(params.stage).toBe(bot.botType === 'service' ? stage : undefined);
  expect(Object.hasOwn(params, 'stage')).toBe(bot.botType === 'service');
});

test.each(cases)('%s uses the same stage on all conversation requests', async (_name, override, stage) => {
  const bot = { ...base, ...override };
  await botSessionService.listSessionsPage(bot, 'human_viewer');
  await botSessionService.listSessions(bot, 'human_viewer');
  await botSessionService.createSession(bot, 'human_viewer');
  await botSessionService.getSessionDetail(bot, 'human_viewer', 's1');
  await botSessionService.deleteSession(bot, 'human_viewer', 's1');
  await botSessionService.updateSessionTitle(bot, 'human_viewer', 's1', 'Renamed');
  await botSessionService.clearContext(bot, 'human_viewer', 's1');
  await botSessionService.listMessagesPage(bot, 'human_viewer', 's1');
  await botSessionService.listModels(bot, 'human_viewer');
  await botSessionService.updateSessionModel(bot, 'human_viewer', 's1', 'model');
  await botSessionService.listFavoriteSessionsPage(bot, 'human_viewer');
  await botSessionService.toggleFavorite(bot, 'human_viewer', 's1', true);
  await botSessionService.toggleFavorite(bot, 'human_viewer', 's1', false);

  expect(request).toHaveBeenCalledTimes(13);
  for (const [url, options] of request.mock.calls) {
    expect(url).toMatch(/^\/openapi\/v1\/bots\/service\/(sessions|models)/);
    expect(options?.params).toMatchObject({ user_id: 'viewer' });
    expect(options?.params?.stage).toBe(bot.botType === 'service' ? stage : undefined);
    expect(Object.hasOwn(options?.params ?? {}, 'stage')).toBe(bot.botType === 'service');
    const ownerParams = bot.isTeamBot || bot.isFriendBot ? { owner_id: 'entity' } : {};
    expect(options?.params).toMatchObject(ownerParams);
    expect(options?.params?.f_user_id).toBe('viewer');
  }
});

test.each(['isTeamBot', 'isFriendBot'] as const)(
  '%s cannot downgrade service requests through a draft instance range',
  async (role) => {
    const bot = { ...base, [role]: true };
    const range = { deviceUuid: 'device', stage: 'draft' as const };
    await botSessionService.listSessionsPage(bot, 'viewer', 1, 20, '', range);
    await botSessionService.listFavoriteSessionsPage(bot, 'viewer', 1, 20, range);
    for (const [, options] of request.mock.calls) expect(options?.params).toMatchObject({ stage: 'online' });
  },
);

test('my Bot preserves an explicitly selected request stage', () => {
  expect(withConversationSubjectParams(base, 'viewer', { user_id: 'viewer', stage: 'verify' })).toMatchObject({
    stage: 'verify',
  });
});

test('non-subject-scoped service session lists still carry the service runtime stage', async () => {
  const bot = { ...base, runtimeStage: 'online' as const };
  await botSessionService.listSessionsPage(bot, 'viewer', 1, 100, '', undefined, false);

  expect(request).toHaveBeenCalledWith(
    '/openapi/v1/bots/service/sessions',
    expect.objectContaining({
      params: expect.objectContaining({ user_id: 'viewer', page: 1, page_size: 100, stage: 'online' }),
    }),
  );
  const params = request.mock.calls[0][1]?.params;
  expect(params).not.toHaveProperty('f_user_id');
});

test('non-subject-scoped personal session lists still omit stage', async () => {
  const bot = { ...base, botType: 'personal', runtimeStage: 'online' as const };
  await botSessionService.listSessionsPage(bot, 'viewer', 1, 100, '', undefined, false);

  expect(request).toHaveBeenCalledWith(
    '/openapi/v1/bots/service/sessions',
    expect.objectContaining({
      params: expect.objectContaining({ user_id: 'viewer', page: 1, page_size: 100 }),
    }),
  );
  const params = request.mock.calls[0][1]?.params;
  expect(params).not.toHaveProperty('stage');
  expect(params).not.toHaveProperty('f_user_id');
});

test('non-service team Bots omit even stale explicit instance-range stages', () => {
  const bot = { ...base, isTeamBot: true, botType: undefined };
  expect(withConversationSubjectParams(bot, 'viewer', { user_id: 'viewer', stage: 'verify' })).not.toHaveProperty('stage');
});

test.each(['service', 'personal'])(
  'owned %s catalog selects online and its sessions use the mapped runtime',
  async (botType) => {
    request.mockResolvedValueOnce({
      code: 200000,
      data: {
        items: [
          { bot_id: 'service', owner_entity_id: 'entity', bot_name: 'My Bot', bot_type: botType, status: 'ACTIVE' },
        ],
        total: 1,
      },
    });
    const result = await botSessionService.listOwnedBots('human_viewer');
    expect(request).toHaveBeenCalledWith(
      '/openapi/v1/bots',
      expect.objectContaining({
        method: 'GET',
        params: expect.objectContaining({ user_id: 'viewer', stage: 'online' }),
      }),
    );
    expect(result.ok).toBe(true);
    if (!result.ok) throw new Error(result.error.friendlyMessage);
    const bot = result.data[0];
    const stage = botType === 'service' ? 'online' : 'draft';
    expect(bot).toMatchObject({ botType, runtimeStage: stage });
    await botSessionService.createSession(bot, 'human_viewer');
    await botSessionService.listSessionsPage(bot, 'human_viewer');
    await botSessionService.listFavoriteSessionsPage(bot, 'human_viewer');
    await botSessionService.listModels(bot, 'human_viewer');
    for (const [, options] of request.mock.calls.slice(1)) {
      expect(options?.params?.stage).toBe(botType === 'service' ? 'online' : undefined);
      expect(Object.hasOwn(options?.params ?? {}, 'stage')).toBe(botType === 'service');
    }
  },
);

test('owned online service cannot be downgraded by stale draft instance ranges', async () => {
  const bot = { ...base, runtimeStage: 'online' as const };
  const range = { deviceUuid: 'device', stage: 'draft' as const };
  await botSessionService.listSessionsPage(bot, 'viewer', 1, 20, '', range);
  await botSessionService.listFavoriteSessionsPage(bot, 'viewer', 1, 20, range);
  for (const [, options] of request.mock.calls) expect(options?.params).toMatchObject({ stage: 'online' });
});

test.each(['personal', 'desktop', undefined])(
  'non-service type=%p omits stage even when an instance range supplies draft',
  async (botType) => {
    const bot = { ...base, botType };
    const range = { deviceUuid: 'device', stage: 'draft' as const };
    await botSessionService.listSessionsPage(bot, 'viewer', 1, 20, '', range);
    await botSessionService.listFavoriteSessionsPage(bot, 'viewer', 1, 20, range);
    for (const [, options] of request.mock.calls) expect(options?.params).not.toHaveProperty('stage');
  },
);

test('多实例范围会话详情和消息历史都透传 device_uuid', async () => {
  const range = { deviceUuid: 'device-1', stage: 'online' as const };
  request.mockClear();

  const detailResult = await botSessionService.getSessionDetail(base, 'human_viewer', 's1', range);
  const detailOptions = request.mock.calls.find(([url]) => url.endsWith('/sessions/s1'))?.[1];
  const messagesResult = await botSessionService.listMessagesPage(
    base,
    'human_viewer',
    's1',
    1,
    50,
    range,
  );
  const messagesOptions = request.mock.calls.find(([url]) => url.endsWith('/sessions/s1/messages'))?.[1];

  expect(detailResult.ok).toBe(true);
  expect(messagesResult.messages).toEqual([]);
  for (const options of [detailOptions, messagesOptions]) {
    expect(options?.params).toMatchObject({
      user_id: 'viewer',
      owner_id: 'entity',
      stage: 'online',
      device_uuid: 'device-1',
    });
  }
});

test('buildConversationSessionRequestRange derives stage and supportsConversationInstanceScope gates supported bots', () => {
  const range = buildConversationSessionRequestRange(
    { ...base, runtimeStage: 'online' as const },
    'device-1',
  );
  expect(range).toEqual({ deviceUuid: 'device-1', stage: 'online' });
  expect(supportsConversationInstanceScope({ ...base, runtimeStage: 'online' as const })).toBe(true);
  expect(supportsConversationInstanceScope({ ...base, callType: 'caller' })).toBe(false);
  expect(supportsConversationInstanceScope({ ...base, isFriendBot: true })).toBe(false);
  expect(supportsConversationInstanceScope({ ...base, engine: 'teclaw' })).toBe(false);
});

test('withConversationSubjectParams follows the directory call_type for owned personal Bots', () => {
  const owned: ChatBotView = {
    ...base,
    botId: 'personal:entity',
    realBotId: 'personal',
    botType: 'personal',
    engineOwnerId: 'entity',
  };
  // owner 模式：本人自有个人 Bot 走受鉴权保护的管理会话接口，不附加 f_user_id（既有行为）。
  expect(withConversationSubjectParams(owned, 'entity', { user_id: 'entity' })).not.toHaveProperty('f_user_id');
  // caller 模式：按 caller 排除分支处理，显式附加 f_user_id 作为会话主体。
  expect(withConversationSubjectParams({ ...owned, callType: 'caller' }, 'entity', { user_id: 'entity' })).toMatchObject({
    f_user_id: 'entity',
  });
  // 缺省（目录未下发该字段）按 owner 处理，与 owner 模式一致。
  expect(
    withConversationSubjectParams({ ...owned, callType: undefined }, 'entity', { user_id: 'entity' }),
  ).not.toHaveProperty('f_user_id');
});
