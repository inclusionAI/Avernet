export interface WorkflowBindingTarget {
  botId: string;
  botOwnerId: string;
}

export type WorkflowBindingConfig =
  | { bindingEnabled: 0 | 1; versionMode: 'follow'; primaryReleaseId: null }
  | { bindingEnabled: 0 | 1; versionMode: 'lock'; primaryReleaseId: string };

function isExactId(value: string | undefined): value is string {
  return Boolean(value && !/[\s\p{Cc}\p{Cf}*:]/u.test(value));
}

export function resolveWorkflowBindingTarget(botId?: string, ownerId?: string): WorkflowBindingTarget | null {
  if (!botId || !isExactId(ownerId)) return null;
  const [id, suffix, ...rest] = botId.split(':');
  if (!isExactId(id) || rest.length || (suffix !== undefined && suffix !== ownerId)) return null;
  return { botId: id, botOwnerId: ownerId };
}

export interface WorkflowBindingPermission extends WorkflowBindingTarget {
  workflowId: string;
  id: number;
  bindingEnabled: 0 | 1 | null;
  versionMode: WorkflowBindingConfig['versionMode'] | null;
  primaryReleaseId: string | null;
  bindingRevision: string | null;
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
  return releases.some((release) => release.releaseId === releaseId);
}

export function retainedLockId(permission: WorkflowBindingPermission | null): string | null {
  return permission?.versionMode === 'lock' && !permission.lockUnavailable ? permission.primaryReleaseId : null;
}

export function toConfig(
  draft: BindingDraft,
  permission: WorkflowBindingPermission | null,
  releases: WorkflowBindingRelease[],
): WorkflowBindingConfig | null {
  const bindingEnabled = draft.enabled ? 1 : 0;
  if (draft.mode === 'follow') return { bindingEnabled, versionMode: 'follow', primaryReleaseId: null };
  if (!canUseBindingRelease(draft.releaseId, permission, releases)) return null;
  return { bindingEnabled, versionMode: 'lock', primaryReleaseId: draft.releaseId };
}

export function draftFrom(permission: WorkflowBindingPermission | null): BindingDraft {
  return {
    enabled: permission?.bindingEnabled === 1,
    mode: permission?.versionMode ?? 'follow',
    releaseId: retainedLockId(permission) ?? '',
  };
}
