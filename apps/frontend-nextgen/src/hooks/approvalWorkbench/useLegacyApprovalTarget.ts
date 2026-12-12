import type { TaskEscortWorkflowSummary } from '@/domain/taskEscortParity/types';
import { approvalWorkbenchService } from '@/services/approvalWorkbenchService';
import { useCallback } from 'react';
import type { ApprovalScope } from './types';
import { useApprovalPrincipal } from './useApprovalPrincipal';
import { useApprovalRead } from './useApprovalRead';

/** Locate an old ID-only link. No card fields or capabilities escape this read. */
export function useLegacyApprovalTarget(scope: ApprovalScope, id: number, workflows: TaskEscortWorkflowSummary[]) {
  const auth = useApprovalPrincipal(scope);
  const read = useCallback(
    async (signal: AbortSignal) => (await approvalWorkbenchService.detail(id, signal)).workflowId,
    [id],
  );
  const target = useApprovalRead(auth.base, auth.allowed, String(id), read);
  // Intersect with the current directory, not the directory captured when the GET started.
  const listed = target.data !== null && workflows.some((row) => row.id === target.data);
  return {
    workflowId: listed ? target.data : null,
    error:
      auth.principalError ??
      target.error ??
      (target.data !== null && !listed ? '审批链接不可用，请检查链接或访问权限。' : null),
  };
}
