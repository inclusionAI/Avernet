import { draftRuntimeState } from '@/services/botWorkshop/draftRuntimeState';
import { botLifecycleLabel } from '@/components/BotWorkshop/BotCard/config';
import BotAvatar from '@/components/BotWorkshop/BotAvatar';
import { BotBasicInfoDialog } from '@/components/BotWorkshop/BotBasicInfoDialog';
import { Badge, type BadgeTone } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/Tooltip';
import { serviceBotStageLabel, type BotDomain, type BotRuntimeStage } from '@/domain/botWorkshop';
import { generateBotAvatar } from '@/services/botWorkshop/botAvatarGenerator';
import { ArrowLeft, ChevronRight, SlidersHorizontal, SquarePen } from 'lucide-react';
import { useState } from 'react';

// 名称旁状态徽标配色，与列表页 BotStatusCell 的圆点口径一致（草稿黄/运行绿/预发蓝/失败红）。
const lifecycleBadgeTone: Record<BotDomain['lifecycle'], BadgeTone> = {
  running: 'success',
  deploying: 'primary',
  prestable: 'primary',
  draft: 'warning',
  failed: 'error',
  offline: 'neutral',
  unknown: 'neutral',
};
const runtimeStageBadgeTone: Record<BotRuntimeStage, BadgeTone> = {
  draft: 'warning',
  verify: 'primary',
  online: 'success',
};
export function DetailHeader({
  bot,
  runtimeStage,
  editable,
  isOwner,
  debugOpen,
  saving,
  onBack,
  onOpenDebug,
  onSaveBasic,
  onReload,
}: {
  bot: BotDomain;
  runtimeStage?: BotRuntimeStage;
  editable: boolean;
  isOwner: boolean;
  debugOpen: boolean;
  saving: boolean;
  onBack: () => void;
  onOpenDebug: () => void;
  onSaveBasic: (values: { name: string; description: string }) => Promise<void>;
  onReload: () => void;
}) {
  const [basicInfoOpen, setBasicInfoOpen] = useState(false);
  const canEditBasic = editable && isOwner;
  const avatarUrl = bot.avatarUrl || generateBotAvatar(bot.id || bot.name);
  const displayedRuntimeStage = bot.serviceMode === 'service' ? runtimeStage : undefined;
  const runtimeState = draftRuntimeState(bot);
  const statusTone = displayedRuntimeStage === 'draft' && runtimeState
    ? lifecycleBadgeTone[runtimeState]
    : displayedRuntimeStage
    ? runtimeStageBadgeTone[displayedRuntimeStage]
    : lifecycleBadgeTone[bot.lifecycle];
  const statusLabel = displayedRuntimeStage === 'draft' && runtimeState
    ? runtimeState === 'deploying' ? '草稿容器部署中' : '草稿容器部署失败'
    : displayedRuntimeStage
    ? serviceBotStageLabel[displayedRuntimeStage]
    : botLifecycleLabel(bot);
  return (
    // 对话区可见(lg+)时的右侧竖线由 DetailSplitHandle 统一绘制,header 不再各自补右描边。
    <header className="flex h-14 shrink-0 items-center gap-2 border-b border-divider bg-card px-4 sm:px-6">
      {/* 返回按钮终稿（四轮：ghost icon→描边 icon→反色实底→品牌浅底 均不达标，共同点
          都在"用色买显眼"，而突兀感正来自色）。终稿换"结构+动效"双轴零色方案：
          「返回」文字承担可发现性，muted 半透明仓位承担"是控件"的轮廓感，静止态完全
          无色不与 header/content 抢戏；唯一的品牌色与动效都留给箭头 hover 微移 2px
          ——动效即语义（指明离去方向），motion-safe 尊重 reduce-motion。
          负 margin 保持贴 header 左缘，圆角沿用编辑按钮 10px 规格。 */}
      <TooltipProvider>
        <Tooltip>
          <TooltipTrigger asChild>
            <Button
              variant="secondary"
              size="sm"
              className="group -ml-2 gap-1.5 rounded-[10px] border-border/60 bg-muted/45 text-content-strong hover:border-border hover:bg-muted hover:text-foreground active:bg-muted/80 sm:-ml-3"
              aria-label="返回 Bot 管理"
              onClick={onBack}
              leftIcon={
                <ArrowLeft className="size-4 transition-[color,transform] duration-150 motion-safe:group-hover:-translate-x-0.5 motion-safe:group-hover:text-brand" />
              }
            >
              返回
            </Button>
          </TooltipTrigger>
          <TooltipContent>返回 Bot 管理</TooltipContent>
        </Tooltip>
      </TooltipProvider>
      <div className="hidden items-center gap-1 text-sm text-muted-foreground sm:flex">
        <span>Bot 管理</span>
        <ChevronRight className="size-3.5" aria-hidden />
      </div>
      <div className="min-w-0 flex flex-1 items-center gap-2">
        <BotAvatar name={bot.name} avatarUrl={avatarUrl} className="size-7 rounded-full" />
        <h1 className="m-0 truncate text-base font-semibold text-foreground">{bot.name}</h1>
        {/* 需求 2026120100121120499：名称右侧标识当前打开 Bot 的运行状态（草稿/试运行/正式运行…），文案与列表页同口径。 */}
        <Badge tone={statusTone} className="shrink-0">
          {statusLabel}
        </Badge>
        {canEditBasic ? (
          <Button
            variant="secondary"
            size="icon"
            // artboard-047 (Group 1312321303):名称右侧编辑按钮为独立白底描边规格
            // 32×32、描边 #E4E4E4(=--border)、圆角 10、阴影 0 1px 2px rgba(0,0,0,0.03)。
            // 图标为「方框+笔」编辑形(SquarePen,16×16 框内 13.3 矢量)而非纯铅笔,fill #525252(=--content-strong)。
            className="rounded-[10px] bg-card text-content-strong shadow-[0_1px_2px_0_rgba(0,0,0,0.03)] transition-none hover:bg-card"
            aria-label="编辑 Bot 基础信息"
            leftIcon={<SquarePen className="size-4" />}
            onClick={() => setBasicInfoOpen(true)}
          />
        ) : null}
      </div>
      {!debugOpen ? <Button
        variant="outline"
        size="sm"
        className="hidden gap-2 lg:inline-flex"
        aria-pressed={debugOpen}
        onClick={onOpenDebug}
        leftIcon={<SlidersHorizontal className="size-4" />}
      >
        调试对话
      </Button> : null}
      <BotBasicInfoDialog
        bot={bot}
        editable={canEditBasic}
        open={basicInfoOpen}
        saving={saving}
        onOpenChange={setBasicInfoOpen}
        onSave={onSaveBasic}
        onAvatarSaved={onReload}
      />
    </header>
  );
}
