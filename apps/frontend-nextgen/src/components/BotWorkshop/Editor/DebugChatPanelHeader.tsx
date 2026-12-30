import { TaskEscortTrigger } from '@/components/Workspace/TaskEscortPanel/TaskEscortTrigger';
import { Badge, type BadgeTone } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { ConfirmDialog } from '@/components/ui/ConfirmDialog';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/Select';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/Tooltip';
import type { UseBotSessionFilesFeatureResult } from '@/pages/Workspace/hooks/useBotSessionFilesFeature';
import type { BotChatSessionView } from '@/services/workspace/botSessionService';
import { FolderOpen, Loader2, Maximize2, MessagesSquare, Minimize2, Plus, RefreshCw, Trash2, X } from 'lucide-react';

/**
 * 调试对话列标题栏：muted「对话」icon 位 + 标题/连接徽标 + 历史会话选择框 + 行末操作按钮组
 * （新建/刷新/会话资源/全屏/删除/任务护航/关闭）。由 DebugChatPanel 持全部会话状态与编排，
 * 此组件按 props 纯展示渲染，DOM 结构与拆出前逐字节一致（header 测试按 label 顺序断言）。
 */
export function DebugChatPanelHeader({
  connection,
  sessions,
  session,
  loading,
  identityId,
  creatingSession,
  deletingSession,
  runtimeBlocked,
  composerDisabled,
  isRequesting,
  files,
  fullscreen,
  deleteTooltipOpen,
  deleteTarget,
  onDeleteTooltipOpenChange,
  onDeleteTargetChange,
  onSessionChange,
  onCreateSession,
  onReloadSessions,
  onRemoveSession,
  onToggleFullscreen,
  onClose,
  workflowRunOpen,
  onEscortTriggerClick,
}: {
  connection: { text: string; tone: BadgeTone };
  sessions: BotChatSessionView[];
  session: BotChatSessionView | null;
  loading: boolean;
  identityId: string | null;
  creatingSession: boolean;
  deletingSession: boolean;
  runtimeBlocked: boolean;
  composerDisabled: boolean;
  /** 对话请求在途（删除按钮禁用条件之一）。 */
  isRequesting: boolean;
  files: UseBotSessionFilesFeatureResult | null;
  fullscreen: boolean;
  /** 删除 tooltip 受控开关：确认浮层的全屏蒙层会给 body 落 pointer-events:none，trigger 收不到
   * pointerleave，Radix 自身关闭链断掉，气泡会悬在蒙层上——确认浮层打开期间强制收起。 */
  deleteTooltipOpen: boolean;
  deleteTarget: BotChatSessionView | null;
  onDeleteTooltipOpenChange: (open: boolean) => void;
  onDeleteTargetChange: (target: BotChatSessionView | null) => void;
  onSessionChange: (session: BotChatSessionView | null) => void;
  onCreateSession: () => void;
  onReloadSessions: () => void;
  onRemoveSession: () => void | Promise<void>;
  onToggleFullscreen?: () => void;
  onClose?: () => void;
  /** 任务护航入口的展开态（workflow-run 抽屉是否开着）。 */
  workflowRunOpen: boolean;
  onEscortTriggerClick: import('react').MouseEventHandler<HTMLButtonElement>;
}) {
  return (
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
          onSessionChange(sessions.find((item) => item.sessionId === id) ?? null);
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
              onClick={() => void onCreateSession()}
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
              onClick={() => void onReloadSessions()}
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
          onOpenChange={onDeleteTooltipOpenChange}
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
                onCancel={() => onDeleteTargetChange(null)}
                onConfirm={onRemoveSession}
              >
                <Button
                  variant="ghost"
                  size="icon"
                  aria-label="删除当前会话"
                  disabled={!session || !identityId || loading || creatingSession || deletingSession || isRequesting || composerDisabled}
                  leftIcon={<Trash2 className="size-4" />}
                  onClick={() => {
                    // 点击即收回 tooltip 状态:确认浮层关闭后不因 hover 遗留态复现气泡。
                    onDeleteTooltipOpenChange(false);
                    onDeleteTargetChange(session);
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
        onClick={onEscortTriggerClick}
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
  );
}
