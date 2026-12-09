import type { ConversationBotView } from '@/domain/conversation';
import { isManagedConversationSection } from '@/domain/conversation/types';
import { conversationBotSelectionService } from '@/services/workspace/conversationBotSelectionService';
import { useConversationStore } from '@/stores/conversationStore';
import { useCallerRuntimePreparingStore } from '@/stores/callerRuntimePreparingStore';
import { selectedSnapshotMatches } from '@/stores/conversationStoreState';
import { useRef, useState } from 'react';
import { toast } from 'sonner';
import type { ConversationSessionsModel } from './useConversationSessions.types';

export interface ConversationSessionPlaceholderModel {
  botName: string;
  status:
    | 'loading'
    | 'error'
    | 'empty'
    | 'favorite-empty'
    | 'archive-unselected'
    | 'archive-empty'
    | 'unselected';
  error?: string;
  creating: boolean;
  /** Caller 模式 Bot：首次会话需要等待专属实例部署。 */
  callerMode: boolean;
  /** 当前 Bot 正在等待 Caller 专属实例部署（409113 等待链）。 */
  callerPreparing: boolean;
  /** 当前占位 Bot 的目录视图：Caller 部署前引导条读取 call_type 并轮询实例状态。 */
  bot: ConversationBotView['bot'];
  /** 当前登录用户 ID，只读轮询专属实例状态时使用。 */
  userId: string | null;
  /** 部署等待失败后的重试入口，复用同一创建链路。 */
  retryCreate(): void;
  create(): Promise<void>;
  retry(): void;
  showAll(): void;
}

/** 区分未选 Bot、目标列表加载、失败与确认空列表，禁止显示上一 Bot 的聊天内容。 */
export function useConversationSessionPlaceholder(options: {
  userId: string | null;
  managedBots: ConversationBotView[];
  friendBots: ConversationBotView[];
  sessions: ConversationSessionsModel;
}): ConversationSessionPlaceholderModel | null {
  const state = useConversationStore();
  const [friendCreating, setFriendCreating] = useState(false);
  const inFlight = useRef(false);
  const view = [...options.managedBots, ...options.friendBots].find(
    (item) => item.bot.botId === state.selectedBotId && item.section === state.selectedSection,
  );
  const callerEntry = useCallerRuntimePreparingStore((s) => s.byBotId[view?.bot.botId ?? '']);
  // 好友 Bot 的生效范围读 scopeByFriendBotId(选中范围恒 all,不随好友筛选投影);
  // 管理/团队空间 Bot 沿用已同步的 selectedScope。
  const effectiveScope =
    view?.section === 'friend' ? state.scopeByFriendBotId[view.bot.botId] ?? 'all' : state.selectedScope;
  const managedCodingBot =
    view !== undefined && isManagedConversationSection(view.section) && view.bot.isAgentCodingBot === true;
  const archiveScope = managedCodingBot && effectiveScope === 'archived';
  // Coding Bot 的 others/collab 归档也允许占位装配;普通 Bot 的 others 仍保持只读链路。
  if (!view || (!archiveScope && state.selectedOrigin !== 'mine')) return null;
  // 已打开的主会话被过滤条件移出列表(spec: 搜索只改变侧栏列表,不自动关闭主会话),
  // 占位一律不遮蔽:加载/空态/失败/未命中都不会切换舞台,仍由保留快照驱动。
  if (
    selectedSnapshotMatches(state.selectedSessionSnapshot, {
      botId: state.selectedBotId,
      section: state.selectedSection,
      origin: state.selectedOrigin,
      scope: state.selectedScope,
      friendUserId: state.selectedFriendUserId,
      sessionId: state.selectedSessionId,
    })
  )
    return null;
  // 归档列表不是普通 session list 缓存;不能把它的空占位误判成「Bot 暂无会话」。
  // URL 带 sessionId 但详情快照未就绪时保持 loading,让深链 hydration 精确拉取会话。
  if (archiveScope) {
    const archives = state.sessionsByBotId[view.bot.botId]?.sessionArchives ?? null;
    const status = state.selectedSessionId
      ? 'loading'
      : !archives || archives.loading
      ? 'loading'
      : archives.error
      ? 'error'
      : archives.items.length
      ? 'archive-unselected'
      : 'archive-empty';
    return {
      botName: view.bot.displayName,
      status,
      error: archives?.error ?? undefined,
      creating: false,
      callerMode: view.bot.callType?.trim().toLowerCase() === 'caller',
      callerPreparing: false,
      bot: view.bot,
      userId: options.userId,
      retryCreate: () => {
        void options.sessions.createSession(view.bot.botId);
      },
      create: async () => undefined,
      retry: () => {
        void options.sessions.archives.retry(view);
      },
      showAll: () => {
        conversationBotSelectionService.showAll(view.bot.botId, view.section);
        options.sessions.retrySessions(view.bot.botId, view.section);
      },
    };
  }
  const list = conversationBotSelectionService.getList({
    botId: view.bot.botId,
    section: view.section,
    origin: 'mine',
    scope: effectiveScope,
  });
  if (list && !list.loading && !list.error && list.items.some((item) => item.sessionId === state.selectedSessionId))
    return null;
  const managedCodingBotCreating =
    isManagedConversationSection(view.section) &&
    view.bot.isAgentCodingBot === true &&
    options.sessions.isCreatingSession(view.bot.botId);

  // 跨 Bot 点击 `+` 后目标 Bot 已被选中但 sessionId 仍为 null；此时不是自然的
  // “请选择一个会话”未选态。复用 loading 状态的鱼骨屏，Stage 仍在下面完成
  // Runtime bootstrap；不额外增加文案。
  const status = managedCodingBotCreating
    ? 'loading'
    : !list || list.loading
    ? 'loading'
    : list.error
    ? 'error'
    : list.items.length || list.hasMore
    ? 'unselected'
    : effectiveScope === 'favorite'
    ? 'favorite-empty'
    : 'empty';
  return {
    botName: view.bot.displayName,
    status,
    error: list?.error ?? undefined,
    // Friend Bot 保持既有本地 pending；managed/team 与行尾 + 共享同一 Bot 级 pending。
    creating: view.section === 'friend' ? friendCreating : options.sessions.isCreatingSession(view.bot.botId),
    callerMode: view.bot.callType?.trim().toLowerCase() === 'caller',
    callerPreparing: callerEntry?.state === 'preparing',
    bot: view.bot,
    userId: options.userId,
    retryCreate: () => {
      void options.sessions.createSession(view.bot.botId);
    },
    create: async () => {
      if (inFlight.current || !options.userId || status !== 'empty') return;
      const isFriendBot = view.section === 'friend';
      inFlight.current = true;
      if (isFriendBot) setFriendCreating(true);
      try {
        await options.sessions.createSession(view.bot.botId);
      } catch {
        toast.error('创建会话失败，请稍后重试。');
      } finally {
        inFlight.current = false;
        if (isFriendBot) setFriendCreating(false);
      }
    },
    retry: () => options.sessions.retrySessions(view.bot.botId, view.section),
    showAll: () => {
      conversationBotSelectionService.showAll(view.bot.botId, view.section);
      options.sessions.retrySessions(view.bot.botId, view.section);
    },
  };
}
