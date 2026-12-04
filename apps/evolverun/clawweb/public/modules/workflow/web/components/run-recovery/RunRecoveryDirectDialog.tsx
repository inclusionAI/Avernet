import { useEffect, useId, useRef, useState } from 'react'
import { expiredDirectPreview, useDirectRunRecovery } from '../../hooks/useDirectRunRecovery'
import type { RecoveryItemStatus } from '../../types/run-recovery'
import { Button, Modal, ModalContent } from '../callback-compensation/primitives'
import { formatRecoveryTime, RecoveryCounts, RecoveryItems, recoveryModeName, recoveryTimeZone } from './RecoveryBatchView'
import { RecoveryDialogHeader } from './RecoveryDialogHeader'
import { defaultRecoveryForm, recoveryScope, RecoveryScopeForm } from './RecoveryScopeForm'

export function RunRecoveryDirectDialog({ workflowId, title, onClose, onDenied }: {
  workflowId: string; title?: string; onClose: () => void; onDenied: () => void
}) {
  const titleId = useId()
  const content = useRef<HTMLDivElement>(null)
  const [form, setForm] = useState(defaultRecoveryForm)
  const [confirming, setConfirming] = useState(false)
  const [acknowledged, setAcknowledged] = useState(false)
  const [invalidRange, setInvalidRange] = useState(false)
  const [expiredDeadline, setExpiredDeadline] = useState<number>()
  const { preview, pending, execution, error, clearPreview, loadPreview, send, stop, dispose } = useDirectRunRecovery(workflowId, onDenied)
  const scope = recoveryScope(form, true)
  const sample = preview?.hasMore === true
  const expired = !!preview && (expiredDeadline === preview.expiresAt || Date.now() >= preview.expiresAt)
  const ready = preview?.items.filter(item => item.status === 'ready').length ?? 0
  const canConfirm = !!preview?.snapshot && !sample && !expired && !pending && ready > 0
  const running = execution?.phase === 'sending' || execution?.phase === 'stopping'
  const step = execution ? (running ? 'progress' : 'result') : preview ? 'preview' : 'scope'
  const alert = error ?? (sample ? '匹配的失败运行超过 200 条。以下仅为样本，不能发送；请缩小失败完成时间范围后重新预览。'
    : !execution && expired ? expiredDirectPreview : invalidRange ? '请选择有效的失败完成时间范围，结束时间必须晚于开始时间，最多 31 天。' : null)

  useEffect(() => {
    if (!preview || execution || sample) return
    const timeout = window.setTimeout(() => setExpiredDeadline(preview.expiresAt), Math.max(0, Math.min(preview.expiresAt - Date.now(), 2_147_483_647)))
    return () => window.clearTimeout(timeout)
  }, [preview, execution, sample])
  useEffect(() => {
    if (!content.current) return
    content.current.scrollTop = 0
    content.current.focus({ preventScroll: true })
  }, [step, confirming])

  function makePreview() {
    setInvalidRange(!scope)
    if (scope) void loadPreview(scope)
  }

  function close() {
    dispose()
    onClose()
  }

  const count = (...statuses: RecoveryItemStatus[]) => execution?.items.filter(item => statuses.includes(item.status)).length ?? 0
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
            execution.phase === 'sending' ? '正在逐条发送' : execution.phase === 'stopping' ? '已停止后续发送，正在等待当前请求结果'
              : execution.phase === 'stopped' ? '发送已停止' : '发送已结束'}</h3>
          <RecoveryCounts counts={[
            ['已发送', count('sent'), 'primary'], ['发送失败', count('failed'), 'error'], ['待人工确认', count('unknown'), 'warning'],
            ['跳过', count('skipped')], ['发送中 / 待发送', count('dispatching', 'queued')], ['已停止', count('stopped')],
          ]} />
          <RecoveryItems items={execution.items} mode={form.mode} direct />
          <p className="text-xs text-muted-foreground">「已发送」仅表示命令已提交投递，不代表工作流执行成功。发送结果不明时不会自动重发。</p>
        </div> : confirming && scope ? <div className="space-y-3 text-sm">
          <h3 className="text-base font-semibold">确认发送 · {recoveryModeName[form.mode]}</h3>
          <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2">
            <dt className="text-muted-foreground">失败时间</dt><dd>{formatRecoveryTime(scope.from)} 至 {formatRecoveryTime(scope.to)}（{recoveryTimeZone}）</dd>
            <dt className="text-muted-foreground">可发送</dt><dd>{ready} 条运行 · 跳过 {(preview?.items.length ?? 0) - ready} 条</dd>
          </dl>
          <p className="text-muted-foreground">仅处理预览中的可发送项，逐条发送，每项最多发起一次。关闭窗口会停止后续发送，但不会撤回已发起的请求。</p>
          <p className="rounded-lg border border-warning/25 bg-warning/10 p-3 text-xs text-warning-foreground">
            {form.mode === 'rerun' ? '向新会话发送原启动命令，整条工作流可能重复业务操作。' : '向原会话发送重试命令，指定原 Run 中唯一失败的节点。'}
            「已发送」仅表示命令已提交投递，不代表工作流执行成功。
          </p>
          <label className="flex items-start gap-2 text-xs text-muted-foreground">
            <input type="checkbox" className="accent-primary" checked={acknowledged} disabled={!canConfirm}
              onChange={event => setAcknowledged(event.target.checked)} />
            我确认只处理预览中的可发送项，且结果不明时不会自动重发。
          </label>
        </div> : <RecoveryScopeForm singleRoundOnly messageDelivery previewSample={sample} form={form} preview={preview} pending={pending}
          onChange={next => { setForm(next); clearPreview(); setInvalidRange(false) }} onPreview={makePreview} />}
      </div>
      <footer className="flex shrink-0 flex-wrap items-center justify-end gap-2 border-t border-border bg-card px-4 py-3 sm:px-6">
        <p className="mr-auto text-xs text-muted-foreground">仅在此窗口发送并显示结果；关闭后不会继续发送，也不会保留结果。</p>
        {execution ? <>
          {running && <Button size="sm" variant="outline" disabled={execution.phase === 'stopping'} onClick={stop}>停止后续发送</Button>}
          <Button size="sm" onClick={close}>关闭</Button>
        </> : confirming ? <>
          <Button size="sm" variant="outline" onClick={() => { setConfirming(false); setAcknowledged(false) }}>返回预览</Button>
          <Button size="sm" disabled={!canConfirm || !acknowledged} onClick={() => { if (acknowledged) void send() }}>确认并发送</Button>
        </> : <>
          <Button size="sm" variant="outline" onClick={close}>取消</Button>
          <Button size="sm" disabled={!canConfirm} onClick={() => setConfirming(true)}>下一步：确认发送</Button>
        </>}
      </footer>
    </ModalContent>
  </Modal>
}
