import type { ServicePublication } from '@/domain/botEditor';
import { botEditorService } from '@/services/botWorkshop/botEditorService';
import { useCallback, useEffect, useState } from 'react';
import { toast } from 'sonner';

/**
 * 判断发布记录是否仍处在部署进行中（需要轮询跟进）。
 * 终态失败记录的 status 会被后端留在 'deploying' 形态（display_state=service_deploying +
 * internal_status=failed），只看 status 会把「查看失败详情」抽屉拖进无意义的 5s 轮询，
 * 因此失败信号（internal_status / deployment.status 任一为 failed）一律视为终态。
 */
const isDeploying = (item: ServicePublication) =>
  item.internalStatus !== 'failed' &&
  item.deployment?.status !== 'failed' &&
  (item.status === 'deploying' || item.deployment?.status === 'running');

export function useServicePublications(botId?: string, ownerId?: string) {
  const [items, setItems] = useState<ServicePublication[]>([]);
  const [loading, setLoading] = useState(Boolean(botId));
  const load = useCallback(async () => {
    if (!botId) {
      setItems([]);
      setLoading(false);
      return;
    }
    setLoading(true);
    try {
      setItems(await botEditorService.listLifecycle(botId, ownerId));
    } catch (error) {
      toast.error(error instanceof Error ? error.message : '发布状态加载失败');
    } finally {
      setLoading(false);
    }
  }, [botId, ownerId]);
  useEffect(() => {
    void load();
  }, [load]);
  useEffect(() => {
    if (!botId || !items.some(isDeploying)) return;
    const timer = window.setInterval(() => void load(), 5000);
    return () => window.clearInterval(timer);
  }, [botId, items, load]);
  const act = useCallback(
    async (work: () => Promise<unknown>, message: string) => {
      try {
        await work();
        toast.success(message);
        await load();
      } catch (error) {
        toast.error(error instanceof Error ? error.message : '发布操作失败');
        throw error;
      }
    },
    [load],
  );
  return {
    items,
    loading,
    reload: load,
    advance: (stage: 'prestable' | 'online') =>
      act(
        () => botEditorService.advanceLifecycle(botId!, stage, ownerId),
        stage === 'prestable' ? '试运行请求已提交' : '正式运行请求已提交',
      ),
    restart: (stage: 'prestable' | 'online') =>
      act(() => botEditorService.restartLifecycle(botId!, stage, ownerId), '重启发布已提交'),
    cancel: () => act(() => botEditorService.cancelStaging(botId!, ownerId), '已取消试运行'),
    offline: () => act(() => botEditorService.offlineLifecycle(botId!, ownerId), '下线请求已提交'),
    retry: () => act(() => botEditorService.retryLifecycle(botId!, ownerId), '重试请求已提交'),
    resetToDraft: (version: number, entityId?: string) =>
      act(() => botEditorService.resetToDraft(botId!, version, entityId), '已退回草稿，可继续编辑并重新发布'),
    upgrade: (publicationId: number) =>
      act(() => botEditorService.upgradeLifecycle(botId!, publicationId, ownerId), '升级草稿已创建'),
    deleteDraft: () => act(() => botEditorService.deleteLifecycleDraft(botId!, ownerId), '服务 Bot 草稿已删除'),
  };
}
