/**
 * The exported document shown for a bot-sourced roster entry.
 *
 * A bot entry carries no `config_manifest` of its own until submit, so the
 * 能力配置 panel must show what the run will actually execute. The picker
 * already fetched it at selection and the entry carries it in; only an entry
 * without it falls back to a fetch here, so the two never race.
 */
import { useEffect, useState } from 'react';

import { exportBotManifest } from '@/services/agentswarm/service';

export interface BotSourceDocument {
  document: string;
  warnings: string[];
}

export interface UseBotSourceExportResult {
  /** The document to render, once known. */
  preview: BotSourceDocument | null;
  error: string | null;
}

export function useBotSourceExport({
  sourceBotId,
  tenant,
  embedded,
}: {
  /** The Bot this entry points at; empty for other origins. */
  sourceBotId: string;
  tenant: string;
  /** The document the entry arrived with, when the picker fetched it. */
  embedded: BotSourceDocument | null;
}): UseBotSourceExportResult {
  const [preview, setPreview] = useState<BotSourceDocument | null>(null);
  const [error, setError] = useState<string | null>(null);
  const embeddedDocument = embedded?.document ?? '';

  useEffect(() => {
    if (!sourceBotId || !tenant || embeddedDocument !== '') {
      setPreview(null);
      setError(null);
      return;
    }
    let cancelled = false;
    exportBotManifest(tenant, sourceBotId)
      .then((result) => {
        if (cancelled) return;
        setPreview(result);
        setError(null);
      })
      .catch((failure: unknown) => {
        if (cancelled) return;
        setPreview(null);
        setError(failure instanceof Error ? failure.message : String(failure));
      });
    return () => {
      cancelled = true;
    };
  }, [sourceBotId, tenant, embeddedDocument]);

  return { preview, error };
}