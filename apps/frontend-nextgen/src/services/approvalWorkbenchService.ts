import type {
  ApprovalDetail,
  ApprovalPage,
  ApprovalPrincipal,
  ApprovalResolvePayload,
  ApprovalResolveResult,
  ApprovalSearchParams,
} from '@/domain/approvalWorkbench';
import { approvalWorkbenchController } from '@/services/backendApi/approval/approvalWorkbenchController';

export interface ApprovalWorkbenchService {
  principal(signal?: AbortSignal): Promise<ApprovalPrincipal>;
  search(params: ApprovalSearchParams, signal?: AbortSignal): Promise<ApprovalPage>;
  detail(id: number, signal?: AbortSignal): Promise<ApprovalDetail>;
  resolve(id: number, payload: ApprovalResolvePayload, signal?: AbortSignal): Promise<ApprovalResolveResult>;
}

/** Application boundary; session auth, validation, and write retry policy remain in the controller. */
export const approvalWorkbenchService: ApprovalWorkbenchService = {
  principal: (signal) => approvalWorkbenchController.principal(signal),
  search: (params, signal) => approvalWorkbenchController.search(params, signal),
  detail: (id, signal) => approvalWorkbenchController.detail(id, signal),
  resolve: (id, payload, signal) => approvalWorkbenchController.resolve(id, payload, signal),
};
