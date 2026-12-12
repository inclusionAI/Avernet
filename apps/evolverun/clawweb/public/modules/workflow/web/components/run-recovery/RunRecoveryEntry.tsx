import { useCallback, useEffect, useId, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { recoveryAccessDenied, runRecoveryApi } from '../../api/run-recovery'
import { useCallbackCompensationIdentity } from '../../hooks/callback-compensation/useCallbackCompensationIdentity'
import { Button } from '../callback-compensation/primitives'
import { recoveryDialogTitle, RecoveryIcon } from './RecoveryDialogHeader'
import { RunRecoveryDirectDialog } from './RunRecoveryDirectDialog'
import { RunRecoveryDialog } from './RunRecoveryDialog'
import { RunRecoveryReadOnlyDialog } from './RunRecoveryReadOnlyDialog'

type Props = { workflowId: string; title?: string }
type RecoveryDialogMode = 'preview' | 'range-preview' | 'direct' | 'single-round' | 'entire-range' | 'execute'

export function RunRecoveryEntry({ workflowId, title }: Props) {
  const identity = useCallbackCompensationIdentity()
  if (!workflowId || !identity) return null
  const key = JSON.stringify([identity.scopeKey, identity.actorId, identity.generation, workflowId])
  return <CapabilityEntry key={key} workflowId={workflowId} title={title} />
}

function CapabilityEntry({ workflowId, title }: Props) {
  const instance = useId()
  const [openKey, setOpenKey] = useState<string | null>(null)
  const [revoked, setRevoked] = useState(false)
  const capabilities = useQuery({
    queryKey: ['run-recovery-capabilities', instance, workflowId],
    queryFn: ({ signal }) => runRecoveryApi.capabilities(workflowId, signal),
    retry: false, gcTime: 0, refetchInterval: 5_000, refetchOnWindowFocus: 'always',
  })
  const close = useCallback(() => setOpenKey(null), [])
  const deny = useCallback(() => { close(); setRevoked(true) }, [close])
  const previewOnly = capabilities.data?.previewOnly === true
  const direct = capabilities.data?.directSend === true
  const singleRoundOnly = capabilities.data?.singleRoundOnly === true
  const entireRange = capabilities.data?.entireRange === true
  const messageDelivery = !previewOnly && capabilities.data?.deliveryMode === 'openclaw-message'
  const retryInNewSession = direct && messageDelivery && capabilities.data?.retryInNewSession === true
  const authorized = !capabilities.isError && capabilities.data?.allowed === true
    && (previewOnly || !direct || (singleRoundOnly && messageDelivery))
  const mode: RecoveryDialogMode = previewOnly ? (entireRange ? 'range-preview' : 'preview')
    : direct ? 'direct' : entireRange ? 'entire-range' : singleRoundOnly ? 'single-round' : 'execute'
  const modeKey = `${mode}:${messageDelivery}:${retryInNewSession}`
  useEffect(() => { if (!authorized || openKey !== modeKey) close() }, [authorized, close, modeKey, openKey])
  if (revoked || (capabilities.isError && !recoveryAccessDenied(capabilities.error))) {
    return <Button size="sm" variant="ghost" loading={capabilities.isFetching} onClick={async () => {
      const result = await capabilities.refetch()
      if (!result.isError) setRevoked(false)
    }}>{revoked ? '重新检查批量恢复权限' : '重试加载批量恢复权限'}</Button>
  }
  if (!authorized) return null
  const dialogProps = { workflowId, title, onDenied: deny, onClose: close }
  return <>
    <Button aria-haspopup="dialog" size="sm" variant="outline" className="border-primary/30 bg-primary/5 text-primary hover:bg-primary/10"
      onClick={() => setOpenKey(modeKey)}><RecoveryIcon className="size-3.5" />{recoveryDialogTitle}</Button>
    {openKey === modeKey && (previewOnly
      ? <RunRecoveryReadOnlyDialog {...dialogProps} previewOnlyReason={capabilities.data?.previewOnlyReason} entireRange={entireRange} />
      : direct ? <RunRecoveryDirectDialog {...dialogProps} retryInNewSession={retryInNewSession} />
      : <RunRecoveryDialog {...dialogProps}
        singleRoundOnly={mode === 'single-round' || entireRange} entireRange={entireRange} messageDelivery={messageDelivery} />)}
  </>
}
