import { backendRequest } from '../httpClient';
import type { BackendApiEnvelope } from '../types';

/**
 * 独立 Bot Policy 资源：GET/PATCH /openapi/v1/collaboration/bots/{bot_id}/policy。
 * Owner 单开关，路径带完整 BCS Bot ID；不附加 user_id，敏感写不做网络自动重试，
 * 失败交给当前区域（开关行）自行展示，不投递全局错误提示。
 */
export function requestBotPolicy(id: string, value: boolean | undefined, signal?: AbortSignal) {
  const path = `/openapi/v1/collaboration/bots/${encodeURIComponent(id)}/policy`;
  return backendRequest<BackendApiEnvelope<{ bot_id: string; allow_public_workflow_usage: boolean }>>(path, {
    ...(value === undefined ? { method: 'GET' } : { method: 'PATCH', data: { allow_public_workflow_usage: value } }),
    signal,
    injectUserId: false,
    retryOnTransient: false,
    suppressErrorNotification: true,
  });
}
