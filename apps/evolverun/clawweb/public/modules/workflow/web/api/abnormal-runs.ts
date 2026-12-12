import { useQuery } from '@tanstack/react-query'
import type { AbnormalRunKind, AbnormalRunsResponse } from '../../shared/abnormal-runs.js'
import { readOnlyJson } from './read-only-json'

type ScanFilters = {
  kind: AbnormalRunKind
  flowThresholdSeconds: number
  query: string
  cursor: string | null
}

export function useAbnormalRuns(workflowId: string, filters: ScanFilters) {
  const { kind, query, cursor } = filters
  const flowThresholdSeconds = kind === 'node-long-running' ? undefined : filters.flowThresholdSeconds
  return useQuery({
    queryKey: ['workflow-abnormal-runs', workflowId, kind, flowThresholdSeconds, query, cursor],
    queryFn: ({ signal }) => {
      const params = new URLSearchParams({ limit: '20' })
      // Keep the node-only tab usable on older replicas that reject both new fields.
      if (flowThresholdSeconds !== undefined) {
        params.set('kind', kind)
        params.set('flowThresholdSeconds', String(flowThresholdSeconds))
      }
      if (query) params.set('query', query)
      if (cursor !== null) params.set('cursor', cursor)
      return readOnlyJson<AbnormalRunsResponse>(`/api/workflows/${encodeURIComponent(workflowId)}/abnormal-runs?${params}`, signal)
    },
    staleTime: 0,
    retry: false,
    // Reopening the subtab deliberately checks the current permissions.
    refetchOnMount: 'always',
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  })
}
