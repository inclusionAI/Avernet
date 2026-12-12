import { useLayoutEffect, useRef, useState } from 'react'
import { directPagingUnavailable, recoveryAccessDenied, recoveryErrorCode, recoveryErrorStatus, recoveryRequestBlocked, runRecoveryApi } from '../api/run-recovery'
import type { RecoveryDirectPreview, RecoveryItem, RecoveryScope } from '../types/run-recovery'

export const expiredDirectPreview = '预览已过期，请重新预览。'
const blockedRequest = '请求未通过来源校验。请从受信任的工作台地址打开后再操作。'

interface DirectCounts {
  scanned: number
  sent: number
  failed: number
  unknown: number
  skipped: number
}

interface DirectExecution {
  items: RecoveryItem[]
  phase: 'sending' | 'stopping' | 'stopped' | 'finished'
  page: number
  hasMore: boolean
  loadingPage: boolean
  previous: DirectCounts
  previousUnknown: RecoveryItem[]
}

function queuedItems(items: RecoveryItem[]): RecoveryItem[] {
  return items.map(item => item.status === 'ready' ? { ...item, status: 'queued' } : item)
}

function addPage(previous: DirectCounts, items: RecoveryItem[]): DirectCounts {
  const counts = { ...previous, scanned: previous.scanned + items.length }
  for (const { status } of items) {
    if (status === 'sent' || status === 'failed' || status === 'unknown' || status === 'skipped') counts[status]++
  }
  return counts
}

/** The dialog owns the preview and a single send sequence; it never persists or resumes them. */
export function useDirectRunRecovery(workflowId: string, onDenied: () => void, retryInNewSession: boolean) {
  const lifetime = useRef<AbortController | null>(null)
  const previewing = useRef(false)
  const sequence = useRef<{ stopped: boolean } | null>(null)
  const [preview, setPreview] = useState<RecoveryDirectPreview>()
  const [pending, setPending] = useState(false)
  const [execution, setExecution] = useState<DirectExecution | null>(null)
  const [error, setError] = useState<string | null>(null)

  useLayoutEffect(() => {
    const controller = new AbortController()
    lifetime.current = controller
    // Fence continuations when the dialog is removed (e.g. workflow or actor changes).
    return () => controller.abort()
  }, [])

  function clearPreview() {
    setPreview(undefined)
    setError(null)
  }

  async function loadPreview(scope: RecoveryScope) {
    const signal = lifetime.current?.signal
    if (!signal || signal.aborted || previewing.current || sequence.current) return
    previewing.current = true
    clearPreview()
    setPending(true)
    try {
      const next = await runRecoveryApi.previewDirect(workflowId, scope, signal, retryInNewSession)
      if (!signal.aborted) setPreview(next)
    } catch (failure) {
      if (signal.aborted) return
      if (recoveryAccessDenied(failure)) { lifetime.current?.abort(); onDenied(); return }
      setError(recoveryRequestBlocked(failure) ? blockedRequest
        : failure instanceof Error && failure.message === directPagingUnavailable ? directPagingUnavailable : '无法预览失败运行，请检查时间范围后重试。')
    } finally {
      previewing.current = false
      if (!signal.aborted) setPending(false)
    }
  }

  function stop() {
    if (!sequence.current || lifetime.current?.signal.aborted) return
    sequence.current.stopped = true
    setExecution(current => current?.phase === 'sending' ? {
      ...current, phase: 'stopping', items: current.items.map(item => item.status === 'queued' ? { ...item, status: 'stopped' } : item),
    } : current)
    // Keep reading the current response; stopping cannot revoke the request already started.
  }

  async function send() {
    const signal = lifetime.current?.signal
    if (!signal || signal.aborted || sequence.current || previewing.current || !preview?.snapshot) return
    if (!preview.hasMore && !preview.items.some(item => item.status === 'ready')) return
    if (Date.now() >= preview.expiresAt) { setError(expiredDirectPreview); return }
    const run = { stopped: false }
    sequence.current = run
    setError(null)
    let page = preview
    let pageNumber = 1
    let previous: DirectCounts = { scanned: 0, sent: 0, failed: 0, unknown: 0, skipped: 0 }
    let previousUnknown: RecoveryItem[] = []
    const seen = new Set<string>()
    const cursors = new Set<string>()
    const stopWithError = (message: string) => { setError(message); stop() }
    const showPage = () => setExecution({ phase: 'sending', items: queuedItems(page.items), page: pageNumber,
      hasMore: page.hasMore, loadingPage: false, previous, previousUnknown })

    while (!signal.aborted && !run.stopped) {
      if (page.items.some(item => seen.has(item.flowId)) || (page.continuation && cursors.has(page.continuation))) {
        stopWithError('后续批次包含重复记录或游标，已停止发送。请先核对已发送结果。'); break
      }
      for (const { flowId } of page.items) seen.add(flowId)
      if (page.continuation) cursors.add(page.continuation)
      showPage()
      // Keep only current-page details and earlier unknown receipts for reconciliation.
      const results = [...page.items]
      const update = (index: number, item: RecoveryItem) => {
        results[index] = item
        setExecution(current => current && { ...current, items: current.items.map((row, i) => i === index ? item : row) })
      }
      for (const [index, item] of page.items.entries()) {
        if (signal.aborted) return
        if (run.stopped) break
        if (item.status !== 'ready') continue
        if (Date.now() >= page.expiresAt) { stopWithError(expiredDirectPreview); break }
        if (!Object.hasOwn(page.snapshot, item.flowId)) { stopWithError('预览数据不完整，请重新预览。'); break }
        update(index, { ...item, status: 'dispatching' })
        try {
          const result = await runRecoveryApi.sendDirect(workflowId, page.snapshot[item.flowId], item, signal)
          if (signal.aborted) return
          update(index, result)
          // Expiry can also be reported during the final server-side recheck.
          if (result.status === 'skipped' && result.detail === '预览已过期，未发送此项。') {
            stopWithError(expiredDirectPreview); break
          }
        } catch (failure) {
          if (signal.aborted) return
          if (recoveryAccessDenied(failure)) { lifetime.current?.abort(); onDenied(); return }
          const expired = recoveryErrorStatus(failure) === 410
          const blocked = recoveryRequestBlocked(failure)
          const confirmedExpiry = expired && recoveryErrorCode(failure) === 'RECOVERY_PREVIEW_EXPIRED'
          update(index, blocked || confirmedExpiry ? { ...item, status: 'stopped', detail: blocked ? blockedRequest : expiredDirectPreview }
            : { ...item, status: 'unknown', detail: '发送结果未确认，可能已发送；请人工核对，不会自动重发。' })
          if (expired || blocked) { stopWithError(expired ? expiredDirectPreview : blockedRequest); break }
        }
      }
      if (signal.aborted) return
      if (run.stopped || !page.continuation) break
      if (Date.now() >= page.expiresAt) { stopWithError(expiredDirectPreview); break }
      setExecution(current => current && { ...current, loadingPage: true })
      try {
        const next = await runRecoveryApi.nextDirectPage(workflowId, page.continuation, signal)
        if (signal.aborted) return
        if (run.stopped) break
        previous = addPage(previous, results)
        previousUnknown = previousUnknown.concat(results.filter(item => item.status === 'unknown'))
        page = next
        pageNumber++
      } catch (failure) {
        if (signal.aborted) return
        if (recoveryAccessDenied(failure)) { lifetime.current?.abort(); onDenied(); return }
        if (!run.stopped) stopWithError(recoveryRequestBlocked(failure) ? blockedRequest
          : recoveryErrorStatus(failure) === 410 ? expiredDirectPreview : '无法读取后续批次，已停止发送。请先核对已发送结果。')
        break
      }
    }
    setExecution(current => current && { ...current, loadingPage: false, phase: run.stopped ? 'stopped' : 'finished' })
  }

  return { preview, pending, execution, error, clearPreview, loadPreview, send, stop, dispose: () => lifetime.current?.abort() }
}
