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
    seedStore((store) => {
      store.setManagedBotOrigin(botId, 'collab', { supportsScopesOutsideMine: true });
      store.setManagedBotCache(botId, {
        botId,
        origin: 'collab',
        scope: 'all',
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
    selected = true, coding = true, scope = 'all', archiveState, hasMore = false,
  }: {
    selected?: boolean;
    coding?: boolean;
    scope?: 'all' | 'favorite';
    archiveState?: ConversationSessionArchiveListState;
    hasMore?: boolean;
  } = {}) {
    const { props } = setup();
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

  it('空列表也能进入已归档并返回全部，不预取、不恢复、不切换右侧会话', () => {
    const { props, refresh } = renderList();
    const shortcut = screen.getByRole('button', { name: '查看已归档会话' });
    expect(shortcut).toHaveTextContent(/^已归档$/);
    expect(screen.getByText(/找不到之前的会话/)).toBeInTheDocument();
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

  it('正常分页未完成也能进入；只显示当前来源可见的完整归档数', () => {
    const mine = { ...archiveItem, sessionSource: 'mine' as const, archiveId: 'mine' };
    renderList({ hasMore: true, archiveState: { ...emptyArchives(), items: [
      archiveItem, mine, { ...mine, archiveId: 'done', restoreStatus: 'succeeded' },
    ] } });
    expect(screen.getByRole('button', { name: '加载更多会话' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '查看已归档会话' })).toHaveTextContent('已归档1');
  });

  it('归档还有下一页时不把已加载数当成总数', () => {
    renderList({ archiveState: {
      ...emptyArchives(), nextCursor: 'next', items: [{ ...archiveItem, sessionSource: 'mine' }],
    } });
    expect(screen.getByRole('button', { name: '查看已归档会话' })).toHaveTextContent(/^已归档$/);
  });

  it.each([
    { selected: false }, { coding: false }, { scope: 'favorite' as const },
    { archiveState: { ...emptyArchives(), availability: 'unsupported' as const } },
  ])('未选中、普通 Bot、收藏或不支持时不展示入口：%j', (input) => {
    renderList(input);
    expect(screen.queryByRole('button', { name: '查看已归档会话' })).not.toBeInTheDocument();
  });
});
