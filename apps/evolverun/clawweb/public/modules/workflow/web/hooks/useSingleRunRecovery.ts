import { useEffect, useId, useState } from 'react'
import { useMutation, useMutationState, useQuery, useQueryClient, type Mutation, type QueryClient } from '@tanstack/react-query'
import type { FlowRun } from '@avernet/clawweb-shared/web/types'
import { botRunUnverifiedMessage } from '../../shared/run-recovery-feedback.js'
import { runRecoveryApi, singleActionRejection, type RetryNodeRequest, type RetryRequestStatus } from '../api/run-recovery'

export type RecoveryRun = Pick<FlowRun, 'flow_id' | 'status' | 'completed_at'> & { retry_epoch?: number | null }
type RetryAction = { mode: 'retry' } & RetryNodeRequest
type Action = { mode: 'rerun' } | RetryAction
type Impression = { status: RecoveryRun['status']; epoch: number | null; completedAt: string | null }
type Attempt = { action: Action; viewId: string; impression: Impression }
function readAttempt(mutation: Mutation) {
  const receipt = mutation.state.data as Awaited<ReturnType<typeof runRecoveryApi.rerun>> | undefined
  return {
    receiptOutcome: receipt?.outcome,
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
  const phase = last.status === 'pending' ? 'pending' : last.status === 'success' ? last.receiptOutcome ?? 'accepted'
    : rejection ? 'rejected' : 'uncertain'
  const requestId = action.mode === 'retry' ? action.requestId : undefined
  return { id: last.id, mode: action.mode, freshRetry: action.mode === 'retry' && action.retryDelivery === 'new-session-message', byRun: requestId !== undefined, requestId, viewId, phase, rejection } as const
}

type Outcome = NonNullable<ReturnType<typeof inspectAttempt>>
type FinishedWithoutAdmission = 'not_admitted' | 'expired'

function finishedWithoutAdmission(status: RetryRequestStatus | undefined): status is FinishedWithoutAdmission {
  return status === 'not_admitted' || status === 'expired'
}

const retryStatusKey = (flowId: string, requestId?: string) => ['run-retry-request', flowId, requestId] as const

function holdsSend(outcome: Outcome | null, viewId: string, reviewed: number | null, status?: RetryRequestStatus) {
  if (!outcome || outcome.phase === 'rejected' || finishedWithoutAdmission(status)) return false
  return outcome.byRun || outcome.phase === 'pending' || outcome.viewId === viewId || reviewed !== outcome.id
}

function feedback(outcome: Outcome | null, status?: RetryRequestStatus) {
  if (!outcome || outcome.phase === 'pending') return null
  if (status === 'expired') return '重试请求已过期，原运行没有通过本次请求恢复。'
  if (status === 'not_admitted') return '引擎未通过本次请求恢复原运行。请核对原运行后再试。'
  if (status === 'admitted') return '服务端已记录受理，尚未确认原运行开始执行。'
  if (outcome.phase === 'sent' && outcome.mode === 'rerun') return '重跑命令已发送，尚未确认新 Run。请刷新运行列表核对。'
  if (outcome.phase === 'sent') return outcome.freshRetry ? '已发送重试命令。是否已执行，请核对原 Run 的节点记录。' : '已发送'
  if (outcome.phase === 'queued') return '已提交重试请求，等待持有原运行进度的引擎处理。'
  const label = outcome.mode === 'rerun' ? '重跑' : '重试'
  if (outcome.phase === 'accepted') return outcome.mode === 'rerun'
    ? '重跑命令已受理，尚未确认新 Run。'
    : '重试请求已受理，尚未确认原 Run 已恢复执行。'
  if (outcome.phase === 'uncertain') return outcome.byRun
    ? '未确认重试请求是否提交，请先查看原运行的进度。'
    : outcome.freshRetry ? '重试请求结果未确认，Bot 可能已收到请求，不会自动重发。' : `${label}请求结果未确认，Bot 可能已收到请求。`
  switch (outcome.rejection) {
    case 'RECOVERY_CSRF_REJECTED':
    case 'RECOVERY_ORIGIN_REJECTED': return `${label}请求未通过来源校验。`
    case 'unauthorized':
    case 'forbidden': return `没有权限${label}此运行。`
    case 'dispatch_rejected': return `Bot 拒绝了${label}请求。`
    case 'retry_protocol_unavailable': return outcome.byRun ? '按运行重试暂不可用，未提交请求。请刷新后重试。'
      : outcome.freshRetry ? '新会话重试暂不可用，未发送请求。请刷新后核对投递方式。' : '原 Bot 不支持此重试协议，未发送重试请求。请确认 Bot 版本及重试配置。'
    case 'bad_request': return outcome.freshRetry ? '服务端未接受新会话重试请求，未发送命令。请刷新后核对投递方式。' : `${label}请求无效，未发送。`
    case 'bot_run_unverified': return botRunUnverifiedMessage[outcome.mode]
    case 'invalid_source': return outcome.mode === 'rerun' ? '缺少可安全重放的启动信息，无法重跑。'
      : outcome.freshRetry ? '无法核实原运行或发起 Bot，未发送重试命令。' : '缺少可安全重试的原始运行信息。'
    case 'not_eligible':
      if (outcome.byRun) return '运行状态已变化，或已有重试在处理。请刷新后查看原运行。'
      return `此运行或节点已不可${label}，请刷新后核对状态。`
    case 'not_found': return `此运行或节点已不可${label}，请刷新后核对状态。`
    case 'original_session_unavailable': return outcome.freshRetry ? '服务端未能使用新的重试会话，未发送请求。请刷新后核对投递方式。' : '无法确认原会话可用，未发送重试请求。'
    case 'target_unavailable': return '原 Bot 的投递通道不可用，未发送请求。'
    case 'unavailable': return `${label}服务当前不可用，未发送请求。`
    default: return `${label}请求无效，未发送。`
  }
}

function refreshRetryRun(client: QueryClient, flowId: string) {
  for (const queryKey of [['run', flowId], ['nodes', flowId], ['events', flowId]]) {
    void client.invalidateQueries({ queryKey }, { cancelRefetch: false })
  }
}

export function useSingleRunRecovery(run: RecoveryRun, enabled = true, onRetrySourceRejected?: () => Promise<void> | void) {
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
  // Only the server's matching request status (never an elapsed client timer or 404) can unlock a queued attempt.
  const statusRequestId = outcome && (outcome.phase === 'queued' || outcome.phase === 'uncertain') ? outcome.requestId : undefined
  const { data: retryStatus } = useQuery({
    queryKey: retryStatusKey(flowId, statusRequestId), enabled: enabled && !!statusRequestId,
    queryFn: ({ signal }) => runRecoveryApi.retryStatus(flowId, statusRequestId!, signal),
    retry: false,
    refetchInterval: query => query.state.data && query.state.data !== 'queued' ? false : 15_000,
  })
  const locked = holdsSend(outcome, viewId, reviewed, retryStatus)
  const needsReview = locked && !outcome?.byRun && outcome?.phase !== 'pending' && outcome?.viewId !== viewId
  const pendingMode = outcome?.phase === 'pending' ? outcome.mode : null
  const verifyRecord = outcome?.mode === 'rerun' ? '刷新运行列表并核对是否已出现新 Run' : '核对原 Run 的最新状态和节点记录'

  const mutation = useMutation({
    mutationKey, retry: false, networkMode: 'always',
    mutationFn: ({ action }: Attempt) => {
      if (action.mode === 'rerun') return runRecoveryApi.rerun(flowId)
      const { mode: _mode, ...body } = action
      return runRecoveryApi.retryNode(flowId, body)
    },
    onSettled: (_receipt, error, { action }) => {
      const rejection = singleActionRejection(error)
      if (rejection) {
        // This rejection invalidates the specific source the operator confirmed. Wait for
        // the caller's read-only refresh before allowing another strict retry.
        if (action.mode === 'retry' && (rejection === 'invalid_source'
          || (action.retryDelivery === 'new-session-message' && (rejection === 'bad_request' || rejection === 'retry_protocol_unavailable'))
          || (action.requestId !== undefined
          && (rejection === 'retry_protocol_unavailable' || rejection === 'not_eligible')))) return onRetrySourceRejected?.()
        return
      }
      void client.invalidateQueries({ queryKey: ['runs'] }, { cancelRefetch: false })
      if (action.mode === 'retry') refreshRetryRun(client, flowId)
      else void client.invalidateQueries({ queryKey: ['workflow-types'] })
    },
  })

  // Keep best-effort observation while awaiting an engine update; a queue receipt is not a start.
  // An unchanged Run or a timeout is not proof of non-delivery and cannot release the lock.
  const observing = enabled && !finishedWithoutAdmission(retryStatus) && outcome?.viewId === viewId && outcome.mode === 'retry' && (['accepted', 'uncertain', 'queued'].includes(outcome.phase)) ? outcome.id : null
  const observeQueue = outcome?.byRun === true
  useEffect(() => {
    if (observing == null) return
    const timers = (observeQueue ? [2_000, 5_000, 10_000, 30_000, 60_000] : [2_000, 5_000, 10_000]).map(ms => setTimeout(() => refreshRetryRun(client, flowId), ms))
    return () => timers.forEach(clearTimeout)
  }, [client, flowId, observing, observeQueue])

  useEffect(() => {
    if (retryStatus === 'admitted' || finishedWithoutAdmission(retryStatus)) refreshRetryRun(client, flowId)
  }, [client, flowId, retryStatus])

  function send(action: Action) {
    if (!enabled) return
    // Recheck synchronously so a fast second click or another mounted copy can't get ahead of React rendering.
    const last = client.getMutationCache().findAll(filters).at(-1)
    const current = inspectAttempt(last && readAttempt(last), impression)
    const authoritative = current?.requestId ? client.getQueryData<RetryRequestStatus>(retryStatusKey(flowId, current.requestId)) : undefined
    if (holdsSend(current, viewId, reviewed, authoritative)) return
    mutation.mutate({ action, impression, viewId })
  }

  return {
    send, locked, pendingMode, needsReview,
    impressionKey: JSON.stringify(impression),
    acknowledgeReview: () => { if (needsReview && outcome) setReviewed(outcome.id) },
    notice: feedback(outcome, retryStatus), rejected: outcome?.phase === 'rejected' || finishedWithoutAdmission(retryStatus),
    verifyHint: finishedWithoutAdmission(retryStatus) || retryStatus === 'admitted' ? null
      : outcome?.phase === 'queued' ? '已提交不等于已开始；结果以原运行的状态和节点记录为准。'
      : outcome?.byRun && outcome.phase === 'uncertain' ? '页面会继续查询这次请求；没有确认前不会再次发送。'
      : outcome?.phase === 'accepted' || outcome?.phase === 'uncertain'
      ? `再次发送前，请${verifyRecord}${locked && !needsReview ? '，再重新打开此页面' : ''}。` : null,
  }
}
