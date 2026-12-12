import type { ResolveWorkflowApprovalInput, WorkflowApprovalDetail } from '@/domain/workflowApproval';
import type { ApprovalWaitCard } from '@/domain/workflowWaitCards';
import { getWorkflowApproval, resolveWorkflowApproval } from '@/services/backendApi/workflowWaitCards';

/** A chat marker is only a reference; the formal record must match all three identities. */
function validateBinding(detail: WorkflowApprovalDetail, card: ApprovalWaitCard): void {
  if (detail.id !== card.approvalCardId || detail.flowId !== card.flowId || detail.nodeId !== card.nodeId) {
    throw new Error('审批记录与卡片标识不匹配，请从原审批通知核对');
  }
}

export async function readWorkflowApproval(card: ApprovalWaitCard, signal?: AbortSignal) {
  const detail = await getWorkflowApproval(card.approvalCardId, signal);
  validateBinding(detail, card);
  return detail;
}

export function voteWorkflowApproval(
  card: ApprovalWaitCard,
  detail: WorkflowApprovalDetail,
  input: ResolveWorkflowApprovalInput,
) {
  validateBinding(detail, card);
  // The cookie-backed endpoint remains the authorization and voting-policy authority.
  return resolveWorkflowApproval(card.approvalCardId, input);
}
