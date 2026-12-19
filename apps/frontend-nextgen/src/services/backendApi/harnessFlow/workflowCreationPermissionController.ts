/** Existing workflow permission HTTP contracts; input and receipt validation live in Service. */
import { managementWritePreflight, managementWriteRequest } from './managementWriteController';

export interface WorkflowCreationPermissionGrantDto {
  botOwnerId: string;
  botId: string;
  canView: 1;
  canExecute: 1;
  canEdit: 1;
}

const permissionsPath = (workflowId: string) => `/workflows/${encodeURIComponent(workflowId)}/bot-permissions`;

export const workflowCreationPermissionController = {
  upsert: (
    workflowId: string,
    data: WorkflowCreationPermissionGrantDto,
    requesterUserId: string,
    signal: AbortSignal,
  ) => managementWriteRequest(permissionsPath(workflowId), 'PUT', requesterUserId, signal, { data }),
  permissions: (workflowId: string, requesterUserId: string, signal: AbortSignal) =>
    managementWritePreflight(permissionsPath(workflowId), requesterUserId, signal),
};
