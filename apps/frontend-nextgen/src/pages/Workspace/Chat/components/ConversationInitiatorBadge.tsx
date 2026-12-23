import { Avatar, Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui';
import type { SessionInitiator } from '@/domain/conversation/sessionInitiator';
import { UserRound } from 'lucide-react';

export function ConversationInitiatorBadge({
  initiator,
  callerMode = false,
}: {
  initiator?: SessionInitiator;
  /** Caller 模式下后端只返回当前用户发起的会话；无发起人证据时显示「身份未知」。 */
  callerMode?: boolean;
}) {
  const knownName = initiator?.displayName || initiator?.userId;
  const name = knownName ?? (callerMode ? '身份未知' : '用户');
  const tooltip = knownName
    ? `发起人：${name}${initiator?.displayName ? `（${initiator.userId}）` : ''}`
    : callerMode
      ? 'Caller 模式下无法识别该会话的发起人身份'
      : `发起人：${name}`;
  return (
    <TooltipProvider>
      <Tooltip>
        <TooltipTrigger asChild>
          <span
            aria-label={`发起人：${name}`}
            className="inline-flex max-w-24 shrink-0 items-center gap-1 rounded bg-muted px-1 py-0.5 text-[11px] text-muted-foreground"
          >
            {initiator?.avatarUrl ? (
              <Avatar key={initiator.avatarUrl} name={name} src={initiator.avatarUrl} size={14} />
            ) : (
              <UserRound aria-hidden="true" className="size-3 shrink-0" />
            )}
            <span className="truncate">{name}</span>
          </span>
        </TooltipTrigger>
        <TooltipContent>{tooltip}</TooltipContent>
      </Tooltip>
    </TooltipProvider>
  );
}
