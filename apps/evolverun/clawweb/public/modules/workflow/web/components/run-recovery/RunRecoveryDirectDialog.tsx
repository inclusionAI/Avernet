import { useEffect, useId, useRef, useState } from 'react'
import { freshRetryDescription, rerunDescription } from './recovery-copy'
import { expiredDirectPreview, useDirectRunRecovery } from '../../hooks/useDirectRunRecovery'
import type { RecoveryItemStatus } from '../../types/run-recovery'
import { Button, Modal, ModalContent } from '../callback-compensation/primitives'
import { formatRecoveryTime, RecoveryCounts, RecoveryItems, recoveryModeName, recoveryTimeZone } from './RecoveryBatchView'
import { RecoveryDialogHeader } from './RecoveryDialogHeader'
import { defaultRecoveryForm, recoveryScope, RecoveryScopeForm } from './RecoveryScopeForm'

export function RunRecoveryDirectDialog({ workflowId, title, retryInNewSession, onClose, onDenied }: {
  workflowId: string; title?: string; retryInNewSession: boolean; onClose: () => void; onDenied: () => void
}) {
  const titleId = useId()
  const content = useRef<HTMLDivElement>(null)
  const [form, setForm] = useState(defaultRecoveryForm)
  const [confirming, setConfirming] = useState(false)
  const [acknowledged, setAcknowledged] = useState(false)
  const [invalidRange, setInvalidRange] = useState(false)
  const [expiredDeadline, setExpiredDeadline] = useState<number>()
  const { preview, pending, execution, error, clearPreview, loadPreview, send, stop, dispose } = useDirectRunRecovery(workflowId, onDenied, retryInNewSession)
  const scope = recoveryScope(form, true)
  const sample = preview?.hasMore === true
  const expired = !!preview && (expiredDeadline === preview.expiresAt || Date.now() >= preview.expiresAt)
  const ready = preview?.items.filter(item => item.status === 'ready').length ?? 0
  const canConfirm = !!preview?.snapshot && !pending && !expired && (ready > 0 || sample)
  const running = execution?.phase === 'sending' || execution?.phase === 'stopping'
  const step = execution ? (running ? 'progress' : 'result') : preview ? 'preview' : 'scope'
  const alert = error ?? (!execution && expired ? expiredDirectPreview
    : invalidRange ? '请选择有效的失败完成时间范围，结束时间必须晚于开始时间，最多 31 天。' : null)

  useEffect(() => {
    if (!preview || execution) return
    const timeout = window.setTimeout(() => setExpiredDeadline(preview.expiresAt), Math.max(0, Math.min(preview.expiresAt - Date.now(), 2_147_483_647)))
    return () => window.clearTimeout(timeout)
  }, [preview, execution])
  useEffect(() => {
    if (!content.current) return
    content.current.scrollTop = 0
    content.current.focus({ preventScroll: true })
  }, [step, confirming])

  function makePreview() {
    setInvalidRange(!scope)
    if (scope) void loadPreview(scope)
  }

  function withFreshPreview(action: () => void) {
    if (!canConfirm || !preview) return
    if (Date.now() >= preview.expiresAt) {
      setExpiredDeadline(preview.expiresAt)
      return
    }
    action()
  }

  function close() {
    dispose()
    onClose()
  }

  const count = (...statuses: RecoveryItemStatus[]) => execution?.items.filter(item => statuses.includes(item.status)).length ?? 0
  const moreToScan = !!execution && (execution.hasMore || execution.loadingPage)
  const paged = !!execution && (sample || execution.page > 1 || moreToScan)
  return <Modal open onOpenChange={open => { if (!open) close() }}>
    <ModalContent labelledBy={titleId} closeLabel="关闭批量恢复窗口"
      className="flex max-h-[calc(100dvh-2rem)] max-w-[900px] flex-col gap-0 overflow-hidden rounded-xl p-0">
      <RecoveryDialogHeader titleId={titleId} workflowId={workflowId} title={title} step={step} />
      <div ref={content} tabIndex={-1} className="min-h-0 flex-1 space-y-3 overflow-y-auto p-4 outline-none sm:px-6">
        {alert && <p role="alert" className="rounded-lg border border-warning/25 bg-warning/10 p-2 text-xs text-warning-foreground">{alert}</p>}
        {preview && !sample && ready === 0 && <p role="status" className="rounded-lg border border-border bg-muted p-2 text-xs text-muted-foreground">
          没有符合条件的运行可发送。{preview.items.length ? '请查看各条运行的跳过原因，或调整失败完成时间范围后重新预览。' : '请调整失败完成时间范围后重新预览。'}
        </p>}
        {execution ? <div className="space-y-3">
          <h3 className="text-base font-semibold">{recoveryModeName[form.mode]} · {
            execution.phase === 'sending' ? (execution.loadingPage ? '正在扫描下一批' : '正在逐条发送')
              : execution.phase === 'stopping' ? '已停止后续发送，正在等待当前请求结果'
              : execution.phase === 'stopped' ? '发送已停止' : '发送已结束'}</h3>
          {paged && <section aria-label="整个范围的累计进度" className="space-y-2 rounded-lg border border-primary/20 bg-primary/5 p-3">
            <h4 className="text-sm font-medium">整个所选范围（自动分批）</h4>
            <p className="text-xs tabular-nums text-muted-foreground">累计已扫描 {execution.previous.scanned + execution.items.length} 条运行</p>
            <p className="text-xs text-muted-foreground">{moreToScan
              ? execution.phase === 'sending'
                ? '范围总数未知：浏览器会自动扫描后续批次，无需再次确认。'
                : '范围未扫描完，范围总数未知；累计统计仅包含已扫描的运行。'
              : execution.phase === 'sending' ? '范围扫描已结束，仍在处理本批运行。'
                : execution.phase === 'finished' ? '范围扫描已结束。' : '范围已扫描完，但发送已停止；累计统计仅反映已处理的结果。'}</p>
            <RecoveryCounts counts={[
              ['累计已发送', execution.previous.sent + count('sent'), 'primary'],
              ['累计发送失败', execution.previous.failed + count('failed'), 'error'],
              ['累计待人工确认', execution.previous.unknown + count('unknown'), 'warning'],
              ['累计跳过', execution.previous.skipped + count('skipped')],
            ]} />
          </section>}
          {paged && <h4 className="text-sm font-medium">第 {execution.page} 批 · 本批扫描 {execution.items.length} 条 · 已处理 {count('sent', 'failed', 'unknown', 'skipped')} / {execution.items.length} 条</h4>}
          <RecoveryCounts counts={[
            ['已发送', count('sent'), 'primary'], ['发送失败', count('failed'), 'error'], ['待人工确认', count('unknown'), 'warning'],
            ['跳过', count('skipped')], ['发送中 / 待发送', count('dispatching', 'queued')], ['已停止', count('stopped')],
          ]} />
          <RecoveryItems items={execution.items} mode={form.mode} direct />
          {execution.previousUnknown.length > 0 && <details className="space-y-2 rounded-lg border border-warning/25 bg-warning/10 p-2">
            <summary className="cursor-pointer text-sm font-medium">前序批次待人工确认（{execution.previousUnknown.length} 条）</summary>
            <p className="text-xs text-muted-foreground">这些命令可能已发送。请先核对对应 Run 和 Bot 日志，不要直接重发。</p>
            <RecoveryItems items={execution.previousUnknown} mode={form.mode} direct regionLabel="前序批次待人工确认清单" />
          </details>}
          <p className="text-xs text-muted-foreground">「已发送」仅表示命令已提交投递，不代表工作流执行成功。发送结果不明时不会自动重发。</p>
        </div> : confirming && scope ? <div className="space-y-3 text-sm">
          <h3 className="text-base font-semibold">确认发送 · {recoveryModeName[form.mode]}</h3>
          <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2">
            <dt className="text-muted-foreground">失败时间</dt><dd>{formatRecoveryTime(scope.from)} 至 {formatRecoveryTime(scope.to)}（{recoveryTimeZone}）</dd>
            <dt className="text-muted-foreground">执行范围</dt><dd>整个所选时间范围</dd>
            <dt className="text-muted-foreground">{sample ? '首批可发送' : '可发送'}</dt><dd>{ready} 条运行 · 跳过 {(preview?.items.length ?? 0) - ready} 条</dd>
          </dl>
          {sample && <p className="text-muted-foreground">首批仅为样本，不代表整个范围。确认一次后，浏览器会在此窗口自动扫描后续批次，即使首批没有可发送项也会继续。</p>}
          <p className="text-muted-foreground">仅逐条发送所选范围内符合条件的运行，每项最多发起一次，不会自动重发。关闭窗口会停止后续发送，但不会撤回已发起的请求。</p>
          <p className="rounded-lg border border-warning/25 bg-warning/10 p-3 text-xs text-warning-foreground">
            {form.mode === 'rerun' ? `${rerunDescription} 整条工作流可能重复业务操作。`
              : retryInNewSession ? freshRetryDescription : '向原会话发送重试命令，指定原 Run 中唯一失败的节点。'}
            「已发送」仅表示命令已提交投递，不代表工作流执行成功。
          </p>
          <label className="flex items-start gap-2 text-xs text-muted-foreground">
            <input type="checkbox" className="accent-primary" checked={acknowledged} disabled={!canConfirm}
              onChange={event => setAcknowledged(event.target.checked)} />
            我确认处理整个所选时间范围内的可发送项，且结果不明时不会自动重发。
          </label>
        </div> : <RecoveryScopeForm retryInNewSession={retryInNewSession} singleRoundOnly messageDelivery entireRange directRange form={form}
          preview={preview && { items: preview.items, range: { hasMore: preview.hasMore } }} pending={pending}
          onChange={next => { setForm(next); clearPreview(); setInvalidRange(false) }} onPreview={makePreview} />}
      </div>
      <footer className="flex shrink-0 flex-wrap items-center justify-end gap-2 border-t border-border bg-card px-4 py-3 sm:px-6">
        <p className="mr-auto text-xs text-muted-foreground">仅在此窗口发送并显示结果；关闭后不会继续发送，也不会保留结果。</p>
        {execution ? <>
          {running && <Button size="sm" variant="outline" disabled={execution.phase === 'stopping'} onClick={stop}>停止后续发送</Button>}
          <Button size="sm" onClick={close}>关闭</Button>
        </> : confirming ? <>
          <Button size="sm" variant="outline" onClick={() => { setConfirming(false); setAcknowledged(false) }}>返回预览</Button>
          <Button size="sm" disabled={!canConfirm || !acknowledged}
            onClick={() => { if (acknowledged) withFreshPreview(() => void send()) }}>确认并发送</Button>
        </> : <>
          <Button size="sm" variant="outline" onClick={close}>取消</Button>
          <Button size="sm" disabled={!canConfirm} onClick={() => withFreshPreview(() => setConfirming(true))}>下一步：确认发送</Button>
        </>}
      </footer>
    </ModalContent>
  </Modal>
}
