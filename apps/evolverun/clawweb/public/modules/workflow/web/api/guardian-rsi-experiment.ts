import { fetchJson } from '@avernet/clawweb-shared/web/api/client'
import type { GuardianRsiExperimentView, GuardianExperimentExportFormat, GuardianRsiEvidencePackage } from '../../server/contracts/guardian-rsi-experiment.js'

export type { GuardianRsiExperimentView, GuardianExperimentExportFormat, GuardianRsiEvidencePackage }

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
  exportUrl(params: GuardianRsiExperimentQuery & { format?: GuardianExperimentExportFormat } = {}): string {
    const { format, ...query } = params
    const suffix = format ? `export?format=${encodeURIComponent(format)}${queryString(query).replace(/^\?/, '&')}` : `export${queryString(query)}`
    return query.workflowId
      ? `/api/workflows/${encodeURIComponent(query.workflowId)}/guardian-rsi/experiments/${suffix}`
      : `/api/workflows/guardian-rsi/experiments/${suffix}`
  },
}
