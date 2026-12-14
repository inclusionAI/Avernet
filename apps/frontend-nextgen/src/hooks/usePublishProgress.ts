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

/** 手动模式下一批完成的观察间隔；自动模式仍保持 fetch-once。 */
const MANUAL_POLL_INTERVAL_MS = 3000;
const TERMINAL_PROGRESS_STATUSES = new Set(['SUCCESS', 'FAILED', 'REJECTED', 'REVOKED']);

/**
 * Read-only BaaS batched publish progress reader for one publication. Fetches
 * once per enable/revision. Manual-mode online publishes additionally poll while
 * the workflow is non-terminal so the next APPROVING gate (or the terminal
 * result) surfaces without a manual refresh; auto mode keeps fetch-once. Pass
 * `enabled=false` to skip fetching.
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
  }, [botId, publicationId, ownerId, enabled, revision]);

  // 手动模式：批次门即使无人点击也会在 approve 后继续推进，轮询必须自己把
  // 下一批 APPROVING / 终态带回来；自动模式保持原有 fetch-once 语义。
  const manualMode = progress?.publish_mode === 'manual';
  const currentStatus = String(progress?.status ?? '');
  const shouldPoll =
    Boolean(enabled && botId && publicationId) &&
    manualMode &&
    currentStatus !== '' &&
    !TERMINAL_PROGRESS_STATUSES.has(currentStatus);
  useEffect(() => {
    if (!shouldPoll) return;
    const timer = setTimeout(() => setRevision((n) => n + 1), MANUAL_POLL_INTERVAL_MS);
    return () => clearTimeout(timer);
  }, [shouldPoll, progress, error, revision]);

  return { progress, loading, error, retry: () => setRevision((n) => n + 1) };
}
