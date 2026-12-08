import type {
  ManagementCallbackWrite,
  ManagementNotificationWrite,
  ManagementPermissionWrite,
  ManagementPolicyWrite,
} from '@/domain/taskEscortParity/managementWriteTypes';
import {
  managementWritePreflight,
  managementWriteRequest,
} from '@/services/backendApi/harnessFlow/managementWriteController';
import { count, identity, object } from './managementValidation';

const segment = (value: string) => {
  if (!value || value !== value.trim() || value === '.' || value === '..' || /[\x00-\x1f\x7f]/.test(value))
    throw new Error('无效的工作流或配置标识');
  return encodeURIComponent(value);
};
const workflow = (id: string) => `/workflows/${segment(id)}`;
const callback = (id: string, configId: string) => `${workflow(id)}/callback-configs/${segment(configId)}`;
const restore = (id: string, deployNumber: number) =>
  `${workflow(id)}/history/by-deploy/${count(deployNumber)}/restore`;
const policy = (id: string) => `/task-guard/workflows/${segment(id)}`;
const facade = (command: string) => `/facades/${segment(command)}`;

export class ManagementWriteError extends Error {
  constructor(message: string, readonly status?: number) {
    super(message);
    this.name = 'ManagementWriteError';
  }
}

const messages: Record<number, string> = {
  400: '配置无效，请检查填写内容',
  401: '身份已失效，请重新登录',
  403: '无权执行此操作，请检查工作流编辑权限',
  404: '记录不存在或已删除，请刷新',
  409: '配置已变化或与现有记录冲突，请刷新后确认',
  503: '服务暂不可用，请刷新后再试',
};
const safeCodes: Record<string, string> = {
  WORKFLOW_RETIREMENT_REQUIRED: '此工作流曾部署或关联 Pack，不能在此删除。请使用正式下线流程。',
  ACTIVE_DEPLOYMENT_REQUIRED: '没有可确认的激活版本，无法安全恢复草稿。',
  CALLBACK_MANAGEMENT_UNAVAILABLE: 'HTTP 回调的投递安全检查尚未启用，暂不支持新增或编辑。',
};
const uncertain = '未能确认操作结果，请先刷新查看服务端状态';

async function write(
  load: () => Promise<unknown>,
  verify: (receipt: Record<string, unknown>) => boolean,
): Promise<void> {
  try {
    if (!verify(object(await load()))) throw new Error('无效的写入回执');
  } catch (error) {
    const value = error as { status?: unknown; data?: { code?: unknown } } | null;
    const status = typeof value?.status === 'number' ? value.status : undefined;
    // Upstream errors may echo config or credentials. Never pass bodies through to UI.
    const code = value?.data?.code;
    const hint = typeof code === 'string' && Object.hasOwn(safeCodes, code) ? safeCodes[code] : undefined;
    throw new ManagementWriteError(hint ?? (status ? messages[status] ?? uncertain : uncertain), status);
  }
}
const ok = (receipt: Record<string, unknown>) => receipt.ok === true;
const matches = (id: string, check: (receipt: Record<string, unknown>) => boolean) => (r: Record<string, unknown>) => {
  identity(r.workflowId, id);
  return check(r);
};

export const managementWrites = {
  upsertPermission: (id: string, user: string, input: ManagementPermissionWrite, signal: AbortSignal) =>
    write(
      () =>
        managementWriteRequest(`${workflow(id)}/bot-permissions`, 'PUT', user, signal, {
          data: {
            botOwnerId: input.botOwnerId,
            botId: input.botId,
            canView: input.canView ? 1 : 0,
            canExecute: input.canExecute ? 1 : 0,
            canEdit: input.canEdit ? 1 : 0,
          },
        }),
      ok,
    ),
  removePermission: (
    id: string,
    user: string,
    input: { id: number; botOwnerId: string; botId: string | null },
    signal: AbortSignal,
  ) =>
    write(
      () =>
        managementWriteRequest(`${workflow(id)}/bot-permissions`, 'DELETE', user, signal, {
          params: { permissionId: count(input.id), botOwnerId: input.botOwnerId, botId: input.botId ?? '' },
        }),
      ok,
    ),
  bindFacade: (id: string, user: string, input: { command: string; remark?: string }, signal: AbortSignal) =>
    write(
      () => managementWriteRequest('/facades', 'POST', user, signal, { data: { ...input, workflowId: id } }),
      matches(id, (r) => r.command === input.command),
    ),
  updateFacade: (id: string, user: string, input: { command: string; remark: string }, signal: AbortSignal) =>
    write(
      () =>
        managementWriteRequest(facade(input.command), 'PUT', user, signal, {
          data: { workflowId: id, remark: input.remark },
        }),
      matches(id, (r) => r.command === input.command),
    ),
  unbindFacade: (id: string, user: string, input: { command: string }, signal: AbortSignal) =>
    write(
      () => managementWriteRequest(facade(input.command), 'DELETE', user, signal, { params: { workflowId: id } }),
      (r) => r.affected === true,
    ),
  savePolicy: (id: string, user: string, input: ManagementPolicyWrite, signal: AbortSignal) =>
    write(
      () => managementWriteRequest(`${policy(id)}/auto-analysis`, 'PUT', user, signal, { data: input }),
      matches(id, (r) => Number.isSafeInteger(r.version) && typeof r.enabled === 'boolean'),
    ),
  retryAutomation: (id: string, user: string, input: { jobId: string }, signal: AbortSignal) =>
    write(
      () => managementWriteRequest(`${policy(id)}/automation-retry`, 'POST', user, signal, { data: input }),
      matches(id, (r) => Array.isArray(r.jobs)),
    ),
  saveNotification: (id: string, user: string, input: ManagementNotificationWrite, signal: AbortSignal) =>
    write(
      () => managementWriteRequest(`${workflow(id)}/notification-config`, 'PUT', user, signal, { data: input }),
      ok,
    ),
  deleteNotification: (id: string, user: string, signal: AbortSignal) =>
    write(() => managementWriteRequest(`${workflow(id)}/notification-config`, 'DELETE', user, signal), ok),
  createCallback: (id: string, user: string, input: ManagementCallbackWrite, signal: AbortSignal) =>
    write(
      () => managementWriteRequest(`${workflow(id)}/callback-configs`, 'POST', user, signal, { data: input }),
      matches(id, (r) => typeof r.configId === 'string' && !!r.configId),
    ),
  updateCallback: (
    id: string,
    user: string,
    input: { configId: string; changes: Partial<ManagementCallbackWrite> },
    signal: AbortSignal,
  ) =>
    write(
      () => managementWriteRequest(callback(id, input.configId), 'PUT', user, signal, { data: input.changes }),
      matches(id, (r) => r.configId === input.configId),
    ),
  deleteCallback: (id: string, user: string, input: { configId: string }, signal: AbortSignal) =>
    write(() => managementWriteRequest(callback(id, input.configId), 'DELETE', user, signal), ok),
  restoreToken: async (id: string, user: string, deployNumber: number, signal: AbortSignal): Promise<string> => {
    let confirmation = '';
    await write(
      () => managementWritePreflight(restore(id, deployNumber), user, signal),
      matches(id, (r) => {
        if (
          r.restoredFromDeployNumber !== deployNumber ||
          typeof r.draftToken !== 'string' ||
          !/^[a-f0-9]{64}$/.test(r.draftToken)
        )
          return false;
        confirmation = r.draftToken;
        return true;
      }),
    );
    return confirmation;
  },
  rollback: (id: string, user: string, deployNumber: number, expectedDraftToken: string, signal: AbortSignal) =>
    write(
      () => managementWriteRequest(restore(id, deployNumber), 'POST', user, signal, { data: { expectedDraftToken } }),
      matches(id, (r) => r.restoredFromDeployNumber === deployNumber && r.restored === true),
    ),
  deleteWorkflow: (id: string, user: string, signal: AbortSignal) =>
    write(() => managementWriteRequest(workflow(id), 'DELETE', user, signal), matches(id, ok)),
};
