import { useVisibleInterval } from '@/hooks/useVisibleInterval';
import { draftRuntimeState } from '@/services/botWorkshop/draftRuntimeState';
import { botWorkshopService, type BotDomain } from '@/services/botWorkshop';
import { getCapabilities } from '@/capabilities';
import { history } from '@umijs/max';
import { markRequestReady } from '@/tracking/perf';
import { useCallback, useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';

export function useBotWorkshopDetail(
  id: string | null,
  editable: boolean,
  enabled = true,
  ownerId?: string,
  currentUserId?: string,
) {
  const [bot, setBot] = useState<BotDomain>();
  const [loading, setLoading] = useState(Boolean(id));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string>();
  const requestSequence = useRef(0);
  const load = useCallback(async (silent = false) => {
    if (!id || !enabled) return;
    const sequence = ++requestSequence.current;
    if (!silent) setLoading(true);
    setError(undefined);
    try {
      const next = await botWorkshopService.detail(id, ownerId, currentUserId);
      if (sequence === requestSequence.current) setBot(next);
    } catch (reason) {
      if (!silent && sequence === requestSequence.current) setError(reason instanceof Error ? reason.message : 'Bot 详情加载失败');
    } finally {
      if (sequence === requestSequence.current) setLoading(false);
      markRequestReady('workshop/bot-detail'); // 成败均回执：page_ready 终态可观测
    }
  }, [currentUserId, enabled, id, ownerId]);
  useEffect(() => {
    void load();
    return () => { requestSequence.current += 1; };
  }, [load]);
  useVisibleInterval(() => { void load(true); }, 5_000, Boolean(bot && draftRuntimeState(bot) === 'deploying'));
  const save = useCallback(
    async (values: { name: string; description: string }) => {
      if (!id || !editable) return;
      setSaving(true);
      // save_persisted 口径（语雀"服务 Bot 生命周期推进"前端可测段）：接口 200 不立判
      // success，后台只读重读比对关键字段，比对通过才终态成功；校验链自身故障 fail-open
      // （业务照常），打点如实记 failed。全程后台进行，不打扰业务 Toast 与用户操作。
      const perf = getCapabilities().perfTelemetry;
      const perfOp = perf.actionStart('save_bot_config', { dims: { bot_id: id } });
      try {
        const updated = await botWorkshopService.update(id, values);
        // 基础信息写回不含空间/锁/权限投影，保留已加载的协作上下文。
        setBot((current) => current ? { ...current, name: updated.name, description: updated.description } : updated);
        toast.success('Bot 基础信息已保存');
        if (perfOp) {
          void (async () => {
            try {
              const reread = await botWorkshopService.detail(id, ownerId, currentUserId);
              // undefined（数据不可得/权限态）视同校验不通过——落库生效与否未知，failed(persist)。
              if (reread?.name === updated.name && reread?.description === updated.description) {
                perf.actionEnd(perfOp, 'success');
              } else {
                perf.actionEnd(perfOp, 'failed', 'persist');
              }
            } catch {
              perf.actionEnd(perfOp, 'failed', 'persist');
            }
          })();
        }
      } catch (reason) {
        if (perfOp) perf.actionEnd(perfOp, 'failed', 'request');
        toast.error(reason instanceof Error ? reason.message : '保存失败');
        throw reason;
      } finally {
        setSaving(false);
      }
    },
    [currentUserId, editable, id, ownerId],
  );
  return { bot, loading, saving, error, retry: () => load(), save, back: () => history.push('/bot-workshop') };
}
