import { useEffect, useId, useRef, useState, type RefObject } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { notificationIdentity, getResendIntent, retainResendIntent, type DingTalkNotification, type ResendIntent } from '../../api/dingtalk-notifications'
import { blockedReasonText, buttonClass, inputClass, lifecycleEventText, notificationActionErrorText } from './evidence'

export default function ResendDialog({ flowId, notification, fallbackFocus, onSend, onClose }: {
  flowId: string
  notification: DingTalkNotification
  fallbackFocus: RefObject<HTMLHeadingElement | null>
  onSend: (intent: ResendIntent) => Promise<unknown>
  onClose: () => void
}) {
  const client = useQueryClient()
  const identity = notificationIdentity(notification)
  const [intent, setIntent] = useState(() => getResendIntent(client, flowId, identity))
  const [reason, setReason] = useState(intent?.reason ?? '')
  const [acknowledged, setAcknowledged] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const lock = useRef(false)
  const sent = useRef(false)
  const dialogRef = useRef<HTMLDialogElement>(null)
  const titleRef = useRef<HTMLHeadingElement>(null)
  const reasonRef = useRef<HTMLTextAreaElement>(null)
  const titleId = useId()
  const reasonId = useId()
  const helpId = useId()
  const latest = notification.attempts.at(-1)
  const isLifecycle = notification.purpose === 'lifecycle'
  const blocked = !notification.canResend || !latest
  const valid = reason.trim().length >= 4 && reason.trim().length <= 180 && acknowledged

  useEffect(() => {
    const dialog = dialogRef.current
    if (!dialog) return
    const opener = document.activeElement
    if (typeof dialog.showModal === 'function') dialog.showModal()
    else dialog.open = true
    reasonRef.current?.focus()
    return () => {
      if (typeof dialog.close === 'function') dialog.close()
      else dialog.open = false
      if (!sent.current && opener instanceof HTMLElement && opener.isConnected && !opener.matches(':disabled')) opener.focus({ preventScroll: true })
      else fallbackFocus.current?.focus({ preventScroll: true })
    }
  }, [fallbackFocus])

  async function submit() {
    if (lock.current) { titleRef.current?.focus(); return }
    if (blocked || !valid) return
    lock.current = true
    setBusy(true)
    setError('')
    titleRef.current?.focus()
    try {
      const saved = retainResendIntent(client, flowId, identity, latest.attemptId, reason)
      setIntent(saved)
      await onSend(saved)
      // Capabilities may update asynchronously; do not return to an old action becoming disabled.
      sent.current = true
      onClose()
    } catch (failure) {
      const safeReason = notificationActionErrorText(failure)
      setError(`${safeReason ? `${safeReason} ` : ''}重发请求未获确认，结果未知。请核对运行日志；重试将使用相同幂等键、原 attempt 与理由，不创建新的发送意图。`)
    } finally {
      lock.current = false
      setBusy(false)
    }
  }

  return (
    <dialog ref={dialogRef} aria-labelledby={titleId} className="m-auto max-h-[90dvh] w-[min(32rem,calc(100%_-_2rem))] overflow-auto rounded-lg border border-border bg-background p-0 text-foreground shadow-xl backdrop:bg-foreground/50"
      onClick={(event) => event.stopPropagation()} onCancel={(event) => { event.preventDefault(); onClose() }}>
      <form onSubmit={(event) => { event.preventDefault(); void submit() }} className="space-y-4 p-5">
        <h2 ref={titleRef} id={titleId} tabIndex={-1} className="text-base font-semibold">确认重发钉钉通知</h2>
        <p className="break-words text-sm">{notification.title || (isLifecycle ? lifecycleEventText(notification.lifecycleEvent) : notification.purpose)}</p>
        <dl className="space-y-2 text-xs [overflow-wrap:anywhere]">
          <div><dt className="text-muted-foreground">原通知对象（历史记录）</dt><dd>{notification.recipients.join('、') || '未记录收件人'}</dd></div>
          {notification.resendRecipients !== undefined && <div><dt className="text-muted-foreground">当前重发对象</dt><dd>{notification.resendRecipients.join('、') || '无可用重发对象'}</dd></div>}
          <div><dt className="text-muted-foreground">原 attempt</dt><dd className="font-mono">{intent?.attemptId ?? latest?.attemptId ?? '无发送证据'}</dd></div>
        </dl>
        <p className="rounded border border-border bg-muted p-3 text-xs">平台受理不等于终端送达，未读不等于未送达。重发会新增 attempt 并保留原回执。{isLifecycle ? '将按工作流当前通知配置的目标补发原事件摘要，不重放历史敏感正文，也不表示事件重新发生。' : '仅待处理（pending）审批可重发原动作链接；已结束审批不能重发原动作链接。'}</p>
        {intent && <p className="text-xs text-muted-foreground">保留上次重发意图；理由已锁定，重试复用同一幂等键。{intent.attemptId !== latest?.attemptId && '上述历史对象仅对应最近一次发送记录；保留意图的原 attempt 不是该记录，其原始对象未单独提供，不能据此归属阅读证据。'}</p>}
        <div>
          <label htmlFor={reasonId} className="mb-1 block text-xs font-medium">重发理由（必填，4–180 字）</label>
          <textarea ref={reasonRef} id={reasonId} value={reason} onChange={(event) => setReason(event.target.value)} required minLength={4} maxLength={180} readOnly={!!intent} disabled={busy}
            className={`${inputClass} min-h-24 w-full`} aria-describedby={helpId} />
        </div>
        <label className="flex items-start gap-2 text-xs"><input type="checkbox" checked={acknowledged} disabled={busy} onChange={(event) => setAcknowledged(event.target.checked)} required />
          <span>{notification.resendRecipients !== undefined ? '我已核对原通知与当前重发对象，理解重复通知风险并确认重发。' : isLifecycle ? '我已核对原事件与当前通知配置，理解按当前配置目标补发的重复通知风险并确认重发。' : '我已核对收件人与通知，理解重复通知风险并确认重发。'}</span></label>
        <p id={helpId} className="text-xs text-muted-foreground">{blocked ? blockedReasonText(notification.resendBlockedReason, '服务端未允许重发，或缺少发送证据。') : isLifecycle ? '服务端将重新校验原事件、当前通知配置、精确机器人凭据、目标、权限和幂等标识。请勿填写敏感信息。' : '服务端将重新校验审批状态、权限和幂等标识。请勿填写敏感信息。'}</p>
        {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
        <div className="flex justify-end gap-2">
          <button type="button" onClick={onClose} className={buttonClass}>取消</button>
          <button type="submit" disabled={busy || blocked || !valid} aria-busy={busy} className={`${buttonClass} border-primary text-primary`}>
            {busy ? '提交中…' : intent ? '以原幂等键重试' : '确认重发'}
          </button>
        </div>
      </form>
    </dialog>
  )
}
