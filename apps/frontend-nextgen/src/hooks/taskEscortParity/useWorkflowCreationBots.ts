import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';
import type { WorkflowCreationBotOption } from '@/domain/taskEscortParity/workflowCreationTypes';
import { readWorkflowCreationBots } from '@/services/taskEscortParity/workflowCreationBotService';
import { useCallback } from 'react';
import { useTaskEscortRead } from './useTaskEscortRead';

export function useWorkflowCreationBots(context: TaskEscortParityContext): {
  options: WorkflowCreationBotOption[];
  loading: boolean;
  error: string | undefined;
  ready: boolean;
  retry: () => void;
} {
  const userId = context.userId ?? '';
  const spaceId = context.spaceId ?? '';
  const enabled = (context.creationReady ?? context.ready) && !!userId.trim() && !!spaceId.trim();
  // The explicit identity dependencies invalidate the render-time read token even
  // when scopeKey is unchanged. Existing workflow selection is not a creation gate.
  const read = useCallback(
    (signal: AbortSignal) => readWorkflowCreationBots(spaceId, userId, signal),
    [spaceId, userId],
  );
  const result = useTaskEscortRead({ ...context, ready: enabled, workflowId: '' }, 'workflow-creation-bots', read);
  return {
    options: result.data ?? [],
    loading: result.loading,
    error: result.error ?? undefined,
    ready: enabled && result.data !== null && !result.loading && result.error === null,
    retry: result.refresh,
  };
}
