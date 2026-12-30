import type { BotServiceMode } from './botWorkshop';

export interface WorkflowBindingTarget {
  botId: string;
  botOwnerId: string;
}

export type WorkflowBindingConfig =
  | { bindingEnabled: 0 | 1; versionMode: 'follow'; primaryReleaseId: null }
  | { bindingEnabled: 0 | 1; versionMode: 'lock'; primaryReleaseId: string };

function isExactId(value: string | undefined): value is string {
  return typeof value === 'string' && value.length > 0 && !/[\s\p{Cc}\p{Cf}*:]/u.test(value);
}

export function resolveWorkflowBindingTarget(botId?: string, ownerId?: string): WorkflowBindingTarget | null {
  if (!botId || !isExactId(ownerId)) return null;
  const [id, suffix, ...rest] = botId.split(':');
  if (!isExactId(id) || rest.length || (suffix !== undefined && suffix !== ownerId)) return null;
  return { botId: id, botOwnerId: ownerId };
}

export function workflowBindingBotRef({ botId, botOwnerId }: WorkflowBindingTarget): string {
  if (!isExactId(botId) || !isExactId(botOwnerId)) throw new Error('Bot 绑定目标无效');
  return `${botId}:${botOwnerId}`;
}

export interface WorkflowBindingPermission extends WorkflowBindingTarget {
  workflowId: string;
  id: number;
  canManageBinding: boolean;
  botType: 'personal' | 'service';
  bindingEnabled: 0 | 1 | null;
  versionMode: WorkflowBindingConfig['versionMode'] | null;
  primaryReleaseId: string | null;
  bindingRevision: string | null;
  /** Service Bot draft for a future publication, not the live lock. */
  pendingReleaseId?: string | null;
  /** Set by the server when the saved release no longer belongs to this workflow. */
  lockUnavailable?: boolean;
}

export interface WorkflowBindingReleaseLabel {
  version: number;
  deployNumber: number;
  tagName: string | null;
}

export interface WorkflowBindingRelease extends WorkflowBindingReleaseLabel {
  releaseId: string;
  isActive: boolean;
}

export interface WorkflowBindingReleases {
  options: WorkflowBindingRelease[];
  active: WorkflowBindingReleaseLabel | null;
}

export type BindingDraft = {
  enabled: boolean;
  mode: WorkflowBindingConfig['versionMode'];
  releaseId: string;
};

/** New locks must come from the published options; the server revalidates an existing lock by ID. */
export function canUseBindingRelease(
  releaseId: string,
  permission: WorkflowBindingPermission | null,
  releases: WorkflowBindingRelease[],
): boolean {
  if (!releaseId) return false;
  if (permission?.versionMode === 'lock' && permission.primaryReleaseId === releaseId)
    return !permission.lockUnavailable;
  if (permission?.pendingReleaseId === releaseId) return true;
  return releases.some((release) => release.releaseId === releaseId);
}

export function retainedLockId(permission: WorkflowBindingPermission | null): string | null {
  return permission?.versionMode === 'lock' && !permission.lockUnavailable ? permission.primaryReleaseId : null;
}

export function bindingVersionPolicy(
  serviceMode: BotServiceMode,
  permission: WorkflowBindingPermission | null,
  releases: WorkflowBindingReleases | null,
) {
  // Workshop can veto an inconsistent scope, but cannot grant access or relax the host's version policy.
  const typeMatches =
    (permission?.botType === 'personal' && serviceMode === 'non-service') ||
    (permission?.botType === 'service' && serviceMode === 'service');
  // Only an authoritative empty history qualifies, not a failed read or an empty filtered picker.
  const neverPublished =
    releases?.active === null && releases.options.length === 0 && permission?.versionMode !== 'lock';
  const options = (releases?.options ?? []).filter(
    (release) => !permission?.lockUnavailable || release.releaseId !== permission.primaryReleaseId,
  );
  // The default can be a rollback or outside the page. Never infer its ID from the newest row or version alone.
  const active = releases?.active;
  const marked = options.filter((release) => release.isActive);
  const activeReleaseId =
    active &&
    marked.length === 1 &&
    marked[0].deployNumber === active.deployNumber &&
    marked[0].version === active.version
      ? marked[0].releaseId
      : null;
  return {
    options,
    activeReleaseId,
    typeMatches,
    canManage: typeMatches && permission?.canManageBinding === true,
    allowFollow: typeMatches && (permission?.botType === 'personal' || neverPublished),
  };
}

type BindingVersionPolicy = ReturnType<typeof bindingVersionPolicy>;

export function changesServiceLock(permission: WorkflowBindingPermission, releaseId: string): boolean {
  return (
    permission.botType === 'service' &&
    permission.versionMode === 'lock' &&
    permission.primaryReleaseId !== null &&
    permission.primaryReleaseId !== releaseId
  );
}

// Re-saving the live lock cancels a draft, even if another editor staged it
// after this card loaded. Never send an untouched fixed-version selection.
export function unchangedServiceLock(permission: WorkflowBindingPermission, config: WorkflowBindingConfig): boolean {
  return (
    permission.botType === 'service' &&
    permission.versionMode === 'lock' &&
    config.versionMode === 'lock' &&
    permission.bindingEnabled === config.bindingEnabled &&
    config.primaryReleaseId === (permission.pendingReleaseId ?? permission.primaryReleaseId)
  );
}

export function toConfig(
  draft: BindingDraft,
  permission: WorkflowBindingPermission | null,
  policy: BindingVersionPolicy,
): WorkflowBindingConfig | null {
  if (!permission || !policy.canManage) return null;
  const bindingEnabled = draft.enabled ? 1 : 0;
  if (draft.mode === 'follow') {
    return policy.allowFollow ? { bindingEnabled, versionMode: 'follow', primaryReleaseId: null } : null;
  }
  if (!canUseBindingRelease(draft.releaseId, permission, policy.options)) return null;
  if (changesServiceLock(permission, draft.releaseId) && (!draft.enabled || permission.bindingEnabled !== 1))
    return null;
  return { bindingEnabled, versionMode: 'lock', primaryReleaseId: draft.releaseId };
}

export function draftFrom(permission: WorkflowBindingPermission | null, policy: BindingVersionPolicy): BindingDraft {
  const locked = permission?.versionMode === 'lock';
  return {
    enabled: permission?.bindingEnabled === 1,
    mode: locked || !policy.allowFollow ? 'lock' : 'follow',
    // A missing or invalid existing pin requires explicit repair, even when the default is selectable.
    releaseId: locked
      ? permission.pendingReleaseId ?? retainedLockId(permission) ?? ''
      : policy.allowFollow
      ? ''
      : policy.activeReleaseId ?? '',
  };
}
