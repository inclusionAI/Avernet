import { backendRequest } from '../httpClient';
import { parseResolveInput, parseWorkflowApproval, parseWorkflowApprovalResolution } from './contract';
import type { ResolveWorkflowApprovalInput, WorkflowApprovalDetail, WorkflowApprovalResolution } from './types';
import { approvalCardId } from './validation';

// Same route mapping as harnessFlowController: gateway strips /openapi/v1/harnessflow.
// httpClient does not rewrite /api/approval, which would target the wrong backend.
const BASE = '/openapi/v1/harnessflow/api/approval';

/**
 * Fetch formal details. Before enabling a chat card, the consumer must also compare
 * flowId/nodeId against its marker; the response id is checked here against cardId.
 * isApprover is only an old query hint, not a server-verified authorization signal.
 */
export async function getWorkflowApproval(
  cardId: number | string,
  signal?: AbortSignal,
): Promise<WorkflowApprovalDetail> {
  const id = approvalCardId(cardId);
  const response = await backendRequest<unknown>(`${BASE}/${id}`, {
    method: 'GET',
    injectUserId: false,
    suppressErrorNotification: true,
    signal,
  });
  return parseWorkflowApproval(response, id);
}

/**
 * Record a vote using the Cookie-backed server login, never a chat employee id.
 * `ok` is not terminal approval: countersign policy may leave status pending.
 * Auth, conflict, transport and cancellation errors propagate without replacement.
 */
export async function resolveWorkflowApproval(
  cardId: number | string,
  input: ResolveWorkflowApprovalInput,
): Promise<WorkflowApprovalResolution> {
  const id = approvalCardId(cardId);
  // Whitelisting also strips accidental/forged empId, user_id, userId and authCode.
  const data = parseResolveInput(input);
  const response = await backendRequest<unknown>(`${BASE}/${id}/resolve/session`, {
    method: 'POST',
    data,
    injectUserId: false,
    suppressErrorNotification: true,
  });
  return parseWorkflowApprovalResolution(response, data.action);
}
