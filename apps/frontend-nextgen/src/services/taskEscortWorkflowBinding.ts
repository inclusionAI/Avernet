import type {
  WorkflowBindingConfig,
  WorkflowBindingPermission,
  WorkflowBindingReleases,
  WorkflowBindingTarget,
} from '@/domain/taskEscortWorkflowBinding';
import { isAceLoginResponse } from '@/services/backendApi/aceLoginBody';
import { AceLoginRedirectError, BackendRequestError } from '@/services/backendApi/httpClient';
import {
  isEnvelopeSuccessAnyDialect,
  isEnvelopeUnauthenticated,
  type BackendApiEnvelope,
} from '@/services/backendApi/types';
import { taskEscortWorkflowBindingController as controller } from '@/services/backendApi/workflows/taskEscortWorkflowBindingController';

export type { WorkflowBindingConfig, WorkflowBindingPermission, WorkflowBindingReleases, WorkflowBindingTarget };

export function bindingErrorStatus(error: unknown): number | null {
  // A gateway can wrap a denial in HTTP 200. The HTTP client owns prompting; only classify it here.
  if (error instanceof AceLoginRedirectError) return 401;
  if (!(error instanceof BackendRequestError)) return null;
  if (isAceLoginResponse(error.data) || isEnvelopeUnauthenticated(error.data)) return 401;
  const envelope = error.data as BackendApiEnvelope<{ error_code?: unknown }> | undefined;
  if (envelope?.data?.error_code === 'invite_code_required' && !isEnvelopeSuccessAnyDialect(envelope)) return 403;
  return error.status ?? null;
}

export const taskEscortWorkflowBindingService = Object.freeze({ ...controller });
