import { getCapabilities } from '@/capabilities';
import { reconcileOwnedBotGrants } from '@/services/collaboration/botGrantReconciliationService';
import { useEffect } from 'react';
import { useHumanIdentity } from './useHumanIdentity';

const reconciledUsers = new Set<string>();

/** Trigger one silent full-fleet reconciliation when a Human identity is ready. */
export function useBotGrantReconciliation(): void {
  const { identity, status } = useHumanIdentity();

  useEffect(() => {
    const userId = identity?.userId;
    if (status !== 'ready' || !userId || reconciledUsers.has(userId)) return;
    // collab 等无任务后端的部署形态经能力开关短路：请求不在不可达上游发出
    // （reconcile 由 TeamClaw Backend 提供，非 BCS——见 capabilities 契约注释）。
    if (!getCapabilities().getBotGrantReconciliationEnabled().value) return;
    reconciledUsers.add(userId);
    void reconcileOwnedBotGrants();
  }, [identity?.userId, status]);
}
