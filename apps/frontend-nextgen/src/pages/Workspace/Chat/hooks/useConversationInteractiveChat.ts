// useConversationInteractiveChat —— 交互式(Human-facing)主舞台模型 Hook。
// 从旧混合 Workspace 页抽出的可交互单聊装配:任务发起/卡片执行、发送拦截(首条消息
// 自动重命名 + 文件引用)、会话文件能力(上传/管理/引用 + /clear /skill)、模型切换。
// 纯装配收口:不读 workspaceStore.activeIdentityId,登录 Human 的目标/会话/身份由
// 页边界(Task 8 ConversationPage)提供;组件层只消费这里的模型。
import type { IdentityView } from '@/domain/collaboration/types';
import { buildSingleChatBridgeRequest } from '@/hooks/singleChatBridgeRequest';
import { useComposerSend } from '@/hooks/useComposerSend';
import { useTaskExecuteFromCard } from '@/hooks/useTaskExecuteFromCard';
import { useTaskExecution, type UseTaskExecutionResult } from '@/hooks/useTaskExecution';
import { useTaskPreflightAssistant } from '@/hooks/useTaskPreflightAssistant';
import { useBotChat } from '@/pages/Workspace/hooks/useBotChat';
import {
  useBotSessionFilesFeature,
  type UseBotSessionFilesFeatureResult,
} from '@/pages/Workspace/hooks/useBotSessionFilesFeature';
import type { TaskComposerContext } from '@/services/tasks/taskMapper';
import type { BotChatSessionView, ChatBotView } from '@/services/workspace/botSessionService';
import { resolveUserId, splitBotId } from '@/services/workspace/botSessionService';
import { useExternalAuthStore } from '@/stores/externalAuthStore';
import { chatBridge } from '@/services/workspace/chatBridge';
import type { ConversationTarget } from '@/services/workspace/workspaceModel';
import type { ChatBridge, PanelAction, PanelHandle, ResourceReference } from '@tc-chat/core';
import type { SenderRef, SubmitContext } from '@tc-chat/ui/es/Sender';
import { useCallback, useEffect, useMemo, useRef, useState, type RefObject } from 'react';
import { Points } from '@/tracking/points';
import { Tracert } from '@/utils/tracert';
import type { ConversationPresentation } from '../conversationPresentation';

/** 交互式主舞台依赖的既有会话操作(来自 useBotSessions,按结构最小面收窄)。 */
export interface ConversationInteractiveSessionOperations {
  renameSessionOnFirstMessage(bot: ChatBotView, session: BotChatSessionView, content: string): Promise<boolean>;
  clearContext(bot: ChatBotView, sessionId: string): Promise<boolean>;
  updateSessionModel(botId: string, sessionId: string, model: string): void;
}

export interface UseConversationInteractiveChatOptions {
  /** Human-facing 目标 Bot(ChatPanel 顶栏等)。 */
  target: ConversationTarget | null;
  /** 当前查看者(登录 Human)身份视图。 */
  viewer: IdentityView | null;
  /** 登录用户认证信息(ChatPanel 用户消息名称/头像)。 */
  authenticatedUserId: string | null | undefined;
  authenticatedUserName: string | null | undefined;
  authenticatedUserAvatarUrl: string | undefined;
  /** 请求身份 ID(任务 ownerUserId 源 / 会话文件 user_id / 模型切换接口)。 */
  requesterIdentityId: string | null;
  /** 全量可单聊 Bot(管理 + 好友,模型选择器用)。 */
  chatBots: ChatBotView[];
  /** 当前选中的「我发起」会话。 */
  selectedSession: BotChatSessionView | null;
  /** 既有 bot 单聊对话 Hook(WebSocket/历史分页/发送)。 */
  botChat: ReturnType<typeof useBotChat>;
  panelRef: RefObject<PanelHandle | null>;
  /** 主屏输入框 ref(页面持有;桥注册在页面/旧 useWorkspace 内)。 */
  inputRef: RefObject<SenderRef | null>;
  /** 既有会话操作(重命名/清除上下文/模型切换)。 */
  sessions: ConversationInteractiveSessionOperations;
  /** 当前会话展示能力；好友 Coding Bot 兼容模式用它裁剪普通 CC 扩展能力。 */
  presentation: ConversationPresentation;
  /** 副屏面板非填充动作的发送出口;缺省按旧页行为(单聊不处理)。 */
  onPanelSend?: (content: string) => void;
  /** 会话入口 URL 带来的初始 prompt(外部链接 ?prompt=):仅首次目标就绪时写入草稿。 */
  initialPrompt?: string | null;
  /** 初始 prompt 已写入草稿后的回调,供页面清除一次性种子。 */
  onInitialPromptConsumed?: () => void;
}

export interface ConversationInteractiveChatModel {
  target: ConversationTarget | null;
  viewer: IdentityView | null;
  selectedSession: BotChatSessionView | null;
  botChat: ReturnType<typeof useBotChat>;
  panelRef: RefObject<PanelHandle | null>;
  /** 登录用户认证信息(ChatPanel 用户消息名称/头像)。 */
  authenticatedUserId: string | null | undefined;
  authenticatedUserName: string | null | undefined;
  userAvatarUrl: string | undefined;
  draft: string;
  onDraftChange: (draft: string) => void;
  handleSend: (content: string, context?: SubmitContext) => Promise<void>;
  handlePanelAction: (action: PanelAction) => void;
  chatBridge: ChatBridge;
  inputRef: RefObject<SenderRef | null>;
  /** 任务发起编排(+ 号菜单装配)。 */
  taskExecution: UseTaskExecutionResult;
  taskComposerDisabled: boolean;
  taskComposerDisabledReason: string | null;
  /** 模型选择器装配(全量 Bot + 请求身份)。 */
  chatBots: ChatBotView[];
  requesterIdentityId: string | null;
  onSessionModelChange: (botId: string, sessionId: string, model: string) => void;
  /** 会话文件能力(上传/管理/引用 + 命令)。 */
  fileFeature: UseBotSessionFilesFeatureResult;
  /** desktop Bot 无本机文件能力:上传/文件管理/引用入口一并隐藏(desktop-web-migration)。 */
  desktopFileFeaturesHidden: boolean;
  presentation: ConversationPresentation;
}

/**
 * 组装交互式单聊主舞台所需模型。仅做装配:目标/会话/身份由调用方(页边界)注入,
 * 标准模式与旧 Workspace 页能力一一对应；好友 Coding Bot 兼容模式按 presentation 裁剪扩展能力。
 */
export function useConversationInteractiveChat(
  options: UseConversationInteractiveChatOptions,
): ConversationInteractiveChatModel {
  const { target, viewer, selectedSession, botChat, panelRef, inputRef, sessions, presentation } = options;

  const [draft, setDraft] = useState('');
  // 切换目标即清空草稿(对齐旧 Workspace 页 activeTargetId 清空逻辑)。
  useEffect(() => {
    setDraft('');
  }, [target?.id]);

  // 会话入口 URL 的 prompt 是一次性种子:等目标 Bot 就绪(深链目录解析完成)后写入草稿,
  // 再通知页面清除,避免同一 prompt 在页内切换会话/重挂载时被重复注入。
  const pendingPromptRef = useRef<string | null>(options.initialPrompt?.trim() ? options.initialPrompt : null);
  const focusTimerRef = useRef<number | null>(null);
  const onInitialPromptConsumed = options.onInitialPromptConsumed;
  const targetId = target?.id ?? null;
  // SPA 内导航可能更新入口 seed;同步到 ref,等目标就绪时消费。
  useEffect(() => {
    if (options.initialPrompt?.trim()) pendingPromptRef.current = options.initialPrompt;
  }, [options.initialPrompt]);
  useEffect(() => {
    const pending = pendingPromptRef.current;
    if (!pending || !targetId) return;
    pendingPromptRef.current = null;
    setDraft(pending);
    onInitialPromptConsumed?.();
    // 预填后把焦点放回输入框并尽量把光标移到内容末尾(AC-1);DOM 编辑器就绪是异步的,
    // 放到下一个宏任务里做,失败也不阻断发送。
    if (typeof window === 'undefined') return;
    focusTimerRef.current = window.setTimeout(() => {
      const sender = inputRef.current;
      if (!sender) return;
      sender.focus();
      const element = sender.nativeElement;
      if (!element) return;
      try {
        const range = document.createRange();
        range.selectNodeContents(element);
        range.collapse(false);
        const selection = window.getSelection();
        selection?.removeAllRanges();
        selection?.addRange(range);
      } catch {
        // 光标定位是增强项,失败时保留 focus 结果。
      }
    }, 0);
  }, [targetId, onInitialPromptConsumed, inputRef, options.initialPrompt]);

  useEffect(
    () => () => {
      if (focusTimerRef.current !== null && typeof window !== 'undefined') {
        window.clearTimeout(focusTimerRef.current);
        focusTimerRef.current = null;
      }
    },
    [],
  );

  const selectedChatBot = useMemo(
    () => (selectedSession ? options.chatBots.find((bot) => bot.botId === selectedSession.botId) ?? null : null),
    [options.chatBots, selectedSession],
  );

  // desktop Bot 无本机文件能力:上传/文件管理/引用入口整体隐藏(desktop-web-migration,沿 upstream 旧页条件)。
  const desktopFileFeaturesHidden = selectedChatBot?.botType === 'desktop';

  // 真实用户 Bot 单聊:任务发起上下文(owner/session)。会话文件/模型接口沿用请求身份 ID。
  const taskOwnerUserId = options.requesterIdentityId ? resolveUserId(options.requesterIdentityId) : '';
  const externalAuthEpoch = useExternalAuthStore((state) => state.authEpoch);
  const taskComposerContext = useMemo<TaskComposerContext | null>(() => {
    if (!presentation.taskComposer || viewer?.kind === 'bot') return null;
    const ownerBotId = selectedSession?.botId ?? target?.id;
    const sessionKey = selectedSession?.sessionId;
    if (!ownerBotId || !sessionKey || !options.requesterIdentityId || !taskOwnerUserId) return null;
    const identity = splitBotId(ownerBotId);
    const workflowBotRef = `${identity.realBotId}:${identity.ownerId ?? selectedChatBot?.ownerId ?? taskOwnerUserId}`;
    return {
      sourceType: 'bot',
      ownerUserId: taskOwnerUserId,
      ownerBotId,
      mainSessionId: sessionKey,
      mainSessionName: selectedSession?.title,
      parentTaskId: null,
      workflowScope: {
        userId: taskOwnerUserId,
        botRef: workflowBotRef,
        sessionKey,
        authEpoch: externalAuthEpoch,
      },
    };
  }, [presentation.taskComposer, viewer?.kind, target?.id, options.requesterIdentityId, selectedSession, selectedChatBot?.ownerId, taskOwnerUserId, externalAuthEpoch]);

  const submitPanelMessage = useCallback(
    (content: string) => {
      botChat.chat.onRequest(buildSingleChatBridgeRequest(target?.id ?? null, content));
    },
    [botChat.chat, target?.id],
  );

  const taskExecution = useTaskExecution({
    panelRef,
    context: taskComposerContext,
    submitPanelMessage,
  });

  // 卡片「执行」按钮拦截:task_ready 点执行 → execute + 本地插 panel 消息 → 副屏持久。
  const { appendAssistantMessage, streamAssistantMessage } = useTaskPreflightAssistant({
    chat: botChat.chat,
    sessionKey: selectedSession?.sessionId,
  });
  useTaskExecuteFromCard({
    panelRef,
    context: taskComposerContext,
    submitPanelMessage,
    appendAssistantMessage,
    streamAssistantMessage,
  });

  const handleSend = useComposerSend(taskExecution, {
    beforeSend: async (content) => {
      if (!selectedChatBot || !selectedSession) return;
      await sessions.renameSessionOnFirstMessage(selectedChatBot, selectedSession, content);
    },
    sendMessage: (content, context) => {
      Tracert.click(Points.workspaceChat.sendMessage, { bot_id: selectedChatBot?.botId });
      const refs = context?.fileRefs;
      if (refs && refs.length > 0) {
        botChat.send(context?.resolvedContent ?? content, {
          resourceReferences: refs.map(
            (f): ResourceReference => ({ type: 'file', resource_id: f.resource_id, insert_id: f.insert_id }),
          ),
          promptFileRefs: refs.map((f) => ({ resource_id: f.resource_id, insert_id: f.insert_id })),
          fileRefDisplay: refs.map((f) => ({ insert_id: f.insert_id, name: f.display_name })),
        });
      } else {
        botChat.send(content);
      }
    },
    clearDraft: () => setDraft(''),
  });

  const handleClearContext = useCallback(async () => {
    if (selectedChatBot && selectedSession) {
      await sessions.clearContext(selectedChatBot, selectedSession.sessionId);
      botChat.reloadHistory();
    }
  }, [selectedChatBot, selectedSession, sessions, botChat]);

  const fileFeature = useBotSessionFilesFeature(
    presentation.fileFeatures ? selectedChatBot : null,
    presentation.fileFeatures ? selectedSession : null,
    presentation.fileFeatures ? options.requesterIdentityId : null,
    handleClearContext,
  );

  const handlePanelAction = useCallback(
    (action: PanelAction) => {
      if (action.type === 'fill_input') {
        setDraft(action.content);
        return;
      }
      options.onPanelSend?.(action.content);
    },
    [options.onPanelSend],
  );

  return {
    target,
    viewer,
    selectedSession,
    botChat,
    panelRef,
    authenticatedUserId: options.authenticatedUserId,
    authenticatedUserName: options.authenticatedUserName,
    userAvatarUrl: options.authenticatedUserAvatarUrl,
    draft,
    onDraftChange: setDraft,
    handleSend,
    handlePanelAction,
    chatBridge,
    inputRef,
    taskExecution,
    taskComposerDisabled: !taskComposerContext,
    taskComposerDisabledReason: !taskComposerContext ? '请先选择一个 Bot 会话' : null,
    chatBots: options.chatBots,
    requesterIdentityId: options.requesterIdentityId,
    onSessionModelChange: sessions.updateSessionModel,
    fileFeature,
    desktopFileFeaturesHidden,
    presentation,
  };
}
