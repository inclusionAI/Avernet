import { normalizeHumanUserId } from '@/domain/userIdentity';
import { projectWorkflowRunCard, type WorkflowRunReference } from '@/domain/workflowRunCard';
import { useMemo } from 'react';
import { useRunSnapshot } from './useWorkflowRunCard/useRunSnapshot';
import { useWorkflowRunProgress } from './useWorkflowRunCard/useWorkflowRunProgress';

export function useWorkflowRunCard(options: {
  reference: WorkflowRunReference;
  ready?: boolean;
  authenticatedUserId: string | null | undefined;
  conversationKey: string;
}) {
  const {
    reference: { workflowId, runId },
    authenticatedUserId,
    conversationKey,
  } = options;
  const userId = normalizeHumanUserId(authenticatedUserId, 'human');
  const state = useWorkflowRunProgress({
    ...options,
    scopeKey: conversationKey,
    poll: true,
  });
  const { data } = state;
  // No definition request based on chat content alone: the run reader must first verify membership and identity.
  const enabled =
    state.canRead && !state.error && !!conversationKey && data?.run.workflowId === workflowId && data.run.id === runId;
  const snapshot = useRunSnapshot(userId, workflowId, runId, conversationKey, data?.run.version ?? null, enabled);
  const projection = useMemo(() => data && projectWorkflowRunCard(data, snapshot), [data, snapshot]);
  return { ...state, projection, retry: state.refresh };
}
