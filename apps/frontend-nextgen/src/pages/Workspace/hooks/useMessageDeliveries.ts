import type { DeliveryStatusView } from '@/domain/collaboration/types';
import { isActiveDelivery } from '@/domain/collaboration/types';
import type { GroupChatProvider } from '@/services/workspace/groupChatProvider';
import { cancelQueuedDelivery } from '@/services/workspace/messageDeliveryService';
import {
  selectActiveDeliveries,
  selectProcessingDeliveries,
  selectQueuedDeliveries,
  useMessageDeliveryStore,
} from '@/stores/messageDeliveryStore';
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { toast } from 'sonner';

/** 终态投递在 store 中保留的毫秒数（让 UI 短暂展示最终状态）。 */
const TERMINAL_RETENTION_MS = 3_000;

/**
 * 消息投递状态 Hook——合并 HTTP 快照、发送回执与实时事件，提供取消能力。
 *
 * 数据流：
 *   provider.subscribeToDeliveryUpdates → 按投递版本去重 → upsertDelivery → store
 *   用户点击取消 → cancelDeliveryApi → WS 确认状态变更 → store 更新 → UI 刷新
 */
export function useMessageDeliveries(
  provider: GroupChatProvider | null,
  sessionId: string | null,
  onCancelledMessages?: (clientMessageIds: string[], canonicalMessageIds: string[]) => void,
) {
  const [cancellingDeliveryIds, setCancellingDeliveryIds] = useState<Set<string>>(() => new Set());
  const cancellingRef = useRef(new Set<string>());
  const scopeRef = useRef<object | null>(null);
  useEffect(() => {
    scopeRef.current = {};
    return () => {
      scopeRef.current = null;
      // A new provider in the same Session must also release pending UI state.
      cancellingRef.current.clear();
      setCancellingDeliveryIds(new Set());
    };
  }, [provider, sessionId]);

  // 同会话更换查看身份时，同步解绑旧身份，隔离投递预览和操作。
  useLayoutEffect(() => {
    if (!provider || !sessionId) return;
    // 防御：mock provider 或旧版 SDK 可能未实现 subscribeToDeliveryUpdates
    if (typeof provider.subscribeToDeliveryUpdates !== 'function') return;
    // 终态移出 store 后仍拒绝迟到的旧回执/历史快照。
    const terminalVersions = new Map<string, number>();
    const timers = new Map<string, ReturnType<typeof setTimeout>>();
    const reset = () => {
      timers.forEach((timer) => clearTimeout(timer));
      timers.clear();
      terminalVersions.clear();
      useMessageDeliveryStore.getState().clearSession(sessionId);
    };
    const unsubscribe = provider.subscribeToDeliveryUpdates((delivery: DeliveryStatusView) => {
      const store = useMessageDeliveryStore.getState();
      const id = delivery.delivery_id;
      const previous = store.deliveriesBySessionId[sessionId]?.[id];
      const version = previous?.state_version ?? terminalVersions.get(id);
      if (version !== undefined && version >= delivery.state_version) return;
      clearTimeout(timers.get(id));
      timers.delete(id);
      if (!delivery.task && !isActiveDelivery(delivery.status)) {
        terminalVersions.set(id, delivery.state_version);
        // 历史中已结束的投递无需逐条写入 store 或创建清理定时器。
        if (!previous) return;
        timers.set(id, setTimeout(() => {
          useMessageDeliveryStore.getState().removeDelivery(sessionId, id);
          timers.delete(id);
        }, TERMINAL_RETENTION_MS));
      }
      store.upsertDelivery(sessionId, delivery);
    }, reset);
    return () => {
      unsubscribe();
      reset();
    };
  }, [provider, sessionId]);

  // 取消单个投递
  const cancelDelivery = useCallback(
    async (messageId: string, deliveryId: string) => {
      if (!sessionId || cancellingRef.current.has(deliveryId)) return;
      const scope = scopeRef.current;
      cancellingRef.current.add(deliveryId);
      setCancellingDeliveryIds(new Set(cancellingRef.current));
      try {
        // 取消经 messageDeliveryService（分层：Hook 不直连 API Controller）；
        // 接口裸返回结果数组，HTTP 失败抛错，单项失败经 firstError 返回。
        const outcome = await cancelQueuedDelivery(messageId, deliveryId, sessionId);
        if (scope !== scopeRef.current) return;
        if (outcome.clientMessageIds.length > 0) {
          onCancelledMessages?.(outcome.clientMessageIds, outcome.canonicalMessageIds);
        }
        if (outcome.firstError) {
          toast.error(outcome.firstError);
        }
      } catch {
        if (scope === scopeRef.current) toast.error('取消失败，请重试');
      } finally {
        if (scope === scopeRef.current) {
          cancellingRef.current.delete(deliveryId);
          setCancellingDeliveryIds(new Set(cancellingRef.current));
        }
      }
    },
    [onCancelledMessages, sessionId],
  );

  // 从 store 读取当前会话的投递状态
  const storeState = useMessageDeliveryStore();
  const activeDeliveries = sessionId ? selectActiveDeliveries(storeState, sessionId) : [];
  const queuedDeliveries = sessionId ? selectQueuedDeliveries(storeState, sessionId) : [];
  const processingDeliveries = sessionId ? selectProcessingDeliveries(storeState, sessionId) : [];

  return {
    activeDeliveries,
    queuedDeliveries,
    processingDeliveries,
    cancelDelivery,
    cancellingDeliveryIds,
  };
}
