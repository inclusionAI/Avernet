import { useEffect, useState } from 'react'
import { isDevAuthMode } from '@avernet/clawweb-shared/web/hooks/useClientUser'

export interface CallbackCompensationIdentity { actorId: string; scopeKey: string; generation: number }

/** Native /auth/me observation fences UI only; capabilities still prove exact administrator access.
 * Visible focus/pageshow/storage rechecks preserve an unchanged identity during the bounded read.
 * Hidden documents, failed reads and actual actor/role/scope changes still invalidate the UI. */
export function useCallbackCompensationIdentity(): CallbackCompensationIdentity | null {
  const [identity, setIdentity] = useState<CallbackCompensationIdentity | null>(null)
  useEffect(() => {
    let disposed = false, sequence = 0, generation = 0, fingerprint: string | null = null
    let request: AbortController | null = null
    // Repeated browser events may replace requests, but cannot extend the first read's deadline.
    let deadline: number | null = null
    const forget = () => { fingerprint = null; deadline = null; setIdentity(null) }
    const check = async () => {
      const serial = ++sequence
      const expires = deadline ?? (deadline = Date.now() + 3000)
      request?.abort()
      const controller = new AbortController()
      request = controller
      const timer = window.setTimeout(() => {
        if (disposed || serial !== sequence) return
        ++sequence; controller.abort(); forget()
      }, Math.max(0, expires - Date.now()))
      try {
        const mode = isDevAuthMode() ? 'dev' : 'normal'
        const response = await fetch(mode === 'dev' ? '/api/auth/me?dev=1' : '/api/auth/me', {
          credentials: 'include', cache: 'no-store', signal: controller.signal,
        })
        if (!response.ok) throw new Error('Identity unavailable')
        const value = await response.json() as { userId?: unknown; isAdmin?: unknown }
        if (typeof value?.userId !== 'string' || !value.userId.trim()) throw new Error('Identity unavailable')
        if (disposed || controller.signal.aborted || serial !== sequence) return
        if (Date.now() >= expires) { ++sequence; controller.abort(); forget(); return }
        deadline = null
        const scopeKey = JSON.stringify([window.location.origin, mode])
        const next = JSON.stringify([scopeKey, value.userId, value.isAdmin === true])
        if (next !== fingerprint) {
          fingerprint = next
          setIdentity({ actorId: value.userId, scopeKey, generation: ++generation })
        }
      } catch {
        if (disposed || serial !== sequence) return
        forget()
      } finally { window.clearTimeout(timer) }
    }
    const invalidate = () => { if (document.visibilityState === 'visible') void check() }
    const visibility = () => {
      if (document.visibilityState === 'visible') invalidate()
      else { ++sequence; request?.abort(); forget() }
    }
    invalidate()
    const timer = window.setInterval(() => { if (document.visibilityState === 'visible') void check() }, 5000)
    window.addEventListener('focus', invalidate)
    window.addEventListener('pageshow', invalidate)
    window.addEventListener('storage', invalidate)
    document.addEventListener('visibilitychange', visibility)
    return () => {
      disposed = true; ++sequence; request?.abort(); window.clearInterval(timer)
      window.removeEventListener('focus', invalidate)
      window.removeEventListener('pageshow', invalidate)
      window.removeEventListener('storage', invalidate)
      document.removeEventListener('visibilitychange', visibility)
    }
  }, [])
  return identity
}
