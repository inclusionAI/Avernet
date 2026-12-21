import { PageHeader } from '@/components/Common/PageHeader';
import { personalizeTodoOwners } from '@/domain/todos/ownerFilter';
import type { BotTeamRecord, TodoBotOption, TodoExecutorOption, TodoOwner } from '@/domain/todos/models';
import { useHumanIdentity } from '@/hooks/useHumanIdentity';
import { initSpaceContext, useSpaceContext } from '@/hooks/useSpaceContext';
import { useTodoUsageTracking } from '@/hooks/useTodoUsageTracking';
import { useTodos } from '@/hooks/useTodos';
import { loadBotTeams, loadTodoBots, loadTodoOwners } from '@/services/todos/todoService';
import { safeReportError } from '@/utils/errorToast';
import { history, useLocation } from '@umijs/max';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { eligibleTodoBots } from './botScope';
import { BotTeamPage } from './components/BotTeamPage';
import { TodoAutomationPage } from './components/TodoAutomationPage';
import { TodoBoard } from './components/TodoBoard';
import { TodoCreateModal } from './components/TodoCreateModal';
import { TodoDimaImportModal } from './components/TodoDimaImportModal';
import { TodoToolbar, todoExecutorFilterValue } from './components/TodoToolbar';
import { readTodoListRouteState, todoListRouteSearch } from './todoListQuery';

type TodoWorkbenchView = 'list' | 'bot-teams' | 'automation';

/** 实验室待办工作台：待办列表、Bot 小队、Dima 导入与周期导入入口。 */
export default function LabTodosPage() {
  const location = useLocation();
  const [initialListState] = useState(() => readTodoListRouteState(location.search));
  const currentSpace = useSpaceContext((state) => state.currentSpace);
  const currentSpaceId = useSpaceContext((state) => state.currentSpaceId);
  const spaceInitialized = useSpaceContext((state) => state.initialized);
  const spaceLoading = useSpaceContext((state) => state.loading);
  const spaceError = useSpaceContext((state) => state.error);
  const { identity: humanIdentity } = useHumanIdentity();
  const currentUserId = humanIdentity?.userId.trim() || undefined;
  const currentUserName = humanIdentity?.displayName.trim() || currentUserId;
  const [ownerFilterHydrated, setOwnerFilterHydrated] = useState(
    Boolean(initialListState.ownerId || currentUserId),
  );
  const [view, setView] = useState<TodoWorkbenchView>('list');
  const [createOpen, setCreateOpen] = useState(false);
  const [dimaImportOpen, setDimaImportOpen] = useState(false);
  const [executorFilter, setExecutorFilter] = useState<string | undefined>(initialListState.executorFilter);
  const [bots, setBots] = useState<TodoBotOption[]>([]);
  const [botTeams, setBotTeams] = useState<BotTeamRecord[]>([]);
  const [botTeamsLoaded, setBotTeamsLoaded] = useState(false);
  const [owners, setOwners] = useState<TodoOwner[]>([]);

  const initialExecutorSeparator = initialListState.executorFilter?.indexOf(':') ?? -1;
  const initialExecutorType = initialExecutorSeparator > 0
    ? initialListState.executorFilter?.slice(0, initialExecutorSeparator)
    : undefined;
  const initialExecutorId = initialExecutorSeparator > 0
    ? initialListState.executorFilter?.slice(initialExecutorSeparator + 1)
    : undefined;
  const todos = useTodos({
    currentSpaceId,
    initialized: spaceInitialized && ownerFilterHydrated,
    initialState: {
      page: initialListState.page,
      pageSize: initialListState.pageSize,
      keyword: initialListState.keyword,
      status: initialListState.status,
      botId: initialExecutorType === 'bot' ? initialExecutorId : undefined,
      templateId: initialExecutorType === 'bot_team' ? initialExecutorId : undefined,
      ownerId: initialListState.ownerId ?? currentUserId,
    },
  });
  const usage = useTodoUsageTracking();

  useEffect(() => {
    if (!spaceInitialized || currentSpaceId === undefined) return;
    usage.trackPageEntry('list_view', { spaceId: currentSpaceId });
  }, [currentSpaceId, spaceInitialized, usage.trackPageEntry]);

  useEffect(() => {
    const isTeamSpace = currentSpace?.spaceType === 'TEAM';
    const personalScopeReady = currentSpace?.spaceType === 'PERSONAL' && Boolean(currentUserId);
    if (!spaceInitialized || !currentSpace || currentSpaceId === undefined || (!isTeamSpace && !personalScopeReady)) {
      setBots([]);
      return;
    }
    let aborted = false;
    void loadTodoBots(currentSpaceId)
      .then((items) => {
        if (aborted) return;
        setBots(eligibleTodoBots(items, currentSpace, currentUserId));
      })
      .catch((cause) => {
        if (aborted) return;
        setBots([]);
        safeReportError(cause, { title: '当前空间 Bot 加载失败' });
      });
    return () => {
      aborted = true;
    };
  }, [currentSpace, currentSpaceId, currentUserId, spaceInitialized]);

  const refreshBotTeams = useCallback(async () => {
    setBotTeamsLoaded(false);
    if (currentSpaceId === undefined) {
      setBotTeams([]);
      setBotTeamsLoaded(true);
      return;
    }
    try {
      const page = await loadBotTeams(currentSpaceId, 'active');
      setBotTeams(page.items);
    } catch (cause) {
      setBotTeams([]);
      safeReportError(cause, { title: 'Bot 小队加载失败' });
    } finally {
      setBotTeamsLoaded(true);
    }
  }, [currentSpaceId]);

  useEffect(() => {
    if (!spaceInitialized) return;
    void refreshBotTeams();
  }, [refreshBotTeams, spaceInitialized]);

  useEffect(() => {
    const fallbackOwner: TodoOwner[] = currentUserId
      ? [{ userId: currentUserId, userName: currentUserName || currentUserId }]
      : [];
    if (!spaceInitialized || currentSpaceId === undefined || !currentUserId) {
      setOwners(fallbackOwner);
      return;
    }
    let aborted = false;
    void loadTodoOwners(currentSpaceId)
      .then((members) => {
        if (aborted) return;
        setOwners(members.length ? members : fallbackOwner);
      })
      .catch((cause) => {
        if (aborted) return;
        setOwners(fallbackOwner);
        safeReportError(cause, { title: '空间成员加载失败' });
      });
    return () => {
      aborted = true;
    };
  }, [currentSpaceId, currentUserId, currentUserName, spaceInitialized]);

  const executorOptions = useMemo<TodoExecutorOption[]>(
    () =>
      botTeams.flatMap((team) =>
        team.publishedRevisionId
          ? [
              {
                type: 'bot_team' as const,
                id: team.botTeamId,
                revisionId: team.publishedRevisionId,
                name: team.name,
                description: team.description,
              },
            ]
          : [],
      ),
    [botTeams],
  );
  const schedulerBots = bots;

  const currentOwner = useMemo<TodoOwner | undefined>(
    () =>
      currentUserId
        ? { userId: currentUserId, userName: currentUserName || currentUserId }
        : undefined,
    [currentUserId, currentUserName],
  );

  const ownerFilterOptions = useMemo(
    () => personalizeTodoOwners(owners, currentOwner),
    [currentOwner, owners],
  );

  const ownerNameMap = useMemo(() => {
    const result = new Map<string, string>();
    owners.forEach((owner) => {
      if (owner.userName) result.set(owner.userId, owner.userName);
    });
    return result;
  }, [owners]);

  useEffect(() => {
    if (ownerFilterHydrated || !currentUserId) return;
    setOwnerFilterHydrated(true);
    todos.setOwnerId(currentUserId);
  }, [currentUserId, ownerFilterHydrated, todos.setOwnerId]);

  const handleOwnerChange = useCallback((value: string | undefined) => {
    todos.markSearchIntent();
    setOwnerFilterHydrated(true);
    todos.setOwnerId(value);
  }, [todos.markSearchIntent, todos.setOwnerId]);

  useEffect(() => {
    if (!executorFilter || !botTeamsLoaded) return;
    if (!executorOptions.some((executor) => todoExecutorFilterValue(executor) === executorFilter)) {
      setExecutorFilter(undefined);
      todos.setBotId(undefined);
      todos.setTemplateId(undefined);
    }
  }, [botTeamsLoaded, executorFilter, executorOptions, todos.setBotId, todos.setTemplateId]);

  const listRouteSearch = todoListRouteSearch({
    page: todos.page,
    pageSize: todos.pageSize,
    keyword: todos.keyword,
    status: todos.status,
    executorFilter,
    ownerId: todos.ownerId,
  });

  useEffect(() => {
    if (location.search === listRouteSearch) return;
    history.replace(`${location.pathname}${listRouteSearch}`);
  }, [listRouteSearch, location.pathname, location.search]);

  const visibleTodos = useMemo(() => {
    return todos.todos.map((todo) => {
      const ownerName = todo.ownerName || (todo.ownerId ? ownerNameMap.get(todo.ownerId) : undefined);
      return ownerName ? { ...todo, ownerName } : todo;
    });
  }, [ownerNameMap, todos.todos]);

  const changeExecutorFilter = useCallback(
    (value: string | undefined) => {
      todos.markSearchIntent();
      setExecutorFilter(value);
      const separator = value ? value.indexOf(':') : -1;
      if (!value || separator < 0) {
        todos.setBotId(undefined);
        todos.setTemplateId(undefined);
        return;
      }
      const type = value.slice(0, separator);
      const id = value.slice(separator + 1);
      if (type === 'bot') {
        todos.setBotId(id);
        todos.setTemplateId(undefined);
        return;
      }
      if (type === 'bot_team') {
        todos.setBotId(undefined);
        todos.setTemplateId(id);
      }
    },
    [todos],
  );

  const changeKeyword = useCallback(
    (value: string) => {
      todos.markSearchIntent();
      todos.setKeyword(value);
    },
    [todos.markSearchIntent, todos.setKeyword],
  );

  const changeStatus = useCallback(
    (value: Parameters<typeof todos.setStatus>[0]) => {
      todos.markSearchIntent();
      todos.setStatus(value);
    },
    [todos.markSearchIntent, todos.setStatus],
  );

  if (view === 'bot-teams') {
    return (
      <main className="app-scrollbar h-full min-h-0 overflow-y-auto">
        <div className="mx-auto flex w-full max-w-[1600px] flex-col gap-4 px-6 py-6">
          <BotTeamPage
            spaceId={currentSpaceId}
            currentUserId={currentUserId}
            bots={bots}
            owners={owners}
            onBack={() => setView('list')}
            onChanged={() => void refreshBotTeams()}
          />
        </div>
      </main>
    );
  }

  if (view === 'automation') {
    return (
      <main className="app-scrollbar h-full min-h-0 overflow-y-auto">
        <div className="mx-auto flex w-full max-w-[1600px] flex-col gap-4 px-6 py-6">
          <TodoAutomationPage
            spaceId={currentSpaceId}
            currentUserId={currentUserId}
            ownerNameMap={ownerNameMap}
            executorOptions={executorOptions}
            schedulerBots={schedulerBots}
            onBack={() => setView('list')}
          />
        </div>
      </main>
    );
  }

  return (
    <main className="app-scrollbar h-full min-h-0 overflow-y-auto">
      <div className="mx-auto flex w-full max-w-[1600px] flex-col gap-4 px-6 py-6">
        <PageHeader
          title="待办"
          compact
          description="在同一空间内，让 Bot 与团队协作，与团队一起完成工作"
          onBack={() => history.push('/lab')}
        />

        <TodoToolbar
          executors={executorOptions}
          owners={ownerFilterOptions}
          keyword={todos.keyword}
          status={todos.status}
          executorFilter={executorFilter}
          ownerId={todos.ownerId}
          total={todos.total}
          onKeywordChange={changeKeyword}
          onStatusChange={changeStatus}
          onExecutorFilterChange={changeExecutorFilter}
          onOwnerChange={handleOwnerChange}
          onAutomation={() => setView('automation')}
          onBotTeams={() => setView('bot-teams')}
          onImportDima={() => setDimaImportOpen(true)}
          onCreate={() => setCreateOpen(true)}
        />

        <TodoBoard
          todos={visibleTodos}
          total={todos.total}
          page={todos.page}
          pageSize={todos.pageSize}
          loading={
            todos.loading ||
            spaceLoading ||
            (!spaceInitialized && !spaceError)
          }
          error={spaceInitialized ? todos.error : (spaceError ?? todos.error)}
          onRetry={() => {
            if (!spaceInitialized) {
              void initSpaceContext();
              return;
            }
            void todos.refresh();
          }}
          onSelect={(todoId) => history.push(`/lab/todos/${encodeURIComponent(todoId)}${listRouteSearch}`)}
          onPageChange={todos.setPage}
          onPageSizeChange={todos.setPageSize}
        />
      </div>

      <TodoCreateModal
        open={createOpen}
        executorOptions={executorOptions}
        owners={owners}
        currentOwner={currentOwner}
        loading={todos.mutationLoading}
        onOpenChange={setCreateOpen}
        onSubmit={async (input) => Boolean(await todos.create(input))}
      />

      <TodoDimaImportModal
        open={dimaImportOpen}
        spaceId={currentSpaceId}
        executorOptions={executorOptions}
        owners={owners}
        currentOwner={currentOwner}
        onOpenChange={setDimaImportOpen}
        onImported={todos.refresh}
      />
    </main>
  );
}
