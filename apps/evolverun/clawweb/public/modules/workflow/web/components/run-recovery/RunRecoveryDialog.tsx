import { useEffect, useId, useRef, useState } from 'react'
import { recoveryAccessDenied, recoveryErrorCode, recoveryErrorStatus, recoveryRequestBlocked } from '../../api/run-recovery'
import { useRunRecoveryBatch } from '../../hooks/useRunRecovery'
import { Button, Modal, ModalContent, ModalDescription, ModalHeader, ModalTitle } from '../callback-compensation/primitives'
import { formatRecoveryTime, RecoveryBatchView, recoveryModeName, recoveryTimeZone } from './RecoveryBatchView'
import { defaultRecoveryForm, recoveryScope, RecoveryScopeForm } from './RecoveryScopeForm'

const previewIdPattern = /^[a-f0-9-]{36}$/

function clearPendingPreview(storageKey: string, previewId: string | null) {
  try {
    if (previewId && window.sessionStorage.getItem(storageKey) === previewId) window.sessionStorage.removeItem(storageKey)
  } catch { /* Storage can be unavailable. */ }
}

export function RunRecoveryDialog({ workflowId, title, onClose, onDenied, singleRoundOnly = false, entireRange = false }: {
  workflowId: string; title?: string; onClose: () => void; onDenied: () => void; singleRoundOnly?: boolean; entireRange?: boolean
}) {
  const titleId = useId()
  const content = useRef<HTMLDivElement>(null)
  // Keep only the opaque confirmation ID across dialog remounts/reloads in this tab.
  // The server still authorizes exact reads and checks preview ownership on every POST.
  const storageKey = `run-recovery:pending:${workflowId}`
  const [submittedPreviewId, setSubmittedPreviewId] = useState<string | null>(() => {
    try {
      const id = window.sessionStorage.getItem(storageKey)
      return id && previewIdPattern.test(id) ? id : null
    } catch { return null }
  })
  const { latest, detail, create, stop, preview, configureNewBatch } = useRunRecoveryBatch(workflowId, submittedPreviewId)
  const [form, setForm] = useState(defaultRecoveryForm)
  const [confirming, setConfirming] = useState(false)
  const [acknowledged, setAcknowledged] = useState(false)
  const [expired, setExpired] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const denied = [latest.error, detail.error, create.error, stop.error, preview.error].some(recoveryAccessDenied)
  const batch = detail.data
  const rangeBatch = entireRange ? batch?.range : undefined
  const singleRoundBatch = singleRoundOnly && batch?.maxRounds === 1
  const loadingLatest = latest.isPending || latest.isFetching
  const reconciling = !!submittedPreviewId && !batch
  const resolving = create.isPending || detail.isFetching
  const exactNotFound = recoveryErrorStatus(detail.error) === 404 && recoveryErrorCode(detail.error) === 'RECOVERY_BATCH_NOT_FOUND'
  const createCode = recoveryErrorCode(create.error)
  // An expiry response on a retry does not settle an earlier POST that might still be committing.
  // A missing/purged preview or a preview with no eligible items cannot be activated.
  const canReset = exactNotFound && !resolving
    && (createCode === 'RECOVERY_BATCH_NOT_FOUND' || createCode === 'RECOVERY_NO_ELIGIBLE_ITEMS')
  const canRetry = reconciling && exactNotFound && !resolving && !canReset
  const terminal = !!batch && batch.status !== 'running'
  const stage = batch ? terminal ? 3 : 2 : preview.data ? 1 : 0
  const scope = recoveryScope(form, singleRoundOnly)
  const items = preview.data?.items ?? []
  const ready = items.filter(item => item.status === 'ready').length
  const canConfirmPreview = ready > 0 || (entireRange && preview.data?.range?.hasMore === true)
  const skipped = items.filter(item => item.status === 'skipped').length
  const writing = create.isPending || stop.isPending
  const expiryMs = preview.data?.expiresAt

  useEffect(() => {
    if (denied) onDenied()
  }, [denied, onDenied])
  useEffect(() => {
    setExpired(false)
    if (expiryMs === undefined) return
    const timeout = window.setTimeout(() => setExpired(true), Math.max(0, Math.min(expiryMs - Date.now(), 2_147_483_647)))
    return () => window.clearTimeout(timeout)
  }, [expiryMs])
  useEffect(() => {
    if (batch?.batchId === submittedPreviewId) clearPendingPreview(storageKey, submittedPreviewId)
  }, [batch?.batchId, storageKey, submittedPreviewId])
  useEffect(() => {
    if (!content.current) return
    content.current.scrollTop = 0
    content.current.focus({ preventScroll: true })
  }, [stage, confirming, reconciling])

  function makePreview() {
    setError(null)
    if (!scope) {
      setError('请选择有效的失败完成时间范围，结束时间必须晚于开始时间，最多 31 天。')
      return
    }
    preview.reset()
    preview.mutate(entireRange ? { ...scope, executionScope: 'range' } : scope)
  }

  function start() {
    if (submittedPreviewId || !preview.data || !acknowledged || !canConfirmPreview || create.isPending) return
    const { previewId, expiresAt } = preview.data
    if (!previewIdPattern.test(previewId) || !Number.isFinite(expiresAt) || Date.now() >= expiresAt) return
    try { window.sessionStorage.setItem(storageKey, previewId) } catch { /* Retain in this dialog if storage is unavailable. */ }
    setSubmittedPreviewId(previewId)
    setError(null)
    create.mutate(previewId)
  }

  function resetConfirmation() {
    clearPendingPreview(storageKey, submittedPreviewId)
    configureNewBatch()
    setSubmittedPreviewId(null)
    preview.reset()
    setConfirming(false)
    setAcknowledged(false)
    setError(null)
  }

  if (denied) return null
  const sourceRejected = [latest.error, detail.error, create.error, stop.error, preview.error].some(recoveryRequestBlocked)
  const reconcileAlert = resolving || !detail.isError ? null
    : canReset ? '原预览不可再确认，按原预览编号未找到已创建的批次。'
    : !exactNotFound ? '无法读取原批次状态，请重新查询；不会自动提交。'
    : createCode === 'RECOVERY_PREVIEW_EXPIRED' ? '原预览已过期；仍未确认前一次提交的结果，请继续核对原批次。'
    : '暂未找到原批次。确认结果仍不明确；可查询状态或仅重试同一预览。'
  const alert = sourceRejected ? '请求未通过来源校验。请从受信任的工作台地址打开后再操作。'
    : reconciling ? reconcileAlert
    : detail.isError ? '批次状态刷新失败，以下为上次读取结果；请刷新状态后再操作。'
    : latest.isError ? '无法读取最新批次，暂不能创建新批次。'
    : stop.isError && !terminal && !batch?.stopRequested ? '未能确认停止结果；请查看最新批次状态。'
    : preview.isError ? (!entireRange && recoveryErrorStatus(preview.error) === 413 ? '匹配的失败运行超过 200 条，请缩小失败完成时间范围后重新预览。' : '无法预览失败运行，请检查时间范围后重试。')
    : expired && !batch ? '预览已过期，请重新预览。' : error
  return <Modal open onOpenChange={open => { if (!open && !writing) onClose() }}>
    <ModalContent labelledBy={titleId} closeLabel="关闭批量恢复窗口" closeDisabled={writing}
      className="flex max-h-[calc(100dvh-2rem)] max-w-[900px] flex-col gap-0 overflow-hidden rounded-xl p-0">
      <ModalHeader className="shrink-0 space-y-2 border-b border-border px-4 pt-5 sm:px-6">
        <div className="flex items-center gap-2 pr-8">
          <RecoveryIcon className="size-5 shrink-0 text-primary" />
          <ModalTitle id={titleId} className="text-lg font-semibold">批量重跑 / 重试</ModalTitle>
        </div>
        <ModalDescription className="break-all text-xs text-muted-foreground">
          仅处理当前工作流的失败运行 · {title || workflowId}{title && title !== workflowId ? <> · <code>{workflowId}</code></> : null}
        </ModalDescription>
        <ol aria-label="批量操作步骤" className="grid grid-cols-4 gap-2">
          {['选择范围', entireRange ? '首批预览' : '数据预览', rangeBatch || (!batch && entireRange) ? '范围进度' : '批次进度', '最终结果'].map((label, index) => <li key={label}
            aria-current={stage === index ? 'step' : undefined}
            className={`flex items-center gap-1 border-t-2 py-2 text-xs ${stage >= index ? 'border-primary text-primary' : 'border-border text-muted-foreground'}`}>
            <span className={`grid size-5 shrink-0 place-items-center rounded-full ${stage === index ? 'bg-primary text-primary-foreground' : 'bg-muted'}`}>{index + 1}</span>
            {label}
          </li>)}
        </ol>
      </ModalHeader>
      <div ref={content} tabIndex={-1} className="min-h-0 flex-1 space-y-3 overflow-y-auto p-4 outline-none sm:px-6">
        {alert && <p role="alert" className="rounded-lg border border-destructive/20 bg-destructive/5 p-2 text-xs text-destructive">{alert}</p>}
        {batch ? <RecoveryBatchView batch={batch} singleRoundOnly={singleRoundBatch} range={rangeBatch} /> : reconciling ?
          <div className="space-y-2 text-sm">
            <h3 className="font-semibold">核对批次创建结果</h3>
            <p className="break-all text-xs text-muted-foreground">原预览编号：<code>{submittedPreviewId}</code></p>
            {resolving ? <p role="status" className="text-muted-foreground">
              {create.isPending ? '正在提交确认…' : '正在按原预览编号查询批次…'}
            </p> : null}
          </div> : loadingLatest && !latest.isError ?
          <p role="status" className="text-sm text-muted-foreground">正在读取最新批次…</p> : latest.isError ? null : confirming && scope ?
          <div className="space-y-3 text-sm">
            <h3 className="text-base font-semibold">{entireRange ? '确认执行整个范围' : '确认创建批次'} · {recoveryModeName[form.mode]}</h3>
            <p className="text-muted-foreground">{entireRange
              ? '本次确认授权整个所选范围，不限于首批样本。服务端会自动扫描并处理后续各批，无需再次确认。范围总数须在扫描结束后才能确定。'
              : '本次只处理预览中的固定清单；新出现的失败运行不会自动加入。'}</p>
            <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2">
              <dt className="text-muted-foreground">失败时间</dt>
              <dd>{formatRecoveryTime(scope.from)} 至 {formatRecoveryTime(scope.to)}（{recoveryTimeZone}）</dd>
              {entireRange && <><dt className="text-muted-foreground">执行范围</dt><dd>整个所选范围（自动分批）</dd></>}
              <dt className="text-muted-foreground">{entireRange ? '首批可发送' : '可发送'}</dt><dd>{ready} 条运行 · 跳过 {skipped} 条</dd>
              <dt className="text-muted-foreground">执行策略</dt>
              <dd>{entireRange ? '每个可发送项最多发起一次，不会自动重发。可随时停止后续发送，已发送的请求不会取消。'
                : singleRoundOnly ? '只执行一轮，每个可发送项最多发起一次，不会自动重发。'
                : `最多 ${scope.maxRounds} 轮，轮次间隔 ${scope.intervalSeconds / 60} 分钟`}</dd>
            </dl>
            <p className="rounded-lg border border-warning/25 bg-warning/10 p-3 text-xs text-warning-foreground">
              {form.mode === 'rerun' ? '重跑会重新发送启动命令，整条工作流可能重复业务操作。' : '重试会在原 Run 中从唯一失败节点继续。'}
            </p>
            <label className="flex items-start gap-2 text-xs text-muted-foreground">
              <input type="checkbox" className="accent-primary" checked={acknowledged} disabled={writing || expired}
                onChange={event => setAcknowledged(event.target.checked)} />
              {entireRange ? '我确认处理整个所选范围内的可发送项，且结果不明时不会自动重发。'
                : '我确认只处理预览中的可发送项，且结果不明时不会自动重发。'}
            </label>
          </div> : <RecoveryScopeForm form={form} preview={preview.data} pending={preview.isPending} singleRoundOnly={singleRoundOnly} entireRange={entireRange}
            onChange={next => { setForm(next); preview.reset(); setError(null) }} onPreview={makePreview} />}
      </div>
      <footer className="flex shrink-0 flex-wrap items-center justify-end gap-2 border-t border-border bg-card px-4 py-3 sm:px-6">
        <p className="mr-auto text-xs text-muted-foreground">{rangeBatch ? '任务由服务端执行，关闭窗口不会停止；重新打开可查看进度。'
          : batch ? '关闭不影响批次执行；重新打开可继续查看。' : reconciling ? '只核对本次提交；不会自动重试。' : '预览并确认后才会创建批次。'}</p>
        {batch ? <>
          {detail.isError && <Button size="sm" variant="outline" loading={detail.isFetching} onClick={() => void detail.refetch()}>刷新状态</Button>}
          {terminal ? <Button size="sm" variant="outline" disabled={detail.isError} onClick={resetConfirmation}>配置新批次</Button> :
            <Button size="sm" variant="outline" loading={stop.isPending} disabled={batch.stopRequested || detail.isError}
              onClick={() => stop.mutate(batch.batchId)}>{batch.stopRequested ? '等待已发送请求结束'
                : rangeBatch ? '停止后续发送' : singleRoundBatch ? '停止未发送请求' : '停止后续轮次'}</Button>}
          <Button size="sm" disabled={writing} onClick={onClose}>关闭</Button>
        </> : reconciling ? <>
          <Button size="sm" variant="outline" disabled={writing} onClick={onClose}>关闭</Button>
          <Button size="sm" variant="outline" loading={detail.isFetching} disabled={writing}
            onClick={() => void detail.refetch()}>查询原批次</Button>
          {canReset ?
            <Button size="sm" disabled={writing} onClick={resetConfirmation}>返回配置</Button> :
            <Button size="sm" loading={create.isPending} disabled={!canRetry} onClick={() => {
              if (submittedPreviewId && canRetry) create.mutate(submittedPreviewId)
            }}>重试同一预览的确认</Button>}
        </> : latest.isError ? <>
          <Button size="sm" variant="outline" onClick={onClose}>关闭</Button>
          <Button size="sm" loading={latest.isFetching} onClick={() => void latest.refetch()}>重新读取最新批次</Button>
        </> : confirming ? <>
          <Button size="sm" variant="outline" disabled={writing} onClick={() => { setConfirming(false); setAcknowledged(false) }}>返回预览</Button>
          <Button size="sm" loading={create.isPending} disabled={!canConfirmPreview || !acknowledged || expired} onClick={start}>确认并启动</Button>
        </> : <>
          <Button size="sm" variant="outline" onClick={onClose}>取消</Button>
          <Button size="sm" disabled={!canConfirmPreview || expired || preview.isPending || loadingLatest} onClick={() => { setConfirming(true); setError(null) }}>下一步：确认发送</Button>
        </>}
      </footer>
    </ModalContent>
  </Modal>
}

export function RecoveryIcon({ className }: { className: string }) {
  return <svg className={className} aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
    <path d="m3 7 9-4 9 4-9 4-9-4Zm0 5 9 4 9-4M3 17l9 4 9-4" />
  </svg>
}
