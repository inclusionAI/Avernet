import { consumeCodingRestartHint } from '@/services/botWorkshop/restartProgressStorage';
import { useCodingRestartProgress } from './useCodingRestartProgress';
import { getCapabilities } from '@/capabilities';
import { useBotWorkshopActions } from './useBotWorkshopActions';
import { useBotWorkshopRequestIdentity } from '@/hooks/useBotWorkshopEditorIdentity';
import { useBotWorkshopNavigation } from '@/hooks/useBotWorkshopNavigation';
import { useSpaceContext } from '@/hooks/useSpaceContext';
import { useVisibleInterval } from '@/hooks/useVisibleInterval';
import type { BotCreateInput, BotDomain } from '@/services/botWorkshop';
import {
  botWorkshopService,
  canEnterBotDetail,
  getBotActionAvailability,
  getInventoryActionAvailability,
} from '@/services/botWorkshop';
import { botManagementService } from '@/services/botWorkshop/botManagementService';
import { resolveBotRuntimeStage } from '@/services/botWorkshop/botRuntimeStage';
import {
  needsFastInventorySync,
  reconcileRestartPins,
} from '@/services/botWorkshop/botRestartTracking';
import { canOpenDraftOrPrestableServiceCodingBot } from '@/services/botWorkshop/botPolicy';
import { useBotWorkshopStore } from '@/stores/botWorkshopStore';
import { useWorkspaceStore } from '@/stores/workspaceStore';
import { markRequestReady } from '@/tracking/perf';
import { history } from '@umijs/max';
import { useCallback, useEffect, useMemo, useRef } from 'react';
import { toast } from 'sonner';
import { orderByPins, useBotPins } from '@/hooks/useBotPins';
import { useBotWorkshopAccess } from './useBotWorkshopAccess';
import { Points } from '@/tracking/points';
import { Tracert } from '@/utils/tracert';
import { useBotWorkshopCopyHost } from './useBotWorkshopCopyHost';
import { useBotWorkshopCreateFlow } from './useBotWorkshopCreateFlow';
import { useBotWorkshopLocks } from './useBotWorkshopLocks';

export function useBotWorkshop() {
  const state = useBotWorkshopStore();
  const requestIdentity = useBotWorkshopRequestIdentity();
  const activeIdentityId = useWorkspaceStore((workspace) => workspace.activeIdentityId);
  const currentSpaceId = useSpaceContext((space) => space.currentSpaceId);
  const currentSpace = useSpaceContext((space) => space.currentSpace);
  const spaceInitialized = useSpaceContext((space) => space.initialized);
  const spaceLoading = useSpaceContext((space) => space.loading);
  const spaceError = useSpaceContext((space) => space.error);
  const spaceId = currentSpaceId === undefined ? '' : String(currentSpaceId);
  // Bot 管理页按空间独立维护置顶:scope 随当前空间切换,列表按置顶集合重排。
  const pinScope = spaceId ? `space:${spaceId}` : '';
  const pinScopes = useMemo(() => (pinScope ? [pinScope] : []), [pinScope]);
  // Read pins only after the verified human identity exists: cold boot renders
  // this page before listMyBots resolves, and a user-scoped read without
  // user_id is refused with 422. Identity change also refetches by subjectKey.
  const pins = useBotPins(
    pinScopes,
    Boolean(pinScope) && requestIdentity.ready,
    requestIdentity.userId ?? '',
  );
  const orderedItems = useMemo(
    () => (pinScope ? orderByPins(state.items, pins.pinnedIds(pinScope), (bot: BotDomain) => bot.id) : state.items),
    [state.items, pinScope, pins],
  );
  const pinnedBotIds = useMemo(
    () => new Set(pinScope ? pins.pinnedIds(pinScope) : []),
    [pinScope, pins],
  );
  const pinPendingBotIds = useMemo(
    () =>
      new Set(
        (!pins.settled ? state.items : state.items.filter((bot: BotDomain) => pins.isPending(pinScope, bot.id))).map(
          (bot: BotDomain) => bot.id,
        ),
      ),
    [state.items, pinScope, pins],
  );
  const pinKey = pinScope ? pins.pinnedIds(pinScope).join(',') : '';
  const loadSequence = useRef(0);
  const { keyword, engine, deployment, serviceMode, page, pageSize } = state;
  // 列表筛选打点（perf-rum-ledger-completion，台账"列表筛选条件选择 ≤1s"）：筛选变化起
  // filter action，分页数据上屏（load 完成）收口首反馈+终态；快速连选时旧轮 cancelled。
  const filterOpRef = useRef<string | null>(null);
  const prevFiltersRef = useRef({ engine, deployment, serviceMode });
  useEffect(() => {
    const prev = prevFiltersRef.current;
    if (prev.engine === engine && prev.deployment === deployment && prev.serviceMode === serviceMode) return;
    prevFiltersRef.current = { engine, deployment, serviceMode };
    const perf = getCapabilities().perfTelemetry;
    if (filterOpRef.current) perf.actionEnd(filterOpRef.current, 'cancelled');
    filterOpRef.current = perf.actionStart('filter', { dims: { scope: 'bot_list' } });
  }, [engine, deployment, serviceMode]);
  const navigation = useBotWorkshopNavigation();
  const currentUser = getCapabilities().getCurrentOpenApiUserId({ activeIdentityId });
  const currentOpenApiUserId = currentUser.status === 'available' ? currentUser.value?.trim() || undefined : undefined;
  const canCreateLocal = currentSpace?.spaceType === 'PERSONAL';
  const localCreateRestriction = '桌面 Bot 仅支持在个人空间创建和运维';
  const localCreateDisabledReason = canCreateLocal ? undefined : localCreateRestriction;
  const load = useCallback(
    async (options?: { silent?: boolean }) => {
      if (!requestIdentity.ready || !spaceInitialized || !spaceId) return;
      // The first page must already be pin-ordered: wait for this space's pin
      // read to settle (identity + success/failure), not for a swallowed
      // failure to masquerade as an empty list. `ready` then decides whether
      // pinned_bot_ids is sent at all.
      if (pinScope && !pins.settled) return;
      const sequence = ++loadSequence.current;
      if (!options?.silent) {
        const current = useBotWorkshopStore.getState();
        state.setResult({
          items: current.items,
          total: current.total,
          hasMore: current.hasMore,
          loading: true,
          error: undefined,
        });
      }
      try {
        const result = await botWorkshopService.list({
          currentUserId: currentOpenApiUserId,
          spaceId,
          keyword,
          engine,
          deployment,
          serviceMode,
          page,
          pageSize,
          pinnedBotIds: pinKey ? pinKey.split(',') : undefined,
        });
        result.items = await botManagementService.fillOwnerNames(result.items, currentOpenApiUserId);
        if (sequence !== loadSequence.current) return;
        // 重启 pin 在每次库存同步时合并：滞后 ACTIVE 不打断「重启中」，过渡态后跟随服务端。
        if (consumeCodingRestartHint(result.items, window.location.search)) {
          const params = new URLSearchParams(window.location.search);
          ['restart_bot_id', 'restart_owner_id', 'restart_operation_id'].forEach((key) => params.delete(key));
          const query = params.toString();
          window.history.replaceState(window.history.state, '',
            `${window.location.pathname}${query ? `?${query}` : ''}${window.location.hash}`);
        }
        result.items = reconcileRestartPins(useBotWorkshopStore.getState().items, result.items);
        state.setResult({
          items: result.items,
          total: result.total,
          hasMore: result.hasMore,
          loading: false,
          error: undefined,
        });
        markRequestReady('workshop/bot-list');
        // filter 样本收口（筛选触发的本轮列表请求上屏即操作生效）。
        if (filterOpRef.current) {
          const perf = getCapabilities().perfTelemetry;
          perf.markFirstFeedback(filterOpRef.current);
          perf.actionEnd(filterOpRef.current, 'success');
          filterOpRef.current = null;
        }
      } catch (error) {
        if (sequence !== loadSequence.current) return;
        if (filterOpRef.current) {
          getCapabilities().perfTelemetry.actionEnd(filterOpRef.current, 'failed', 'request');
          filterOpRef.current = null;
        }
        if (options?.silent) return;
        const message = error instanceof Error ? error.message : 'Bot 列表加载失败';
        state.setResult({ items: [], total: undefined, hasMore: undefined, loading: false, error: message });
        markRequestReady('workshop/bot-list'); // 失败也回执：终态可观测
      }
    },
    [
      currentOpenApiUserId,
      deployment,
      engine,
      keyword,
      page,
      pageSize,
      pinKey,
      pinScope,
      pins.settled,
      requestIdentity.ready,
      serviceMode,
      spaceId,
      spaceInitialized,
    ],
  );
  useEffect(() => {
    void load();
  }, [load]);
  const createFlow = useBotWorkshopCreateFlow({ load, setCreateScenario: state.setCreateScenario });
  const copyHost = useBotWorkshopCopyHost({ load, currentOpenApiUserId });
  const refreshVisibleList = useCallback(() => void load({ silent: true }), [load]);
  useVisibleInterval(
    refreshVisibleList,
    state.items.some((bot) => needsFastInventorySync(bot)) ? 5_000 : 30_000,
    requestIdentity.ready && spaceInitialized && Boolean(spaceId) && !createFlow.creating && !createFlow.authorization,
  );
  useCodingRestartProgress(
    state.items,
    currentOpenApiUserId,
    requestIdentity.ready && spaceInitialized && Boolean(spaceId) && !state.loading,
  );

  const accessControl = useBotWorkshopAccess(currentOpenApiUserId, load);
  const runAction = useBotWorkshopActions(load, currentOpenApiUserId);
  const locks = useBotWorkshopLocks(load);
  const canEnterDetail = useCallback(
    (bot: BotDomain) => canEnterBotDetail(bot, currentOpenApiUserId),
    [currentOpenApiUserId],
  );
  return {
    ...state,
    items: orderedItems,
    pinnedBotIds,
    pinPendingBotIds,
    togglePin: (bot: BotDomain) => {
      if (pinScope) void pins.togglePin(pinScope, bot.id);
    },
    spaceId,
    currentUserId: currentOpenApiUserId,
    currentSpaceKind: currentSpace?.spaceType === 'TEAM' ? 'team' : 'personal',
    canOpenConversation: (bot: BotDomain) =>
      canOpenDraftOrPrestableServiceCodingBot(bot, currentOpenApiUserId) ||
      Boolean(currentOpenApiUserId && bot.actions.includes('chat') && !bot.disabledActions?.chat),
    canEnterDetail,
    loading: requestIdentity.loading || spaceLoading || !spaceInitialized || state.loading,
    error: requestIdentity.error ?? spaceError ?? state.error,
    retry: load,
    ...navigation,
    openLogs: (bot: BotDomain) => {
      const params = new URLSearchParams({ bot_id: bot.id, bot_name: bot.name });
      if (bot.ownerId) params.set('owner_id', bot.ownerId);
      history.push(`/bot-workshop/logs?${params.toString()}`);
    },
    openTaskInstances: (bot: BotDomain) => {
      const params = new URLSearchParams({ bot_id: bot.id, bot_name: bot.name });
      if (bot.entityId) params.set('entity_id', bot.entityId);
      else if (bot.ownerId) params.set('owner_id', bot.ownerId);
      // 与 openDetail 同口径携带阶段：定时任务页的 Caller 配置、实例校验都按它取数。
      params.set('runtime_stage', resolveBotRuntimeStage(bot.lifecycle));
      history.push(`/bot-workshop/scheduled-tasks?${params.toString()}`);
    },
    // 可见用户可进入；管理操作另行校验 ADMIN/OWNER 与编辑锁。
    canOpenTaskInstances: (bot: BotDomain) =>
      Boolean(currentOpenApiUserId && (bot.actions.includes('view') || bot.ownerId === currentOpenApiUserId || bot.actions.includes('edit'))),
    containerUserId: requestIdentity.userId,
    canViewContainers: (bot: BotDomain) => Boolean(bot.runtime.engine !== 'teclaw' && currentOpenApiUserId && (bot.ownerId === currentOpenApiUserId || bot.actions.includes('edit'))),
    canRestartContainer: (bot: BotDomain) => Boolean(bot.runtime.engine !== 'teclaw' && currentOpenApiUserId && bot.ownerId === currentOpenApiUserId),
    creating: createFlow.creating,
    createAuthorization: createFlow.authorization,
    createSpaces: state.createScenario
      ? botWorkshopService.getCreateSpaces(
          state.createScenario,
          spaceId || undefined,
          currentOpenApiUserId,
          currentSpace
            ? {
                id: String(currentSpace.spaceId),
                name: currentSpace.spaceName,
                ownership: currentSpace.spaceType === 'PERSONAL' ? 'personal' : 'team',
                canCreate: true,
              }
            : undefined,
        )
      : [],
    localCreateDisabledReason,
    openCreateLocal: () => {
      if (!canCreateLocal) {
        toast.error(localCreateRestriction);
        return;
      }
      Tracert.click(Points.botWorkshop.createLocal);
      state.setCreateScenario('local');
    },
    openCreateCloud: () => {
      Tracert.click(Points.botWorkshop.createCloud);
      state.setCreateScenario('cloud');
    },
    closeCreate: () => {
      createFlow.cancelAuthorization();
      state.setCreateScenario(undefined);
    },
    submitCreate: async (input: BotCreateInput) => {
      Tracert.click(Points.botWorkshop.createSubmit);
      if (input.scenario === 'local' && !canCreateLocal) {
        const error = new Error(localCreateRestriction);
        toast.error(error.message);
        throw error;
      }
      await createFlow.submitCreate(input);
    },
    ...copyHost,
    runAction,
    ...locks,
    ...accessControl,
    logActionFor: (bot: BotDomain) =>
      getBotActionAvailability(bot, { apiReady: { logs: true } }).find((action) => action.action === 'logs'),
    inventoryActionFor: (bot: BotDomain, action: Parameters<typeof getInventoryActionAvailability>[1]) => {
      if (action === 'view' && !canEnterDetail(bot)) {
        return { action: 'view' as const, visible: true, enabled: true };
      }
      return getInventoryActionAvailability(bot, action);
    },
  };
}
