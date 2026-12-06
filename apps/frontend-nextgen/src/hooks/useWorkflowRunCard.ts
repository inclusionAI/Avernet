import type { WorkflowRunReference } from '@/domain/workflowRunCard';
import { useWorkflowRunProgress } from './useWorkflowRunCard/useWorkflowRunProgress';

export function useWorkflowRunCard(options: {
  reference: WorkflowRunReference;
  authenticatedUserId: string | null | undefined;
  conversationKey: string;
}) {
  const state = useWorkflowRunProgress({ ...options, scopeKey: options.conversationKey, poll: true });
  return { ...state, retry: state.refresh };
}
