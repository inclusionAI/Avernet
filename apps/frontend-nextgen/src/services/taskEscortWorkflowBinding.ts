import type {
  WorkflowBindingConfig,
  WorkflowBindingPermission,
  WorkflowBindingReleases,
  WorkflowBindingTarget,
} from '@/domain/taskEscortWorkflowBinding';
import { BackendRequestError } from '@/services/backendApi/httpClient';
import { taskEscortWorkflowBindingController as controller } from '@/services/backendApi/workflows/taskEscortWorkflowBindingController';

export type { WorkflowBindingConfig, WorkflowBindingPermission, WorkflowBindingReleases, WorkflowBindingTarget };

export function bindingErrorStatus(error: unknown): number | null {
  return error instanceof BackendRequestError ? error.status ?? null : null;
}

export const taskEscortWorkflowBindingService = Object.freeze({ ...controller });
