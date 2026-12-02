import { Avatar } from '@/components/ui/Avatar';
import { BotDisplayAvatar } from '@/components/Workspace/BotDisplayAvatar';
import { formatInteractionTime } from './todoInteractionModel';

interface TodoInteractionActorHeaderProps {
  actor: 'human' | 'bot';
  createdAt: string;
  actorId?: string;
  actorName?: string;
  botId: string;
  botName: string;
}

export function TodoInteractionActorHeader({
  actor,
  createdAt,
  actorId,
  actorName,
  botId,
  botName,
}: TodoInteractionActorHeaderProps) {
  const isBot = actor === 'bot';
  const displayName = isBot
    ? actorName?.trim() || botName?.trim() || botId || 'Bot'
    : actorName?.trim() || actorId || '未知用户';
  return (
    <div className="flex items-center gap-3">
      {isBot ? (
        <BotDisplayAvatar botId={botId} name={displayName} size={40} />
      ) : (
        <Avatar name={displayName} size={40} />
      )}
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <span className="truncate text-sm font-semibold text-foreground">{displayName}</span>
        {isBot ? <span className="rounded-md bg-muted px-2 py-0.5 text-xs text-muted-foreground">Bot</span> : null}
        <time className="text-sm tabular-nums text-muted-foreground">{formatInteractionTime(createdAt)}</time>
      </div>
    </div>
  );
}
