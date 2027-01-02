import { fetchJson } from '@avernet/clawweb-shared/web/api/client'
import type { GuardianRepairEpisode, GuardianRepairEpisodeDetail, GuardianRepairEpisodeListItem, GuardianRepairEpisodeStats, GuardianMechanismRevision } from '../../server/contracts/guardian-rsi.js'

export type { GuardianRepairEpisode, GuardianRepairEpisodeDetail, GuardianRepairEpisodeListItem, GuardianRepairEpisodeStats, GuardianMechanismRevision }

type GuardianRsiQuery = {
  workflowId?: string
  flowId?: string
  scope?: 'all'
  fromMs?: number
  toMs?: number
  limit?: number
  offset?: number
}

function queryString(params: GuardianRsiQuery): string {
  const query = new URLSearchParams()
  if (params.scope) query.set('scope', params.scope)
  if (params.flowId) query.set('flowId', params.flowId)
  if (params.fromMs !== undefined) query.set('fromMs', String(params.fromMs))
  if (params.toMs !== undefined) query.set('toMs', String(params.toMs))
  if (params.limit !== undefined) query.set('limit', String(params.limit))
  if (params.offset !== undefined) query.set('offset', String(params.offset))
  return query.size ? `?${query}` : ''
}

function scopePath(params: GuardianRsiQuery, suffix: string): string {
  return params.workflowId
    ? `/api/workflows/${encodeURIComponent(params.workflowId)}/guardian-rsi/${suffix}`
    : `/api/workflows/guardian-rsi/${suffix}`
}

export const guardianRsiApi = {
  getStats(params: Omit<GuardianRsiQuery, 'limit' | 'offset'> = {}): Promise<{ stats: GuardianRepairEpisodeStats }> {
    return fetchJson(scopePath(params, `stats${queryString(params)}`))
  },
  getMechanisms(params: Pick<GuardianRsiQuery, 'workflowId' | 'scope'> = {}): Promise<{ mechanisms: GuardianMechanismRevision[] }> {
    return fetchJson(scopePath(params, `mechanisms${queryString(params)}`))
  },
  listEpisodes(params: GuardianRsiQuery = {}): Promise<{ episodes: GuardianRepairEpisodeListItem[]; total: number; limit: number; offset: number }> {
    return fetchJson(scopePath(params, `episodes${queryString(params)}`))
  },
  getEpisode(episodeId: string, params: Pick<GuardianRsiQuery, 'workflowId' | 'scope'> = {}): Promise<{ episode: GuardianRepairEpisodeDetail }> {
    return fetchJson(scopePath(params, `episodes/${encodeURIComponent(episodeId)}${queryString(params)}`))
  },
}
