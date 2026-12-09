import { normalizeHumanUserId } from '@/domain/userIdentity';
import type { WorkflowRunReference } from '@/domain/workflowRunCard';
import { useCallback, useMemo, useSyncExternalStore } from 'react';
import { pendingRunSnapshot, subscribeRunReader, type RunReader, type RunSnapshot } from './reader';

const missingIdentity: RunSnapshot = { data: null, loading: false, error: '缺少已认证用户身份，无法读取运行进度' };
const missingScope: RunSnapshot = { data: null, loading: false, error: '缺少会话作用域，无法读取运行进度' };
const inactive: RunSnapshot = { data: null, loading: false, error: null };

/** Card owns polling; formal detail only subscribes and can explicitly refresh the same reader. */
export function useWorkflowRunProgress(options: {
  reference: WorkflowRunReference;
  authenticatedUserId: string | null | undefined;
  scopeKey: string;
  ready?: boolean;
  poll?: boolean;
}) {
  const {
    reference: { workflowId, runId },
    authenticatedUserId,
    scopeKey,
    ready = true,
    poll = false,
  } = options;
  const userId = normalizeHumanUserId(authenticatedUserId, 'human');
  const enabled = ready && !!userId && !!scopeKey.trim() && !!workflowId && !!runId;
  // A new view starts blank even before effects clean up the previous scope's subscription.
  const view = useMemo(
    () => ({ entry: null as RunReader | null }),
    [userId, workflowId, runId, scopeKey, enabled, poll],
  );
  const subscribe = useCallback(
    (listener: () => void) => {
      if (!enabled) return () => undefined;
      const subscription = subscribeRunReader({ workflowId, runId }, userId, poll, listener);
      view.entry = subscription.entry;
      listener();
      return subscription.unsubscribe;
    },
    [enabled, workflowId, runId, userId, poll, view],
  );
  const getSnapshot = useCallback(() => {
    if (!ready) return inactive;
    if (!userId) return missingIdentity;
    if (!scopeKey.trim()) return missingScope;
    if (!enabled) return inactive;
    return view.entry?.snapshot ?? pendingRunSnapshot;
  }, [ready, userId, scopeKey, enabled, view]);
  const state = useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
  const refresh = useCallback(() => view.entry?.read(), [view]);
  return { ...state, refresh, canRead: enabled };
}
