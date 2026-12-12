/**
 * Fetches each ticked Bot's export the moment it is ticked.
 *
 * The add dialog closes before the agent card is on screen, so an export read
 * there would arrive after the panel that needs it is gone. Fetching at
 * selection keeps the document in the entry the roster receives, and the card
 * then renders what was already fetched instead of racing its own request.
 *
 * A Bot is fetched once per open modal: unticking and reticking keeps the
 * result, because the export depends on the Bot, not on the selection order.
 */
import { useCallback, useState } from 'react';

import { exportBotManifest } from '@/services/agentswarm/service';
import type { BotExportMap } from '@/domain/agentswarm/botExport';

export interface UseBotExportsResult {
  exports: BotExportMap;
  /** Starts the export for `botId` unless one was already requested. */
  requestExport: (botId: string) => void;
}

export function useBotExports(tenant: string | undefined): UseBotExportsResult {
  const [exports, setExports] = useState<BotExportMap>({});

  const requestExport = useCallback(
    (botId: string) => {
      setExports((current) =>
        current[botId] ? current : { ...current, [botId]: { status: 'loading' } },
      );
      exportBotManifest(tenant || 'teamclaw', botId)
        .then((data) =>
          setExports((current) => ({ ...current, [botId]: { status: 'ok', data } })),
        )
        .catch((error: unknown) =>
          setExports((current) => ({
            ...current,
            [botId]: {
              status: 'error',
              message: error instanceof Error ? error.message : String(error),
            },
          })),
        );
    },
    [tenant],
  );

  return { exports, requestExport };
}