import { getCapabilities } from '@/capabilities';
import { recoveryOriginalSessionPath } from '@/domain/recovery/originalSession';
import type { RecoveryListItem } from '@/domain/recovery/types';
import { ArrowUpRight } from 'lucide-react';
import { Hint } from '../shared';

export function RecoveryBotCell({ item }: { item: Pick<RecoveryListItem, 'botName' | 'botId' | 'entityId' | 'env'> }) {
  const name = item.botName?.trim();
  return (
    <>
      <Hint content={name || item.botId}>
        <strong className="block break-all text-sm font-medium">{name || item.botId}</strong>
      </Hint>
      {name && <div className="break-all font-mono text-xs text-muted-foreground">{item.botId}</div>}
      <div className="text-xs text-muted-foreground">
        {item.entityId} · {item.env}
      </div>
    </>
  );
}

export function OriginalSessionLink({
  botId,
  ownerId,
  sessionKey,
  env,
}: {
  botId: string;
  ownerId: string;
  sessionKey: string;
  env: string;
}) {
  const path = recoveryOriginalSessionPath({ botId, ownerId, sessionKey });
  if (!path) return null;
  const origin = env === 'pre' || env === 'prod'
    ? getCapabilities().getSessionRecoveryConversationOrigin?.(env).value
    : undefined;
  const href = origin ? new URL(path, origin).href : path;
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      className="inline-flex items-center gap-1 whitespace-nowrap text-xs text-primary hover:underline"
      onClick={(event) => event.stopPropagation()}
      onKeyDown={(event) => event.stopPropagation()}
    >
      查看原会话 <ArrowUpRight size={12} aria-hidden />
    </a>
  );
}
