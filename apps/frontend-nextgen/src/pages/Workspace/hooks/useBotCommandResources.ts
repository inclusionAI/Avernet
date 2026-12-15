import { listActiveFlatResources } from '@/services/workspace/botCapabilitySetService';
import { useMemo } from 'react';

type Resources = Awaited<ReturnType<typeof listActiveFlatResources>>;

/** One lazy request and one short-lived snapshot shared by /mcp and /cli. */
export function useBotCommandResources(botId: string | undefined, ownerId: string | undefined, scope: string) {
  return useMemo(() => {
    let pending: Promise<Resources> | undefined;
    let cached: { data: Resources; expires: number } | undefined;
    return async (kind: 'mcp' | 'cli') => {
      if (!botId || !scope) return [];
      if (cached && cached.expires > Date.now()) return cached.data[kind];
      pending ??= listActiveFlatResources(botId, ownerId).then((data) => {
        cached = { data, expires: Date.now() + 60_000 };
        return data;
      }).finally(() => { pending = undefined; });
      return (await pending)[kind];
    };
  }, [botId, ownerId, scope]);
}
