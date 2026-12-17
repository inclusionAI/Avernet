/** @jest-environment jsdom */
jest.mock('@/capabilities', () => ({
  getCapabilities: () => ({
    trackerAdapter: { expo: jest.fn(), click: jest.fn() },
    getConversationInstanceScope: () => ({ value: null }),
    getCodingBotConversationHost: () => ({
      value: {
        runSessionAction: jest.fn(async () => ({ ok: true })),
        sessionArchive: {
          list: jest.fn(async () => ({ ok: true })),
          restore: jest.fn(async () => ({ ok: true })),
          preview: jest.fn(async () => ({ ok: true })),
          listRestored: jest.fn(async () => ({ ok: true })),
        },
      },
    }),
  }),
}));

import type { CodingBotSessionArchiveItem, ConversationBotView, ConversationSessionArchiveListState } from '@/domain/conversation/types';
import type { ConversationSidebarProps } from '@/pages/Workspace/Chat/components/ConversationSidebar';
import { ManagedItem } from '@/pages/Workspace/Chat/components/ConversationSidebarItems';
import { useConversationStore } from '@/stores/conversationStore';
import { beforeEach, describe, expect, it } from '@jest/globals';
import '@testing-library/jest-dom';
import '@testing-library/jest-dom/jest-globals';
import { fireEvent, render, screen } from '@testing-library/react';
import { emptyList, seedStore, sessionsModel, sidebarProps } from './ConversationSidebar.testUtils';

const bot = {
  botId: 'coding-team:entity-other',
  realBotId: 'coding-team',
  ownerId: 'entity-other',
  displayName: '协作 Coding Bot',
  online: true,
  chatable: true,
  isFriendBot: false,
  isAgentCodingBot: true,
  engine: 'aicoding',
};
const view: ConversationBotView = { bot, section: 'team' };
const botId = bot.botId;

const collabSessionId = 'agent:main:session:collab:agent:member-task';
const archiveItem: CodingBotSessionArchiveItem = {
  sessionKey: collabSessionId,
  archiveId: 'archive-collab-1',
  title: '协作归档会话',
  sessionKind: 'user',
  createdAt: '2026-11-01T08:00:00.000Z',
  updatedAt: '2026-11-01T08:00:00.000Z',
  lastActiveAt: '2026-11-01T08:00:00.000Z',
  archivedAt: '2026-11-02T08:00:00.000Z',
  messageCount: 6,
  restoredAt: null,
  restoreStatus: 'archived',
  restore: null,
  sessionSource: 'collab',
};

const emptyArchives = () => ({
  items: [],
  nextCursor: null,
  catalogRevision: null,
  loading: false,
  error: null,
  isLoadingMore: false,
  loadMoreError: null,
  availability: 'supported' as const,
  restoreAvailability: 'supported' as const,
  operationIds: [],
  isSubmitting: false,
  restoreError: null,
  restoredItems: [],
});

beforeEach(() => {
  useConversationStore.getState().reset();
});

function setup(overrides: Partial<ConversationSidebarProps> = {}) {
  const props = sidebarProps({ sessions: sessionsModel(), ...overrides });
  return { props };
}

describe('协作 Coding Bot 的协作会话与归档能力', () => {
  it('即使不是当前用户 owner，也在协作来源下展示普通协作会话', () => {
    const { props } = setup();
    props.sessions.archives.shortcut = { botId, counts: { mine: 0, others: 0, collab: 1 }, hasMore: false };
    seedStore((store) => {
      store.setManagedBotOrigin(botId, 'collab', { supportsScopesOutsideMine: true });
      store.setManagedBotCache(botId, {
        botId,
        origin: 'collab',
        scope: 'all',
        sessionArchives: emptyArchives(),
        sessions: {
          ...emptyList(),
          total: 1,
          items: [
            {
              sessionId: collabSessionId,
              botId,
              title: '协作派发会话',
              messageCount: 3,
              gmtCreate: '2026-11-01T08:00:00.000Z',
              gmtModified: '2026-11-01T08:10:00.000Z',
            },
          ],
        },
        friendDirectory: { items: [], loading: false, error: null },
        friendGroups: {},
      });
      store.setExpandedBot(botId, true);
      store.selectConversation({
        botId,
        section: 'team',
        origin: 'collab',
        scope: 'all',
        friendUserId: null,
        sessionId: null,
      });
    });

    render(<ManagedItem view={view} props={{ ...props, store: useConversationStore.getState() }} />);

    expect(screen.getByText('协作派发会话')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '发起人与会话筛选' }));
    expect(screen.getByRole('button', { name: '协作' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '已归档' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '发起人与会话筛选' }));
    fireEvent.click(screen.getByRole('button', { name: '查看已归档会话' }));
    expect(useConversationStore.getState().effectiveScopeByManagedBotId[botId]).toBe('archived');
    expect(useConversationStore.getState().originByManagedBotId[botId]).toBe('collab');
  });

  it('协作来源的已归档 scope 能渲染协作归档列表', () => {
    const { props } = setup();
    seedStore((store) => {
      store.setManagedBotOrigin(botId, 'collab', { supportsScopesOutsideMine: true });
      store.setManagedBotScope(botId, 'archived');
      store.setManagedBotCache(botId, {
        botId,
        origin: 'collab',
        scope: 'archived',
        sessions: emptyList(),
        friendDirectory: { items: [], loading: false, error: null },
        friendGroups: {},
        sessionArchives: { ...emptyArchives(), items: [archiveItem] },
      });
      store.setExpandedBot(botId, true);
      store.selectConversation({
        botId,
        section: 'team',
        origin: 'collab',
        scope: 'archived',
        friendUserId: null,
        sessionId: null,
      });
    });

    render(<ManagedItem view={view} props={{ ...props, store: useConversationStore.getState() }} />);

    expect(screen.getByText('协作归档会话')).toBeInTheDocument();
    expect(screen.queryByLabelText('搜索归档会话')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '会话ID检索' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '批量恢复' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '发起人与会话筛选' }));
    expect(screen.getByRole('button', { name: '协作', hidden: false })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '已归档', hidden: false })).toBeInTheDocument();
  });
});

describe('isAgentCodingBot · 会话列表归档快捷入口', () => {
  function renderList({
    selected = true, coding = true, scope = 'all', archiveState, hasMore = false, count,
  }: {
    count?: number;
    selected?: boolean;
    coding?: boolean;
    scope?: 'all' | 'favorite';
    archiveState?: ConversationSessionArchiveListState;
    hasMore?: boolean;
  } = {}) {
    const { props } = setup();
    if (count !== undefined) props.sessions.archives.shortcut = { botId, counts: { mine: count, collab: 0, others: 0 }, hasMore: false };
    const target: ConversationBotView = {
      section: 'managed',
      bot: { ...bot, isAgentCodingBot: coding, engine: coding ? 'aicoding' : 'openclaw' },
    };
    seedStore((store) => {
      store.setManagedBotScope(botId, scope);
      store.setManagedBotCache(botId, {
        botId, origin: 'mine', scope, sessions: { ...emptyList(), hasMore },
        friendDirectory: { items: [], loading: false, error: null }, friendGroups: {}, sessionArchives: archiveState,
      });
      store.setExpandedBot(botId, true);
      if (selected) store.selectConversation({
        botId, section: 'managed', origin: 'mine', scope, sessionId: 'reading', friendUserId: null,
      });
    });
    const element = () => <ManagedItem view={target} props={{ ...props, store: useConversationStore.getState() }} />;
    const { rerender } = render(element());
    return { props, refresh: () => rerender(element()) };
  }

  it('支持归档的空列表可返回全部，不恢复、不切换右侧会话', () => {
    const { props, refresh } = renderList({ count: 0 });
    const shortcut = screen.getByRole('button', { name: '查看已归档会话' });
    expect(shortcut).toHaveTextContent(/^已归档0$/);
    expect(screen.queryByText(/找不到之前的会话/)).not.toBeInTheDocument();
    expect(props.sessions.archives.load).not.toHaveBeenCalled();
    fireEvent.click(shortcut);
    refresh();
    expect(useConversationStore.getState()).toMatchObject({ selectedScope: 'archived', selectedSessionId: 'reading' });
    expect(screen.queryByRole('button', { name: '查看已归档会话' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '返回全部会话' }));
    refresh();
    expect(useConversationStore.getState()).toMatchObject({ selectedScope: 'all', selectedSessionId: 'reading' });
    expect(props.sessions.archives.restore).not.toHaveBeenCalled();
    expect(props.sessions.selectMineSession).not.toHaveBeenCalled();
  });

  it('仅在有可见归档时引导空列表用户查找旧会话', () => {
    renderList({ count: 2 });
    expect(screen.getByText(/找不到之前的会话/)).toBeInTheDocument();
  });

  it('点已恢复的整行先回全部，再选择对应会话', () => {
    const item = { ...archiveItem, sessionSource: 'mine' as const, restoreStatus: 'succeeded' as const, restoredAt: '2026-12-17' };
    const { props, refresh } = renderList({ archiveState: {
      ...emptyArchives(), items: [item], restoredItems: [{
        sessionKey: item.sessionKey, archiveId: item.archiveId, sessionSource: 'mine', restoredAt: item.restoredAt,
        conversation: { sessionId: 'actual' },
      }],
    } });
    const store = useConversationStore.getState();
    store.setManagedBotScope(botId, 'archived');
    store.setCodingSessionKeyFilter(botId, 'session');
    refresh();
    expect(screen.getByText('已归档会话 1')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '协作归档会话' }));
    expect(useConversationStore.getState().selectedScope).toBe('all');
    expect(useConversationStore.getState().sessionKeyByBotId[botId]).toBeUndefined();
    expect(props.sessions.selectMineSession).toHaveBeenCalledWith(botId, 'actual', 'managed');
    expect(props.sessions.archives.preview).not.toHaveBeenCalled();
    expect(props.sessions.archives.restore).not.toHaveBeenCalled();
  });

  it('普通会话尚未翻完时也展示当前来源的归档数', () => {
    renderList({ hasMore: true, count: 1 });
    expect(screen.getByRole('button', { name: '加载更多会话' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '查看已归档会话' })).toHaveTextContent('已归档1');
  });

  it('归档还有下一页时不把已加载数当成总数', () => {
    const { props, refresh } = renderList();
    props.sessions.archives.shortcut = { botId, counts: { mine: 1, others: 0, collab: 0 }, hasMore: true };
    refresh();
    expect(screen.getByRole('button', { name: '查看已归档会话' })).toHaveTextContent(/^已归档1\+$/);
  });

  it.each([
    {}, { archiveState: emptyArchives() }, { selected: false }, { coding: false, count: 5 }, { scope: 'favorite' as const, count: 3 },
    { archiveState: { ...emptyArchives(), availability: 'unsupported' as const } },
  ])('未确认、普通 Bot、收藏或不支持时不展示入口：%j', (input) => {
    renderList(input);
    expect(screen.queryByRole('button', { name: '查看已归档会话' })).not.toBeInTheDocument();
  });

  it.each(['unknown', 'unsupported'] as const)('能力为 %s 时筛选也不显示归档，保留收藏和协作', (availability) => {
    renderList({ archiveState: { ...emptyArchives(), availability } });
    fireEvent.click(screen.getByRole('button', { name: '发起人与会话筛选' }));
    expect(screen.queryByRole('button', { name: '已归档' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '协作' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '已收藏' })).toBeInTheDocument();
  });

  it('仅展开也展示确认过的归档数，显式点击才激活目标，清理普通检索', () => {
    const { props, refresh } = renderList({ selected: false, count: 19 });
    const store = useConversationStore.getState();
    store.selectConversation({ botId: 'other', section: 'managed', origin: 'mine', scope: 'all', sessionId: 'reading', friendUserId: null });
    store.setCodingSessionKeyFilter(botId, 'previous');
    refresh();
    const shortcut = screen.getByRole('button', { name: '查看已归档会话' });
    expect(shortcut).toHaveTextContent('已归档19');
    expect(useConversationStore.getState().selectedSessionId).toBe('reading');
    fireEvent.click(shortcut);
    refresh();
    expect(useConversationStore.getState()).toMatchObject({ selectedBotId: botId, selectedScope: 'archived', selectedSessionId: null });
    expect(useConversationStore.getState().sessionKeyByBotId[botId]).toBeUndefined();
    expect(screen.getByRole('button', { name: '返回全部会话' })).toBeInTheDocument();
    expect(props.sessions.archives.restore).not.toHaveBeenCalled();
  });
});
