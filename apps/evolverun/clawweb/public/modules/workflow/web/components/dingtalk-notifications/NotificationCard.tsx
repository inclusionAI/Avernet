import { useId, useRef, useState } from 'react'
import { useIsMutating, useQueryClient } from '@tanstack/react-query'
import { notificationIdentity, notificationActionKey, useDingTalkNotificationAction, type DingTalkNotification, type ResendIntent } from '../../api/dingtalk-notifications'
import AttemptEvidence, { NotificationStatus } from './AttemptEvidence'
import { blockedReasonText, buttonClass, lifecycleEventText, notificationActionErrorText } from './evidence'
import ResendDialog from './ResendDialog'

export default function NotificationCard({ flowId, notification, readOnly = false }: { flowId: string; notification: DingTalkNotification; readOnly?: boolean }) {
  const client = useQueryClient()
  const identity = notificationIdentity(notification)
  const action = useDingTalkNotificationAction(flowId, notification.notificationId, identity)
  const mutationKey = notificationActionKey(flowId, identity)
  const busy = useIsMutating({ mutationKey }) > 0
  const lock = useRef(false)
  const headingRef = useRef<HTMLHeadingElement>(null)
  const [resendOpen, setResendOpen] = useState(false)
  const [failedQueryAttempt, setFailedQueryAttempt] = useState<string | null>(null)
  const [queryError, setQueryError] = useState('')
  const queryHelpId = useId()
  const resendHelpId = useId()
  const latest = notification.attempts.at(-1)
  const isLifecycle = notification.purpose === 'lifecycle'
  const eventLabel = isLifecycle && notification.lifecycleEvent ? lifecycleEventText(notification.lifecycleEvent) : ''
  const title = notification.title || eventLabel || notification.purpose || '钉钉通知'
  const queryBlocked = readOnly || !latest || !notification.canQuery
  const resendBlocked = readOnly || !latest || !notification.canResend
  const queryReason = readOnly ? '只读视图不能发起阅读状态查询。' : !latest ? '无发送证据，不能查询。' : notification.canQuery ? '' : blockedReasonText(notification.queryBlockedReason, '服务端未允许查询当前回执。')
  const resendReason = readOnly ? '只读视图不能重发通知。' : !latest ? '无发送证据，不能重发。' : notification.canResend ? '' : blockedReasonText(notification.resendBlockedReason, isLifecycle ? '服务端未允许补发；请核对当前通知配置与操作权限。' : '服务端未允许重发；请核对审批状态与操作权限。')
  const sharedReason = queryBlocked && resendBlocked && queryReason === resendReason
  const isLocked = () => lock.current || client.isMutating({ mutationKey }) > 0

  async function queryRead() {
    if (queryBlocked || isLocked()) return
    lock.current = true
    try {
      await action.mutateAsync({ kind: 'query-read', attemptId: latest.attemptId })
      setFailedQueryAttempt(null)
      setQueryError('')
    } catch (error) {
      // Keep the stored attempt/history intact, but do not present an old result as this query's result.
      setFailedQueryAttempt(latest.attemptId)
      setQueryError(notificationActionErrorText(error))
    } finally { lock.current = false }
  }

  async function resend(intent: ResendIntent) {
    if (resendBlocked || isLocked()) throw new Error('notification_action_blocked')
    lock.current = true
    try { return await action.mutateAsync({ kind: 'resend', ...intent }) }
    finally { lock.current = false }
  }

  return (
    <article aria-label={title} className="min-w-0 space-y-3 rounded-lg border border-border bg-card p-4 text-foreground">
      <header className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0 space-y-1 [overflow-wrap:anywhere]">
          <h4 ref={headingRef} tabIndex={-1} className="text-sm font-semibold">{title}</h4>
          <p className="text-xs text-muted-foreground">{notification.targetType === 'group' ? '群聊' : '私聊'} · {notification.purpose || '未记录用途'} · 节点 {notification.nodeId ?? '未关联'}{eventLabel && ` · 事件：${eventLabel}`}</p>
          <p className="text-xs text-muted-foreground">最近一次发送对象：{notification.recipients.join('、') || '未记录'}</p>
        </div>
        <span className="rounded border border-border bg-muted px-2 py-1 text-xs">{notification.attempts.length} 次发送</span>
      </header>
      {latest ? <NotificationStatus attempt={latest} queryFailed={failedQueryAttempt === latest.attemptId} /> : (
        <p className="rounded-md bg-muted p-3 text-xs text-muted-foreground">暂无发送证据。历史数据未采集不等于未发送，不能据此推断已送达或未读。</p>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <button type="button" className={buttonClass} disabled={busy || queryBlocked} aria-busy={busy && action.variables?.kind === 'query-read'} aria-describedby={queryHelpId} onClick={() => { void queryRead() }}>查询已读状态</button>
        <button type="button" className={buttonClass} disabled={busy || resendBlocked} aria-describedby={sharedReason ? queryHelpId : resendHelpId} onClick={() => setResendOpen(true)}>重发钉钉</button>
      </div>
      <p id={queryHelpId} className="text-xs text-muted-foreground">{queryReason || '查询当前 attempt 的阅读状态；失败或不支持均不等于未读。'}</p>
      {!sharedReason && <p id={resendHelpId} className="text-xs text-muted-foreground">{resendReason || '仅服务端允许时可重发；需二次确认，新增 attempt 并保留历史。'}</p>}
      {failedQueryAttempt === latest?.attemptId && <p role="alert" className="text-xs text-destructive">{queryError && `${queryError} `}本次查询失败，当前阅读状态未知。历史查询证据保留在原 attempt 中；请核对后重试。</p>}
      <details className="text-xs">
        <summary className="cursor-pointer text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">发送上下文与 attempt 历史</summary>
        <dl className="my-3 grid gap-2 [overflow-wrap:anywhere] sm:grid-cols-2">
          <div><dt className="text-muted-foreground">notification ID</dt><dd className="font-mono">{notification.notificationId}</dd></div>
          <div><dt className="text-muted-foreground">关联审批 ID</dt><dd>{notification.cardId ?? '未关联'}</dd></div>
          <div><dt className="text-muted-foreground">robotCode</dt><dd className="font-mono">{notification.robotCode || '未采集'}</dd></div>
          <div><dt className="text-muted-foreground">最新回执 processQueryKey</dt><dd className="font-mono">{latest?.processQueryKey || '未保存回执，无可用证据'}</dd></div>
        </dl>
        <div className="space-y-2">{notification.attempts.map((attempt, index) => <AttemptEvidence key={attempt.attemptId} attempt={attempt} index={index} />)}</div>
      </details>
      {resendOpen && !readOnly && <ResendDialog flowId={flowId} notification={notification} fallbackFocus={headingRef} onSend={resend} onClose={() => setResendOpen(false)} />}
    </article>
  )
}
