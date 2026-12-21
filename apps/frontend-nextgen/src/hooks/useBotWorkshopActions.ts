import type { BotDomain, BotManagementVerb } from '@/domain/botWorkshop';
import { getCapabilities } from '@/capabilities';
import { isDormantPersonalBot } from '@/services/botWorkshop/botDormantService';
import { botManagementActionService } from '@/services/botWorkshop/botManagementActionService';
import { applyRestartOutcome, type BotRestartResponse } from '@/services/botWorkshop/botRestartTracking';
import { getBotManagementErrorMessage } from '@/services/botWorkshop/botWorkshopErrorPolicy';
import { useBotWorkshopStore } from '@/stores/botWorkshopStore';
import { useWorkspaceStore } from '@/stores/workspaceStore';
import { useCallback, useRef } from 'react';
import { toast } from 'sonner';

// restart_publish 已迁入发布单 per-record 菜单（useBotPublicationMenu），不再走
// BotCard 管理动作路径；RESTART_ACTIONS 只保留容器/引擎重启。
const RESTART_ACTIONS = new Set<BotManagementVerb>(['restart', 'engine_restart']);

export function useBotWorkshopActions(load: () => Promise<void>, userId?: string) {
  const pending = useRef(new Set<string>());

  return useCallback(
    async (action: BotManagementVerb, bot: BotDomain) => {
      const key = `${bot.ownerId}:${bot.id}:${action}`;
      if (pending.current.has(key)) return;
      pending.current.add(key);
      // 重启打点（perf-rum-ledger-completion，台账"重启Bot/重启引擎 ≤200ms 首反馈"）：
      // 8002 量"指令受理"口径（点击→受理+展示修正）；"恢复可服务"时长属 R5 场景，
      // 随巡检职责移交 QA（口径对齐单声明）。engine/botKind 发起即知，缺 engine 不注入。
      const perf = getCapabilities().perfTelemetry;
      const perfAction = action === 'restart' ? 'restart_bot' : action === 'engine_restart' ? 'restart_engine' : null;
      const perfOp = perfAction
        ? perf.actionStart(perfAction, {
            dims: { bot_id: bot.id },
            ...(bot.runtime?.engine ? { engine: bot.runtime.engine } : {}),
            botKind: bot.serviceMode === 'service' ? 'service' : 'non-service',
          })
        : null;
      try {
        if (bot.runtime?.engine === 'teclaw' && RESTART_ACTIONS.has(action)) {
          throw new Error('TeClaw 暂不支持重启操作');
        }
        const result =
          action === 'activate'
            ? await botManagementActionService.run(action, bot, userId)
            : await botManagementActionService.run(action, bot);
        const updateActivation = () => {
          if (!result) return;
          const status = typeof result.status === 'string' ? result.status : '';
          if (!status) return;
          useBotWorkshopStore.setState((state) => ({
            items: state.items.map((item) =>
              item.id === bot.id &&
              item.ownerId === bot.ownerId &&
              (isDormantPersonalBot(item) || item.rawStatus?.toUpperCase() === 'REACTIVATING')
                ? {
                    ...item,
                    rawStatus: status,
                    rawDisplayState: undefined,
                    lifecycle: status.toUpperCase() === 'ACTIVE' ? 'running' : 'deploying',
                    actions: item.actions.filter((verb) => verb !== 'activate'),
                  }
                : item,
            ),
          }));
        };
        updateActivation();
        if (action === 'restart') {
          // 重启响应已携带落库后的真值：同步引擎（openclaw）直接修正展示；
          // coding 引擎返回 ext.aicoding.restart journal，改为本地 pin + 库存轮询收敛。
          applyRestartOutcome(bot, result as BotRestartResponse | undefined);
        }
        if (action === 'delete' && bot.deployment === 'local') {
          useWorkspaceStore.setState((workspace) => {
            const expandedBotIds = { ...workspace.expandedBotIds };
            const expandedBotSectionKey = { ...workspace.expandedBotSectionKey };
            delete expandedBotIds[bot.id];
            delete expandedBotSectionKey[bot.id];
            return {
              expandedBotIds,
              expandedBotSectionKey,
              selectedBotSessionId: workspace.expandedBotIds[bot.id] ? null : workspace.selectedBotSessionId,
              lastSessionByIdentity: Object.fromEntries(
                Object.entries(workspace.lastSessionByIdentity).map(([id, memo]) => [
                  id,
                  memo.expandedBotId === bot.id
                    ? { ...memo, expandedBotId: null, botSessionId: null, botSectionKey: null }
                    : memo,
                ]),
              ),
            };
          });
        }
        toast.success(botManagementActionService.successMessage(action));
        // 首反馈+终态（受理口径）：成功 toast 与重启中展示修正即用户可感知反馈；
        // 失败态含 teclaw 拒绝的早退 throw，统一 failed/request 收口。
        if (perfOp) {
          if (perfAction) perf.markFirstFeedback(perfOp);
          perf.actionEnd(perfOp, 'success');
        }
        await load();
      } catch (error) {
        const fallback = action === 'delete' ? 'Bot 删除失败，请稍后重试' : '操作失败';
        toast.error(getBotManagementErrorMessage(action, error, fallback));
        if (perfOp) perf.actionEnd(perfOp, 'failed', 'request');
        throw error;
      } finally {
        pending.current.delete(key);
      }
    },
    [load, userId],
  );
}
