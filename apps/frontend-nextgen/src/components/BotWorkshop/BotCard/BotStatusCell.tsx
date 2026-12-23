import { draftRuntimeState } from '@/services/botWorkshop/draftRuntimeState';
import { Button } from '@/components/ui/Button';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/Tooltip';
import { BOT_COPY_FEATURE_ENABLED } from '@/hooks/useBotWorkshopCopyHost';
import type { BotCopyStatus, BotDomain } from '@/services/botWorkshop';
import { ChevronDown, ChevronRight, LoaderCircle } from 'lucide-react';
import React from 'react';
import { BotStatusPublicationMenu } from './BotStatusPublicationMenu';
import { CodingRestartProgress } from './CodingRestartProgress';
import { botLifecycleLabel } from './config';

export interface BotStatusCellProps {
  bot: BotDomain;
  progressExpanded?: boolean;
  onToggleProgress?: () => void;
  onPublicationChanged?: () => Promise<void>;
  onPublicationGateBlocked?: (bot: BotDomain) => void;
  onViewPublishProgress?: (bot: BotDomain, publicationId: number, internalStatus?: string, version?: number) => void;
}

/**
 * 复制态文案:中间态一律「复制中」;终态只有成功(收敛后 copy_state 已为 null →
 * 不显徽标)与「复制失败」。故非 null 的 copy_state 必为进行中或 FAILED,二分即可。
 */
const copyStatusLabel = (status: BotCopyStatus): string => (status === 'FAILED' ? '复制失败' : '复制中');

/**
 * 状态圆点配 dmore 稿（10/19 Bot管理首页）：8px 圆点 + 13px 文字，不再用彩色底 Badge。
 * 圆点色走语义 token（草稿=warning 橙、预发/部署中=info 蓝、运行中=success 绿、
 * 离线/未知=zinc、失败=destructive 红），暗色模式随 token 自动翻转。
 */
function dotColor(lifecycle: BotDomain['lifecycle']): string {
  switch (lifecycle) {
    case 'running':
      return 'bg-success';
    case 'deploying':
    case 'prestable':
      return 'bg-info';
    case 'failed':
      return 'bg-destructive';
    case 'offline':
    case 'unknown':
      return 'bg-content-icon';
    default:
      return 'bg-warning';
  }
}

const BotStatusCell: React.FC<BotStatusCellProps> = ({
  bot,
  progressExpanded,
  onToggleProgress,
  onPublicationChanged,
  onPublicationGateBlocked,
  onViewPublishProgress,
}) => {
  // 复制进行中(gated by 特性开关):copy_state 非空时,该 bot 仍是「复制中」态,
  // 状态列直接展示复制进度文案替代生命周期状态(部署/发布菜单在此态无意义),
  // 操作列则只保留「重试」按钮(见 useBotTableColumns 的 actions 列)。
  const copyState = BOT_COPY_FEATURE_ENABLED ? bot.copyState : undefined;
  if (copyState) {
    const failed = copyState.status === 'FAILED';
    return (
      <span className="inline-flex items-center gap-1.5">
        <span aria-hidden className={`size-2 shrink-0 rounded-full ${failed ? 'bg-destructive' : 'bg-info'}`} />
        <span className="whitespace-nowrap text-[13px] text-muted-foreground">{copyStatusLabel(copyState.status)}</span>
      </span>
    );
  }

  if (bot.pendingRestart) {
    const failed = bot.pendingRestart.status === 'FAILED';
    return (
      <div className="flex flex-col items-start gap-1.5 py-1">
        <span className="inline-flex items-center gap-1.5 text-[13px] text-muted-foreground">
          {failed ? (
            <span aria-hidden className="size-2 rounded-full bg-destructive" />
          ) : (
            <LoaderCircle aria-hidden className="size-3.5 animate-spin motion-reduce:animate-none text-primary" />
          )}
          {failed ? '重启失败' : '重启中'}
        </span>
        <CodingRestartProgress progress={bot.pendingRestart} />
      </div>
    );
  }

  const failureReason = bot.lifecycle === 'failed' ? bot.disabledActions.restart : undefined;
  // 纯草稿服务 Bot 的源实例可能残留上次发布尝试的 FAILED/ERROR（reset 退回草稿
  // 不清理源实例）。主状态保持草稿，实例异常降级为 Tooltip 子标提示，恢复走草稿
  // 记录自带的 RESTART 操作（后端 bot 级容器重启）。
  const draftInstanceHint =
    bot.serviceMode === 'service' &&
    bot.lifecycle === 'draft' &&
    ['FAILED', 'ERROR'].includes(bot.rawStatus?.toUpperCase() ?? '')
      ? '草稿实例异常，可通过操作菜单「重启」恢复'
      : undefined;
  const personalCloud = bot.serviceMode === 'non-service' && bot.deployment === 'cloud';
  const recoveryLabel = personalCloud
    ? ({ RECYCLED: '已回收', REACTIVATING: '激活中', RECYCLING: '回收中' } as Record<string, string>)[
        bot.rawStatus?.toUpperCase() ?? ''
      ]
    : undefined;
  const statusLabel =
    (draftRuntimeState(bot) === 'failed' ? '草稿容器部署失败' : undefined) ?? recoveryLabel ??
    (personalCloud && bot.rawDisplayState === 'dormant'
      ? '已回收'
      : bot.serviceMode === 'service' && bot.lifecycle === 'failed'
      ? '部署失败'
      : botLifecycleLabel(bot));
  const statusDisplay = (
    <span className="inline-flex items-center gap-1.5">
      <span aria-hidden className={`size-2 shrink-0 rounded-full ${dotColor(bot.lifecycle)}`} />
      <span className="whitespace-nowrap text-[13px] text-muted-foreground">{statusLabel}</span>
    </span>
  );

  const status = (
    <BotStatusPublicationMenu
      bot={bot}
      onPublicationChanged={onPublicationChanged}
      onPublicationGateBlocked={onPublicationGateBlocked}
      onViewPublishProgress={onViewPublishProgress}
    >
      {statusDisplay}
    </BotStatusPublicationMenu>
  );

  if (bot.deployment === 'local' && ['deploying', 'failed', 'offline'].includes(bot.lifecycle))
    return (
      <div className="flex items-center gap-1">
        {status}
        <TooltipProvider>
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                variant="ghost"
                size="icon"
                aria-label={progressExpanded ? '收起桌面 Bot 状态详情' : '展开桌面 Bot 状态详情'}
                aria-expanded={progressExpanded}
                aria-controls={`desktop-progress-${bot.id}`}
                onClick={(event) => {
                  event.stopPropagation();
                  onToggleProgress?.();
                }}
              >
                {progressExpanded ? <ChevronDown className="size-4" /> : <ChevronRight className="size-4" />}
              </Button>
            </TooltipTrigger>
            <TooltipContent>{progressExpanded ? '收起详情' : '查看详情'}</TooltipContent>
          </Tooltip>
        </TooltipProvider>
      </div>
    );
  const statusHint = failureReason ?? draftInstanceHint;
  if (!statusHint) {
    return status;
  }

  return (
    <TooltipProvider>
      <Tooltip>
        <TooltipTrigger asChild>
          <span className="inline-flex">{status}</span>
        </TooltipTrigger>
        <TooltipContent>{statusHint}</TooltipContent>
      </Tooltip>
    </TooltipProvider>
  );
};

export default BotStatusCell;
