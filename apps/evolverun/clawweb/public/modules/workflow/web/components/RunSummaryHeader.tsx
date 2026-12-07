import { useCallback, useId, useState } from 'react'
import type { FlowRun, NodeExecution, RetryDelivery, RetrySourceBlocker } from '@avernet/clawweb-shared/web/types'
import StatusBadge from '@avernet/workflow/web/components/StatusBadge'
import RunMarkers from './RunMarkers'
import { useDeleteFlowRun, useAbortFlowRun } from '@avernet/clawweb-shared/web/api/hooks'
import type { RunRuntimeMetadata } from '../../shared/run-runtime-metadata'
import type { RunLaunchMetadata } from '../../shared/run-launch-metadata'
import { confirmRunRerun, freshRetryDescription, rerunDescription } from './run-recovery/recovery-copy'
import RunLaunchDetails from './RunLaunchDetails'
import { formatTime, formatDuration } from '@avernet/workflow/web/utils/time'
import { useSingleRunRecovery, type RecoveryRun } from '../hooks/useSingleRunRecovery'

type RecoveryNode = NodeExecution & { id?: number }

interface RunSummaryHeaderProps {
  run: FlowRun & RecoveryRun & Partial<RunRuntimeMetadata> & Partial<RunLaunchMetadata>
  nodeCount: number
  nodes?: readonly RecoveryNode[]
  succeededCount?: number
  failedCount?: number
  onAutoHeal?: (run: FlowRun) => void
  onApproval?: () => void
  pendingApprovalCount?: number
  readOnly?: boolean
  recoveryExecutionEnabled?: boolean
  retrySourceBlocker?: RetrySourceBlocker
  retryDelivery?: RetryDelivery
  checkingRetrySource?: boolean
  onCheckRetrySource?: () => Promise<void>
}

const actionClass = 'inline-flex min-h-8 items-center justify-center gap-1 rounded-md border px-2.5 py-1 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 disabled:cursor-not-allowed disabled:opacity-50'
function startTime(value: string | number | null) {
  if (value === null) return -Infinity
  const n = Number(value)
  const parsed = Number.isFinite(n) ? (n < 1e12 ? n * 1000 : n) : Date.parse(String(value))
  return Number.isFinite(parsed) ? parsed : -Infinity
}

function retrySourceReason(blocker: RetrySourceBlocker | undefined, delivery?: RetryDelivery): string | undefined {
  if (blocker && delivery === 'new-session-message') {
    switch (blocker) {
      case 'not_eligible': return '此运行暂不能重试。'
      case 'source_check_unavailable': return '暂时无法检查重试来源，未发送命令。'
      default: return '无法核实原运行或发起 Bot，不能发送重试命令。'
    }
  }
  switch (blocker) {
    case undefined:
      return undefined
    case 'unverified_launch':
      return '无法验证原始启动，不能在原会话中重试。请联系工作流负责人。'
    case 'invalid_original_route':
      return '原会话路由无效，不能在原会话中重试。'
    case 'not_eligible':
      return '此运行不符合原会话重试条件。'
    case 'source_check_unavailable':
      return '暂时无法检查重试来源，不能在原会话中重试。'
    default:
      return '无法确认重试来源，不能在原会话中重试。'
  }
}

const neutralActionClass = `${actionClass} border-input bg-card text-muted-foreground hover:bg-muted hover:text-foreground`
const dangerActionClass = `${actionClass} border-destructive/25 bg-card text-destructive hover:border-destructive/50 hover:bg-destructive/10`
const confirmActionClass = `${actionClass} border-destructive bg-destructive text-primary-foreground hover:bg-destructive/90`

export default function RunSummaryHeader(props: RunSummaryHeaderProps) {
  // Destructive confirmations belong to one run, never a cached navigation destination.
  return <RunScopedSummaryHeader key={props.run.flow_id} {...props} />
}

function RunScopedSummaryHeader({
  run, nodeCount, nodes = [], succeededCount, failedCount, onAutoHeal, onApproval,
  pendingApprovalCount = 0, readOnly = false, recoveryExecutionEnabled = true,
  retrySourceBlocker, retryDelivery, checkingRetrySource = false, onCheckRetrySource,
}: RunSummaryHeaderProps) {
  const succeeded = succeededCount ?? run.succeeded_count
  const failed = failedCount ?? run.failed_count
  const succeededPct = nodeCount > 0 ? Math.round((succeeded / nodeCount) * 100) : 0
  const failedPct = nodeCount > 0 ? Math.round((failed / nodeCount) * 100) : 0

  const deleteMutation = useDeleteFlowRun()
  const canExecuteRecovery = !readOnly && recoveryExecutionEnabled
  const abortMutation = useAbortFlowRun()
  const retryFormId = useId()
  const recoveryDescriptionId = useId()
  const [retryChoice, setRetryChoice] = useState<{ nodeId: string; impressionKey: string; expectedEpoch: number; retryDelivery?: RetryDelivery } | null>(null)
  const recovery = useSingleRunRecovery(run, canExecuteRecovery, () => {
    setRetryChoice(null)
    return onCheckRetrySource?.()
  })
  // Only this Run Detail picker (which receives the run and its nodes together) uses legacy epoch 0.
  // A present but invalid value is not a legacy omission.
  const displayedEpoch = run.retry_epoch === undefined ? 0 : run.retry_epoch
  const validEpoch = typeof displayedEpoch === 'number' && Number.isSafeInteger(displayedEpoch) &&
    displayedEpoch >= 0 && displayedEpoch < (retryDelivery === 'run-id-mailbox' ? 2_147_483_647 : Number.MAX_SAFE_INTEGER)
  const latestNodes = new Map<string, RecoveryNode>()
  for (const node of nodes) {
    const previous = latestNodes.get(node.node_id)
    // Match the server's latest-row ordering; attempt numbers may restart after manual retry.
    if (!previous || startTime(node.started_at) > startTime(previous.started_at) ||
      (startTime(node.started_at) === startTime(previous.started_at) &&
        (Number.isSafeInteger(node.id) && Number.isSafeInteger(previous.id) ? node.id > previous.id :
          previous.status === 'failed' && node.status !== 'failed'))) {
      latestNodes.set(node.node_id, node)
    }
  }
  const failedNodes = [...latestNodes.values()].filter(node => node.status === 'failed')
  const canRerun = !!run.origin_bot_id
  const environmentReason = recoveryExecutionEnabled ? undefined : '当前环境不支持重跑或重试失败节点。'
  // Explain an ineligible run before the host setting, which cannot make it eligible.
  const sourceReason = retryDelivery === 'run-id-mailbox' && retrySourceBlocker === 'not_eligible'
    ? '此运行暂不能重试。' : retrySourceReason(retrySourceBlocker, retryDelivery)
  const retryUnavailableReason = sourceReason ?? (run.status !== 'failed' ? '仅失败的运行可重试节点。'
    : !run.origin_bot_id ? '运行记录缺少发起 Bot。'
    : failedNodes.length === 0 ? '没有可重试的失败节点。'
    : !validEpoch ? '无法确认 Run 的重试代次，请刷新运行详情。'
    : environmentReason)
  const pendingReason = recovery.pendingMode === 'retry' && checkingRetrySource ? '正在重新检查重试来源，请稍候。'
    : recovery.pendingMode ? '正在发送恢复请求，请等待发送结果。' : undefined
  const rerunReason = canRerun ? environmentReason ?? pendingReason : undefined
  const retryReason = retryUnavailableReason ?? pendingReason
  const sharedReason = !!rerunReason && rerunReason === retryReason
  const noticeId = `${recoveryDescriptionId}-notice`
  const lockDescription = recovery.locked && recovery.notice ? noticeId : undefined
  const rerunReasonId = `${recoveryDescriptionId}-rerun`
  const retryReasonId = sharedReason ? rerunReasonId : `${recoveryDescriptionId}-retry`
  const currentChoice = canExecuteRecovery && !retryUnavailableReason && retryChoice &&
    retryChoice.impressionKey === recovery.impressionKey && retryChoice.expectedEpoch === displayedEpoch && retryChoice.retryDelivery === retryDelivery ? retryChoice : null
  // Discard old confirmations even if eligibility or the previous impression later returns.
  if (retryChoice && !currentChoice) setRetryChoice(null)
  const choosingRetry = !!currentChoice && (!recovery.locked || recovery.pendingMode === 'retry')
  const freshRetry = retryDelivery === 'new-session-message'
  const retryNodeId = failedNodes.some(node => node.node_id === currentChoice?.nodeId) ? currentChoice.nodeId : ''
  const [confirming, setConfirming] = useState(false)
  const [confirmingAbort, setConfirmingAbort] = useState(false)

  const handleDelete = useCallback((e: React.MouseEvent) => {
    e.stopPropagation()
    if (!confirming) {
      setConfirming(true)
      return
    }
    deleteMutation.mutate(run.flow_id)
    setConfirming(false)
  }, [confirming, deleteMutation, run.flow_id])

  const handleCancelDelete = useCallback((e: React.MouseEvent) => {
    e.stopPropagation()
    setConfirming(false)
  }, [])

  const handleRerun = useCallback((e: React.MouseEvent) => {
    e.stopPropagation()
    if (!canExecuteRecovery || rerunReason || recovery.locked || !confirmRunRerun(run)) return
    recovery.send({ mode: 'rerun' })
  }, [canExecuteRecovery, rerunReason, recovery, run])

  const handleAbort = useCallback((e: React.MouseEvent) => {
    e.stopPropagation()
    if (!confirmingAbort) {
      setConfirmingAbort(true)
      return
    }
    abortMutation.mutate(run.flow_id)
    setConfirmingAbort(false)
  }, [confirmingAbort, abortMutation, run.flow_id])

  const handleCancelAbort = useCallback((e: React.MouseEvent) => {
    e.stopPropagation()
    setConfirmingAbort(false)
  }, [])

  const handleAutoHeal = useCallback((e: React.MouseEvent) => {
    e.stopPropagation()
    onAutoHeal?.(run)
  }, [onAutoHeal, run])

  const isAutoHealable = ['failed', 'blocked', 'waiting'].includes(run.status)
  const isAbortable = ['running', 'waiting', 'blocked', 'pending', 'queued', 'postActionsRunning'].includes(run.status)

  return (
    <section className="min-w-0 rounded-xl border border-border bg-card p-4 text-foreground sm:p-5" aria-label="运行摘要">
      <div className="flex items-start justify-between gap-3">
        <div className="flex min-w-0 items-start gap-3">
          <div aria-hidden="true" className="flex size-10 shrink-0 items-center justify-center rounded-xl bg-primary/10 text-primary">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" className="size-5">
              <rect x="9" y="2" width="6" height="6" rx="1.5" />
              <rect x="2" y="16" width="6" height="6" rx="1.5" />
              <rect x="16" y="16" width="6" height="6" rx="1.5" />
              <path d="M12 8v4M5 16v-4h14v4" />
            </svg>
          </div>
          <div className="min-w-0">
            <p aria-hidden="true" className="text-[10px] font-medium tracking-widest text-muted-foreground">WORKFLOW RUN</p>
            <h1 className="mt-0.5 break-words text-lg font-semibold tracking-tight text-foreground [overflow-wrap:anywhere] sm:text-xl">
              {run.workflow_title || run.workflow_id}
            </h1>
            <p className="mt-1 break-words font-mono text-[11px] leading-relaxed text-muted-foreground [overflow-wrap:anywhere]">{run.flow_id}</p>
          </div>
        </div>
        <StatusBadge status={run.status} className="mt-1 shrink-0 text-xs" />
      </div>
      {!readOnly && (
        <div role="group" aria-label="运行操作" className="mt-3 flex flex-wrap items-center justify-end gap-1.5">
          <div className="inline-flex max-w-full flex-wrap justify-end gap-1.5">
            {canRerun && (
              <button
                type="button"
                onClick={handleRerun}
                disabled={!!rerunReason || recovery.locked}
                aria-describedby={rerunReason ? rerunReasonId : lockDescription}
                className={`${actionClass} whitespace-nowrap border-success/25 bg-card text-success hover:border-success/50 hover:bg-success/10`}
                title={rerunDescription}
              >
                {recovery.pendingMode === 'rerun' ? '发送重跑命令中…' : '🔄 重跑'}
              </button>
            )}
            <button
              type="button"
              className={`${neutralActionClass} whitespace-nowrap`}
              aria-expanded={choosingRetry}
              aria-controls={choosingRetry ? retryFormId : undefined}
              aria-describedby={retryReason ? retryReasonId : lockDescription}
              disabled={!!retryReason || recovery.locked}
              onClick={() => {
                if (!canExecuteRecovery || retryUnavailableReason || !validEpoch || recovery.locked) return
                setRetryChoice(choosingRetry ? null : {
                  nodeId: failedNodes.length === 1 ? failedNodes[0].node_id : '',
                  impressionKey: recovery.impressionKey, expectedEpoch: displayedEpoch, retryDelivery,
                })
              }}
            >
              重试失败节点
            </button>
          </div>
          {!readOnly && isAbortable && (
            confirmingAbort ? (
              <span className="inline-flex items-center gap-1">
                <button
                  type="button"
                  onClick={handleAbort}
                  disabled={abortMutation.isPending}
                  className={confirmActionClass}
                >
                  {abortMutation.isPending ? '中止中…' : '确认中止'}
                </button>
                <button
                  type="button"
                  onClick={handleCancelAbort}
                  className={neutralActionClass}
                >
                  取消
                </button>
              </span>
            ) : (
              <button
                type="button"
                onClick={handleAbort}
                disabled={abortMutation.isPending}
                className={dangerActionClass}
                title="中止运行中的工作流"
              >
                ⛔ 中止
              </button>
            )
          )}
          {!readOnly && isAutoHealable && (
            <button
              type="button"
              onClick={handleAutoHeal}
              className={`${actionClass} border-primary/25 bg-card text-primary hover:border-primary/50 hover:bg-primary/5`}
              title="AI 自动诊断与修复"
            >
              🩹 修复
            </button>
          )}
          {!readOnly && run.status === 'waiting' && pendingApprovalCount > 0 && onApproval && (
            <button
              type="button"
              onClick={onApproval}
              className={`${actionClass} border-warning/30 bg-warning/10 text-warning-foreground hover:border-warning/50 hover:bg-warning/20`}
              title="审批"
            >
              📋 审批
              {pendingApprovalCount > 1 && (
                <span className="ml-0.5 rounded border border-warning/40 px-1 text-[10px] leading-4">{pendingApprovalCount}</span>
              )}
            </button>
          )}
          {!readOnly && (confirming ? (
            <span className="inline-flex items-center gap-1">
              <button
                type="button"
                onClick={handleDelete}
                disabled={deleteMutation.isPending}
                className={confirmActionClass}
              >
                {deleteMutation.isPending ? '删除中…' : '确认删除'}
              </button>
              <button
                type="button"
                onClick={handleCancelDelete}
                className={neutralActionClass}
              >
                取消
              </button>
            </span>
          ) : (
            <button
              type="button"
              onClick={handleDelete}
              className={`${actionClass} border-input bg-card text-muted-foreground hover:border-destructive/30 hover:bg-destructive/10 hover:text-destructive`}
              title="删除此运行实例"
            >
              🗑 删除
            </button>
          ))}
          {canRerun && <p className="w-full text-right text-xs text-muted-foreground">重跑：{rerunDescription}</p>}
          {(rerunReason || retryReason) && (
            <div className="w-full space-y-0.5 text-right text-xs leading-relaxed text-muted-foreground">
              {rerunReason && <p id={rerunReasonId}>{sharedReason ? rerunReason : `重跑：${rerunReason}`}</p>}
              {retryReason && !sharedReason && <p id={retryReasonId}>重试失败节点：{retryReason}</p>}
              {retrySourceBlocker === 'source_check_unavailable' && onCheckRetrySource && (
                <button
                  type="button"
                  className={neutralActionClass}
                  aria-describedby={retryReasonId}
                  disabled={checkingRetrySource || recovery.pendingMode === 'retry'}
                  onClick={() => void onCheckRetrySource()}
                >
                  {checkingRetrySource ? '正在重新检查重试来源…' : '重新检查重试来源'}
                </button>
              )}
            </div>
          )}
        </div>
      )}

      {choosingRetry && (
        <form id={retryFormId} aria-label="重试失败节点" className="mt-3 flex flex-wrap items-end justify-end gap-2 rounded-lg border border-border bg-muted/40 p-3 text-xs"
          onSubmit={event => {
            event.preventDefault()
            if (!canExecuteRecovery || !currentChoice || !retryNodeId || recovery.locked) return
            const byRun = currentChoice.retryDelivery === 'run-id-mailbox'
            recovery.send({ mode: 'retry', nodeId: retryNodeId, expectedEpoch: currentChoice.expectedEpoch,
              ...(byRun && { requestId: `web-retry-${crypto.randomUUID()}` }),
              ...(freshRetry && { retryDelivery: 'new-session-message' as const }) })
            // After an expiry or denial, a fresh manual attempt must reopen confirmation.
            if (byRun) setRetryChoice(null)
          }}>
          {freshRetry && <p className="w-full text-muted-foreground">{freshRetryDescription} 送达不代表已执行；结果不明时不会自动重发。</p>}
          {failedNodes.length === 1 && retryNodeId ? <p className="mr-auto self-center text-muted-foreground">
            {freshRetry ? '失败节点：' : retryDelivery === 'run-id-mailbox' ? '在原运行中重试：' : '向原会话发送重试命令：'}<code className="break-all text-foreground">{retryNodeId}</code>
          </p> : <label className="mr-auto flex min-w-0 flex-col gap-1 text-muted-foreground">
            选择失败节点
            <select className="max-w-full rounded-md border border-input bg-background p-1.5 text-foreground" value={retryNodeId}
              disabled={recovery.locked} onChange={event => {
                if (currentChoice) setRetryChoice({ ...currentChoice, nodeId: event.target.value })
              }}>
              <option value="">请选择一个节点</option>
              {failedNodes.map(node => <option key={node.node_id} value={node.node_id}>
                {node.node_title && node.node_title !== node.node_id ? `${node.node_title} · ${node.node_id}` : node.node_id}
              </option>)}
            </select>
          </label>}
          <button type="button" className={neutralActionClass} disabled={recovery.locked} onClick={() => setRetryChoice(null)}>取消重试</button>
          <button type="submit" className={`${actionClass} border-primary bg-primary text-primary-foreground hover:bg-primary/90`}
            disabled={!retryNodeId || recovery.locked}>
            {recovery.pendingMode === 'retry' ? '发送重试请求中…' : '确认重试'}
          </button>
        </form>
      )}
      {!readOnly && recovery.notice && (
        <div className="mt-2 flex flex-wrap items-center justify-end gap-2">
          <p id={noticeId} role={recovery.rejected ? 'alert' : 'status'} className={`text-xs ${recovery.rejected ? 'text-destructive' : 'text-foreground'}`}>
            {recovery.notice} {recovery.verifyHint}
          </p>
          {recovery.needsReview && (
            <button type="button" className={neutralActionClass} onClick={recovery.acknowledgeReview}>我已核对运行记录</button>
          )}
        </div>
      )}

      <section aria-label="运行身份" className="mt-4 border-t border-border pt-3">
        <GroupHeading label="运行身份" caption="IDENTITY" />
        <dl className="mt-2.5 grid grid-cols-2 gap-x-5 gap-y-3 sm:grid-cols-4">
          <Stat label="工作流" value={run.workflow_id} mono />
          <Stat label="版本" value={run.workflow_version != null ? (run.workflow_version === -1 ? '未绑定发布版本' : String(run.workflow_version)) : '—'} mono={run.workflow_version != null && run.workflow_version !== -1} />
          <Stat label="创建者" value={run.user_id || run.triggered_by || '—'} mono={!!(run.user_id || run.triggered_by)} />
          <Stat label="发起 Bot" value={run.origin_bot_id || '—'} mono={!!(run.origin_bot_id || run.plugin_version)} note={run.plugin_version ? `plugin_version · ${run.plugin_version}` : undefined} />
        </dl>
      </section>

      <section aria-label="执行上下文" className="mt-4 border-t border-border pt-3">
        <GroupHeading label="执行上下文" caption="RUNTIME" />
        <dl className="mt-2.5 grid grid-cols-2 gap-x-5 gap-y-3 md:grid-cols-3 xl:grid-cols-6">
          <Stat label="运行引擎" value={run.engine || '—'} mono={!!run.engine} />
          <RunMarkers run={run} variant="details" />
          <Stat label="device_id" value={run.device_id ?? ''} mono className="break-all" />
          <Stat label="BOT_TYPE" value={run.bot_type ?? ''} mono className="break-all" />
          <Stat label="STAGE" value={run.stage ?? ''} mono className="break-all" />
        </dl>
      </section>

      <RunLaunchDetails run={run} />

      <section aria-label="运行用量与进度" className="mt-4 border-t border-border pt-3">
        <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
          <dl className="flex min-w-0 flex-wrap gap-x-7 gap-y-3">
            <Stat label="耗时" value={formatDuration(run.total_duration_ms)} mono />
            <Stat label="开始时间" value={formatTime(run.started_at)} />
          </dl>
          {run.total_token_usage !== null && run.total_token_usage > 0 && (
            <dl className="flex min-w-0 items-baseline gap-2">
              <dt className="text-xs text-muted-foreground">Token 用量</dt>
              <dd className="font-mono text-base font-medium tabular-nums text-foreground">{run.total_token_usage.toLocaleString()}</dd>
            </dl>
          )}
        </div>
        <div className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-2 text-xs text-muted-foreground">
          <span>节点进度</span>
          <div
            role="progressbar"
            aria-label="节点进度"
            aria-valuemin={0}
            aria-valuemax={nodeCount}
            aria-valuenow={succeeded + failed}
            aria-valuetext={`${succeeded} 成功 / ${failed} 失败 / ${nodeCount} 总计`}
            className="flex h-1.5 min-w-24 flex-1 overflow-hidden rounded-full bg-muted"
          >
            {nodeCount > 0 && (
              <>
                <div className="shrink-0 bg-success transition-all motion-reduce:transition-none" style={{ width: `${succeededPct}%` }} />
                <div className="shrink-0 bg-destructive transition-all motion-reduce:transition-none" style={{ width: `${failedPct}%` }} />
              </>
            )}
          </div>
          <span className="font-mono text-[11px] tabular-nums">
            {succeeded} 成功 / {failed} 失败 / {nodeCount} 总计
          </span>
        </div>
      </section>
    </section>
  )
}

function GroupHeading({ label, caption }: { label: string; caption: string }) {
  return (
    <h2 className="flex items-baseline gap-2 text-xs font-semibold text-muted-foreground">
      {label}
      <span aria-hidden="true" className="text-[9px] font-normal tracking-widest">{caption}</span>
    </h2>
  )
}

function Stat({ label, value, mono, className, note }: { label: string; value: string; mono?: boolean; className?: string; note?: string }) {
  return (
    <div className={`min-w-0 ${className ?? ''}`}>
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className={`mt-1 min-w-0 break-words text-xs font-medium leading-relaxed text-foreground [overflow-wrap:anywhere] ${mono ? 'font-mono' : ''}`}>
        {value}
        {note && <small className="mt-0.5 block text-[10px] font-normal text-muted-foreground">{note}</small>}
      </dd>
    </div>
  )
}
