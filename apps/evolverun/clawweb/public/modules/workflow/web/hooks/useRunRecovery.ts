import { useId, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { runRecoveryApi as api } from '../api/run-recovery'
import type { RecoveryExecutableScope } from '../types/run-recovery'

/** Each dialog has its own read cache. A submitted preview pins reads to its exact batch ID. */
export function useRunRecoveryBatch(workflowId: string, submittedPreviewId: string | null) {
  const client = useQueryClient()
  const instance = useId()
  const latestKey = ['run-recovery-latest', instance, workflowId] as const
  const detailKey = (batchId: string) => ['run-recovery-batch', instance, workflowId, batchId] as const
  const [dismissedId, setDismissedId] = useState<string | null>(null)
  const latest = useQuery({
    queryKey: latestKey,
    queryFn: ({ signal }) => api.latest(workflowId, signal),
    enabled: !submittedPreviewId,
    retry: false, refetchOnWindowFocus: false, refetchOnReconnect: false, gcTime: 0,
  })
  const selected = !submittedPreviewId && latest.data?.batchId !== dismissedId ? latest.data : null
  const batchId = submittedPreviewId ?? selected?.batchId ?? ''
  const create = useMutation({
    mutationFn: async (previewId: string) => {
      const batch = await api.create(workflowId, previewId)
      if (batch?.batchId !== previewId) throw new Error('Unexpected recovery batch ID')
      return batch
    },
    retry: false, networkMode: 'always',
    onSuccess: (batch) => {
      client.setQueryData(detailKey(batch.batchId), batch)
      void client.invalidateQueries({ queryKey: ['runs', { workflowId }] })
    },
  })
  const stop = useMutation({
    mutationFn: (id: string) => api.stop(workflowId, id),
    retry: false, networkMode: 'always',
    onMutate: (id) => client.cancelQueries({ queryKey: detailKey(id) }),
    onSuccess: (batch) => client.setQueryData(detailKey(batch.batchId), batch),
    onSettled: (_data, _error, id) => { void client.invalidateQueries({ queryKey: detailKey(id) }) },
  })
  const detail = useQuery({
    queryKey: detailKey(batchId),
    queryFn: async ({ signal }) => {
      const batch = await api.batch(workflowId, batchId, signal)
      if (batch?.batchId !== batchId) throw new Error('Unexpected recovery batch ID')
      return batch
    },
    enabled: !!batchId && !create.isPending && !stop.isPending,
    initialData: selected ?? undefined,
    retry: false, gcTime: 0,
    refetchInterval: (query) => query.state.data?.status === 'running' ? 3_000 : false,
  })
  const preview = useMutation({
    mutationFn: (scope: RecoveryExecutableScope) => api.preview(workflowId, scope),
    retry: false, networkMode: 'always',
  })

  function configureNewBatch() {
    if (detail.data) setDismissedId(detail.data.batchId)
    create.reset()
    stop.reset()
  }

  return { latest, detail, preview, create, stop, configureNewBatch }
}
