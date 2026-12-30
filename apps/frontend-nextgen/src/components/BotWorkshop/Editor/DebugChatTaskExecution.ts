/**
 * useDebugTaskExecution —— 调试对话 task_ready「确认」的编排接管接线。
 *
 * chatBridge 模块级 submit 拦截层识别 __taskAction==='execute' 后不再透传为普通消息，
 * 调本 hook 注入的 handler：编排 hook（useTaskExecuteFromCard，workspace 单聊同源）以
 * TaskComposerContext 调 executeTaskService 创建任务实例，成功后经 submitPanelMessage
 * 向当前调试会话发 TaskLoopView 的 <AixUI type="panel"> 副屏消息（落库 → loadHistory
 * 拉回 → 副屏可恢复）。handler 随组件卸载注销，与 workspace 单聊路由互斥不抢槽。
 */
import { useTaskExecuteFromCard } from '@/hooks/useTaskExecuteFromCard';
import { resolveDebugTaskPanelDefaultWidth } from '@/components/BotWorkshop/Editor/DebugChatPanelSlot';
import type { BotChatSessionView } from '@/services/workspace/botSessionService';
import type { TaskComposerContext } from '@/services/tasks/taskMapper';
import type { PanelHandle } from '@tc-chat/core';
import { useCallback, useMemo } from 'react';
import type { RefObject } from 'react';

/** 调试桥路径请求构造（与 DebugChatPanel 的 buildChatRequest 同 shape）。 */
export type DebugChatRequestBuilder = (content: string) => {
  content: string;
  sessionId: string;
  userMessage: { content: string; extra: Record<string, unknown> };
};

/** debug.chat.onRequest 的最小面（useBotChat 产出的 chat 域对象子集）。 */
export type DebugChatRequestSink = { onRequest: (request: ReturnType<DebugChatRequestBuilder>) => void };

/**
 * @param identityId 当前调试者工号（owner_user_id）
 * @param session 当前调试会话（botId 作 owner_bot_id 的复合 id 口径，对齐 workspace）
 * @param panelRef 副屏句柄（既有生命周期接线复用）
 * @param chat useBotChat 的 chat 域对象（onRequest 直发副屏消息）
 * @param buildChatRequest 与 bridge 同源的请求构造器
 */
export function useDebugTaskExecution({
  identityId,
  session,
  panelRef,
  chat,
  buildChatRequest,
}: {
  identityId: string | null;
  session: BotChatSessionView | null;
  panelRef: RefObject<PanelHandle | null>;
  chat: DebugChatRequestSink;
  buildChatRequest: DebugChatRequestBuilder;
}): void {
  // 编排上下文：对齐 workspace useConversationInteractiveChat 的单聊映射（sourceType:'bot' /
  // ownerUserId=当前调试者 / ownerBotId=会话侧 botId / mainSession）。群聊与工作流菜单链路
  // 字段（sourceGroupId/parentTaskId/workflowScope）在单 Bot 调试无概念，不填。
  const taskComposerContext = useMemo<TaskComposerContext | null>(() => {
    if (!identityId || !session) return null;
    return {
      sourceType: 'bot',
      ownerUserId: identityId,
      ownerBotId: session.botId,
      mainSessionId: session.sessionId,
      mainSessionName: session.title,
    };
  }, [identityId, session]);
  // 副屏消息直发通道：与 buildChatRequest 同口径进当前调试会话。
  const submitPanelMessage = useCallback(
    (content: string) => { chat.onRequest(buildChatRequest(content)); },
    [buildChatRequest, chat],
  );
  // 演示脚本（大促 OKR 本地模拟回复）不入调试链路，不注入 append/streamAssistantMessage。
  // 任务 tab 开屏恢复宽读调试列记忆键（SDK 中 tab defaultWidth 优先于容器级拖宽，
  // 须注入才能让拖宽过的副屏以记忆宽打开 TaskLoopView，见 DebugChatPanelSlot 注释）。
  useTaskExecuteFromCard({
    panelRef,
    context: taskComposerContext,
    submitPanelMessage,
    resolveTaskTabDefaultWidth: resolveDebugTaskPanelDefaultWidth,
  });
}
