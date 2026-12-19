import { backendRequest } from '../httpClient';

import type {
  WorkflowBindingConfig,
  WorkflowBindingPermission,
  WorkflowBindingRelease,
  WorkflowBindingReleaseLabel,
  WorkflowBindingReleases,
  WorkflowBindingTarget,
} from '@/domain/taskEscortWorkflowBinding';

function bindingPath(workflowId: string): string {
  if (!workflowId.trim() || workflowId === '.' || workflowId === '..') throw new Error('工作流 ID 无效');
  return `/api/workflows/${encodeURIComponent(workflowId)}/binding-management`;
}

function isExactId(value: string | undefined): value is string {
  return Boolean(value && !/[\s\p{Cc}\p{Cf}*:]/u.test(value));
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

function isReleaseId(value: unknown): value is string {
  return typeof value === 'string' && /^\d+$/.test(value);
}

function isBindingRevision(value: unknown): value is string {
  return typeof value === 'string' && /^[1-9]\d{0,18}$/.test(value);
}

function parsePermission(
  row: Record<string, unknown>,
  workflowId: string,
  target: WorkflowBindingTarget,
): WorkflowBindingPermission {
  const { id, bindingEnabled, versionMode, primaryReleaseId, bindingRevision, lockUnavailable } = row;
  if (
    typeof id !== 'number' ||
    !Number.isSafeInteger(id) ||
    id <= 0 ||
    (bindingEnabled !== 0 && bindingEnabled !== 1 && bindingEnabled !== null) ||
    (versionMode !== 'follow' && versionMode !== 'lock' && versionMode !== null) ||
    (primaryReleaseId !== null && !isReleaseId(primaryReleaseId)) ||
    (bindingRevision !== null && !isBindingRevision(bindingRevision)) ||
    (lockUnavailable !== undefined && typeof lockUnavailable !== 'boolean') ||
    (lockUnavailable === true && versionMode !== 'lock')
  ) {
    throw new Error('工作流绑定数据无效');
  }
  return { ...target, workflowId, id, bindingEnabled, versionMode, primaryReleaseId, bindingRevision, lockUnavailable };
}

const requestOptions = {
  injectUserId: false, // Only the host can verify the ClawWeb actor; do not send a caller-supplied identity.
  suppressErrorNotification: true,
  handleHttp401Locally: true, // Missing ClawWeb identity must not block the existing DAG editor.
  headers: { 'Cache-Control': 'no-store', 'X-ClawWeb-Binding-Management': '1' },
} as const;

async function getPermission(workflowId: string, target: WorkflowBindingTarget, signal: AbortSignal) {
  if (!isExactId(target.botId) || !isExactId(target.botOwnerId)) throw new Error('Bot 绑定目标无效');
  const rows = await backendRequest<unknown>(`${bindingPath(workflowId)}/permissions`, {
    ...requestOptions,
    method: 'GET',
    signal,
  });
  if (!Array.isArray(rows)) throw new Error('工作流权限列表无效');
  const matches = rows.filter(
    (row): row is Record<string, unknown> =>
      isRecord(row) && row.botId === target.botId && row.botOwnerId === target.botOwnerId,
  );
  if (matches.length > 1) throw new Error('工作流存在重复的 Bot 权限记录');
  return matches.length ? parsePermission(matches[0], workflowId, target) : null;
}

function parseReleaseLabel(value: unknown): WorkflowBindingReleaseLabel {
  if (!isRecord(value)) throw new Error('工作流发布记录无效');
  const { version, deployNumber, tagName } = value;
  if (
    typeof version !== 'number' ||
    !Number.isSafeInteger(version) ||
    typeof deployNumber !== 'number' ||
    !Number.isSafeInteger(deployNumber) ||
    (tagName !== null && typeof tagName !== 'string')
  )
    throw new Error('工作流发布记录无效');
  return { version, deployNumber, tagName };
}

function parseRelease(value: unknown): WorkflowBindingRelease {
  if (!isRecord(value) || !isReleaseId(value.releaseId) || typeof value.isActive !== 'boolean') {
    throw new Error('工作流发布记录无效');
  }
  return { ...parseReleaseLabel(value), releaseId: value.releaseId, isActive: value.isActive };
}

async function getReleases(workflowId: string, signal: AbortSignal): Promise<WorkflowBindingReleases> {
  const result = await backendRequest<unknown>(`${bindingPath(workflowId)}/releases`, {
    ...requestOptions,
    method: 'GET',
    signal,
    params: { limit: 100 },
  });
  if (!isRecord(result) || result.workflowId !== workflowId || !Array.isArray(result.versions)) {
    throw new Error('工作流版本列表无效');
  }
  const releases = result.versions.map(parseRelease);
  if (new Set(releases.map((release) => release.releaseId)).size !== releases.length) {
    throw new Error('工作流存在重复的发布记录');
  }
  const options = releases.sort((a, b) => b.deployNumber - a.deployNumber);
  // The actual default can be outside the selectable options (e.g. a rollback).
  const active = result.active === null ? null : parseReleaseLabel(result.active);
  return { options, active };
}

async function saveConfig(
  workflowId: string,
  target: WorkflowBindingTarget,
  permission: WorkflowBindingPermission,
  config: WorkflowBindingConfig,
  signal: AbortSignal,
): Promise<WorkflowBindingPermission> {
  const expectedRevision = permission.bindingRevision;
  if (
    !isExactId(target.botId) ||
    !isExactId(target.botOwnerId) ||
    permission.workflowId !== workflowId ||
    permission.botId !== target.botId ||
    permission.botOwnerId !== target.botOwnerId ||
    !Number.isSafeInteger(permission.id) ||
    permission.id <= 0 ||
    (config.versionMode === 'lock' && !isReleaseId(config.primaryReleaseId))
  )
    throw new Error('Bot 绑定目标或版本无效');
  if (expectedRevision !== null && !isBindingRevision(expectedRevision)) throw new Error('工作流绑定版本无效');

  const { bindingEnabled, versionMode, primaryReleaseId } = config;
  if (versionMode === 'lock' && permission.lockUnavailable && primaryReleaseId === permission.primaryReleaseId) {
    throw new Error('原锁定版本不属于当前工作流，请重新选版');
  }
  const result = await backendRequest<unknown>(
    `${bindingPath(workflowId)}/permissions/${permission.id}/version-config`,
    {
      ...requestOptions,
      method: 'PUT',
      signal,
      data: { bindingEnabled, versionMode, primaryReleaseId, expectedRevision },
    },
  );
  if (
    !isRecord(result) ||
    result.ok !== true ||
    result.permissionId !== permission.id ||
    !isBindingRevision(result.bindingRevision) ||
    result.bindingRevision === expectedRevision
  )
    throw new Error('未确认绑定保存');
  const savedRevision = result.bindingRevision;
  if (signal.aborted) throw new Error('已取消绑定读回');
  const saved = await getPermission(workflowId, target, signal);
  if (
    !saved ||
    saved.id !== permission.id ||
    saved.bindingRevision !== savedRevision ||
    saved.bindingEnabled !== bindingEnabled ||
    saved.versionMode !== versionMode ||
    saved.primaryReleaseId !== primaryReleaseId
  )
    throw new Error('未确认绑定保存结果');
  return saved;
}

export const taskEscortWorkflowBindingController = { getPermission, getReleases, saveConfig };
