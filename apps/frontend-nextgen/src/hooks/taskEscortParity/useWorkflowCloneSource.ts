import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';
import { workflowAuthoringService } from '@/services/taskEscortParity/workflowAuthoringService';
import { useCallback } from 'react';
import { useTaskEscortRead } from './useTaskEscortRead';

/** Candidate sources come from the shared workspace list; this hook only previews a selection. */
export function useWorkflowCloneSource(context: TaskEscortParityContext, enabled: boolean, sourceId: string) {
  const ready = enabled && (context.creationReady ?? context.ready) && !!context.userId?.trim() && !!sourceId;
  return useTaskEscortRead(
    { ...context, ready, workflowId: sourceId },
    'workflow-clone-preview',
    useCallback(
      (signal: AbortSignal) => {
        if (!context.userId) throw new Error('请先加载当前用户身份');
        return workflowAuthoringService.readClonePreview(sourceId, { user_id: context.userId }, signal);
      },
      [context.userId, sourceId],
    ),
  );
}
