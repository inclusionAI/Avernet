import '@/components/BotWorkshop/Editor/DebugChatPanel.css';
import { draftRuntimeState } from '@/services/botWorkshop/draftRuntimeState';
import { getCapabilities } from '@/capabilities';
import { generateBotAvatar } from '@/services/botWorkshop/botAvatarGenerator';
import { DebugChatInput } from '@/components/BotWorkshop/Editor/DebugChatInput';
import { DebugChatFileFeatureScope } from '@/components/BotWorkshop/Editor/DebugChatFileFeatureScope';
import { DebugChatPanelSlot, readDebugPanelWidthPx } from '@/components/BotWorkshop/Editor/DebugChatPanelSlot';
import { useDebugTaskExecution } from '@/components/BotWorkshop/Editor/DebugChatTaskExecution';
import { DebugUserMessage } from '@/components/BotWorkshop/Editor/DebugUserMessage';
import {
  DebugAssistantMessage,
  DebugThinkingReply,
  getDebugMessageBlocks,
} from '@/components/BotWorkshop/Editor/DebugChatMessage';
import { BotModelSelector } from '@/components/Workspace/ChatPanel/BotModelSelector';
import { ChatMessageSkeleton } from '@/components/Workspace/ChatPanel/ChatMessageSkeleton';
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
import type { UseBotSessionFilesFeatureResult } from '@/pages/Workspace/hooks/useBotSessionFilesFeature';
import { useDebugChatClearContext } from '@/pages/Workspace/hooks/useDebugChatClearContext';
import { useMessageAreaSkeleton } from '@/pages/Workspace/hooks/useMessageAreaSkeleton';
import { botEditorService } from '@/services/botWorkshop/botEditorService';
import { resolveBotRuntimeStage } from '@/services/botWorkshop/botRuntimeStage';
import {
  botSessionService,
  type BotChatSessionView,
  type ChatBotView,
} from '@/services/workspace/botSessionService';
import { chatBridge } from '@/services/workspace/chatBridge';
import { TASK_PANEL_INITIAL_WIDTH } from '@/services/workspace/panelWidthMemory';
import { cn } from '@/utils/cn';
import { useChatBridge } from '@tc-chat/adapters';
import type { BridgeInputRef, PanelAction, PanelHandle } from '@tc-chat/core';
// 深路径与 workspace ChatPanel/index.tsx:20 同款——ChatLayout 是 root + Panel 的组合入口。
import { ChatLayout } from '@tc-chat/ui/es/ChatLayout';
import type { SenderRef } from '@tc-chat/ui/es/Sender';
import { FolderOpen, Loader2, Maximize2, MessagesSquare, Minimize2, Plus, RefreshCw, Trash2, X } from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { RefObject } from 'react';
import { toast } from 'sonner';

interface DebugMessageLike {
  role: string;
  content?: string;
}

export function shouldAppendThinking(messages: DebugMessageLike[], isRequesting: boolean) {
  if (!isRequesting) return false;
  const lastMessage = messages[messages.length - 1];
  return !lastMessage || lastMessage.role === 'user';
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
}) {
  const avatarUrl = bot.avatarUrl || generateBotAvatar(bot.id || bot.name);
  const identityId = authenticatedUserId;
  const runtimeBlocked = Boolean(draftRuntimeState(bot));
  const [sessions, setSessions] = useState<BotChatSessionView[]>([]);
  const [session, setSession] = useState<BotChatSessionView | null>(null);
  const [loading, setLoading] = useState(true);
  const [creatingSession, setCreatingSession] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<BotChatSessionView | null>(null);
  // 删除 tooltip 受控开关:确认浮层的全屏蒙层会给 body 落 pointer-events:none,trigger 收不到
  // pointerleave,Radix 自身关闭链断掉,气泡会悬在蒙层上——确认浮层打开期间强制收起。
  const [deleteTooltipOpen, setDeleteTooltipOpen] = useState(false);
  const [deletingSession, setDeletingSession] = useState(false);
  // 副屏宽度记忆：读持久化拖宽作初始宽（无记忆/非法回落 420），拖宽由
  // DebugChatPanelSlot 观测 Root 注入的 dynamicWidth 落盘，见该文件头注。
  const [initialPanelWidth] = useState(() => readDebugPanelWidthPx() ?? TASK_PANEL_INITIAL_WIDTH);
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
  // 输入框桥座（bridge.getInputRef() 通道，对齐 workspace 双通道之一）：files.senderRef
  // 诞生在子层 render-prop 内，若直接把 ref 透传给 useChatBridge，adapter 在 render 期
  // 读 .current 评估 deps，Sender 挂载后需等下一次本组件 re-render 才注册进桥（安静
  // 页面可能一直拿不到）。这里改为常驻代理：mount 即注册，调用期再委托给当前 Sender，
  // 面板卡片 bridge.getInputRef() 自始可用。filesSenderRef 在 content(files) 里回填。
  const filesSenderRef = useRef<RefObject<SenderRef | null> | null>(null);
  const bridgeInputRefHolder = useMemo(
    () => {
      const live = () => filesSenderRef.current?.current ?? null;
      const holder: { current: BridgeInputRef } = {
        current: {
          focus: () => live()?.focus(),
          blur: () => live()?.blur(),
          clear: () => live()?.clear(),
          getValue: () => live()?.getValue() ?? '',
          insert: (text, position) => live()?.insert(text, position),
        },
      };
      return holder;
    },
    // 首次 useMemo 定型（与 useRef 同语义的常驻实例），无外部依赖。
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  );
  // 调试列本地 ChatLayout.Panel 的句柄：useBotChat 据此在切会话时 closePanelForce
  // 清空 tabs，useChatBridge 据此把副屏上下文（panelState/interactions）注入请求。
  const panelRef = useRef<PanelHandle | null>(null);
  const debug = useBotChat(
    chatBot, session, panelRef, registerRenderScreenLibraries, identityId,
    { subjectScoped: false },
  );
  // 全局 aixBridge（卡片沙箱唯一出口）定向当前调试会话：handler 随组件卸载自动注销，
  // 不与 /workspace/chat 的 useChatBridge 注册互扰。buildChatRequest 镜像本面板
  // debug.chat 直发的 chat.onRequest 口径（顶层 content + sessionId + userMessage），
  // 卡片 extra 不透传——task_ready「确认」的 __taskAction 编排信号由 chatBridge 模块级
  // submit 拦截层消化（下方 useTaskExecuteFromCard 注入 handler 接管），普通消息无噪音。
  // panelContext 由 useChat 内部 withPanelContext 统一注入（对齐 singleChatBridgeRequest
  // 口径），此处只挂 panelRef 不手拼上下文。inputRef 注册常驻代理（见上方桥座注释）：
  // bridge.getInputRef().insert() 可回填调试输入框，对齐 workspace
  // StandardConversationStageContainer:110 的通道语义。
  const buildChatRequest = useCallback((content: string) => ({
    content,
    sessionId: session?.sessionId ?? '',
    userMessage: {
      content,
      extra: { displayTime: new Date().toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' }) },
    },
  }), [session?.sessionId]);
  useChatBridge({
    bridge: chatBridge,
    chat: debug.chat,
    panelRef,
    inputRef: bridgeInputRefHolder as unknown as RefObject<BridgeInputRef | null>,
    buildRequestParams: buildChatRequest,
  });
  // task_ready「确认」接管：拦截层识别 __taskAction==='execute' 后不再透传为普通消息，
  // 经既有编排 hook 走真实任务创建（executeTaskService → 发 TaskLoopView 副屏消息）。
  // 上下文映射与槽纪律见 DebugChatTaskExecution 文件头注。
  useDebugTaskExecution({
    identityId, session, panelRef, chat: debug.chat, buildChatRequest,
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
  // 与主对话同款历史骨架屏两态流:historyReady 未到先展示骨架(吸收历史首拉与上屏之间的缝隙),
  // 不再闪 Spin → 空态中间态;空历史确认后走下方「还没有对话」空态。
  const historySkeleton = useMessageAreaSkeleton({
    messages,
    status: debug.connectionStatus,
    historyReady: debug.historyReady,
  });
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
      {/* 标题区:h:14 与左侧 Bot 名称所在行同一基准线,顶部与左侧 header 同起点(对话区整体到顶)。
          下边框用 --divider(暗色态较 --border 亮一阶)——对 ChatArea/PanelArea 取直圆角后
          标题区与下方内容失去天然分界,补 1px 分割线对齐主/副屏竖向 1px 实线的观感。
          布局口径:会话选择框在 header 右侧、按钮组的左边(flex-1 标题占位推右),操作按钮统一在行末。 */}
      <div className="flex h-14 shrink-0 items-center gap-3 border-b border-divider px-5">
        {/* 列头换功能性 icon 位：左侧配置列 header 已有头像+名称+状态，本列紧邻再摆头像
            无新信息（头像密度过高）；此列身份是功能而非 Bot 身份，换成「对话」语义的
            muted icon tile（RenderScreenPanel:98 同款规格缩至 size-7），与标题「调试对话」
            互为图义，size-7 保持与左列头像同一光学基准。 */}
        <div aria-hidden className="flex size-7 shrink-0 items-center justify-center rounded-lg bg-muted text-content-soft">
          <MessagesSquare className="size-4" />
        </div>
        <div className="flex min-w-0 flex-1 items-center gap-2">
          <p className="m-0 truncate text-base font-semibold">调试对话</p>
          <Badge tone={connection.tone}>{connection.text}</Badge>
        </div>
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
            {sessions.length === 0 ? (
              // 空列表也要打开即见反馈:给下一步动作指引,避免下拉面板空白。
              <p className="m-0 px-3 py-4 text-center text-xs text-muted-foreground">
                暂无调试会话,点击右侧「新建会话」开始调试
              </p>
            ) : (
              sessions.map((item) => (
                <SelectItem key={item.sessionId} value={item.sessionId}>
                  {item.title}
                </SelectItem>
              ))
            )}
          </SelectContent>
        </Select>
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
          <Tooltip
            open={deleteTooltipOpen && deleteTarget === null}
            onOpenChange={setDeleteTooltipOpen}
          >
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
                    onClick={() => {
                      // 点击即收回 tooltip 状态:确认浮层关闭后不因 hover 遗留态复现气泡。
                      setDeleteTooltipOpen(false);
                      setDeleteTarget(session);
                    }}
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
      {/* 调试列本地 ChatLayout 树：children = 消息区 + Composer，尾部挂 Panel——SDK root
          完成 PanelContext 提供、containerWidth/dynamicWidth cloneElement 注入与 ResizeHandle
          三段布局（消息 | 拖宽条 | 副屏），副屏完全内嵌调试列不遮蔽左侧配置列。
          --aix-color-bg 本 app 未在 global.css 定义（SDK 硬编码回退 #ffffff），补主题
          卡片色（ChatArea/PanelArea 随主题，暗色态不落死白）。主/副屏分割线在
          DebugChatPanel.css：debug-chat-layout 按子序命中 ResizeGutter，对齐 workspace
          ChatPanel.css 的 1px border 分隔线同款方案（不依赖 styled 内部类名）。
          SDK computeSafePanelWidthPx 会把 panelWidth clamp 到容器 20%–80%，窄列（360px）天然安全。 */}
      <ChatLayout className={cn('min-h-0 flex-1', 'debug-chat-layout', '[--aix-color-bg:hsl(var(--card))]')}>
        <div className="app-scrollbar min-h-0 flex-1 space-y-6 overflow-y-auto px-6 py-5">
          {loading || !identityId ? (
            <Spin tip="加载调试会话…" />
          ) : !session ? (
            <Empty compact title="暂无调试会话" description="新建会话后即可向当前 Bot 发送消息。" />
          ) : historySkeleton ? (
            // 历史(含空历史)首拉在途:主对话同款誊写中骨架,paddingClassName 置空因为
            // 外层滚动容器已带 px-6 py-5(真消息同款),保证骨架→真消息零横跳。
            <ChatMessageSkeleton ariaLabel="加载调试会话消息" paddingClassName="" />
          ) : messages.length === 0 && !debug.chat.isRequesting ? (
            <Empty compact title="还没有对话" description="在下方发送第一条消息，开始与 Bot 调试对话。" />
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
                    {/* 含 iframe 的用户消息(内联 aix-card 经 ReactRender 渲染)需两级同时补
                        确定宽:iframe width:100% → 气泡 min(48rem,100%) → 列容器 w-full,
                        百分比逐层要父层确定宽,任何一层保持 shrink-to-fit 都会循环求宽、
                        浏览器回落 iframe 固有 ~300px 且与列宽脱钩拖拽无感。两级均以
                        :has(iframe) 圈定,纯文本气泡仍是收缩贴内容形态(对齐 SDK Bubble
                        对 user 容器的同款补丁,上限同 workspace CHAT_MESSAGE_MAX_WIDTH);
                        列容器 w-full 为 flex 子项,与右侧头像超配时经默认收缩让出头像位。 */}
                    <div className="flex min-w-0 flex-col items-end [&:has(iframe)]:w-full">
                      <p className="m-0 text-xs font-medium">我</p>
                      <div className="mt-1 max-w-full rounded-2xl rounded-tr-[4px] bg-muted px-3 py-2 [&:has(iframe)]:w-[min(48rem,100%)]">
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
        {/* 副屏面板：包装为 DebugChatPanelSlot——冒充插槽观测 Root 注入的拖宽值落盘（宽度
            记忆），其余 props 原样透传真实 ChatLayout.Panel。closable tab 关闭 + autoCloseWhenEmpty（关最后一个 tab 自动收起）
            即完整收口，无需额外「收起」钮。bridge 传入对齐 workspace ChatPanel 口径，
            Panel 自注册 openPanelTab/closePanel 等命令；send_message 动作直发调试会话，
            fill_input 对齐 workspace useWorkspace.handlePanelAction 的 setDraft 口径——
            草稿封装在 Composer 内部，这里以 Sender 命令式 clear+insert 等价整体回填，
            输入框未挂载时静默丢弃（composer 禁用态的回填由 Sender 受控层自然拦下）。 */}
        <DebugChatPanelSlot
          ref={panelRef}
          bridge={chatBridge}
          panelWidth={initialPanelWidth}
          onAction={(action: PanelAction) => {
            if (action.type === 'fill_input') {
              const sender = files?.senderRef.current;
              if (!sender) return;
              sender.clear();
              sender.insert(action.content);
              return;
            }
            if (action.content) void debug.send(action.content);
          }}
        />
      </ChatLayout>
    </aside>
  );

  const content = (files: UseBotSessionFilesFeatureResult | null) => {
    // 常驻代理桥座的活值来源（render-prop 单向回填，见上方桥座注释）。
    filesSenderRef.current = files?.senderRef ?? null;
    return (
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
  };

  return session && identityId ? (
    <DebugChatFileFeatureScope bot={chatBot} session={session} userId={identityId} onClear={clearContext}>
      {content}
    </DebugChatFileFeatureScope>
  ) : content(null);
}
