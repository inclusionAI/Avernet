/**
 * Space Bots offered as roster agents.
 *
 * A space Bot is one of the caller's own Bots assigned to a business space —
 * the same `/openapi/v1/bots` listing the workspace uses, filtered to rows that
 * carry a team space. It is not a separate catalogue: the caller still owns the
 * Bot, which is what lets the export read it at submit.
 *
 * The list is distinct from "我的 Agent 库": a definition is a saved agent
 * template, a space Bot is a running Bot whose configuration is exported when
 * the run is submitted. Picking one therefore produces a `bot`-sourced roster
 * entry, not an `agent_refs` one.
 */
import { useCallback, useEffect, useState } from 'react';

import type { ChatBotView } from '@/services/workspace/botSessionService';
import { botSessionService } from '@/services/workspace/botSessionService';

export interface UseSpaceBotsResult {
  bots: ChatBotView[];
  loading: boolean;
  error: string | null;
  reload: () => void;
}

/**
 * A Bot is offered when it sits in a business space and could actually be
 * exported: the export surface supports `openclaw` and refuses a Bot whose
 * lifecycle has no settled configuration, so an entry that would fail at submit
 * is not offered as if it were fine.
 */
export function isSelectableSpaceBot(bot: ChatBotView): boolean {
  // Space is not a filter: this source lists every Bot the caller owns, personal
  // and team alike. The tab is named 我的 Bot, and a personal Bot is still the
  // caller's — hiding it made the list empty for an account whose only Bot sits
  // in its personal space.
  //
  // What remains is whether the Bot could actually be exported, because a pick
  // that fails at submit is worse than one never offered.
  const hasId = Boolean((bot.realBotId || bot.botId || '').trim());
  const engineSupported = !bot.engine || bot.engine === 'openclaw';
  const statusOk = !bot.status || bot.status === 'ACTIVE';
  return hasId && engineSupported && statusOk;
}

export function useSpaceBots(
  userId: string | null,
  enabled: boolean,
): UseSpaceBotsResult {
  const [bots, setBots] = useState<ChatBotView[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [nonce, setNonce] = useState(0);

  const reload = useCallback(() => setNonce((current) => current + 1), []);

  useEffect(() => {
    if (!userId || !enabled) {
      setBots([]);
      setError(null);
      return;
    }
    let cancelled = false;
    setLoading(true);
    setError(null);
    void botSessionService
      .listOwnedBots(userId)
      .then((result) => {
        if (cancelled) return;
        if (result.ok) {
          setBots(result.data);
        } else {
          setBots([]);
          setError(result.error.friendlyMessage);
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [userId, enabled, nonce]);

  return { bots, loading, error, reload };
}