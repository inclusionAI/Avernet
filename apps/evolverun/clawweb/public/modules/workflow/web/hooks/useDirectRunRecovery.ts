import { useLayoutEffect, useRef, useState } from 'react'
import { recoveryAccessDenied, recoveryErrorCode, recoveryErrorStatus, recoveryRequestBlocked, runRecoveryApi } from '../api/run-recovery'
import type { RecoveryDirectPreview, RecoveryItem, RecoveryScope } from '../types/run-recovery'

export const expiredDirectPreview = '预览已过期，请重新预览。'
const blockedRequest = '请求未通过来源校验。请从受信任的工作台地址打开后再操作。'

interface DirectExecution {
  items: RecoveryItem[]
  phase: 'sending' | 'stopping' | 'stopped' | 'finished'
}

/** The dialog owns the preview and a single send sequence; it never persists or resumes them. */
export function useDirectRunRecovery(workflowId: string, onDenied: () => void) {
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
      const next = await runRecoveryApi.previewDirect(workflowId, scope, signal)
      if (!signal.aborted) setPreview(next)
    } catch (failure) {
      if (signal.aborted) return
      if (recoveryAccessDenied(failure)) { lifetime.current?.abort(); onDenied(); return }
      setError(recoveryRequestBlocked(failure) ? blockedRequest : '无法预览失败运行，请检查时间范围后重试。')
    } finally {
      previewing.current = false
      if (!signal.aborted) setPending(false)
    }
  }

  function stop() {
    if (!sequence.current || lifetime.current?.signal.aborted) return
    sequence.current.stopped = true
    setExecution(current => current?.phase === 'sending' ? {
      phase: 'stopping', items: current.items.map(item => item.status === 'queued' ? { ...item, status: 'stopped' } : item),
    } : current)
    // Keep reading the current response; stopping cannot revoke the request already started.
  }

  async function send() {
    const signal = lifetime.current?.signal
    if (!signal || signal.aborted || sequence.current || previewing.current || !preview?.snapshot || preview.hasMore) return
    const { items, snapshot, expiresAt } = preview
    const ready = items.filter(item => item.status === 'ready')
    if (!ready.length) return
    if (Date.now() >= expiresAt) { setError(expiredDirectPreview); return }
    const run = { stopped: false }
    sequence.current = run
    setExecution({ phase: 'sending', items: items.map(item => item.status === 'ready' ? { ...item, status: 'queued' } : item) })
    setError(null)
    const update = (item: RecoveryItem) => setExecution(current => current && {
      ...current, items: current.items.map(row => row.flowId === item.flowId ? item : row),
    })
    for (const item of ready) {
      if (signal.aborted) return
      if (run.stopped) break
      if (Date.now() >= expiresAt) { setError(expiredDirectPreview); stop(); break }
      if (!Object.hasOwn(snapshot, item.flowId)) { setError('预览数据不完整，请重新预览。'); stop(); break }
      update({ ...item, status: 'dispatching' })
      try {
        const result = await runRecoveryApi.sendDirect(workflowId, snapshot[item.flowId], item, signal)
        if (signal.aborted) return
        update(result)
        // If expiry is found during the final server-side recheck, the current API
        // returns a skipped item with this exact reason rather than the initial HTTP 410.
        if (result.status === 'skipped' && result.detail === '预览已过期，未发送此项。') {
          setError(expiredDirectPreview); stop(); break
        }
      } catch (failure) {
        if (signal.aborted) return
        if (recoveryAccessDenied(failure)) { lifetime.current?.abort(); onDenied(); return }
        const expired = recoveryErrorStatus(failure) === 410
        const blocked = recoveryRequestBlocked(failure)
        const confirmedExpiry = expired && recoveryErrorCode(failure) === 'RECOVERY_PREVIEW_EXPIRED'
        update(blocked || confirmedExpiry ? { ...item, status: 'stopped', detail: blocked ? blockedRequest : expiredDirectPreview }
          : { ...item, status: 'unknown', detail: '发送结果未确认，可能已发送；请人工核对，不会自动重发。' })
        if (expired || blocked) { setError(expired ? expiredDirectPreview : blockedRequest); stop(); break }
      }
    }
    setExecution(current => current && { ...current, phase: run.stopped ? 'stopped' : 'finished' })
  }

  return { preview, pending, execution, error, clearPreview, loadPreview, send, stop, dispose: () => lifetime.current?.abort() }
}
