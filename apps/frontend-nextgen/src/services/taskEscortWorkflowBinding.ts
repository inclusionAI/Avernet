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

/** Translate only known binding rejections; never render arbitrary gateway text. */
export function bindingRejectionHint(error: unknown): string | null {
  if (!(error instanceof BackendRequestError) || error.status !== 400) return null;
  const message = (error.data as { message?: unknown } | undefined)?.message;
  switch (message) {
    case '服务 Bot 固定版本需要通过 BOT 发布切换；请先启用现有绑定':
      return '服务 Bot 换版需先启用现有绑定，再保存待发布版本。若已启用，请联系管理员检查 ClawWeb 是否支持版本暂存。';
    case 'Locked release is not selectable for this workflow':
      return '所选版本不属于此工作流或已不可用，请刷新绑定后重新选择已发布版本。';
    case '服务 Bot 必须锁定已发布版本':
    case '服务 Bot 不能将锁定版本改为跟随':
      return '服务 Bot 必须锁定已发布版本，请刷新绑定后重新选版。';
    default:
      return '绑定配置被拒绝，请刷新绑定，核对启用状态和所选版本后重试。';
  }
}

export const taskEscortWorkflowBindingService = Object.freeze({ ...controller });
