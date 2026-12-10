/** Existing workflow permission HTTP contracts; input and receipt validation live in Service. */
import { backendRequest } from '../httpClient';

export interface WorkflowCreationPermissionGrantDto {
  botOwnerId: string;
  botId: string;
  canView: 1;
  canExecute: 1;
  canEdit: 1;
}

function send(
  workflowId: string,
  method: 'PUT' | 'GET',
  requesterUserId: string,
  signal: AbortSignal,
  data?: WorkflowCreationPermissionGrantDto,
): Promise<unknown> {
  return backendRequest(`/openapi/v1/harnessflow/api/workflows/${encodeURIComponent(workflowId)}/bot-permissions`, {
    method,
    params: { user_id: requesterUserId },
    // The backend resolves actors from headers/cookies, not the query or edited grant owner.
    headers: {
      'X-User-Id': requesterUserId,
      ...(method === 'PUT' ? { 'Content-Type': 'application/json', 'X-Workflow-Management-CSRF': '1' } : {}),
    },
    injectUserId: false,
    retryOnTransient: false,
    suppressErrorNotification: true,
    signal,
    ...(data === undefined ? {} : { data }),
  });
}

export const workflowCreationPermissionController = {
  upsert: (
    workflowId: string,
    data: WorkflowCreationPermissionGrantDto,
    requesterUserId: string,
    signal: AbortSignal,
  ) => send(workflowId, 'PUT', requesterUserId, signal, data),
  permissions: (workflowId: string, requesterUserId: string, signal: AbortSignal) =>
    send(workflowId, 'GET', requesterUserId, signal),
};
