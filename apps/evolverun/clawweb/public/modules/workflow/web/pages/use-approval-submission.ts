import { useEffect, useRef, useState, type Dispatch, type SetStateAction } from 'react'
import {
  ApprovalHttpError, ApprovalLoginRequiredError, beginApprovalLogin, clearApprovalLoginAttempt,
  fetchApprovalJson, OPEN_IN_BROWSER,
} from './approval-session-fetch'

type Vote = { status: 'pending' | 'approved' | 'rejected'; approvedBy: string[]; rejectedBy: string[] }
type ResolveResult = Partial<Vote> & { ok?: boolean; error?: string; message?: string }
type Feedback = ResolveResult & { notice?: string; conflict?: boolean }

export type ApprovalSessionProps = { onSessionLoginRequired?: () => 'redirecting' | 'unavailable' }

export function useApprovalSubmission<T extends Vote>(id: number, setData: Dispatch<SetStateAction<T | null>>,
  onSessionLoginRequired: ApprovalSessionProps['onSessionLoginRequired']) {
  const [result, setResult] = useState<Feedback | null>(null)
  const [actionLoading, setActionLoading] = useState(false)
  const request = useRef<AbortController | null>(null)
  useEffect(() => () => request.current?.abort(), [])
  const readOnly = !!onSessionLoginRequired && (result?.ok === true || result?.conflict === true)

  async function submit(action: 'approve' | 'reject', comment: string, detail?: Record<string, unknown>) {
    if (request.current || readOnly) return
    const controller = new AbortController()
    const { signal } = controller
    request.current = controller
    setActionLoading(true)
    const cardUrl = `/api/approval/${id}`
    // A read failure cannot undo a vote. Never route it through the POST's host callback.
    async function readBack(vote?: ResolveResult) {
      try {
        if (!onSessionLoginRequired) clearApprovalLoginAttempt()
        const fresh = await fetchApprovalJson<T>(cardUrl, { signal, explicitSessionChallengeOnly: !!onSessionLoginRequired })
        if (signal.aborted) return
        if (onSessionLoginRequired && fresh.status === 'pending' &&
            (vote?.status === 'approved' || vote?.status === 'rejected')) return
        setData(fresh)
      } catch (err) {
        if (signal.aborted) return
        if (!onSessionLoginRequired) {
          if (err instanceof ApprovalLoginRequiredError && beginApprovalLogin()) return
          setResult({ error: err instanceof ApprovalLoginRequiredError ? '未登录或登录状态已失效，请刷新页面后重试'
            : err instanceof Error ? err.message : '操作失败' })
          return
        }
        const reason = err instanceof ApprovalHttpError ? err.message : OPEN_IN_BROWSER
        setResult(prev => prev && ({ ...prev, notice: `未能刷新卡片详情。${reason}` }))
      }
    }

    let redirecting = false
    try {
      let vote: ResolveResult
      try {
        vote = await fetchApprovalJson<ResolveResult>(`${cardUrl}/resolve/session`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, signal,
          body: JSON.stringify({ action, comment: comment || undefined, detail }),
          explicitSessionChallengeOnly: !!onSessionLoginRequired,
        })
      } catch (err) {
        if (signal.aborted) return
        if (err instanceof ApprovalLoginRequiredError) {
          if (onSessionLoginRequired) {
            try { redirecting = onSessionLoginRequired() === 'redirecting' } catch { /* restricted host */ }
            setResult(redirecting ? { notice: `正在恢复登录；若未跳转，${OPEN_IN_BROWSER}` } : { error: `未能恢复登录。${OPEN_IN_BROWSER}` })
          } else if (!beginApprovalLogin()) {
            setResult({ error: '未登录或登录状态已失效，请刷新页面后重试' })
          }
          return
        }
        const conflict = !!onSessionLoginRequired && err instanceof ApprovalHttpError && err.status === 409
        setResult({ error: err instanceof Error ? err.message : '操作失败', conflict })
        if (conflict) await readBack()
        return
      }
      if (signal.aborted) return
      if (vote?.ok !== true || vote.error) {
        setResult({ error: vote?.error || vote?.message || '审批结果未确认，请刷新原卡查看' })
        return
      }
      setResult(vote)
      if (onSessionLoginRequired) {
        setData(prev => prev && ({ ...prev, status: vote.status ?? prev.status,
          approvedBy: vote.approvedBy ?? prev.approvedBy, rejectedBy: vote.rejectedBy ?? prev.rejectedBy }))
      }
      await readBack(vote)
    } finally {
      if (!redirecting && !signal.aborted) {
        request.current = null
        setActionLoading(false)
      }
    }
  }
  return { submit, result, actionLoading, readOnly }
}
