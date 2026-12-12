import { useHumanIdentity } from '@/hooks/useHumanIdentity';
import type { UserTaskOwnerBotOption } from '@/pages/MyTask/components/userTaskFilters';
import { UserTaskTab } from '@/pages/MyTask/components/UserTaskTab';
import { useMyTaskTasks } from '@/pages/MyTask/hooks/useMyTaskTasks';
import type { UserTaskStatusFilter } from '@/pages/MyTask/userTaskUtils';
import { useConversationTeamDirectory } from '@/pages/Workspace/Chat/hooks/useConversationTeamDirectory';
import { useOwnedBots } from '@/pages/Workspace/hooks/useOwnedBots';
import type { MyTaskSortBy } from '@/services/myTask';
import { useMemo, useState } from 'react';
import { LabTasksHeader } from './LabTasksHeader';
import { TaskArtifactsDrawer } from './TaskArtifactsDrawer';

const DEFAULT_PAGE = 1;
const DEFAULT_PAGE_SIZE = 10;

function normalizeBotNameKey(value?: string | null): string {
  return value?.trim().toLowerCase() ?? '';
}

/**
 * 实验室「任务」体验页(PRD:TeamClaw-demo /tasks):
 * 查看跨Bot、跨群的协同任务,可在对话或协作群中发起此类任务。
 * 与「我的任务」不同,本页不做身份切换(定时任务是 Bot 管理侧能力,与本页无关),
 * 恒以登录人工号拉取用户协同任务;表格/类别筛选复用 MyTask 现有组件，
 * 仅在实验室展示模式下调整列布局，并通过 TaskPanel 产物组件展示任务产物。
 */
export default function LabTasksPage() {
  const { identity: humanIdentity } = useHumanIdentity();
  const ownerUserId = humanIdentity?.userId.trim() ?? '';

  const [keyword, setKeyword] = useState('');
  const [page, setPage] = useState(DEFAULT_PAGE);
  const [pageSize, setPageSize] = useState(DEFAULT_PAGE_SIZE);
  const [statusFilter, setStatusFilter] = useState<UserTaskStatusFilter>('all');
  const [sortBy, setSortBy] = useState<MyTaskSortBy>('create_time');
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);

  const { taskRecords, total, loading, error, refresh } = useMyTaskTasks(
    ownerUserId,
    page,
    pageSize,
    statusFilter,
    Boolean(ownerUserId),
    keyword,
    sortBy,
  );
  const { chatBots, isLoading: ownedBotsLoading } = useOwnedBots(ownerUserId || null, Boolean(ownerUserId));
  const { teamBots, teamLoading: teamBotsLoading } = useConversationTeamDirectory(ownerUserId || null);
  const conversationBots = useMemo(() => [...chatBots, ...teamBots.map((item) => item.bot)], [chatBots, teamBots]);
  const ownerBotMetaMap = useMemo(() => {
    const map: Record<string, { botId: string; avatarUrl?: string }> = {};
    conversationBots.forEach((bot) => {
      const meta = { botId: bot.realBotId || bot.botId, avatarUrl: bot.avatarUrl };
      [bot.botId, bot.realBotId].forEach((id) => {
        if (id?.trim()) map[id.trim().toLowerCase()] = meta;
      });
    });
    return map;
  }, [conversationBots]);
  const botNameMap = useMemo(() => {
    const map: Record<string, string> = {};
    conversationBots.forEach((bot) => {
      const botName = bot.displayName || bot.botId;
      const botIdKey = normalizeBotNameKey(bot.botId);
      const realBotIdKey = normalizeBotNameKey(bot.realBotId);
      if (botIdKey) map[botIdKey] = botName;
      if (realBotIdKey) map[realBotIdKey] = botName;
    });
    return map;
  }, [conversationBots]);
  const ownerBotUserIdMap = useMemo(() => {
    const map: Record<string, string> = {};
    conversationBots.forEach((bot) => {
      const ownerId = bot.ownerId?.trim();
      if (!ownerId) return;
      const botIdKey = normalizeBotNameKey(bot.botId);
      const realBotIdKey = normalizeBotNameKey(bot.realBotId);
      if (botIdKey) map[botIdKey] = ownerId;
      if (realBotIdKey) map[realBotIdKey] = ownerId;
    });
    return map;
  }, [conversationBots]);
  const ownerBotOptions = useMemo<UserTaskOwnerBotOption[]>(() => {
    const options = new Map<string, UserTaskOwnerBotOption>();
    conversationBots.forEach((bot) => {
      const botId = normalizeBotNameKey(bot.botId);
      const realBotId = normalizeBotNameKey(bot.realBotId);
      const value = realBotId || botId;
      if (!value) return;
      const aliases = Array.from(new Set([botId, realBotId].filter(Boolean)));
      options.set(value, {
        value,
        label: bot.displayName || bot.botId,
        aliases,
      });
    });
    return Array.from(options.values()).sort((left, right) => left.label.localeCompare(right.label, 'zh-CN'));
  }, [conversationBots]);

  return (
    <main className="app-scrollbar h-full min-h-0 overflow-y-auto">
      <div className="mx-auto flex w-full max-w-[1600px] flex-col gap-6 px-4 py-4 sm:px-6 sm:py-6 2xl:px-8">
        <LabTasksHeader />
        <UserTaskTab
          taskRecords={taskRecords}
          total={total}
          page={page}
          pageSize={pageSize}
          loading={loading || ownedBotsLoading || teamBotsLoading}
          error={error}
          statusFilter={statusFilter}
          sortBy={sortBy}
          keyword={keyword}
          onKeywordChange={setKeyword}
          onStatusFilterChange={(status) => {
            setStatusFilter(status);
            setPage(DEFAULT_PAGE);
          }}
          onSortByChange={(nextSortBy) => {
            setSortBy(nextSortBy);
            setPage(DEFAULT_PAGE);
          }}
          onRetry={() => void refresh()}
          onSelectTask={setSelectedTaskId}
          selectedTaskId={selectedTaskId}
          onPageChange={setPage}
          onPageSizeChange={(next) => {
            setPageSize(next);
            setPage(DEFAULT_PAGE);
          }}
          botNameMap={botNameMap}
          ownerBotUserIdMap={ownerBotUserIdMap}
          ownerBotMetaMap={ownerBotMetaMap}
          ownerBotOptions={ownerBotOptions}
          displayVariant="lab"
        />
      </div>
      <TaskArtifactsDrawer taskId={selectedTaskId} ownerUserId={ownerUserId} onClose={() => setSelectedTaskId(null)} />
    </main>
  );
}
