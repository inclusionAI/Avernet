/**
 * Fetches each ticked expert's export the moment it is ticked.
 *
 * The same shape as `useBotExports`, for the same reason: the add dialog closes
 * before the agent card is on screen, so an export read there would arrive after
 * the panel that needs it is gone. Fetching at selection keeps the document in
 * the entry the roster receives.
 *
 * An expert export is keyed by `expert_id` alone — the catalogue is scoped by
 * tenant, not by person, so there is no owner to pair it with.
 */
import { useCallback, useState } from 'react';

import type { BotExportMap } from '@/domain/agentswarm/botExport';
import { exportExpertManifest } from '@/services/expertMarketService';

export interface UseExpertExportsResult {
  exports: BotExportMap;
  /** Starts the export for `expertId` unless one was already requested. */
  requestExport: (expertId: string) => void;
}

export function useExpertExports(): UseExpertExportsResult {
  const [exports, setExports] = useState<BotExportMap>({});

  const requestExport = useCallback((expertId: string) => {
    setExports((current) =>
      current[expertId] ? current : { ...current, [expertId]: { status: 'loading' } },
    );
    // Through the service, not the controller: Component -> Hook -> Service ->
    // API Controller is the layering the guardrails enforce.
    exportExpertManifest(expertId)
      .then((data) =>
        setExports((current) => ({
          ...current,
          [expertId]: { status: 'ok', data },
        })),
      )
      .catch((error: unknown) =>
        setExports((current) => ({
          ...current,
          [expertId]: {
            status: 'error',
            message: error instanceof Error ? error.message : String(error),
          },
        })),
      );
  }, []);

  return { exports, requestExport };
}