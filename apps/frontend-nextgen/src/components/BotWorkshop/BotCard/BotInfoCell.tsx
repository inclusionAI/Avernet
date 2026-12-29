import { BotEditLockAction } from '@/components/BotWorkshop/BotCard/BotEditLockAction';
import { CopyableBotId, compositeBotId } from '@/components/Common/CopyableBotId';
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/Tooltip';
import { engineVersionTooltip, engineVersionUiState } from '@/domain/botEngineVersion';
import type { BotEngineVersionState } from '@/hooks/useBotEngineVersions';
import { botTableEngineVersionKey } from '@/hooks/useBotTableEngineVersions';
import { hasBotEditStanding, type BotDomain } from '@/services/botWorkshop';
import { generateBotAvatar } from '@/services/botWorkshop/botAvatarGenerator';
import { useBotWorkshopStore } from '@/stores/botWorkshopStore';
import React from 'react';

export interface BotInfoCellProps {
  bot: BotDomain;
  onClaimLock?: (bot: BotDomain) => Promise<void>;
  onReleaseLock?: (bot: BotDomain) => Promise<void>;
  /** 当前用户具备编辑 standing；缺省 true（由列表层注入，见 useBotTableColumns）。 */
  canManageLock?: boolean;
  engineVersionState?: BotEngineVersionState;
  onOpenEngineUpdate?: (bot: BotDomain) => void;
}

/**
 * 名称不再是独立按钮：整行已可点击进入详情，避免行内嵌套可交互元素。
 * 「引擎有更新」tag 紧贴名称右侧，点击直达更新确认弹窗（dmore image 19）。
 */
const BotInfoCell: React.FC<BotInfoCellProps> = ({
  bot,
  onClaimLock,
  onReleaseLock,
  canManageLock,
  engineVersionState,
  onOpenEngineUpdate,
}) => {
  const highlighted = useBotWorkshopStore((state) => state.highlightBotId === bot.id);
  const cell = React.useRef<HTMLDivElement>(null);
  React.useEffect(() => {
    if (highlighted) cell.current?.scrollIntoView?.({ block: 'center' });
  }, [highlighted]);
  // 全站统一口径 {bot_id}:{entity_id}：与 ac_bots 唯一键一致，复制即可定位库行（见 compositeBotId）。
  // entity 锚点缺失时回落裸 botId，不以 owner 充当尾巴；card_id（entityKey）退居行键、不进文案。
  const botIdText = compositeBotId(bot.id, bot.entityId);
  const avatarUrl = bot.avatarUrl || generateBotAvatar(bot.id || bot.name);
  const engineUpdatable =
    engineVersionState?.kind === 'ready' && engineVersionUiState(engineVersionState.observation) === 'updatable';
  return (
    <TooltipProvider>
      <div
        ref={cell}
        className={`flex min-w-0 items-center gap-3 ${
          highlighted ? 'rounded-md bg-primary/10 ring-2 ring-primary' : ''
        }`}
        aria-label={highlighted ? `刚创建的 Bot：${bot.name}` : undefined}
      >
        <span
          aria-hidden
          className="flex size-10 shrink-0 items-center justify-center overflow-hidden rounded-full bg-primary/10"
        >
          <img src={avatarUrl} alt="" className="size-10 rounded-full object-cover" />
        </span>
        <div className="flex min-w-0 flex-1 flex-col">
          <div className="flex min-w-0 items-center gap-1.5">
            <Tooltip>
              <TooltipTrigger asChild>
                <span className="truncate text-sm font-semibold text-foreground">{bot.name}</span>
              </TooltipTrigger>
              <TooltipContent>{bot.name}</TooltipContent>
            </Tooltip>
            {bot.isCollaboratorBot ? (
              <Badge tone="neutral" className="shrink-0 whitespace-nowrap">
                协作
              </Badge>
            ) : null}
            {onOpenEngineUpdate && engineUpdatable ? (
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    variant="ghost"
                    size="sm"
                    className="h-auto shrink-0 rounded-full p-0"
                    aria-label={`引擎有更新：${engineVersionTooltip(engineVersionState.observation)}`}
                    onClick={(event) => {
                      event.stopPropagation();
                      onOpenEngineUpdate(bot);
                    }}
                  >
                    <Badge tone="warning" className="cursor-pointer whitespace-nowrap">
                      引擎有更新
                    </Badge>
                  </Button>
                </TooltipTrigger>
                <TooltipContent>{engineVersionTooltip(engineVersionState.observation)}</TooltipContent>
              </Tooltip>
            ) : null}
          </div>
          {bot.spaceKind === 'personal' && bot.needsSpaceMigration && (
            <Tooltip>
              <TooltipTrigger asChild>
                <span className="self-start"><Badge tone="warning">待迁移</Badge></span>
              </TooltipTrigger>
              <TooltipContent>存在历史协作者，请通过「变更归属空间」迁移至团队空间，恢复协作访问。</TooltipContent>
            </Tooltip>
          )}
          {bot.expertOriginName && (
            <span className="truncate text-xs text-muted-foreground">来自专家市场 · {bot.expertOriginName}</span>
          )}
          <div className="flex min-w-0 items-center gap-1.5">
            <CopyableBotId text={botIdText} textClassName="min-w-0 truncate text-xs text-content-icon" />
            <span className="inline-flex shrink-0">
              <BotEditLockAction bot={bot} onClaimLock={onClaimLock} onReleaseLock={onReleaseLock} canManageLock={canManageLock} />
            </span>
          </div>
        </div>
      </div>
    </TooltipProvider>
  );
};

export interface BotInfoCellRenderOptions {
  onClaimLock?: (bot: BotDomain) => Promise<void>;
  onReleaseLock?: (bot: BotDomain) => Promise<void>;
  /** 当前登录用户（列表层注入）；缺省时不做 standing 门控，维持旧行为。 */
  currentUserId?: string;
  engineVersionStates: Record<string, BotEngineVersionState | undefined>;
  onOpenEngineUpdate?: (bot: BotDomain) => void;
}

/** 「Bot信息」列 cell 组装：编辑锁按当前用户 standing 门控（空间可见 ≠ 协作身份，
 *  无 standing 的锁操作禁用并指引申请编辑权限），由 useBotTableColumns 消费。 */
export function renderBotInfoCell(bot: BotDomain, options: BotInfoCellRenderOptions) {
  const { onClaimLock, onReleaseLock, currentUserId, engineVersionStates, onOpenEngineUpdate } = options;
  return (
    <BotInfoCell
      bot={bot}
      onClaimLock={onClaimLock}
      onReleaseLock={onReleaseLock}
      canManageLock={currentUserId === undefined ? undefined : hasBotEditStanding(bot, currentUserId)}
      engineVersionState={engineVersionStates[botTableEngineVersionKey(bot)]}
      onOpenEngineUpdate={onOpenEngineUpdate}
    />
  );
}

export default BotInfoCell;
