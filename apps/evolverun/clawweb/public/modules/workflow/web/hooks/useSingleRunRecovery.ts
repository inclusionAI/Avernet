import { useEffect, useId, useState } from 'react'
import { useMutation, useMutationState, useQueryClient, type Mutation, type QueryClient } from '@tanstack/react-query'
import type { FlowRun } from '@avernet/clawweb-shared/web/types'
import { runRecoveryApi, singleActionRejection, type RetryNodeRequest } from '../api/run-recovery'
import { singleRunRecoveryCapabilityKey } from './useSingleRunRecoveryAvailability'

export type RecoveryRun = Pick<FlowRun, 'flow_id' | 'status' | 'completed_at'> & { retry_epoch?: number | null }
type Action = { mode: 'rerun' } | ({ mode: 'retry' } & RetryNodeRequest)
type Impression = { status: RecoveryRun['status']; epoch: number | null; completedAt: string | null }
type Attempt = { action: Action; viewId: string; impression: Impression }
function readAttempt(mutation: Mutation) {
  return {
    id: mutation.mutationId,
    status: mutation.state.status,
    variables: mutation.state.variables as Attempt | undefined,
    rejection: singleActionRejection(mutation.state.error),
  }
}

type AttemptState = ReturnType<typeof readAttempt>

function isNewImpression(before: Impression, now: Impression) {
  if (before.epoch != null && now.epoch != null) {
    return now.epoch > before.epoch || (now.epoch === before.epoch && before.status !== now.status)
  }
  // List rows may omit the generation. A different terminal timestamp can reveal a missed transition.
  return before.status !== now.status || (before.completedAt != null && now.completedAt != null && before.completedAt !== now.completedAt)
}

function inspectAttempt(last: AttemptState | undefined, impression: Impression) {
  if (!last?.variables) return null
  const { action, viewId } = last.variables
  if (last.status !== 'pending' && isNewImpression(last.variables.impression, impression)) return null
  const { rejection } = last
  const phase = last.status === 'pending' ? 'pending' : last.status === 'success' ? 'accepted' : rejection ? 'rejected' : 'uncertain'
  return { id: last.id, mode: action.mode, viewId, phase, rejection } as const
}

type Outcome = NonNullable<ReturnType<typeof inspectAttempt>>

function holdsSend(outcome: Outcome | null, viewId: string, reviewed: number | null) {
  if (!outcome || outcome.phase === 'rejected') return false
  return outcome.phase === 'pending' || outcome.viewId === viewId || reviewed !== outcome.id
}

function feedback(outcome: Outcome | null) {
  if (!outcome || outcome.phase === 'pending') return null
  const label = outcome.mode === 'rerun' ? '重跑' : '重试'
  if (outcome.phase === 'accepted') return outcome.mode === 'rerun'
    ? '重跑命令已受理，尚未确认新 Run。'
    : '重试请求已受理，尚未确认原 Run 已恢复执行。'
  if (outcome.phase === 'uncertain') return `${label}请求结果未确认，Bot 可能已收到请求。`
  switch (outcome.rejection) {
    case 'RECOVERY_CSRF_REJECTED':
    case 'RECOVERY_ORIGIN_REJECTED': return `${label}请求未通过来源校验。`
    case 'unauthorized':
    case 'forbidden': return `没有权限${label}此运行。`
    case 'dispatch_rejected': return `Bot 拒绝了${label}请求。`
    case 'retry_protocol_unavailable': return '原 Bot 不支持此重试协议，未发送重试请求。请确认 Bot 版本及重试配置。'
    case 'invalid_source': return outcome.mode === 'rerun' ? '缺少可安全重放的启动信息，无法重跑。' : '缺少可安全重试的原始运行信息。'
    case 'not_eligible':
    case 'not_found': return `此运行或节点已不可${label}，请刷新后核对状态。`
    case 'target_unavailable': return '原 Bot 的投递通道不可用，未发送请求。';
    case 'unavailable': return `${label}服务当前不可用，未发送请求。`
    default: return `${label}请求无效，未发送。`
  }
}

function refreshRetryRun(client: QueryClient, flowId: string) {
  for (const queryKey of [['run', flowId], ['nodes', flowId], ['events', flowId]]) {
    void client.invalidateQueries({ queryKey }, { cancelRefetch: false })
  }
}

export function useSingleRunRecovery(run: RecoveryRun, enabled = true) {
  const { flow_id: flowId } = run
  const impression: Impression = {
    status: run.status, epoch: run.retry_epoch ?? null, completedAt: run.completed_at ?? null,
  }
  const viewId = useId()
  const [reviewed, setReviewed] = useState<number | null>(null)
  const client = useQueryClient()
  const mutationKey = ['single-run-recovery', flowId] as const
  const filters = { mutationKey, exact: true }
  // This is an in-app guard, not persistence or an idempotency boundary. The mutation cache
  // carries recent outcomes between the row and detail views without storing them in the browser.
  const attempts = useMutationState({ filters, select: readAttempt })
  const outcome = inspectAttempt(attempts.at(-1), impression)
  const locked = holdsSend(outcome, viewId, reviewed)
  const needsReview = locked && outcome?.phase !== 'pending' && outcome?.viewId !== viewId
  const pendingMode = outcome?.phase === 'pending' ? outcome.mode : null
  const verifyRecord = outcome?.mode === 'rerun' ? '刷新运行列表并核对是否已出现新 Run' : '核对原 Run 的最新状态和节点记录'

  const mutation = useMutation({
    mutationKey, retry: false, networkMode: 'always',
    mutationFn: ({ action }: Attempt) => action.mode === 'rerun'
      ? runRecoveryApi.rerun(flowId) : runRecoveryApi.retryNode(flowId, { nodeId: action.nodeId, expectedEpoch: action.expectedEpoch }),
    onSettled: (_receipt, error, { action }) => {
      if (singleActionRejection(error)) {
        // An opted-in detail must not keep using the decision that preceded a definitive POST refusal.
        void client.invalidateQueries({ queryKey: singleRunRecoveryCapabilityKey(flowId) })
        return
      }
      void client.invalidateQueries({ queryKey: ['runs'] }, { cancelRefetch: false })
      if (action.mode === 'retry') refreshRetryRun(client, flowId)
      else void client.invalidateQueries({ queryKey: ['workflow-types'] })
    },
  })

  // Terminal runs don't poll by default. Briefly observe the original Run with reads only;
  // a timeout or unchanged Run is not proof of non-delivery and cannot release the lock.
  const observing = enabled && outcome?.viewId === viewId && outcome.mode === 'retry' && (outcome.phase === 'accepted' || outcome.phase === 'uncertain')
    ? outcome.id : null
  useEffect(() => {
    if (observing == null) return
    const timers = [2_000, 5_000, 10_000].map(ms => setTimeout(() => refreshRetryRun(client, flowId), ms))
    return () => timers.forEach(clearTimeout)
  }, [client, flowId, observing])

  function send(action: Action) {
    if (!enabled) return
    // Recheck synchronously so a fast second click or another mounted copy can't get ahead of React rendering.
    const last = client.getMutationCache().findAll(filters).at(-1)
    if (holdsSend(inspectAttempt(last && readAttempt(last), impression), viewId, reviewed)) return
    mutation.mutate({ action, impression, viewId })
  }

  return {
    send, locked, pendingMode, needsReview,
    impressionKey: JSON.stringify(impression),
    acknowledgeReview: () => { if (needsReview && outcome) setReviewed(outcome.id) },
    notice: feedback(outcome), rejected: outcome?.phase === 'rejected',
    verifyHint: outcome?.phase === 'accepted' || outcome?.phase === 'uncertain'
      ? `再次发送前，请${verifyRecord}${locked && !needsReview ? '，再重新打开此页面' : ''}。` : null,
  }
}
