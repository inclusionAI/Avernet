import { draftRuntimeState } from '@/services/botWorkshop/draftRuntimeState';
import { botWorkshopService } from '@/services/botWorkshop';
import { applyRestartOutcome } from '@/services/botWorkshop/botRestartTracking';
import type { ServicePublication, ServicePublicationAction } from '@/domain/botEditor';
import { serviceBotStageLabel, type BotDomain } from '@/domain/botWorkshop';
import { botEditorService } from '@/services/botWorkshop/botEditorService';
import { serviceBotEvalService } from '@/services/botWorkshop/serviceBotEvalService';
import { Points } from '@/tracking/points';
import { Tracert } from '@/utils/tracert';
import { useCallback, useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';

// restart_publish 已迁入「查看发布单」弹窗（PublishProgressModal，回滚按钮前面），
// 不再在发布单 per-record 下拉渲染；此处将其排除出菜单动作集。
export type PublicationMenuAction = Exclude<ServicePublicationAction, 'restart_publish' | 'delete'>;
export const publicationActionLabel: Record<PublicationMenuAction, string> = {
  publish_staging: '提交试运行',
  publish_online: '提交正式运行',
  cancel_staging: '取消试运行',
  offline: '下线',
  retry: '重试',
  upgrade: '创建升级草稿',
  reset_to_draft: '退回草稿',
};
export type PublicationMenuRunResult = 'success' | 'blocked' | 'failed';

export const publicationStatusLabel: Record<ServicePublication['status'], string> = {
  draft: '草稿',
  deploying: '部署中',
  prestable: serviceBotStageLabel.verify,
  staging: serviceBotStageLabel.verify,
  running: serviceBotStageLabel.online,
  offline: '已下线',
};
export function isPublicationMenuAction(action: ServicePublicationAction): action is PublicationMenuAction {
  return action !== 'restart_publish' && action !== 'delete';
}

/** 库存行对应唯一发布记录；缺少标识时不借用其他版本的操作。 */
function rowPublication(bot: BotDomain, items: ServicePublication[]) {
  if (bot.cardId) {
    return items.find(
      (item) =>
        item.cardId === bot.cardId && (bot.publicationVersion === undefined || item.version === bot.publicationVersion),
    );
  }
  if (bot.publicationVersion === undefined) return undefined;
  const matching = items.filter((item) => item.version === bot.publicationVersion);
  return matching.length === 1 ? matching[0] : undefined;
}

/** 仅打开菜单时获取生命周期；确认前再次核对可用操作，避免使用过期状态。 */
export function useBotPublicationMenu(
  bot: BotDomain,
  open: boolean,
  onChanged?: () => Promise<void>,
) {
  const [items, setItems] = useState<ServicePublication[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const [pending, setPending] = useState(false);
  const request = useRef(0);
  const submitting = useRef(false);
  const reload = useCallback(async () => {
    const id = ++request.current;
    setLoading(true);
    setError(false);
    try {
      const next = await botEditorService.listLifecycle(bot.id, bot.ownerId);
      if (id === request.current) {
        const current = rowPublication(bot, next);
        const runtime = draftRuntimeState(bot);
        setItems(current ? [{ ...current, availableActions: current.availableActions.flatMap((action) =>
          action === 'publish_staging' && runtime ? (runtime === 'failed' && bot.actions.includes('restart') ? ['retry' as const] : []) : [action],
        ) }] : []);
      }
    } catch {
      if (id === request.current) {
        setItems([]);
        setError(true);
      }
    } finally {
      if (id === request.current) setLoading(false);
    }
  }, [bot.id, bot.ownerId, bot.cardId, bot.publicationVersion, bot.rawStatus, bot.rawPublishStatus, bot.rawDisplayState, bot.actions, bot.serviceMode]);
  useEffect(() => {
    if (open) void reload();
    else {
      setLoading(true);
      setItems([]);
    }
    return () => {
      ++request.current;
    };
  }, [open, reload]);
  const run = async (
    action: PublicationMenuAction,
    item: ServicePublication,
  ): Promise<PublicationMenuRunResult> => {
    if (submitting.current) return 'failed';
    submitting.current = true;
    setPending(true);
    try {
      if (bot.lock?.status === 'other') throw new Error('该 Bot 正被他人编辑，暂时无法执行此操作。');
      const latest = await botEditorService.listLifecycle(bot.id, bot.ownerId);
      const current = rowPublication(bot, latest);
      const draftRetry = action === 'retry' && current?.internalStatus?.toUpperCase() === 'DRAFT' && draftRuntimeState(bot) === 'failed';
      if (current?.internalStatus?.toUpperCase() === 'DRAFT' && (action === 'publish_staging' || draftRetry)) {
        const fresh = await botWorkshopService.detail(bot.id, bot.ownerId);
        if (!fresh) throw new Error('无法确认草稿容器状态，请刷新后重试。');
        if (draftRuntimeState(fresh) || draftRetry) {
          if (!draftRetry || draftRuntimeState(fresh) !== 'failed' || !fresh.actions.includes('restart')) {
            throw new Error('草稿容器尚未就绪，请等待部署完成或重试容器后再提交试运行。');
          }
        }
      }
      // reset_to_draft 已进入 available_actions 枚举且由后端版本最新性守卫下发
      // （OpenSpec add-reset-draft-newer-version-guard）：旧失败版本卡不再下发
      // 该动作，可见性与提交校验同源，与其他动作共用同一 freshness 检查。
      if (current?.publicationId !== item.publicationId || !(current.availableActions.includes(action) || (draftRetry && current.availableActions.includes('publish_staging')))) {
        throw new Error('发布状态已更新，请重新打开状态菜单后操作。');
      }
      if (action === 'publish_staging') {
        const gate = await serviceBotEvalService.precheck(bot.id, String(item.version), bot.ownerId);
        if (!gate.allowed) return 'blocked';
        Tracert.click(Points.botWorkshop.publishPre, { bot_id: bot.id });
      }
      if (action === 'publish_online') Tracert.click(Points.botWorkshop.publishOnline, { bot_id: bot.id });
      switch (action) {
        case 'publish_staging':
          await botEditorService.advanceLifecycle(bot.id, 'prestable', bot.ownerId);
          break;
        case 'publish_online':
          await botEditorService.advanceLifecycle(bot.id, 'online', bot.ownerId);
          break;
        case 'cancel_staging':
          await botEditorService.cancelStaging(bot.id, bot.ownerId);
          break;
        case 'offline':
          await botEditorService.offlineLifecycle(bot.id, bot.ownerId);
          break;
        case 'retry':
          if (draftRetry) {
            const response = await botWorkshopService.restart(bot);
            applyRestartOutcome(bot, response);
          } else await botEditorService.retryLifecycle(bot.id, bot.ownerId);
          break;
        case 'reset_to_draft':
          // 契约要求显式 entity_id；他人持锁路径已在上方守卫拦截，此处不做任何抢锁。
          await botEditorService.resetToDraft(bot.id, item.version, bot.entityId);
          break;
        case 'upgrade':
          await botEditorService.upgradeLifecycle(bot.id, item.publicationId, bot.ownerId);
          break;
      }
      toast.success(
        action === 'upgrade'
          ? '升级草稿已创建'
          : action === 'cancel_staging'
          ? '已取消试运行'
          : action === 'reset_to_draft'
          ? '已退回草稿，可继续编辑并重新发布'
          : action === 'publish_staging'
          ? '试运行请求已提交'
          : action === 'publish_online'
          ? '正式运行请求已提交'
          : `${publicationActionLabel[action]}请求已提交`,
      );
      // 操作已成功，列表刷新失败不能提示用户重复提交（reset 场景为终态成功，与提交类不同）。
      try {
        await onChanged?.();
      } catch {
        toast.error(
          action === 'reset_to_draft'
            ? '已退回草稿，页面刷新失败，请重新加载'
            : '操作已提交，列表刷新失败，请刷新列表查看最新状态。',
        );
      }
      return 'success';
    } catch (cause) {
      toast.error(cause instanceof Error ? cause.message : '发布操作失败，请稍后重试');
      return 'failed';
    } finally {
      submitting.current = false;
      setPending(false);
    }
  };
  return { items, loading, error, pending, reload, run };
}
