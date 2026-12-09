import { useState } from 'react'
import { notificationIdentity, useDingTalkNotifications } from '../../api/dingtalk-notifications'
import NotificationCard from './NotificationCard'
import { useWorkflowNotifications } from '../../api/workflow-notifications'
import WorkflowNotificationRecord from '../WorkflowNotificationRecord'
import NotificationReadError from '../NotificationReadError'
import { buttonClass, inputClass } from './evidence'

/** Inline approval details use audit evidence only; the run tab also includes business records. */
export default function DingTalkNotificationPanel({ flowId, nodeId, readOnly = false, includeBusiness = true }: {
  flowId: string; nodeId?: string; readOnly?: boolean; includeBusiness?: boolean
}) {
  const query = useDingTalkNotifications(flowId)
  const business = useWorkflowNotifications(includeBusiness ? flowId : '')
  const businessRecords = includeBusiness ? business.data?.notifications ?? [] : []
  const businessLoading = includeBusiness && business.isLoading
  const businessError = includeBusiness && business.isError
  const businessFetching = includeBusiness && business.isFetching
  const [search, setSearch] = useState('')
  const [outcome, setOutcome] = useState('all')
  const businessIds = new Set(businessRecords.map(item => item.notificationId))
  const records = businessRecords.filter(item => nodeId === undefined || item.nodeId === nodeId)
  const visibleRecords = records.filter(item => {
    const text = [item.snapshot.title, item.snapshot.summary, item.snapshot.content, item.notificationId, item.nodeId,
      ...item.snapshot.fields?.flatMap(field => [field.label, field.value]) ?? [],
      ...item.snapshot.recipients.flatMap(target => [target.name, target.targetId]),
      ...item.deliveries.map(target => target.attemptId)].join(' ').toLowerCase()
    return text.includes(search.trim().toLowerCase()) && (outcome === 'all' || item.deliveries.some(target => target.status === outcome))
  })
  // Business rows own their identity; audit rows remain available for approvals/lifecycle notifications.
  const items = (query.data?.items ?? []).filter((item) => !businessIds.has(item.notificationId) && (nodeId === undefined || item.nodeId === nodeId))
  const visible = items.filter((item) => {
    const text = [item.title, item.notificationId, item.nodeId, item.robotCode, ...item.recipients, ...item.attempts.map((attempt) => attempt.processQueryKey)].join(' ').toLowerCase()
    return text.includes(search.trim().toLowerCase()) && (outcome === 'all' || item.attempts.at(-1)?.outcome === outcome)
  })

  return (
    <section aria-label={nodeId ? '节点钉钉通知' : '钉钉通知'} className="min-w-0 space-y-3 text-foreground">
      <header className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold">钉钉通知 / 发送与回执</h3>
        <button type="button" className={buttonClass} disabled={query.isFetching || businessFetching} onClick={() => { void query.refetch(); if (includeBusiness) void business.refetch() }}>刷新通知记录</button>
      </header>
      <p className="rounded-md border border-border bg-muted/40 p-3 text-xs text-muted-foreground">平台受理 ≠ 终端送达。没有独立终端到达证据时统一为送达未知；未读不等于未送达。仅展示已保存的发送、返回与审计证据。</p>
      {!nodeId && <div className="flex flex-wrap gap-2">
        <label className="min-w-0 flex-1 text-xs"><span className="sr-only">搜索钉钉通知</span><input type="search" value={search} onChange={(event) => setSearch(event.target.value)} placeholder="搜索消息、收件人、节点或回执" className={`${inputClass} w-full`} /></label>
        <label className="text-xs"><span className="sr-only">平台受理状态筛选</span><select value={outcome} onChange={(event) => setOutcome(event.target.value)} className={inputClass}>
          <option value="all">全部受理状态</option><option value="accepted">已受理</option><option value="partial">部分受理</option><option value="rejected">未受理</option><option value="unknown">受理未知</option>
        </select></label>
      </div>}
      {businessLoading && <p role="status" className="text-xs text-muted-foreground">加载业务通知记录…</p>}
      {businessError && <NotificationReadError error={business.error} busy={business.isFetching} retry={() => { void business.refetch() }} />}
      {!businessError && visibleRecords.map(item => <WorkflowNotificationRecord key={item.notificationId} notification={item} />)}
      {query.isLoading && <p role="status" className="text-xs text-muted-foreground">加载钉钉通知证据…</p>}
      {query.isError && <div role="alert" className="rounded-md border border-border bg-card p-3 text-xs text-destructive">通知证据读取失败，不能推断没有通知。请点击“刷新通知记录”重试。</div>}
      {!query.isLoading && !query.isError && !businessLoading && !businessError && records.length === 0 && items.length === 0 && <p className="rounded-md border border-border bg-muted p-4 text-xs text-muted-foreground">暂无钉钉通知证据。旧运行可能未采集发送审计，不代表未发送或未读。</p>}
      {!businessLoading && !businessError && items.length + records.length > 0 && visible.length + visibleRecords.length === 0 && <p className="text-xs text-muted-foreground">没有匹配的通知，请调整搜索或筛选。</p>}
      {/* Wait for the business identity set before exposing possibly duplicate audit actions. */}
      {!businessLoading && visible.map((item) => <NotificationCard key={notificationIdentity(item)} flowId={flowId} notification={item} readOnly={readOnly} />)}
    </section>
  )
}
