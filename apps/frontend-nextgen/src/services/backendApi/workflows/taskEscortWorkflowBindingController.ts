import { backendRequest } from '../httpClient';

import {
  changesServiceLock,
  unchangedServiceLock,
  workflowBindingBotRef,
  type WorkflowBindingConfig,
  type WorkflowBindingPermission,
  type WorkflowBindingRelease,
  type WorkflowBindingReleaseLabel,
  type WorkflowBindingReleases,
  type WorkflowBindingTarget,
} from '@/domain/taskEscortWorkflowBinding';

function bindingPath(workflowId: string): string {
  if (!workflowId.trim() || workflowId === '.' || workflowId === '..') throw new Error('工作流 ID 无效');
  return `/api/workflows/${encodeURIComponent(workflowId)}/binding-management`;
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
  const {
    id,
    botType,
    canManageBinding,
    bindingEnabled,
    versionMode,
    primaryReleaseId,
    pendingReleaseId,
    bindingRevision,
    lockUnavailable,
  } = row;
  if (
    row.botId !== target.botId ||
    row.botOwnerId !== target.botOwnerId ||
    (row.workflowId !== undefined && row.workflowId !== workflowId) ||
    (botType !== 'personal' && botType !== 'service') ||
    typeof canManageBinding !== 'boolean' ||
    typeof id !== 'number' ||
    !Number.isSafeInteger(id) ||
    id <= 0 ||
    (bindingEnabled !== 0 && bindingEnabled !== 1 && bindingEnabled !== null) ||
    (versionMode !== 'follow' && versionMode !== 'lock' && versionMode !== null) ||
    (primaryReleaseId !== null && !isReleaseId(primaryReleaseId)) ||
    (pendingReleaseId !== undefined &&
      pendingReleaseId !== null &&
      (!isReleaseId(pendingReleaseId) ||
        botType !== 'service' ||
        versionMode !== 'lock' ||
        bindingEnabled !== 1 ||
        !primaryReleaseId ||
        pendingReleaseId === primaryReleaseId ||
        !bindingRevision)) ||
    (bindingRevision !== null && !isBindingRevision(bindingRevision)) ||
    (lockUnavailable !== undefined && typeof lockUnavailable !== 'boolean') ||
    (lockUnavailable === true && versionMode !== 'lock')
  ) {
    throw new Error('工作流绑定数据无效');
  }
  return {
    ...target,
    workflowId,
    id,
    botType,
    canManageBinding,
    bindingEnabled,
    versionMode,
    primaryReleaseId,
    pendingReleaseId,
    bindingRevision,
    lockUnavailable,
  };
}

const requestOptions = {
  injectUserId: false, // Only the host can verify the ClawWeb actor; do not send a caller-supplied identity.
  suppressErrorNotification: true,
  handleHttp401Locally: true, // Missing ClawWeb identity must not block the existing DAG editor.
  headers: { 'Cache-Control': 'no-store', 'X-ClawWeb-Binding-Management': '1' },
} as const;

async function getPermission(workflowId: string, target: WorkflowBindingTarget, signal: AbortSignal) {
  const rows = await backendRequest<unknown>(`${bindingPath(workflowId)}/permissions`, {
    ...requestOptions,
    method: 'GET',
    params: { botRef: workflowBindingBotRef(target) },
    signal,
  });
  if (!Array.isArray(rows)) throw new Error('工作流权限列表无效');
  if (!rows.length) return null;
  // An unscoped ACL from an older host is not evidence of a current grant, even if one row matches.
  if (rows.length !== 1 || !isRecord(rows[0])) throw new Error('工作流权限列表无效');
  return parsePermission(rows[0], workflowId, target);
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

async function getReleases(
  workflowId: string,
  target: WorkflowBindingTarget,
  signal: AbortSignal,
): Promise<WorkflowBindingReleases> {
  const result = await backendRequest<unknown>(`${bindingPath(workflowId)}/releases`, {
    ...requestOptions,
    method: 'GET',
    signal,
    params: { limit: 100, botRef: workflowBindingBotRef(target) },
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
    permission.canManageBinding !== true ||
    (permission.botType !== 'personal' && permission.botType !== 'service') ||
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
  if (unchangedServiceLock(permission, config)) throw new Error('绑定版本未修改');
  const staging = versionMode === 'lock' && changesServiceLock(permission, primaryReleaseId);
  if (staging && (permission.bindingEnabled !== 1 || bindingEnabled !== 1 || !expectedRevision)) {
    throw new Error('请先单独启用现有绑定，再更换锁定版本');
  }
  const result = await backendRequest<unknown>(
    `${bindingPath(workflowId)}/permissions/${permission.id}/version-config`,
    {
      ...requestOptions,
      method: 'PUT',
      params: { botRef: workflowBindingBotRef(target) },
      signal,
      data: { bindingEnabled, versionMode, primaryReleaseId, expectedRevision },
    },
  );
  if (
    !isRecord(result) ||
    result.ok !== true ||
    result.permissionId !== permission.id ||
    !isBindingRevision(result.bindingRevision)
  )
    throw new Error('未确认绑定保存');
  // Staging and cancellation leave the live lock and its revision untouched.
  // Require the explicit draft receipt, not just an unchanged revision.
  const liveId = staging ? permission.primaryReleaseId : primaryReleaseId;
  const pendingId = staging ? primaryReleaseId : null;
  const draftOnly =
    staging ||
    (permission.pendingReleaseId &&
      permission.botType === 'service' &&
      permission.versionMode === 'lock' &&
      versionMode === 'lock' &&
      permission.primaryReleaseId !== null &&
      permission.bindingEnabled === bindingEnabled);
  const savedRevision = result.bindingRevision;
  if (draftOnly) {
    if (
      savedRevision !== expectedRevision ||
      result.pendingReleaseId !== pendingId ||
      result.primaryReleaseId !== liveId ||
      result.bindingEnabled !== bindingEnabled ||
      result.versionMode !== versionMode
    ) {
      throw new Error('未确认绑定草稿保存');
    }
  } else if (
    savedRevision === expectedRevision ||
    (result.pendingReleaseId !== undefined && result.pendingReleaseId !== null)
  ) {
    throw new Error('未确认绑定保存');
  }
  if (signal.aborted) throw new Error('已取消绑定读回');
  const saved = await getPermission(workflowId, target, signal);
  if (
    !saved ||
    saved.id !== permission.id ||
    saved.botType !== permission.botType ||
    saved.bindingRevision !== savedRevision ||
    saved.bindingEnabled !== bindingEnabled ||
    saved.versionMode !== versionMode ||
    saved.primaryReleaseId !== liveId ||
    (draftOnly
      ? saved.pendingReleaseId !== pendingId
      : saved.pendingReleaseId !== undefined && saved.pendingReleaseId !== null)
  )
    throw new Error('未确认绑定保存结果');
  return saved;
}

export const taskEscortWorkflowBindingController = { getPermission, getReleases, saveConfig };
