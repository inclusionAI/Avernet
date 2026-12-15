import { botEditorService } from '@/services/botWorkshop/botEditorService';
import type { PublishProgress } from '@/domain/botEditor';
import { useEffect, useState } from 'react';

/** 发布单创建中的时序提示:release runner 还没把 BaaS 工作流写入 ext,后端返 409。 */
const PUBLISH_CREATING_HINT = '发布单创建中，请稍后重试';

/** 发布单创建时序窗口:发布单已建但 release runner 尚未写入 BaaS 工作流引用。
 *  按 HTTP status 或信封 code 识别 409(duck typing,不跨层 import controller)。 */
function isPublishCreatingConflict(e: unknown): boolean {
  if (typeof e !== 'object' || e === null) return false;
  const err = e as { status?: number; data?: { code?: number } };
  if (err.status === 409) return true;
  return err.data?.code === 409000;
}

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
  refreshToken = 0,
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
        setError(isPublishCreatingConflict(e) ? PUBLISH_CREATING_HINT : e instanceof Error ? e.message : '发布进度查询失败');
      } finally {
        if (active) setLoading(false);
      }
    };
    setLoading(true);
    void poll();
    return () => {
      active = false;
    };
  }, [botId, publicationId, ownerId, enabled, revision, refreshToken]);

  return { progress, loading, error, retry: () => setRevision((n) => n + 1) };
}
