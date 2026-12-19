import type { BotPermission, VersionListItem } from '@avernet/clawweb-shared/web/types'
import type { BotPermissionReleaseListResponse } from '@avernet/clawweb-shared/web/types/binding-management'

export type ReleaseOptions =
  | { status: 'loading' }
  | { status: 'loaded'; response: BotPermissionReleaseListResponse }
  | { status: 'error'; message: string }

export const primaryInputClass =
  'mt-1 w-full rounded-md border border-gray-300 px-2.5 py-1.5 text-sm focus:border-blue-500 focus:ring-1 focus:ring-blue-500 focus:outline-none'

export const canConfigureVersion = (permission: BotPermission) =>
  Boolean(permission.botId?.trim() && permission.botId.trim() !== '*' && permission.botOwnerId.trim() && permission.botOwnerId.trim() !== '*')

export const releaseLabel = (release: Pick<VersionListItem, 'version' | 'deployNumber' | 'tagName'>) => {
  const tag = release.tagName ? ` ${release.tagName}` : ''
  return `v${release.version} #${release.deployNumber}${tag}`
}

export function isBindingConflict(error: unknown): boolean {
  return error instanceof Error && 'status' in error && error.status === 409
}
