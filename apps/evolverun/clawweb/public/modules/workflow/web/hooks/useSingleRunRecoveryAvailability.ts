import { useId } from 'react'
import { useQuery } from '@tanstack/react-query'
import type { FlowRun } from '@avernet/clawweb-shared/web/types'
import { recoveryErrorStatus, runRecoveryApi } from '../api/run-recovery'
import type { SingleRunRecoveryDecision, SingleRunRecoveryReason } from '../types/run-recovery'
import type { RecoveryRun } from './useSingleRunRecovery'

const reasonText: Record<SingleRunRecoveryReason, string> = {
  forbidden: '没有权限恢复此运行。',
  unavailable: '此运行的恢复服务尚未就绪，请稍后刷新运行详情。',
  launch_unverified: '无法验证此运行的原始启动来源。',
  invalid_source: '此运行缺少可安全恢复的原始运行信息。',
  not_eligible: '此运行当前不满足恢复条件，请刷新运行详情。',
  target_unavailable: '无法确认此运行的原 Bot 或投递通道可用。',
  retry_protocol_unavailable: '无法确认原 Bot 支持失败节点重试，请核对 Bot 版本及重试配置。',
}

const unverifiedReason = '未能验证此运行的恢复能力，请刷新运行详情后重试。'

function explain(decision: SingleRunRecoveryDecision) {
  if (decision?.allowed === true) return undefined
  return (decision?.allowed === false && reasonText[decision.reason]) || unverifiedReason
}

export const singleRunRecoveryCapabilityKey = (flowId: string) => ['single-run-recovery-capabilities', flowId] as const

export function useSingleRunRecoveryAvailability(
  run: RecoveryRun & Pick<FlowRun, 'workflow_id' | 'started_at' | 'origin_bot_id'>,
) {
  const instance = useId()
  // Do not reuse positive decisions across visits or different displayed run states.
  const { flow_id, workflow_id, started_at, origin_bot_id, status, completed_at, retry_epoch } = run
  const query = useQuery({
    queryKey: [...singleRunRecoveryCapabilityKey(flow_id), instance, workflow_id, started_at,
      origin_bot_id, status, completed_at, retry_epoch === undefined ? 'legacy' : retry_epoch],
    queryFn: ({ signal }) => runRecoveryApi.singleRunCapabilities(flow_id, signal),
    enabled: !!flow_id,
    retry: false, gcTime: 0, staleTime: 0,
    placeholderData: undefined,
    refetchOnMount: 'always', refetchOnWindowFocus: 'always', refetchOnReconnect: 'always',
  })
  if (query.isFetchedAfterMount && query.isSuccess && !query.isPlaceholderData && query.fetchStatus === 'idle' && query.data?.flowId === flow_id) {
    const rerun = explain(query.data.rerun)
    const { retry } = query.data
    if (retry.allowed === false) return { rerun, retry: explain(retry) }
    const displayedEpoch = retry_epoch === undefined ? 0 : retry_epoch
    return { rerun, failedNodeIds: retry.failedNodeIds, retry: retry.expectedEpoch === displayedEpoch
      ? undefined : '服务端确认的重试代次与当前详情不一致，请刷新运行详情。' }
  }
  const errorStatus = recoveryErrorStatus(query.error)
  const reason = query.isFetching ? '正在验证此运行的恢复能力…'
    : errorStatus === 401 || errorStatus === 403 ? reasonText.forbidden
    : unverifiedReason
  return { rerun: reason, retry: reason }
}
