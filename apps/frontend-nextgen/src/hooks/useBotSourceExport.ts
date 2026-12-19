/**
 * The exported document shown for a roster entry sourced from something outside
 * the roster: a Bot or an expert.
 *
 * Such an entry carries no `config_manifest` of its own until submit, so the
 * 能力配置 panel must show what the run will actually execute. The picker
 * already fetched it at selection and the entry carries it in; only an entry
 * without it falls back to a fetch here, so the two never race.
 *
 * One hook for both sources rather than two copies: they differ only in where
 * the document comes from, and a second copy would drift the first time one of
 * them learned something about failure states.
 */
import { useEffect, useState } from 'react';

import { exportBotManifest } from '@/services/agentswarm/service';
import { exportExpertManifest } from '@/services/expertMarketService';

export interface SourceDocument {
  document: string;
  warnings: string[];
}

export interface UseSourceExportResult {
  /** The document to render, once known. */
  preview: SourceDocument | null;
  error: string | null;
}

function useSourceExport({
  address,
  embedded,
  fetch,
  enabled,
}: {
  address: string;
  embedded: SourceDocument | null;
  fetch: () => Promise<SourceDocument>;
  enabled: boolean;
}): UseSourceExportResult {
  const [preview, setPreview] = useState<SourceDocument | null>(null);
  const [error, setError] = useState<string | null>(null);
  const embeddedDocument = embedded?.document ?? '';

  useEffect(() => {
    if (!address || !enabled || embeddedDocument !== '') {
      setPreview(null);
      setError(null);
      return;
    }
    let cancelled = false;
    fetch()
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
    // `fetch` is re-created each render by design; the address and the embedded
    // document are what actually decide whether a read is needed.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [address, enabled, embeddedDocument]);

  return { preview, error };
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
  embedded: SourceDocument | null;
}): UseSourceExportResult {
  return useSourceExport({
    address: sourceBotId,
    embedded,
    fetch: () => exportBotManifest(tenant, sourceBotId),
    enabled: Boolean(tenant),
  });
}

export function useExpertSourceExport({
  sourceExpertId,
  embedded,
}: {
  /** The expert this entry points at; empty for other origins. */
  sourceExpertId: string;
  /** The document the entry arrived with, when the picker fetched it. */
  embedded: SourceDocument | null;
}): UseSourceExportResult {
  return useSourceExport({
    address: sourceExpertId,
    embedded,
    // No tenant argument: like every expert read, the catalogue is resolved
    // from the request's authenticated scope rather than a caller-named one.
    // Through the service, not the controller: Component -> Hook -> Service ->
    // API Controller is the layering the guardrails enforce.
    fetch: () => exportExpertManifest(sourceExpertId),
    enabled: true,
  });
}
