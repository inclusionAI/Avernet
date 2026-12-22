import type { BotPermission, VersionListItem, VersionListResponse } from '../types'

export type WorkflowPermissionVersionMode = 'follow' | 'lock'

export type BotPermissionWithVersionConfig = BotPermission & {
  /** Environment of this physical grant row, not a filter on effective ACL. */
  env: string
  bindingEnabled: number | null
  versionMode: WorkflowPermissionVersionMode | null
  /** workflow_deploy_history.id, transmitted as a decimal string. */
  primaryReleaseId: string | null
  /** Next service-Bot publication target; live release is still primaryReleaseId. */
  pendingReleaseId?: string | null
  /** The saved lock no longer belongs to this workflow and cannot be retained. */
  lockUnavailable?: true
  bindingRevision: string | null
}

export type BotPermissionVersionSave = {
  expectedRevision: string | null
  bindingEnabled: number
  versionMode: WorkflowPermissionVersionMode
  primaryReleaseId: string | null
}

export interface BotPermissionRelease extends VersionListItem {
  /** Immutable workflow_deploy_history.id; use this to lock a release. */
  releaseId: string
}

/** Result of GET /api/workflows/:wf/binding-management/releases. */
export interface BotPermissionReleaseListResponse extends VersionListResponse {
  versions: BotPermissionRelease[]
  active: Pick<VersionListItem, 'version' | 'deployNumber' | 'tagName'> | null
}
