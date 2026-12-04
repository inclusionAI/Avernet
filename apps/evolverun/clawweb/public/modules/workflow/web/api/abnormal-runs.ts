import { useQuery } from '@tanstack/react-query'
import type { AbnormalRunsResponse } from '../../shared/abnormal-runs.js'
import { readOnlyJson } from './read-only-json'

export function useAbnormalRuns(workflowId: string, query: string, cursor: string | null) {
  return useQuery({
    queryKey: ['workflow-abnormal-runs', workflowId, query, cursor],
    queryFn: ({ signal }) => {
      const params = new URLSearchParams({ limit: '20' })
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
