import { backendRequest } from '../httpClient';

const BASE = '/openapi/v1/harnessflow/api';
export function managementWriteRequest(
  path: string,
  method: 'POST' | 'PUT' | 'DELETE',
  userId: string,
  signal: AbortSignal,
  options: { data?: unknown; params?: Record<string, unknown> } = {},
): Promise<unknown> {
  if (!userId || userId !== userId.trim() || /[\x00-\x1f\x7f]/.test(userId)) throw new Error('缺少明确的用户身份');
  signal.throwIfAborted();
  return backendRequest(`${BASE}${path}`, {
    ...options,
    method,
    injectUserId: false,
    suppressErrorNotification: true,
    retryOnTransient: false,
    headers: { 'Content-Type': 'application/json', 'X-User-Id': userId, 'X-Workflow-Management-CSRF': '1' },
    signal,
  });
}

export function managementWritePreflight(path: string, userId: string, signal: AbortSignal): Promise<unknown> {
  if (!userId || userId !== userId.trim() || /[\x00-\x1f\x7f]/.test(userId)) throw new Error('缺少明确的用户身份');
  signal.throwIfAborted();
  return backendRequest(`${BASE}${path}`, {
    method: 'GET',
    injectUserId: false,
    suppressErrorNotification: true,
    retryOnTransient: false,
    headers: { 'X-User-Id': userId },
    signal,
  });
}
