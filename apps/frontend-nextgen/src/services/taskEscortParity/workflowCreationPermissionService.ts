import { workflowCreationPermissionController as api } from '@/services/backendApi/harnessFlow/workflowCreationPermissionController';

const retryMessage = '工作流已创建，授权未完成，请重试授权。';
const forbiddenIdentifier = /[\p{Cc}\p{Cf}\u2028\u2029*]/u;

function record(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}
function identifier(value: unknown, label: string, trim = false): string {
  // Check before trimming: a trailing newline/tab must not become a valid grant target.
  if (typeof value !== 'string' || !value.trim() || forbiddenIdentifier.test(value)) {
    throw new Error(`${label}无效，请填写明确的工作流、工号和具体 Bot 后重试授权。`);
  }
  return trim ? value.trim() : value;
}
function abortError(): Error {
  const error = new Error('授权请求已取消。');
  error.name = 'AbortError';
  return error;
}
function checkAbort(signal: AbortSignal): void {
  // Abort reasons may contain upstream details; never expose signal.reason.
  if (signal.aborted) throw abortError();
}
function requestError(upstream: unknown): Error {
  const metadata = record(upstream) ? upstream : {};
  if (metadata.name === 'AbortError') return abortError();
  const response = record(metadata.response) ? metadata.response : {};
  const candidate = metadata.status ?? response.status;
  const status =
    metadata.name === 'AceLoginRedirectError'
      ? 401
      : typeof candidate === 'number' && Number.isInteger(candidate) && candidate >= 400 && candidate <= 599
      ? candidate
      : undefined;
  const message =
    status === 401
      ? '工作流已创建，授权未完成，请重新登录后重试授权。'
      : status === 403
      ? '工作流已创建，授权未完成，请联系管理员确认编辑权限后重试授权。'
      : retryMessage;
  // Fresh error/stack, with only a validated status. No message/body/cause/login URL is retained.
  const error = new Error(message);
  return status === undefined ? error : Object.assign(error, { status });
}

export const workflowCreationPermissionService = {
  async grant(
    workflowId: string,
    target: { botOwnerId: string; botId: string },
    requesterUserId: string,
    signal: AbortSignal,
  ): Promise<void> {
    checkAbort(signal);
    const id = identifier(workflowId, '工作流 ID');
    if (id === '.' || id === '..') throw new Error('工作流 ID 无效，请检查后重试授权。');
    if (!record(target)) throw new Error('授权目标无效，请填写工号并选择具体 Bot 后重试授权。');
    const botOwnerId = identifier(target.botOwnerId, '工号', true);
    const botId = identifier(target.botId, 'Bot ID', true);
    const requester = identifier(requesterUserId, '当前登录用户');
    try {
      checkAbort(signal);
      const receipt = await api.upsert(
        id,
        { botOwnerId, botId, canView: 1, canExecute: 1, canEdit: 1 },
        requester,
        signal,
      );
      checkAbort(signal);
      if (!record(receipt) || receipt.ok !== true || 'error' in receipt) throw new Error(retryMessage);
      const permissions = await api.permissions(id, requester, signal);
      checkAbort(signal);
      // GET is cross-environment. Confirm only its returned target configuration, not an
      // effective ACL or a particular physical row/current environment.
      if (
        !Array.isArray(permissions) ||
        !permissions.some(
          (row: unknown) =>
            record(row) &&
            row.botOwnerId === botOwnerId &&
            row.botId === botId &&
            row.canView === 1 &&
            row.canExecute === 1 &&
            row.canEdit === 1,
        )
      )
        throw new Error(retryMessage);
    } catch (error) {
      checkAbort(signal);
      throw requestError(error);
    }
  },
};
