import { useCallback, useEffect, useId, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { recoveryAccessDenied, runRecoveryApi } from '../../api/run-recovery'
import { useCallbackCompensationIdentity } from '../../hooks/callback-compensation/useCallbackCompensationIdentity'
import { Button } from '../callback-compensation/primitives'
import { RecoveryIcon, RunRecoveryDialog } from './RunRecoveryDialog'

type Props = { workflowId: string; title?: string }

export function RunRecoveryEntry({ workflowId, title }: Props) {
  const identity = useCallbackCompensationIdentity()
  if (!workflowId || !identity) return null
  const key = JSON.stringify([identity.scopeKey, identity.actorId, identity.generation, workflowId])
  return <CapabilityEntry key={key} workflowId={workflowId} title={title} />
}

function CapabilityEntry({ workflowId, title }: Props) {
  const instance = useId()
  const [open, setOpen] = useState(false)
  const [revoked, setRevoked] = useState(false)
  const capabilities = useQuery({
    queryKey: ['run-recovery-capabilities', instance, workflowId],
    queryFn: ({ signal }) => runRecoveryApi.capabilities(workflowId, signal),
    retry: false, gcTime: 0, refetchInterval: 5_000, refetchOnWindowFocus: 'always',
  })
  const deny = useCallback(() => { setOpen(false); setRevoked(true) }, [])
  const authorized = !capabilities.isError && capabilities.data?.allowed === true
  useEffect(() => { if (!authorized) setOpen(false) }, [authorized])
  if (revoked || (capabilities.isError && !recoveryAccessDenied(capabilities.error))) {
    return <Button size="sm" variant="ghost" loading={capabilities.isFetching} onClick={async () => {
      const result = await capabilities.refetch()
      if (!result.isError) setRevoked(false)
    }}>{revoked ? '重新检查批量恢复权限' : '重试加载批量恢复权限'}</Button>
  }
  if (!authorized) return null
  return <>
    <Button aria-haspopup="dialog" size="sm" variant="outline" className="border-primary/30 bg-primary/5 text-primary hover:bg-primary/10"
      onClick={() => setOpen(true)}><RecoveryIcon className="size-3.5" />批量重跑 / 重试</Button>
    {open && <RunRecoveryDialog workflowId={workflowId} title={title} onDenied={deny} onClose={() => setOpen(false)} />}
  </>
}
