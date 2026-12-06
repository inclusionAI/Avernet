import type {
  ApprovalDetail, ApprovalPage, ApprovalPrincipal, ApprovalResolvePayload, ApprovalResolveResult, ApprovalSearchParams,
} from '@/domain/approvalWorkbench';
import { normalizeApprovalFilters, normalizeApprovalResolvePayload } from '@/domain/approvalWorkbench';
import { approvalId } from '@/domain/approvalWorkbench/validation';
import { backendRequest } from '../httpClient';
import { parseApprovalDetail, parseApprovalPage, parseApprovalPrincipal, parseApprovalResolveResult } from './validators';

export interface ApprovalWorkbenchControllerApi {
  principal(signal?: AbortSignal): Promise<ApprovalPrincipal>;
  search(params: ApprovalSearchParams, signal?: AbortSignal): Promise<ApprovalPage>;
  detail(id: number, signal?: AbortSignal): Promise<ApprovalDetail>;
  resolve(id: number, payload: ApprovalResolvePayload, signal?: AbortSignal): Promise<ApprovalResolveResult>;
}

const BASE = '/openapi/v1/harnessflow/api/approval';

/** Session identity is owned by the server. No user_id/empId inference, fallback, or write retry. */
export const approvalWorkbenchController: ApprovalWorkbenchControllerApi = {
  async principal(signal) {
    return parseApprovalPrincipal(await backendRequest<unknown>(`${BASE}/principal`, {
      method: 'GET', injectUserId: false, signal,
    }));
  },
  async search(params, signal) {
    const normalized = normalizeApprovalFilters(params);
    return parseApprovalPage(await backendRequest<unknown>(`${BASE}/search`, {
      method: 'GET', params: { ...normalized }, injectUserId: false, signal,
    }), normalized);
  },
  async detail(id, signal) {
    approvalId(id);
    return parseApprovalDetail(await backendRequest<unknown>(`${BASE}/workbench/${id}`, {
      method: 'GET', injectUserId: false, signal,
    }), id);
  },
  async resolve(id, payload, signal) {
    approvalId(id);
    const validated = normalizeApprovalResolvePayload(payload);
    return parseApprovalResolveResult(await backendRequest<unknown>(`${BASE}/${id}/resolve/session`, {
      method: 'POST', data: validated, retryOnTransient: false, injectUserId: false, signal,
    }), validated.action);
  },
};
