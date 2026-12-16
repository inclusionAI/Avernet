import type { BotPermissionUpsert } from '../types'
import type {
  BotPermissionReleaseListResponse,
  BotPermissionVersionSave,
  BotPermissionWithVersionConfig,
} from '../types/binding-management'
import { fetchJson } from './client'

const base = (workflowId: string) => `/api/workflows/${encodeURIComponent(workflowId)}/binding-management`
const permissions = (workflowId: string) => `${base(workflowId)}/permissions`

// Non-simple, management-only marker; do not attach to any legacy API call.
function request<T>(url: string, init: RequestInit = {}) {
  return fetchJson<T>(url, { ...init, headers: { 'X-ClawWeb-Binding-Management': '1' } })
}

export const bindingManagement = {
  list(workflowId: string): Promise<BotPermissionWithVersionConfig[]> {
    return request(permissions(workflowId))
  },
  create(workflowId: string, data: BotPermissionUpsert): Promise<{ ok: boolean; permissionId: number }> {
    return request(permissions(workflowId), { method: 'POST', body: JSON.stringify(data) })
  },
  delete(workflowId: string, permissionId: number): Promise<{ ok: boolean }> {
    return request(`${permissions(workflowId)}/${permissionId}`, { method: 'DELETE' })
  },
  listReleases(workflowId: string, limit = 50): Promise<BotPermissionReleaseListResponse> {
    return request(`${base(workflowId)}/releases?limit=${limit}`)
  },
  saveAccess(workflowId: string, permissionId: number, data: Pick<BotPermissionUpsert, 'canView' | 'canExecute' | 'canEdit'>): Promise<{ ok: boolean }> {
    return request(`${permissions(workflowId)}/${permissionId}/access`, { method: 'PUT', body: JSON.stringify(data) })
  },
  saveVersionConfig(workflowId: string, permissionId: number, data: BotPermissionVersionSave): Promise<BotPermissionWithVersionConfig & { ok: boolean; permissionId: number }> {
    return request(`${permissions(workflowId)}/${permissionId}/version-config`, { method: 'PUT', body: JSON.stringify(data) })
  },
}
