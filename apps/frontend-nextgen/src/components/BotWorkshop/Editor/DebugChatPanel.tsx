import { draftRuntimeState } from '@/services/botWorkshop/draftRuntimeState';
import BotAvatar from '@/components/BotWorkshop/BotAvatar';
import { getCapabilities } from '@/capabilities';
import { generateBotAvatar } from '@/services/botWorkshop/botAvatarGenerator';
import { DebugChatInput } from '@/components/BotWorkshop/Editor/DebugChatInput';
import { DebugUserMessage } from '@/components/BotWorkshop/Editor/DebugUserMessage';
import {
  DebugAssistantMessage,
  DebugThinkingReply,
  getDebugMessageBlocks,
} from '@/components/BotWorkshop/Editor/DebugChatMessage';
import { BotModelSelector } from '@/components/Workspace/ChatPanel/BotModelSelector';
import { TaskEscortPanel } from '@/components/Workspace/TaskEscortPanel';
import { TaskEscortTrigger } from '@/components/Workspace/TaskEscortPanel/TaskEscortTrigger';
import { useTaskEscortPanelNavigation } from '@/components/Workspace/TaskEscortPanel/useTaskEscortPanelNavigation';
import { WorkflowRunMessageScope } from '@/components/Workspace/WorkflowRunCard/messageRenderers';
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { ConfirmDialog } from '@/components/ui/ConfirmDialog';
import { Empty } from '@/components/ui/Empty';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/Select';
import { Spin } from '@/components/ui/Spin';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/Tooltip';
import type { BotDomain, BotRuntimeStage } from '@/domain/botWorkshop';
import { projectWorkflowRunMessages, type WorkflowRunReference } from '@/domain/workflowRunCard';
import { useSpaceContext } from '@/hooks/useSpaceContext';
import { useBotChat } from '@/pages/Workspace/hooks/useBotChat';
import { useBotModels } from '@/pages/Workspace/hooks/useBotModels';
import {
  useBotSessionFilesFeature,
  type UseBotSessionFilesFeatureResult,
} from '@/pages/Workspace/hooks/useBotSessionFilesFeature';
import { useDebugChatClearContext } from '@/pages/Workspace/hooks/useDebugChatClearContext';
import { botEditorService } from '@/services/botWorkshop/botEditorService';
import { resolveBotRuntimeStage } from '@/services/botWorkshop/botRuntimeStage';
import {
  botSessionService,
  resolveChatRuntimeStage,
  type BotChatSessionView,
  type ChatBotView,
} from '@/services/workspace/botSessionService';
import { chatBridge } from '@/services/workspace/chatBridge';
import { useChatBridge } from '@tc-chat/adapters';
import { FolderOpen, Loader2, Maximize2, Minimize2, Plus, RefreshCw, Trash2, X } from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { toast } from 'sonner';

interface DebugMessageLike {
  role: string;
  content?: string;
}

function DebugChatFileFeatureScope({
  bot,
  session,
  userId,
  onClear,
  children,
}: {
  bot: ChatBotView;
  session: BotChatSessionView;
  userId: string;
  onClear: () => Promise<void>;
  children: (files: UseBotSessionFilesFeatureResult) => React.ReactNode;
}) {
  const files = useBotSessionFilesFeature(
    bot,
    session,
    userId,
    onClear,
    bot.botType === 'service' ? resolveChatRuntimeStage(bot) : undefined,
    { subjectScoped: false },
  );
  return <>{children(files)}</>;
}

export function shouldAppendThinking(messages: DebugMessageLike[], isRequesting: boolean) {
  if (!isRequesting) return false;
  const lastMessage = messages[messages.length - 1];
  return !lastMessage || lastMessage.role === 'user';
}

/** 一轮回复结束的判定：isRequesting 由真翻假（与本文件性能打点的「终态观测」同一口径）。
 *  只认可「确有请求在跑后结束」这一种转换，历史加载/空闲抖动不触发。 */
export function notifyAssistantTurnSettled(prevRequesting: boolean, isRequesting: boolean) {
  return prevRequesting && !isRequesting;
}

export { getDebugMessageBlocks } from '@/components/BotWorkshop/Editor/DebugChatMessage';

export function DebugChatPanel({
  bot,
  authenticatedUserId,
  runtimeStage,
  ownerId,
  fullscreen = false,
  composerDisabled = false,
  composerDisabledPlaceholder,
  onClose,
  onToggleFullscreen,
  onAssistantTurnSettled,
}: {
  bot: BotDomain;
  authenticatedUserId: string | null;
  runtimeStage?: BotRuntimeStage;
  ownerId?: string;
  fullscreen?: boolean;
  /** 外部整体禁用输入区（如查看正式运行服务 Bot 时禁止在调试面板发言）。 */
  composerDisabled?: boolean;
  composerDisabledPlaceholder?: string;
  onClose?: () => void;
  onToggleFullscreen?: () => void;
  /** 一轮助手回复结束（成功或中止）后的回调。调试对话可能已让 Bot 在自己的
   *  工作区产出/改动文件，而引擎（如 teclaw）以运行容器为文件源、资源列表
   *  只在请求时读取——编辑页资源树没有推送通道，靠该信号就地重拉。 */
  onAssistantTurnSettled?: () => void;
}) {
  const avatarUrl = bot.avatarUrl || generateBotAvatar(bot.id || bot.name);
  const identityId = authenticatedUserId;
  const runtimeBlocked = Boolean(draftRuntimeState(bot));
  const [sessions, setSessions] = useState<BotChatSessionView[]>([]);
  const [session, setSession] = useState<BotChatSessionView | null>(null);
  const [loading, setLoading] = useState(true);
  const [creatingSession, setCreatingSession] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<BotChatSessionView | null>(null);
  const [deletingSession, setDeletingSession] = useState(false);
  const chatBot = useMemo<ChatBotView>(
    () => ({
      botId: bot.id,
      realBotId: bot.id,
      ownerId: ownerId ?? bot.ownerId,
      engineOwnerId: bot.ownerId,
      displayName: bot.name,
      online: bot.lifecycle === 'running',
      chatable: true,
      botType: bot.deployment === 'local' ? 'desktop' : bot.serviceMode === 'service' ? 'service' : 'personal',
      engine: bot.runtime?.engine,
      runtimeStage: bot.serviceMode === 'service' ? runtimeStage ?? resolveBotRuntimeStage(bot.lifecycle) : 'draft',
    }),
    [bot.deployment, bot.id, bot.lifecycle, bot.name, bot.ownerId, bot.runtime?.engine, bot.serviceMode, ownerId, runtimeStage],
  );
  const runtimeKey = JSON.stringify([chatBot.realBotId, chatBot.ownerId, chatBot.runtimeStage, identityId]);
  const runtimeToken = useMemo(() => ({ key: runtimeKey }), [runtimeKey]);
  const activeRuntime = useRef<typeof runtimeToken | null>(runtimeToken);
  activeRuntime.current = runtimeToken;
  const deleteInFlight = useRef(false);
  useEffect(() => {
    activeRuntime.current = runtimeToken;
    setDeleteTarget(null);
    setDeletingSession(false);
    deleteInFlight.current = false;
    return () => { activeRuntime.current = null; };
  }, [runtimeToken]);
  const removeSession = async () => {
    if (!identityId || !deleteTarget || deleteInFlight.current) return;
    const targetId = deleteTarget.sessionId;
    const targetRuntime = runtimeToken;
    deleteInFlight.current = true;
    setDeletingSession(true);
    try {
      const result = await botSessionService.deleteSession(chatBot, identityId, targetId, false);
      if (activeRuntime.current !== targetRuntime) return;
      if (!result.ok) {
        toast.error(result.error.friendlyMessage);
        return;
      }
      const remaining = sessions.filter((item) => item.sessionId !== targetId);
      setSessions(remaining);
      setSession((current) => current?.sessionId === targetId ? remaining[0] ?? null : current);
      setDeleteTarget(null);
      toast.success('会话已删除');
    } finally {
      if (activeRuntime.current === targetRuntime) {
        deleteInFlight.current = false;
        setDeletingSession(false);
      }
    }
  };
  const registerRenderScreenLibraries = useCallback(
    (botId: string) => botEditorService.registerRenderScreenLibraries(botId, ownerId ?? bot.ownerId),
    [bot.ownerId, ownerId],
  );
  const debug = useBotChat(
    chatBot, session, undefined, registerRenderScreenLibraries, identityId,
    { subjectScoped: false },
  );
  // 一轮回复结束（isRequesting 真转假）时通知外层重拉资源树。回调经 ref 透传：
  // 依赖只有 isRequesting，避免外层回调身份变化让这个 effect 反复执行。
  const assistantTurnSettledRef = useRef(onAssistantTurnSettled);
  assistantTurnSettledRef.current = onAssistantTurnSettled;
  const wasRequestingRef = useRef(debug.chat.isRequesting);
  useEffect(() => {
    const settled = notifyAssistantTurnSettled(wasRequestingRef.current, debug.chat.isRequesting);
    wasRequestingRef.current = debug.chat.isRequesting;
    if (settled) assistantTurnSettledRef.current?.();
  }, [debug.chat.isRequesting]);
  // 全局 aixBridge（卡片沙箱唯一出口）定向当前调试会话：handler 随组件卸载自动注销，
  // 不与 /workspace/chat 的 useChatBridge 注册互扰。buildRequestParams 镜像本面板
  // debug.chat 直发的 chat.onRequest 口径（顶层 content + sessionId + userMessage），
  // 卡片 extra 不透传——task_ready「确认」动作携带的 __taskAction/task 天然剥除。
  useChatBridge({
    bridge: chatBridge,
    chat: debug.chat,
    buildRequestParams: (content: string) => ({
      content,
      sessionId: session?.sessionId ?? '',
      userMessage: {
        content,
        extra: { displayTime: new Date().toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' }) },
      },
    }),
  });
  const spaceId = useSpaceContext((state) => state.currentSpaceId);
  // During space initialization an open request would be lost when the drawer scope changes.
  // Once initialization fails, let Task Escort show its existing error and retry UI.
  const spaceResolved = useSpaceContext((state) => state.initialized || !!state.error);
  const chatScope = [
    identityId,
    chatBot.realBotId,
    chatBot.ownerId,
    chatBot.engineOwnerId,
    chatBot.runtimeStage,
    session?.sessionId,
  ];
  const conversationKey = JSON.stringify([...chatScope, spaceId]);
  const [drawerSpace, setDrawerSpace] = useState({ id: spaceId, generation: 0 });
  // First resolution can be a retry from inside the drawer. Retain its exact run route,
  // but invalidate the drawer as soon as it leaves an established space.
  const drawerGeneration = drawerSpace.generation + Number(drawerSpace.id !== undefined && drawerSpace.id !== spaceId);
  if (drawerSpace.id !== spaceId) setDrawerSpace({ id: spaceId, generation: drawerGeneration });
  const drawerKey = JSON.stringify([...chatScope, drawerGeneration]);
  const { history: escortHistory, openRun, requestClose } = useTaskEscortPanelNavigation(drawerKey);
  const [openEscortHistory, setOpenEscortHistory] = useState<typeof escortHistory | null>(null);
  const workflowRunOpen = openEscortHistory === escortHistory;
  const workflowRunTriggerRef = useMemo(() => ({ current: null as HTMLElement | null }), [escortHistory]);
  const openWorkflowRun = useCallback(
    (reference: WorkflowRunReference) => {
      const trigger = document.activeElement;
      openRun(reference, () => {
        if (trigger instanceof HTMLElement && trigger.matches('[data-workflow-run-trigger]')) {
          workflowRunTriggerRef.current = trigger;
        }
        setOpenEscortHistory(escortHistory);
      });
    },
    [escortHistory, openRun, workflowRunTriggerRef],
  );
  const closeWorkflowRun = useCallback(() => requestClose(() => setOpenEscortHistory(null)), [requestClose]);
  const messages = debug.chat.messages;
  const projected = useMemo(() => projectWorkflowRunMessages(messages, getDebugMessageBlocks), [messages]);
  const clearContext = useDebugChatClearContext(chatBot, identityId, session?.sessionId, debug.reloadHistory);
  const handleSessionModelChange = useCallback((_botId: string, sessionId: string, model: string) => {
    setSessions((items) => items.map((item) => (item.sessionId === sessionId ? { ...item, model } : item)));
    setSession((current) => (current?.sessionId === sessionId ? { ...current, model } : current));
  }, []);
  const botModels = useBotModels(
    chatBot, session, identityId, handleSessionModelChange, true,
    { subjectScoped: false },
  );
  const loadSessions = useCallback(async () => {
    if (!identityId || runtimeBlocked) {
      setLoading(false);
      return;
    }
    setLoading(true);
    const requestedRuntime = runtimeToken;
    const result = await botSessionService.listSessions(chatBot, identityId, false);
    if (activeRuntime.current !== requestedRuntime) return;
    setLoading(false);
    if (!result.ok) {
      toast.error(result.error.friendlyMessage);
      return;
    }
    setSessions(result.data);
    setSession(
      (current) => result.data.find((item) => item.sessionId === current?.sessionId) ?? result.data[0] ?? null,
    );
  }, [chatBot, identityId, runtimeToken, runtimeBlocked]);
  useEffect(() => {
    void loadSessions();
  }, [loadSessions]);
  const create = async () => {
    if (!identityId || runtimeBlocked || composerDisabled) return;
    setCreatingSession(true);
    // 与对话页 create_session 同链路（语雀"如果是一个接口可以不用测"）——entry
    // 维度切分后看板可单列调试侧样本，不新增 action 类型。
    // engine/botKind：发起即知（台账"区分不同引擎/服务非服务"切分维度）；缺 engine 不注入。
    const perf = getCapabilities().perfTelemetry;
    const perfOp = perf.actionStart('create_session', {
      dims: { entry: 'debug_chat', bot_id: bot.id },
      ...(bot.runtime?.engine ? { engine: bot.runtime.engine } : {}),
      botKind: bot.serviceMode === 'service' ? 'service' : 'non-service',
    });
    try {
      const result = await botSessionService.createSession(
        chatBot, identityId, '新对话', { subjectScoped: false },
      );
      if (perfOp && result.ok) {
        // 首反馈锚（台账 ≤200ms 口径"用户可以输入会话"）：会话上屏并选中即首个可见反馈。
        perf.markFirstFeedback(perfOp);
      }
      if (perfOp) perf.actionEnd(perfOp, result.ok ? 'success' : 'failed', result.ok ? undefined : 'request');
      if (!result.ok) {
        toast.error(result.error.friendlyMessage);
        return;
      }
      setSessions((items) => [result.data, ...items]);
      setSession(result.data);
    } finally {
      setCreatingSession(false);
    }
  };
  const connection =
    debug.connectionStatus === 'connected'
      ? { text: '在线', tone: 'success' as const }
      : debug.connectionStatus === 'connecting' || debug.connectionStatus === 'reconnecting'
      ? { text: '连接中', tone: 'warning' as const }
      : { text: '未连接', tone: 'neutral' as const };

  const renderDebugPane = (files: UseBotSessionFilesFeatureResult | null) => (
    <aside className="flex h-full min-w-0 flex-1 flex-col bg-card">
      {/* 标题区不定下边框:h-14 与左侧 Bot 名称所在行同一基准线,顶部与左侧 header 同起点(对话区整体到顶)。 */}
      <div className="flex h-14 shrink-0 items-center gap-3 px-5">
        <BotAvatar name={bot.name} avatarUrl={avatarUrl} className="size-7 rounded-full" />
        <div className="flex min-w-0 flex-1 items-center gap-2">
          <p className="m-0 truncate text-base font-semibold">调试对话</p>
          <Badge tone={connection.tone}>{connection.text}</Badge>
        </div>
        <TooltipProvider delayDuration={0}>
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                variant="ghost"
                size="icon"
                aria-label="新建会话"
                disabled={creatingSession || deletingSession || runtimeBlocked || composerDisabled}
                leftIcon={
                  creatingSession ? <Loader2 className="size-4 animate-spin" /> : <Plus className="size-4" />
                }
                onClick={() => void create()}
              />
            </TooltipTrigger>
            <TooltipContent>新建会话</TooltipContent>
          </Tooltip>
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                variant="ghost"
                size="icon"
                aria-label="刷新调试会话"
                leftIcon={<RefreshCw className="size-4" />}
                disabled={deletingSession}
                onClick={() => void loadSessions()}
              />
            </TooltipTrigger>
            <TooltipContent>刷新调试会话</TooltipContent>
          </Tooltip>
          {files?.filesSupported && !composerDisabled ? (
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  variant="ghost"
                  size="icon"
                  aria-label="资源管理"
                  aria-pressed={files.fileDrawerOpen}
                  leftIcon={<FolderOpen className="size-4" />}
                  onClick={files.fileDrawerOpen ? files.closeFileDrawer : files.openFileDrawer}
                />
              </TooltipTrigger>
              <TooltipContent>会话资源</TooltipContent>
            </Tooltip>
          ) : null}
          {onToggleFullscreen ? (
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  variant="ghost"
                  size="icon"
                  aria-label={fullscreen ? '还原调试对话窗口' : '全屏调试对话窗口'}
                  aria-pressed={fullscreen}
                  leftIcon={fullscreen ? <Minimize2 className="size-4" /> : <Maximize2 className="size-4" />}
                  onClick={onToggleFullscreen}
                />
              </TooltipTrigger>
              <TooltipContent>{fullscreen ? '还原' : '全屏'}</TooltipContent>
            </Tooltip>
          ) : null}
        </TooltipProvider>
        <Select
          value={session?.sessionId ?? ''}
          onValueChange={(id) => {
            setSession(sessions.find((item) => item.sessionId === id) ?? null);
          }}
        >
          <SelectTrigger className="w-44" aria-label="历史会话" disabled={creatingSession || deletingSession || runtimeBlocked}>
            <SelectValue placeholder="历史会话" />
          </SelectTrigger>
          <SelectContent>
            {sessions.map((item) => (
              <SelectItem key={item.sessionId} value={item.sessionId}>
                {item.title}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <TooltipProvider>
          <Tooltip>
            <TooltipTrigger asChild>
              <span className="inline-flex">
                <ConfirmDialog
                  title="删除会话"
                  description={`确认删除「${deleteTarget?.title ?? session?.title ?? '当前会话'}」？删除后无法恢复。`}
                  open={deleteTarget !== null}
                  loading={deletingSession}
                  confirmText="删除"
                  confirmVariant="destructive"
                  onCancel={() => setDeleteTarget(null)}
                  onConfirm={removeSession}
                >
                  <Button
                    variant="ghost"
                    size="icon"
                    aria-label="删除当前会话"
                    disabled={!session || !identityId || loading || creatingSession || deletingSession || debug.chat.isRequesting || composerDisabled}
                    leftIcon={<Trash2 className="size-4" />}
                    onClick={() => setDeleteTarget(session)}
                  />
                </ConfirmDialog>
              </span>
            </TooltipTrigger>
            <TooltipContent>删除当前会话</TooltipContent>
          </Tooltip>
        </TooltipProvider>
        <TaskEscortTrigger
          open={workflowRunOpen}
          onClick={(event) => {
            if (workflowRunOpen) closeWorkflowRun();
            else {
              workflowRunTriggerRef.current = event.currentTarget;
              setOpenEscortHistory(escortHistory);
            }
          }}
        />
        {onClose ? (
          <>
            {/* 关闭前的短分割线:与常规 icon 区隔,呼应左侧 header 的行末收口。 */}
            <span aria-hidden className="h-5 w-px shrink-0 bg-divider" />
            <Button
              variant="ghost"
              size="icon"
              aria-label="关闭调试对话"
              leftIcon={<X className="size-4" />}
              onClick={onClose}
            />
          </>
        ) : null}
      </div>
      <div className="app-scrollbar min-h-0 flex-1 space-y-6 overflow-y-auto px-6 py-5">
        {loading || !identityId ? (
          <Spin tip="加载调试会话…" />
        ) : !session ? (
          <Empty compact title="暂无调试会话" description="新建会话后即可向当前 Bot 发送消息。" />
        ) : (
          <WorkflowRunMessageScope
            authenticatedUserId={debug.historyReady ? identityId : null}
            conversationKey={conversationKey}
            onOpenWorkflowRun={debug.historyReady && spaceResolved ? openWorkflowRun : undefined}
          >
            {messages.map((message, index) => {
              const blocks = projected.get(message.id);
              if (!blocks) return null;
              return message.role !== 'user' ? (
                <DebugAssistantMessage
                  key={message.id}
                  blocks={blocks}
                  botName={bot.name}
                  avatarUrl={avatarUrl}
                  isStreaming={debug.chat.isRequesting && index === messages.length - 1}
                />
              ) : (
                // 自身消息右置:同构主工作区 MessageSenderLayout(内容在前、头像殿后),
                // 正文包 muted 圆角气泡,表面与对话协作的用户气泡一致(唯右上 4px)。
                <div key={message.id} className="group flex min-w-0 items-start justify-end gap-3">
                  <div className="flex min-w-0 flex-col items-end">
                    <p className="m-0 text-xs font-medium">我</p>
                    <div className="mt-1 max-w-full rounded-2xl rounded-tr-[4px] bg-muted px-3 py-2">
                      <DebugUserMessage content={message.content} />
                    </div>
                  </div>
                  <div className="flex size-8 shrink-0 items-center justify-center rounded-full bg-brand/15 text-xs text-brand">我</div>
                </div>
              );
            })}
            {shouldAppendThinking(messages, debug.chat.isRequesting) ? (
              <DebugThinkingReply botName={bot.name} avatarUrl={avatarUrl} />
            ) : null}
          </WorkflowRunMessageScope>
        )}
      </div>
      {session && identityId ? (
        <DebugChatInput
          key={JSON.stringify([chatBot.realBotId, chatBot.ownerId, chatBot.engineOwnerId, identityId, chatBot.runtimeStage, session?.sessionId])}
          bot={chatBot}
          session={session}
          userId={identityId}
          isRequesting={debug.chat.isRequesting}
          files={files!}
          composerDisabled={composerDisabled || deletingSession || runtimeBlocked}
          composerDisabledPlaceholder={composerDisabledPlaceholder}
          modelSelector={
            <BotModelSelector
              models={botModels.models}
              activeModelId={botModels.activeModelId}
              loading={botModels.isLoadingModels}
              disabled={!session || composerDisabled || deletingSession}
              onSelect={(modelId) => void botModels.selectModel(modelId)}
            />
          }
          onSend={debug.send}
          onStop={debug.stop}
        />
      ) : null}
    </aside>
  );

  const content = (files: UseBotSessionFilesFeatureResult | null) => (
    <div className="relative flex h-full min-w-0 flex-1">
      {renderDebugPane(files)}
      {files?.featureNode}
      <TaskEscortPanel
        key={drawerKey}
        open={openEscortHistory === escortHistory}
        history={escortHistory}
        onClose={closeWorkflowRun}
        botName={bot.name}
        returnFocusRef={workflowRunTriggerRef}
        reserveChatSpace
      />
    </div>
  );

  return session && identityId ? (
    <DebugChatFileFeatureScope bot={chatBot} session={session} userId={identityId} onClear={clearContext}>
      {content}
    </DebugChatFileFeatureScope>
  ) : content(null);
}
