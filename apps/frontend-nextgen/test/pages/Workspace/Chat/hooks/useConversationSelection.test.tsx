/** @jest-environment jsdom */
// useConversationSelection 直测:入向 URL → Store 解析(展开/归属/范围/好友/单选)、
// 目录到达(hydrated)后未决 section 的自动重解析、出向 ConversationRouteState 投影、
// mine(交互式)/others(只读)视图数据推导。
import {
  serializeConversationRoute,
  type ConversationBotView,
  type ConversationRouteState,
} from '@/domain/conversation';
import {
  useConversationSelection,
  type UseConversationSelectionResult,
} from '@/pages/Workspace/Chat/hooks/useConversationSelection';
import type { ChatBotView } from '@/services/workspace/botSessionService';
import { conversationInitialState, useConversationStore, type ConversationState } from '@/stores/conversationStore';
import { beforeEach, describe, expect, it } from '@jest/globals';
import { act, renderHook } from '@testing-library/react';

const managedBot: ChatBotView = {
  botId: 'bot-a:1',
  realBotId: 'bot-a',
  ownerId: '1',
  displayName: '管理 Bot',
  online: true,
  chatable: true,
};
const friendBot: ChatBotView = {
  botId: 'friend:2',
  realBotId: 'friend',
  ownerId: '2',
  displayName: '好友 Bot',
  online: true,
  chatable: true,
  isFriendBot: true,
};
const managedView: ConversationBotView = { bot: managedBot, section: 'managed' };
const friendView: ConversationBotView = { bot: friendBot, section: 'friend' };
const emptyList = {
  items: [],
  page: 1,
  total: 0,
  hasMore: false,
  loading: false,
  error: null,
  isLoadingMore: false,
  loadMoreError: null,
};

interface SelectionHookProps {
  managedBots: ConversationBotView[];
  friendBots: ConversationBotView[];
  hydrated: boolean;
}

function seedStore(patch: Partial<ConversationState>) {
  act(() => {
    // 合并进当前态(不清掉既有选中),与页内 Store 变更语义一致。
    useConversationStore.setState((current) => ({ ...current, ...patch }));
  });
}

beforeEach(() => {
  useConversationStore.setState({ ...conversationInitialState });
});

describe('useConversationSelection 入向(URL → Store)', () => {
  it('friend 深链:展开 Bot、origin=mine、单选会话', () => {
    const { result } = renderHook(() =>
      useConversationSelection({ managedBots: [managedView], friendBots: [friendView], hydrated: false }),
    );

    act(() => result.current.onRouteSelection({ section: 'friend', botId: 'friend:2', sessionId: 's2' }));

    const store = useConversationStore.getState();
    expect(store.expandedBotIds['friend:2']).toBe(true);
    expect(store.selectedBotId).toBe('friend:2');
    expect(store.selectedSection).toBe('friend');
    expect(store.selectedOrigin).toBe('mine');
    expect(store.selectedScope).toBe('all');
    expect(store.selectedFriendUserId).toBeNull();
    expect(store.selectedSessionId).toBe('s2');
  });

  it('managed/mine + scope=favorite:记忆归属与范围并单选', () => {
    const { result } = renderHook(() =>
      useConversationSelection({ managedBots: [managedView], friendBots: [], hydrated: false }),
    );

    act(() =>
      result.current.onRouteSelection({
        section: 'managed',
        botId: 'bot-a:1',
        origin: 'mine',
        scope: 'favorite',
        sessionId: 's1',
      }),
    );

    const store = useConversationStore.getState();
    expect(store.expandedBotIds['bot-a:1']).toBe(true);
    // mine 是缺省归属:记忆位保持未写(与 Sidebar 侧的 `?? 'mine'` 读取一致)。
    expect(store.originByManagedBotId['bot-a:1'] ?? 'mine').toBe('mine');
    expect(store.effectiveScopeByManagedBotId['bot-a:1']).toBe('favorite');
    expect(store.selectedOrigin).toBe('mine');
    expect(store.selectedScope).toBe('favorite');
    expect(store.selectedSessionId).toBe('s1');
  });

  it('managed/others 深链:置归属、展开好友分组、选中只读会话', () => {
    const { result } = renderHook(() =>
      useConversationSelection({ managedBots: [managedView], friendBots: [], hydrated: false }),
    );

    act(() =>
      result.current.onRouteSelection({
        section: 'managed',
        botId: 'bot-a:1',
        origin: 'others',
        friendUserId: 'f9',
        sessionId: 'os1',
      }),
    );

    const store = useConversationStore.getState();
    expect(store.originByManagedBotId['bot-a:1']).toBe('others');
    expect(store.effectiveScopeByManagedBotId['bot-a:1']).toBe('all');
    expect(store.expandedFriendUserIdsByBotId['bot-a:1']?.f9).toBe(true);
    expect(store.selectedOrigin).toBe('others');
    expect(store.selectedFriendUserId).toBe('f9');
    expect(store.selectedSessionId).toBe('os1');
  });

  it('section 未解析的深链:目录到达后自动按目录重解析一次', () => {
    // 目录尚未就绪(hydrated=false、列表为空):解析保持未决(section=null)。
    const { result, rerender } = renderHook<UseConversationSelectionResult, SelectionHookProps>(
      (props) => useConversationSelection(props),
      { initialProps: { managedBots: [], friendBots: [], hydrated: false } },
    );

    act(() => result.current.onRouteSelection({ botId: 'bot-a:1', sessionId: 's1' }));
    expect(useConversationStore.getState().selectedSection).toBeNull();

    // 目录就绪且含该 Bot → 未决路由按目录重解析为 managed。
    rerender({ managedBots: [managedView], friendBots: [], hydrated: true });
    const store = useConversationStore.getState();
    expect(store.selectedSection).toBe('managed');
    expect(store.selectedOrigin).toBe('mine');
    expect(store.selectedSessionId).toBe('s1');
  });

  it('目录不可匹配的 bot:section 保持未解析(原样透传)', () => {
    const { result } = renderHook(() =>
      useConversationSelection({ managedBots: [managedView], friendBots: [friendView], hydrated: true }),
    );

    act(() => result.current.onRouteSelection({ botId: 'ghost-bot', sessionId: 's9' }));

    const store = useConversationStore.getState();
    expect(store.selectedBotId).toBe('ghost-bot');
    expect(store.selectedSection).toBeNull();
  });

  it('完全空的解析(无参数 URL)不清空页内已有选中', () => {
    seedStore({
      selectedBotId: 'bot-a:1',
      selectedSection: 'managed',
      selectedOrigin: 'mine',
      selectedSessionId: 's1',
    });
    const { result } = renderHook(() =>
      useConversationSelection({ managedBots: [managedView], friendBots: [], hydrated: true }),
    );

    act(() => result.current.onRouteSelection({}));

    const store = useConversationStore.getState();
    expect(store.selectedBotId).toBe('bot-a:1');
    expect(store.selectedSessionId).toBe('s1');
  });

  it('origin=others 平铺会话无需 friend，保留 sessionId', () => {
    const { result } = renderHook(() =>
      useConversationSelection({ managedBots: [managedView], friendBots: [], hydrated: true }),
    );

    act(() =>
      result.current.onRouteSelection({
        section: 'managed',
        botId: 'bot-a:1',
        origin: 'others',
        sessionId: 's9',
      }),
    );

    const store = useConversationStore.getState();
    expect(store.selectedBotId).toBe('bot-a:1');
    expect(store.selectedOrigin).toBe('others');
    expect(store.selectedSessionId).toBe('s9');
    // 投影保持 origin=others 且无 session= 串。
    expect(result.current.selection).toEqual({
      botId: 'bot-a:1',
      section: 'managed',
      origin: 'others',
      scope: undefined,
      friendUserId: undefined,
      sessionId: 's9',
    });
    expect(serializeConversationRoute(result.current.selection)).toBe(
      `section=managed&bot=${encodeURIComponent('bot-a:1')}&origin=others&session=s9`,
    );
  });
});

describe('useConversationSelection 出向(Store → 路由投影)', () => {
  it('managed/others 选中:带 origin=others + friend,scope 被剥离', () => {
    seedStore({
      selectedBotId: 'bot-a:1',
      selectedSection: 'managed',
      selectedOrigin: 'others',
      selectedScope: 'all',
      selectedFriendUserId: 'f9',
      selectedSessionId: 'os1',
    });
    const { result } = renderHook(() =>
      useConversationSelection({ managedBots: [managedView], friendBots: [], hydrated: false }),
    );

    expect(result.current.selection).toEqual({
      botId: 'bot-a:1',
      section: 'managed',
      origin: 'others',
      scope: undefined,
      friendUserId: 'f9',
      sessionId: 'os1',
    });
    expect(result.current.origin).toBe('others');
  });

  it('friend 选中:不携带 managed-only 字段', () => {
    seedStore({
      selectedBotId: 'friend:2',
      selectedSection: 'friend',
      selectedOrigin: 'mine',
      selectedScope: 'all',
      selectedSessionId: 's2',
    });
    const { result } = renderHook(() =>
      useConversationSelection({ managedBots: [], friendBots: [friendView], hydrated: false }),
    );

    expect(result.current.selection).toEqual({
      botId: 'friend:2',
      section: 'friend',
      origin: undefined,
      scope: undefined,
      friendUserId: undefined,
      sessionId: 's2',
    });
    expect(result.current.origin).toBe('mine');
  });

  it('无选中:投影空对象', () => {
    const { result } = renderHook(() =>
      useConversationSelection({ managedBots: [managedView], friendBots: [], hydrated: false }),
    );
    const selection: ConversationRouteState = result.current.selection;
    expect(selection).toEqual({});
  });

  it('选中 Bot 的归属切换:投影跟随新归属,不残留 mine(AC-6/AC-7)', () => {
    seedStore({
      selectedBotId: 'bot-a:1',
      selectedSection: 'managed',
      selectedOrigin: 'mine',
      selectedScope: 'all',
      selectedSessionId: 's1',
    });
    const { result } = renderHook(() =>
      useConversationSelection({ managedBots: [managedView], friendBots: [], hydrated: true }),
    );
    // 前置:mine 选中投影 origin=mine。
    expect(result.current.selection.scope).toBe('all');

    // 切到「他人发起的」续选中会话能已失效,但 origin/scope 需立即跟随投影。
    act(() => useConversationStore.getState().setManagedBotOrigin('bot-a:1', 'others'));

    expect(result.current.selection).toEqual({
      botId: 'bot-a:1',
      section: 'managed',
      origin: 'others',
      scope: undefined,
      friendUserId: undefined,
      sessionId: undefined,
    });
    expect(serializeConversationRoute(result.current.selection)).toBe(
      `section=managed&bot=${encodeURIComponent('bot-a:1')}&origin=others`,
    );
  });
});

describe('useConversationSelection 视图数据推导', () => {
  it('mine 选中:交互式推导出 Bot 与会话', () => {
    seedStore({
      selectedBotId: 'bot-a:1',
      selectedSection: 'managed',
      selectedOrigin: 'mine',
      selectedSessionId: 's1',
      sessionsByBotId: {
        'bot-a:1': {
          botId: 'bot-a:1',
          origin: 'mine',
          scope: 'all',
          sessions: {
            ...emptyList,
            items: [
              {
                sessionId: 's1',
                botId: 'bot-a:1',
                title: '我的会话',
                messageCount: 2,
                gmtModified: '',
                gmtCreate: '',
              },
            ],
          },
          friendDirectory: { items: [], loading: false, error: null },
          friendGroups: {},
        },
      },
    });
    const { result } = renderHook(() =>
      useConversationSelection({ managedBots: [managedView], friendBots: [friendView], hydrated: false }),
    );

    expect(result.current.interactive.bot?.botId).toBe('bot-a:1');
    expect(result.current.interactive.session?.sessionId).toBe('s1');
    expect(result.current.readonly).toEqual({ bot: null, friend: null, session: null });
  });

  it('选中会话所在的缓存归属不匹配(origin 被切到 others)时不可见', () => {
    seedStore({
      selectedBotId: 'bot-a:1',
      selectedSection: 'managed',
      selectedOrigin: 'mine',
      selectedSessionId: 's1',
    });
    const { result } = renderHook(() =>
      useConversationSelection({ managedBots: [managedView], friendBots: [], hydrated: false }),
    );
    expect(result.current.interactive.session).toBeNull();

    seedStore({
      sessionsByBotId: {
        'bot-a:1': {
          botId: 'bot-a:1',
          origin: 'others',
          scope: 'all',
          sessions: {
            ...emptyList,
            items: [
              {
                sessionId: 's1',
                botId: 'bot-a:1',
                title: '我的会话',
                messageCount: 0,
                gmtModified: '',
                gmtCreate: '',
              },
            ],
          },
          friendDirectory: { items: [], loading: false, error: null },
          friendGroups: {},
        },
      },
    });
    // 缓存仍挂着旧 origin=mine 印记之外的others 归属:mine 读取按 origin 门禁丢弃。
    expect(result.current.interactive.session).toBeNull();
  });

  it('others 选中:只读三元组来自 others 缓存;缺缓存降级 null', () => {
    seedStore({
      sessionsByBotId: {
        'bot-a:1': {
          botId: 'bot-a:1',
          origin: 'others',
          scope: 'all',
          sessions: emptyList,
          friendDirectory: { items: [], loading: false, error: null },
          friendGroups: {
            f9: {
              friend: { userId: 'f9', displayName: '小明' },
              state: 'loaded',
              sessions: {
                ...emptyList,
                items: [
                  {
                    sessionId: 'os1',
                    botId: 'bot-a:1',
                    title: '他人会话',
                    messageCount: 0,
                    gmtModified: '',
                    gmtCreate: '',
                  },
                ],
              },
              expanded: true,
            },
          },
        },
      },
      selectedBotId: 'bot-a:1',
      selectedSection: 'managed',
      selectedOrigin: 'others',
      selectedFriendUserId: 'f9',
      selectedSessionId: 'os1',
    });
    const { result } = renderHook(() =>
      useConversationSelection({ managedBots: [managedView], friendBots: [], hydrated: false }),
    );

    expect(result.current.readonly.bot?.botId).toBe('bot-a:1');
    expect(result.current.readonly.friend).toEqual({ userId: 'f9', displayName: '小明' });
    expect(result.current.readonly.session?.sessionId).toBe('os1');

    // 清掉缓存(如 sessionKey 过滤重建)后由认领快照兜底:会话与好友资料仍可解析,bot 仍来自目录。
    act(() => seedStore({ sessionsByBotId: {} }));
    expect(result.current.readonly).toEqual({
      bot: managedBot,
      friend: { userId: 'f9', displayName: '小明' },
      session: {
        sessionId: 'os1',
        botId: 'bot-a:1',
        title: '他人会话',
        messageCount: 0,
        gmtModified: '',
        gmtCreate: '',
      },
    });
  });

  it('selectReadonlySession:展开 Bot/好友并写入 others 选中', () => {
    const { result } = renderHook(() =>
      useConversationSelection({ managedBots: [managedView], friendBots: [], hydrated: false }),
    );

    act(() => result.current.selectReadonlySession('bot-a:1', 'os1', 'f9'));

    const store = useConversationStore.getState();
    expect(store.expandedBotIds['bot-a:1']).toBe(true);
    expect(store.expandedFriendUserIdsByBotId['bot-a:1']?.f9).toBe(true);
    expect(store.selectedOrigin).toBe('others');
    expect(store.selectedFriendUserId).toBe('f9');
    expect(store.selectedSessionId).toBe('os1');
  });
});

describe('已打开主会话的保留快照(过滤把会话移出列表时仍驱动主舞台)', () => {
  const rowOf = (botId: string, sessionId: string, title = sessionId) => ({
    sessionId,
    botId,
    title,
    messageCount: 0,
    gmtCreate: '',
    gmtModified: '',
  });
  const mineViewOf = (sessionId: string) => ({
    botId: 'bot-a:1',
    origin: 'mine' as const,
    scope: 'all' as const,
    sessions: { ...emptyList, items: [rowOf('bot-a:1', sessionId)] },
    friendDirectory: { items: [], loading: false, error: null },
    friendGroups: {},
  });

  it('mine:列表缓存被过滤删除后,快照继续驱动主会话;选中身份变化即失效', () => {
    seedStore({
      sessionsByBotId: { 'bot-a:1': mineViewOf('s1') },
      selectedBotId: 'bot-a:1',
      selectedSection: 'managed',
      selectedOrigin: 'mine',
      selectedScope: 'all',
      selectedSessionId: 's1',
    });
    const { result } = renderHook(() =>
      useConversationSelection({ managedBots: [managedView], friendBots: [], hydrated: false }),
    );
    expect(result.current.interactive.session?.sessionId).toBe('s1');

    // setSessionKeyFilter 等过滤变化会删除列表缓存;中央认领在解析成功后已写快照,舞台保持打开。
    expect(useConversationStore.getState().selectedSessionSnapshot?.session.sessionId).toBe('s1');
    act(() => seedStore({ sessionsByBotId: {} }));
    expect(result.current.interactive.session?.sessionId).toBe('s1');
    // spec: 搜索只改变侧栏列表,不因结果为空而自动关闭已打开的主会话。
    expect(result.current.interactive.bot?.botId).toBe('bot-a:1');

    // 选中其他会话后快照身份失效,不得复活旧会话。
    act(() =>
      useConversationStore.getState().selectConversation({
        botId: 'bot-a:1',
        section: 'managed',
        origin: 'mine',
        scope: 'all',
        friendUserId: null,
        sessionId: 's2' as string | null,
      }),
    );
    expect(useConversationStore.getState().selectedSessionSnapshot).toBeNull();
    expect(result.current.interactive.session).toBeNull();
  });

  it('friend:好友列表被过滤删除后,快照继续驱动主会话', () => {
    seedStore({
      friendBotSessionsByBotId: { 'friend:2': { ...emptyList, items: [rowOf('friend:2', 'fs1')] } },
      selectedBotId: 'friend:2',
      selectedSection: 'friend',
      selectedOrigin: 'mine',
      selectedScope: 'all',
      selectedSessionId: 'fs1',
    });
    const { result } = renderHook(() =>
      useConversationSelection({ managedBots: [], friendBots: [friendView], hydrated: false }),
    );
    expect(result.current.interactive.session?.sessionId).toBe('fs1');

    // 解析成功即中央认领;过滤删除好友列表缓存后主会话保持打开。
    expect(useConversationStore.getState().selectedSessionSnapshot?.session.sessionId).toBe('fs1');
    act(() => seedStore({ friendBotSessionsByBotId: {} }));
    expect(result.current.interactive.session?.sessionId).toBe('fs1');
  });

  it('selectReadonlySession 写入快照;others 分组缓存被过滤删除后仍可解析只读会话与好友', () => {
    seedStore({
      sessionsByBotId: {
        'bot-a:1': {
          botId: 'bot-a:1',
          origin: 'others',
          scope: 'all',
          sessions: emptyList,
          friendDirectory: { items: [{ userId: 'f9', displayName: '小明' }], loading: false, error: null },
          friendGroups: {
            f9: {
              friend: { userId: 'f9', displayName: '小明' },
              state: 'loaded',
              sessions: { ...emptyList, items: [rowOf('bot-a:1', 'os1', '他人会话')] },
              expanded: true,
            },
          },
        },
      },
    });
    const { result } = renderHook(() =>
      useConversationSelection({ managedBots: [managedView], friendBots: [], hydrated: false }),
    );

    act(() => result.current.selectReadonlySession('bot-a:1', 'os1', 'f9'));
    expect(useConversationStore.getState().selectedSessionSnapshot?.session.sessionId).toBe('os1');
    expect(result.current.readonly.session?.sessionId).toBe('os1');

    // 过滤变化删除 others 缓存(目录+分组),只读舞台仍由快照提供会话与好友资料。
    act(() => seedStore({ sessionsByBotId: {} }));
    expect(result.current.readonly.session?.sessionId).toBe('os1');
    expect(result.current.readonly.friend).toEqual({ userId: 'f9', displayName: '小明' });
    expect(result.current.readonly.bot?.botId).toBe('bot-a:1');
  });
});

it('URL selections and readonly session selections expand only their target Bot', () => {
  const { result } = renderHook(() =>
    useConversationSelection({ managedBots: [managedView], friendBots: [friendView], hydrated: true }),
  );
  act(() => useConversationStore.getState().setExpandedBot(managedBot.botId, true));
  act(() =>
    result.current.onRouteSelection({ section: 'friend', botId: friendBot.botId, sessionId: 'friend-session' }),
  );
  expect(useConversationStore.getState().expandedBotIds).toEqual({ [friendBot.botId]: true });
  act(() => result.current.selectReadonlySession(managedBot.botId, 'other-session', 'another-user'));
  expect(useConversationStore.getState().expandedBotIds).toEqual({ [managedBot.botId]: true });
});

describe('我协作的 Bot 路由和只读选择', () => {
  const teamView: ConversationBotView = { bot: managedBot, section: 'team' };
  it('无 section 深链解析 team，保留 session；只读选中与 URL 不降级 managed', () => {
    const { result } = renderHook(() =>
      useConversationSelection({ managedBots: [teamView], friendBots: [], hydrated: true }),
    );
    act(() => result.current.onRouteSelection({ botId: managedBot.botId, sessionId: 'explicit' }));
    expect(result.current.selection).toMatchObject({ section: 'team', sessionId: 'explicit' });
    act(() => result.current.selectReadonlySession(managedBot.botId, 'other-session', 'reader'));
    expect(result.current.selection).toMatchObject({
      section: 'team',
      origin: 'others',
      friendUserId: 'reader',
      sessionId: 'other-session',
    });
    expect(result.current.origin).toBe('others');
    expect(result.current.interactive).toEqual({ bot: null, session: null });
  });
});

it('团队 others 深链覆盖之前 favorite 范围，强制 all', () => {
  const teamView: ConversationBotView = { bot: managedBot, section: 'team' };
  useConversationStore.getState().setManagedBotScope(managedBot.botId, 'favorite');
  const { result } = renderHook(() =>
    useConversationSelection({ managedBots: [teamView], friendBots: [], hydrated: true }),
  );
  act(() =>
    result.current.onRouteSelection({
      section: 'team',
      botId: managedBot.botId,
      origin: 'others',
      friendUserId: 'reader',
      sessionId: 's1',
    }),
  );
  expect(useConversationStore.getState().selectedScope).toBe('all');
  expect(useConversationStore.getState().effectiveScopeByManagedBotId[managedBot.botId]).toBe('all');
});

it('团队目录晚到覆盖重复好友归类时，切到 team 请求上下文而不复用好友缓存', () => {
  const bot = { ...friendBot, isFriendBot: false, isTeamBot: true };
  const teamView: ConversationBotView = { bot, section: 'team' };
  const { result, rerender } = renderHook((props: SelectionHookProps) => useConversationSelection(props), {
    initialProps: { managedBots: [] as ConversationBotView[], friendBots: [friendView], hydrated: false },
  });
  act(() => result.current.onRouteSelection({ section: 'friend', botId: bot.botId, sessionId: 'old' }));
  act(() =>
    useConversationStore.getState().setFriendBotSessions(bot.botId, {
      ...emptyList,
      items: [
        { botId: bot.botId, sessionId: 'old', title: '好友缓存', messageCount: 1, gmtCreate: '', gmtModified: '' },
      ],
    }),
  );
  expect(result.current.interactive.bot?.isFriendBot).toBe(true);
  rerender({ managedBots: [teamView], friendBots: [], hydrated: true });
  expect(result.current.selection).toMatchObject({ section: 'team', botId: bot.botId, sessionId: 'old' });
  expect(result.current.interactive).toEqual({ bot: null, session: null });
  expect(useConversationStore.getState().originByManagedBotId[bot.botId] ?? 'mine').toBe('mine');
});

describe('无显式写点的选中由选择 Hook 中央认领快照', () => {
  const rowOf = (botId: string, sessionId: string, title = sessionId) => ({
    sessionId,
    botId,
    title,
    messageCount: 0,
    gmtCreate: '',
    gmtModified: '',
  });

  it('mine:URL 深链解析出生的会话被认领,缓存被过滤删除后主会话仍保持', () => {
    seedStore({
      sessionsByBotId: {
        'bot-a:1': {
          botId: 'bot-a:1',
          origin: 'mine',
          scope: 'all',
          sessions: { ...emptyList, items: [rowOf('bot-a:1', 's1')] },
          friendDirectory: { items: [], loading: false, error: null },
          friendGroups: {},
        },
      },
    });
    const { result } = renderHook(() =>
      useConversationSelection({ managedBots: [managedView], friendBots: [], hydrated: false }),
    );

    // URL 入向只写选中,无显式写点;解析成功即认领。
    act(() => result.current.onRouteSelection({ section: 'managed', botId: 'bot-a:1', sessionId: 's1' }));
    expect(result.current.interactive.session?.sessionId).toBe('s1');
    expect(useConversationStore.getState().selectedSessionSnapshot?.session.sessionId).toBe('s1');

    // 过滤变化删除列表缓存后,已打开主会话仍由快照驱动。
    act(() => seedStore({ sessionsByBotId: {} }));
    expect(result.current.interactive.session?.sessionId).toBe('s1');
  });

  it('others:URL 深链解析出的只读会话与好友资料被认领,缓存被过滤删除后仍可解析', () => {
    const { result } = renderHook(() =>
      useConversationSelection({ managedBots: [managedView], friendBots: [], hydrated: false }),
    );
    act(() =>
      result.current.onRouteSelection({
        section: 'managed',
        botId: 'bot-a:1',
        origin: 'others',
        friendUserId: 'f9',
        sessionId: 'os1',
      }),
    );
    act(() =>
      seedStore({
        sessionsByBotId: {
          'bot-a:1': {
            botId: 'bot-a:1',
            origin: 'others',
            scope: 'all',
            sessions: emptyList,
            friendDirectory: { items: [{ userId: 'f9', displayName: '小明' }], loading: false, error: null },
            friendGroups: {
              f9: {
                friend: { userId: 'f9', displayName: '小明' },
                state: 'loaded',
                sessions: { ...emptyList, items: [rowOf('bot-a:1', 'os1', '他人会话')] },
                expanded: true,
              },
            },
          },
        },
      }),
    );
    expect(result.current.readonly.session?.sessionId).toBe('os1');
    expect(useConversationStore.getState().selectedSessionSnapshot?.session.sessionId).toBe('os1');

    // 过滤变化删除 others 缓存(目录+分组),只读舞台仍由快照提供会话与好友资料。
    act(() => seedStore({ sessionsByBotId: {} }));
    expect(result.current.readonly.session?.sessionId).toBe('os1');
    expect(result.current.readonly.friend).toEqual({ userId: 'f9', displayName: '小明' });
  });
});

describe('Coding Bot 会话归属按 sessionId 解析', () => {
  const codingBot: ChatBotView = {
    ...managedBot,
    botId: 'coding-bot:2088',
    realBotId: 'coding-bot',
    ownerId: '2088',
    isAgentCodingBot: true,
  };
  const codingView: ConversationBotView = { bot: codingBot, section: 'team' };
  const rowOf = (sessionId: string) => ({
    sessionId,
    botId: codingBot.botId,
    title: sessionId,
    messageCount: 0,
    gmtCreate: '',
    gmtModified: '',
  });

  it('深链中的创建者与当前用户相同（含数字前导零）时覆盖错误 origin 为 mine', () => {
    const { result } = renderHook(() =>
      useConversationSelection({ userId: '101', managedBots: [codingView], friendBots: [], hydrated: true }),
    );
    const sessionId = 'user:000101:session:mine:agent:coding-bot';

    act(() =>
      result.current.onRouteSelection({
        section: 'team',
        botId: codingBot.botId,
        origin: 'others',
        friendUserId: '999',
        sessionId,
      }),
    );

    const store = useConversationStore.getState();
    expect(store.selectedOrigin).toBe('mine');
    expect(store.selectedFriendUserId).toBeNull();
    expect(store.selectedSessionId).toBe(sessionId);
  });

  it('深链中的创建者不同时切到 others，并把 Coding 会话解析为交互舞台', () => {
    const sessionId = 'user:202:session:shared:agent:coding-bot';
    seedStore({
      sessionsByBotId: {
        [codingBot.botId]: {
          botId: codingBot.botId,
          origin: 'others',
          scope: 'all',
          sessions: { ...emptyList, items: [rowOf(sessionId)] },
          friendDirectory: { items: [], loading: false, error: null },
          friendGroups: {},
        },
      },
    });
    const { result } = renderHook(() =>
      useConversationSelection({ userId: '101', managedBots: [codingView], friendBots: [], hydrated: true }),
    );

    act(() =>
      result.current.onRouteSelection({
        section: 'team',
        botId: codingBot.botId,
        origin: 'mine',
        sessionId,
      }),
    );

    const store = useConversationStore.getState();
    expect(store.selectedOrigin).toBe('others');
    expect(store.selectedFriendUserId).toBe('202');
    expect(result.current.interactive.session?.sessionId).toBe(sessionId);
    expect(result.current.readonly.session).toBeNull();
  });

  it.each(['legacy-session-id', 'user:202:session:shared:agent:coding-bot'])(
    'reclassifies Coding links for the recipient and ignores stale friend hints: %s',
    (sessionId) => {
      const { result, rerender } = renderHook(
        ({ userId }) => useConversationSelection({ userId, managedBots: [codingView], friendBots: [], hydrated: true }),
        { initialProps: { userId: 'anonymous' } },
      );
      act(() => result.current.onRouteSelection({
        section: 'team', botId: codingBot.botId, origin: 'mine', friendUserId: 'stale', sessionId,
      }));
      expect(useConversationStore.getState().selectedSessionId).toBe(sessionId);
      act(() => rerender({ userId: '101' }));
      expect(useConversationStore.getState()).toMatchObject({
        selectedOrigin: 'others', selectedSessionId: sessionId,
        selectedFriendUserId: sessionId === 'legacy-session-id' ? null : '202',
      });
      // The same URL belongs in mine when opened by its creator, regardless of the sender's origin hint.
      act(() => rerender({ userId: '202' }));
      expect(useConversationStore.getState()).toMatchObject({
        selectedOrigin: sessionId === 'legacy-session-id' ? 'others' : 'mine',
        selectedFriendUserId: null,
      });
    },
  );

  it('目录与用户身份到达后修复老分享链接错误的 origin=mine', () => {
    const sessionId = 'user:202:session:shared:agent:coding-bot';
    const initialProps = {
      userId: '101',
      managedBots: [] as ConversationBotView[],
      friendBots: [] as ConversationBotView[],
      hydrated: false,
    };
    const { result, rerender } = renderHook(
      (props: typeof initialProps) =>
        useConversationSelection(props),
      { initialProps },
    );

    // 模拟真实冷启动：URL 先解析，Coding Bot 目录尚未到达，owner 深链会被旧逻辑保留为 mine。
    act(() =>
      result.current.onRouteSelection({
        section: 'team',
        botId: codingBot.botId,
        origin: 'mine',
        sessionId,
      }),
    );
    expect(useConversationStore.getState().selectedOrigin).toBe('mine');

    act(() =>
      rerender({
        ...initialProps,
        managedBots: [codingView],
        hydrated: true,
      }),
    );

    const store = useConversationStore.getState();
    expect(store.selectedOrigin).toBe('others');
    expect(store.selectedFriendUserId).toBe('202');
    expect(store.selectedSessionId).toBe(sessionId);
  });
});
