import type { BotModelTarget } from '@/domain/botEditor';
import { getCapabilities } from '@/capabilities';
import { useBotWorkshopRequestIdentity } from '@/hooks/useBotWorkshopEditorIdentity';
import { markRequestReady } from '@/tracking/perf';
import { addReportedTargets } from '@/services/botScheduledTasks/metadata';
import { createRoutineClient, type RoutineLock } from '@/services/botScheduledTasks/service';
import type {
  FailedTarget,
  ManagedRoutine,
  OperationResult,
  RoutineContext,
  RoutineForm,
  RoutineTarget,
} from '@/services/botScheduledTasks/types';
import { botEditorService } from '@/services/botWorkshop/botEditorService';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
export function useScheduledTasks(
  botId: string,
  entityId: string | undefined,
  target: RoutineTarget,
  page: number,
  pageSize: number,
  legacyOwnerId?: string,
) {
  const identity = useBotWorkshopRequestIdentity();
  const client = useMemo(
    () => createRoutineClient(botId, entityId, identity.userId || '', target.runtime_stage || undefined, legacyOwnerId),
    [botId, entityId, legacyOwnerId, identity.userId, target.runtime_stage],
  );
  const [context, setContext] = useState<RoutineContext>();
  const [tasks, setTasks] = useState<ManagedRoutine[]>([]);
  const [total, setTotal] = useState(0);
  const [failures, setFailures] = useState<FailedTarget[]>([]);
  const [lock, setLock] = useState<RoutineLock>();
  const [lockError, setLockError] = useState('');
  const [error, setError] = useState('');
  const [contextError, setContextError] = useState('');
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const requestId = useRef(0);
  const contextRequestId = useRef(0);
  const currentClient = useRef(client);
  const loadedContextClient = useRef<typeof client>();
  currentClient.current = client;
  const rowsRef = useRef<ManagedRoutine[]>([]);
  const botType = loadedContextClient.current === client ? context?.bot_type : undefined;
  const stage = botType === 'service' ? target.runtime_stage : undefined;
  const device = botType === 'service' ? target.device_uuid : undefined;
  const operator = botType === 'service' ? target.operator_id : undefined;
  const load = useCallback(async () => {
    if (!identity.ready || !botId || !botType) return;
    const id = ++requestId.current;
    setLoading(true);
    setError('');
    try {
      const result = await client.list(
        { runtime_stage: stage, device_uuid: device, operator_id: operator },
        page,
        pageSize,
      );
      if (id !== requestId.current) return;
      rowsRef.current = result.items;
      setTasks(result.items);
      setTotal(result.total);
      setFailures(result.failed_targets);
      setContext((current) => (current ? addReportedTargets(current, result.items, identity.userId) : current));
    } catch (reason) {
      if (id === requestId.current) setError(reason instanceof Error ? reason.message : '刷新失败');
    } finally {
      if (id === requestId.current) {
        setLoading(false);
        markRequestReady('scheduled/task-list'); // 成败均回执：page_ready 终态可观测
      }
    }
  }, [botId, botType, client, identity.ready, stage, device, operator, page, pageSize]);
  const refreshContext = useCallback(async () => {
    if (!identity.ready || !botId) return;
    const id = ++contextRequestId.current;
    setContextError('');
    try {
      const next = await client.context();
      if (id === contextRequestId.current) {
        loadedContextClient.current = client;
        setContext(addReportedTargets(next, rowsRef.current, identity.userId));
      }
    } catch (reason) {
      if (id === contextRequestId.current) {
        setContext(undefined);
        setContextError(reason instanceof Error ? reason.message : 'Bot 信息加载失败');
      }
    }
  }, [client, identity.ready, botId, identity.userId]);
  useEffect(() => {
    setContext(undefined);
    setLock(undefined);
    setLockError('');
    void refreshContext();
    return () => {
      contextRequestId.current += 1;
    };
  }, [refreshContext]);
  useEffect(() => {
    rowsRef.current = [];
    setTasks([]);
    setFailures([]);
    setTotal(0);
    void load();
    return () => {
      requestId.current += 1;
    };
  }, [load]);
  const lockBotType = context?.bot_type;
  const lockOwner = context?.owner_id;
  const refreshLock = useCallback(async () => {
    try {
      if (!lockBotType || !lockOwner) throw new Error('Bot 信息尚未就绪');
      const value = await client.getLock({ bot_type: lockBotType, owner_id: lockOwner });
      if (currentClient.current === client) {
        setLock(value);
        setLockError('');
      }
      return value;
    } catch (reason) {
      if (currentClient.current === client) {
        setLock(undefined);
        setLockError(reason instanceof Error ? reason.message : '锁查询失败');
      }
      throw reason;
    }
  }, [client, lockBotType, lockOwner]);
  useEffect(() => {
    // 个人 Bot 与老前端一致不做编辑锁检查；锁轮询只针对可管理的服务 Bot。
    if (!identity.ready || !botId || !context?.can_manage || context?.bot_type !== 'service') return;
    let active = true;
    const check = () => {
      if (active)
        void refreshLock().catch(() => {
          if (active) setLock(undefined);
        });
    };
    check();
    const timer = setInterval(check, 30000);
    window.addEventListener('focus', check);
    return () => {
      active = false;
      clearInterval(timer);
      window.removeEventListener('focus', check);
    };
  }, [botId, identity.ready, context?.can_manage, context?.bot_type, refreshLock]);
  const ownsLock = useCallback(
    (value?: RoutineLock) =>
      Boolean(
        value &&
          ((value.need_lock === false && value.locked === false) ||
            (value.locked && value.holder_user_id === identity.userId)),
      ),
    [identity.userId],
  );
  // 个人 Bot 不检查编辑锁，可管理即可编辑；服务 Bot 必须持锁。
  const editable = Boolean(context?.can_manage) && (botType !== 'service' || ownsLock(lock));
  async function mutate(work: (current: RoutineContext) => Promise<OperationResult>) {
    if (busyRef.current) throw new Error('操作处理中，请稍后');
    busyRef.current = true;
    setBusy(true);
    try {
      // 个人 Bot 不查锁（loadRoutineLock 会拒绝非服务 Bot）；服务 Bot 变更前须确认持锁。
      const [next, currentLock] = await Promise.all([
        client.context(),
        botType === 'service' ? refreshLock() : Promise.resolve(undefined),
      ]);
      if (currentClient.current !== client) throw new Error('Bot 或登录身份已切换，请重新操作');
      const current = addReportedTargets(next, rowsRef.current, identity.userId);
      setContext(current);
      if (!current.can_manage) throw new Error('当前账号没有定时任务管理权限');
      if (current.bot_type === 'service' && !ownsLock(currentLock))
        throw new Error('当前未持有 Bot 编辑锁，请到 Bot 列表获取后重试。输入已保留');
      const result = await work(current);
      await load();
      return result;
    } catch (reason) {
      if (botType === 'service') void refreshLock().catch(() => setLock(undefined));
      throw reason;
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  }
  const loadModels = useCallback(
    (modelTarget?: BotModelTarget) => botEditorService.listRoutineModels(botId, entityId ?? legacyOwnerId, modelTarget),
    [botId, entityId, legacyOwnerId],
  );
  const extension = context ? getCapabilities().resolveRoutineExtension?.(context) : undefined;
  const visibleTasks = tasks.filter((task) => extension?.isVisible?.(task) ?? true);
  return {
    showTotal: !extension?.isVisible,
    identity,
    context,
    tasks: visibleTasks,
    total,
    failures,
    lock,
    lockError,
    editable,
    error: contextError || error,
    loading: identity.loading || (identity.ready && loading && !contextError),
    busy,
    client,
    load: async () => {
      await Promise.all([
        load(),
        refreshContext(),
        context?.can_manage && botType === 'service' ? refreshLock().catch(() => undefined) : Promise.resolve(),
      ]);
    },
    loadModels,
    save: (form: RoutineForm, original?: ManagedRoutine) => mutate((current) => client.save(current, form, original)),
    toggle: (task: ManagedRoutine) => mutate((current) => client.toggle(current, task)),
    remove: (task: ManagedRoutine) => mutate((current) => client.remove(current, task)),
    run: (task: ManagedRoutine) => mutate((current) => client.run(current, task)),
  };
}
