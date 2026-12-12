import { Badge } from '@/components/ui/Badge';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/Tooltip';
import type { RecoveryBotOption } from '@/domain/recovery/types';
import { Users } from 'lucide-react';

/** One identity presentation for the filter and settings; badges never grant permissions. */
export function RecoveryBotIdentity({ bot, insideButton = false }: { bot: RecoveryBotOption; insideButton?: boolean }) {
  const engine = bot.activeEngine?.toLowerCase();
  const engineLabel = engine === 'openclaw' ? 'OpenClaw' : engine === 'teclaw' ? 'TE' : bot.activeEngine;
  const typeLabel =
    bot.botType === 'personal'
      ? '非服务化 Bot'
      : bot.botType === 'service'
      ? '服务 Bot'
      : bot.botType === 'desktop'
      ? '桌面 Bot'
      : bot.botType;
  const typeTone =
    bot.botType === 'personal'
      ? 'primary'
      : bot.botType === 'service'
      ? 'warning'
      : bot.botType === 'desktop'
      ? 'success'
      : 'neutral';
  return (
    <>
      <span className="flex flex-wrap items-center gap-2">
        <span className="min-w-0 break-words text-sm font-medium">{bot.botName}</span>
        {typeLabel && (
          <Badge tone={typeTone} className="shrink-0 rounded text-xs font-normal">
            {typeLabel}
          </Badge>
        )}
        {bot.isCollaborator === true && (
          <TooltipProvider>
            <Tooltip>
              <TooltipTrigger asChild>
                <span
                  className="inline-flex"
                  tabIndex={insideButton ? undefined : 0}
                  aria-label={insideButton ? undefined : '协作：通过 Bot 协作授权可查看'}
                >
                  <Badge tone="purple" className="shrink-0 gap-1 rounded text-xs font-normal">
                    <Users size={12} aria-hidden />
                    协作
                  </Badge>
                  {insideButton && <span className="sr-only">通过 Bot 协作授权可查看</span>}
                </span>
              </TooltipTrigger>
              <TooltipContent>通过 Bot 协作授权可查看</TooltipContent>
            </Tooltip>
          </TooltipProvider>
        )}
      </span>
      <span className="mt-1 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
        <span className="break-all">Bot ID：{bot.botId}</span>
        <span>Owner 工号：{bot.ownerVerified === true ? bot.ownerId : '—'}</span>
      </span>
      <span className="mt-1 block text-xs text-muted-foreground">
        {[engineLabel, bot.env].filter(Boolean).join(' · ')}
      </span>
    </>
  );
}
