import { botEditorService } from '@/services/botWorkshop/botEditorService';
import type { PublishProgress } from '@/domain/botEditor';
import { useEffect, useState } from 'react';

/**
 * Read-only BaaS batched publish progress reader for one publication. Fetches
 * once per enable/revision; poll is currently disabled to avoid stale display
 * during the publish finalization window — use `retry` (the refresh button) to
 * re-pull. Pass `enabled=false` to skip fetching.
 *
 * All failures (including transient 409 "Publication/Container is not in a
 * valid state" while mid-deploy) are shown in-place inside the modal as red
 * text, but never trigger the global toast — the request is sent with
 * suppressErrorNotification so the caller decides how to present it.
 */
export function usePublishProgress(
  botId: string | undefined,
  publicationId: number | undefined,
  ownerId: string | undefined,
  enabled: boolean,
) {
  const [progress, setProgress] = useState<PublishProgress | undefined>(undefined);
  const [loading, setLoading] = useState(Boolean(enabled && botId && publicationId));
  const [error, setError] = useState('');
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    if (!enabled || !botId || !publicationId) {
      setProgress(undefined);
      setLoading(false);
      setError('');
      return;
    }
    let active = true;
    const poll = async () => {
      try {
        const data = await botEditorService.getPublishProgress(botId, publicationId, ownerId, {
          suppressErrorNotification: true,
        });
        if (!active) return;
        setProgress(data);
        setError('');
      } catch (e) {
        if (!active) return;
        // Show the failure inside the modal (red text) but never fire the global
        // toast — the request is sent with suppressErrorNotification, and transient
        // 409 "Publication/Container is not in a valid state" (mid-deploy, no BaaS
        // workflow yet) is reported in-place rather than as a separate toast.
        setError(e instanceof Error ? e.message : '发布进度查询失败');
      } finally {
        if (active) setLoading(false);
      }
    };
    setLoading(true);
    void poll();
    return () => {
      active = false;
    };
  }, [botId, publicationId, ownerId, enabled, revision]);

  return { progress, loading, error, retry: () => setRevision((n) => n + 1) };
}

