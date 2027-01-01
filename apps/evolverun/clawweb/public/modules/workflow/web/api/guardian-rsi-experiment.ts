import { fetchJson } from '@avernet/clawweb-shared/web/api/client'
import type { GuardianRsiExperimentView } from '../../server/contracts/guardian-rsi-experiment.js'

export type { GuardianRsiExperimentView }

type GuardianRsiExperimentQuery = {
  workflowId?: string
  scope?: 'all'
  fromMs?: number
  toMs?: number
}

function queryString(params: GuardianRsiExperimentQuery): string {
  const query = new URLSearchParams()
  if (params.scope) query.set('scope', params.scope)
  if (params.fromMs !== undefined) query.set('fromMs', String(params.fromMs))
  if (params.toMs !== undefined) query.set('toMs', String(params.toMs))
  return query.size ? `?${query}` : ''
}

function path(params: GuardianRsiExperimentQuery): string {
  return params.workflowId
    ? `/api/workflows/${encodeURIComponent(params.workflowId)}/guardian-rsi/experiments${queryString(params)}`
    : `/api/workflows/guardian-rsi/experiments${queryString(params)}`
}

export const guardianRsiExperimentApi = {
  get(params: GuardianRsiExperimentQuery = {}): Promise<{ experiment: GuardianRsiExperimentView }> {
    return fetchJson(path(params))
  },
}
