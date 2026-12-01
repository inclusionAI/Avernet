import type { DingTalkAttempt } from '../../api/dingtalk-notifications'
import { formatTime } from '../../utils/time'
import { outcomeLabel, redactEvidence } from './evidence'

function JsonEvidence({ label, value }: { label: string; value: unknown }) {
  return (
    <details className="min-w-0 rounded-md border border-border p-3">
      <summary className="cursor-pointer text-xs text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">{label}</summary>
      {value == null ? <p className="mt-2 text-xs text-muted-foreground">未采集该证据</p> : (
        <pre className="mt-2 max-h-72 overflow-auto whitespace-pre-wrap break-all rounded bg-muted p-2 font-mono text-[11px]">{JSON.stringify(redactEvidence(value), null, 2)}</pre>
      )}
    </details>
  )
}

function GroupReadEvidence({ attempt }: { attempt: DingTalkAttempt }) {
  if (attempt.readUserCount === undefined && attempt.pagesQueried === undefined && attempt.hasMore === undefined) return null
  return <>
    {attempt.readUserCount !== undefined && <dd className="mt-1">已读 {attempt.readUserCount} 人</dd>}
    {attempt.pagesQueried !== undefined && <dd className="mt-1 text-muted-foreground">已查询 {attempt.pagesQueried} 页</dd>}
    <dd className="mt-1 text-muted-foreground">{attempt.hasMore ? '部分查询：仍有更多已读记录，人数仅代表已查询部分。' : '仅返回已读名单，无全员总数，不能推断全部已读或未读。'}</dd>
  </>
}

export function NotificationStatus({ attempt, queryFailed = false }: { attempt: DingTalkAttempt; queryFailed?: boolean }) {
  const reading = queryFailed ? 'unknown' : attempt.readStatus
  return (
    <dl className="grid grid-cols-1 gap-3 rounded-md border border-border bg-muted/40 p-3 text-xs sm:grid-cols-3">
      <div><dt className="text-muted-foreground">01 发送请求</dt><dd className="mt-1">已记录{attempt.httpStatus != null ? ` · HTTP ${attempt.httpStatus}` : ' · 响应未知'}</dd></div>
      <div><dt className="text-muted-foreground">02 平台受理</dt><dd className="mt-1">{outcomeLabel[attempt.outcome] ?? '受理状态未知'}</dd><dd className="mt-1 text-muted-foreground">不等于终端送达</dd></div>
      <div><dt className="text-muted-foreground">03 阅读状态</dt><dd className="mt-1">{reading === 'read' ? '已读' : reading === 'unread' ? '未读' : '阅读状态未知'}</dd>{!queryFailed && <GroupReadEvidence attempt={attempt} />}<dd className="mt-1 text-muted-foreground">送达未知</dd></div>
    </dl>
  )
}

export default function AttemptEvidence({ attempt, index }: { attempt: DingTalkAttempt; index: number }) {
  return (
    <details className="rounded-md border border-border bg-background p-3">
      <summary className="cursor-pointer text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
        第 {index + 1} 次发送 · {outcomeLabel[attempt.outcome] ?? '受理状态未知'} · {formatTime(attempt.requestedAt)}
      </summary>
      <div className="mt-3 space-y-3 text-xs">
        <dl className="grid gap-2 [overflow-wrap:anywhere] sm:grid-cols-2">
          <div><dt className="text-muted-foreground">attempt ID</dt><dd className="font-mono">{attempt.attemptId}</dd></div>
          <div><dt className="text-muted-foreground">processQueryKey</dt><dd className="font-mono">{attempt.processQueryKey || '未保存回执，无可用证据'}</dd></div>
          <div><dt className="text-muted-foreground">请求时间</dt><dd>{formatTime(attempt.requestedAt)}</dd></div>
          <div><dt className="text-muted-foreground">返回时间 / HTTP</dt><dd>{formatTime(attempt.responseAt ?? null)} / {attempt.httpStatus ?? '未知'}</dd></div>
          <div><dt className="text-muted-foreground">历史查询时间 / 阅读结果</dt><dd>{formatTime(attempt.queryAt ?? null)} / {attempt.readStatus === 'read' ? '已读' : attempt.readStatus === 'unread' ? '未读' : '未知'}</dd><GroupReadEvidence attempt={attempt} /></div>
          <div><dt className="text-muted-foreground">已读时间</dt><dd>{formatTime(attempt.readAt ?? null)}</dd></div>
        </dl>
        <div className="grid min-w-0 gap-2 md:grid-cols-2">
          <JsonEvidence label="发送请求（脱敏 JSON）" value={attempt.request} />
          <JsonEvidence label="钉钉返回（脱敏 JSON）" value={attempt.response} />
        </div>
        <details>
          <summary className="cursor-pointer text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">查询与操作审计 · {attempt.events.length} 条</summary>
          {attempt.events.length === 0 ? <p className="mt-2 text-muted-foreground">未采集该 attempt 的审计证据</p> : (
            <ol className="mt-2 space-y-2">
              {attempt.events.map((event) => <li key={event.id}>
                <p className="break-all">{formatTime(event.timestamp)} · {event.level} · {event.event}</p>
                <pre className="mt-1 max-h-56 overflow-auto whitespace-pre-wrap break-all rounded bg-muted p-2 font-mono text-[11px]">{JSON.stringify(redactEvidence(event.data), null, 2)}</pre>
              </li>)}
            </ol>
          )}
        </details>
      </div>
    </details>
  )
}
