import { botEditorService } from '@/services/botWorkshop/botEditorService';
import type { PublishProgress } from '@/domain/botEditor';
import { useCallback, useEffect, useRef, useState } from 'react';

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
 * 受限轮询（service-bot-retry-failed-devices）：仅当 `polling.active` 显式置真才启用——
 * 设备级重试受理后的「重试中」窗口期间由弹窗打开，常规打开/手动刷新行为不变（全局
 * 自动轮询维持禁用）。轮询串行（上一轮回包后才排下一轮），页面隐藏时 5 倍间隔退避；
 * 读取失败只记录 error、不中止轮询（只读退避，不绑定任何写请求）。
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
  polling?: { active?: boolean; intervalMs?: number },
  refreshToken = 0,
) {
  const [progress, setProgress] = useState<PublishProgress | undefined>(undefined);
  const [loading, setLoading] = useState(Boolean(enabled && botId && publicationId));
  const [error, setError] = useState('');
  const [revision, setRevision] = useState(0);
  // 迟到响应防护（last-wins）：目标发布单切换/组件卸载后到达的旧回包不落 state。
  const epoch = useRef(0);

  const poll = useCallback(async () => {
    const id = ++epoch.current;
    try {
      const data = await botEditorService.getPublishProgress(botId!, publicationId!, ownerId, {
        suppressErrorNotification: true,
      });
      if (id !== epoch.current) return;
      setProgress(data);
      setError('');
    } catch (e) {
      if (id !== epoch.current) return;
      setError(isPublishCreatingConflict(e) ? PUBLISH_CREATING_HINT : e instanceof Error ? e.message : '发布进度查询失败');
    } finally {
      if (id === epoch.current) setLoading(false);
    }
  }, [botId, publicationId, ownerId]);

  useEffect(() => {
    if (!enabled || !botId || !publicationId) {
      ++epoch.current;
      setProgress(undefined);
      setLoading(false);
      setError('');
      return;
    }
    setLoading(true);
    void poll();
  }, [enabled, botId, publicationId, poll, revision, refreshToken]);

  // 受限轮询循环：串行排程（回包→下一轮），active 翻假/依赖变更即取消，卸载随 effect 清理。
  const pollingActive = Boolean(polling?.active);
  const pollingIntervalMs = polling?.intervalMs;
  useEffect(() => {
    if (!enabled || !botId || !publicationId || !pollingActive) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const interval = pollingIntervalMs ?? 3_000;
    const schedule = () => {
      if (cancelled) return;
      timer = setTimeout(async () => {
        if (cancelled) return;
        await poll();
        schedule();
      }, document.hidden ? interval * 5 : interval);
    };
    // 受理后立即读一次（interaction.md §5），随后按节奏串行轮询。
    void poll();
    schedule();
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [enabled, botId, publicationId, poll, pollingActive, pollingIntervalMs]);

  return { progress, loading, error, retry: () => setRevision((n) => n + 1) };
}
