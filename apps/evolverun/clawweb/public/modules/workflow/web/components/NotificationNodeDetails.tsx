import { useWorkflowNotifications } from '../api/workflow-notifications'
import NotificationReadError from './NotificationReadError'
import WorkflowNotificationRecord from './WorkflowNotificationRecord'
import { buttonClass } from './dingtalk-notifications/evidence'

export default function NotificationNodeDetails({ flowId, nodeId }: { flowId: string; nodeId: string }) {
  const query = useWorkflowNotifications(flowId)
  const records = (query.data?.notifications ?? []).filter(item => item.flowId === flowId && item.nodeId === nodeId)
    .toSorted((a, b) => b.createdAt - a.createdAt || a.notificationId.localeCompare(b.notificationId))
  return <section aria-label="通知详情" className="space-y-2 text-xs text-foreground">
    <header className="flex flex-wrap items-center justify-between gap-2">
      <h4 className="font-semibold text-muted-foreground">通知详情</h4>
      <button type="button" className={buttonClass} disabled={query.isFetching || !flowId} onClick={() => { void query.refetch() }}>刷新通知记录</button>
    </header>
    {query.isLoading && <p role="status" className="rounded-md border border-border bg-muted px-3 py-2 text-muted-foreground">加载通知记录…</p>}
    {query.isError && <NotificationReadError error={query.error} busy={query.isFetching} retry={() => { void query.refetch() }} />}
    {!query.isLoading && !query.isError && records.length === 0 && <p className="text-muted-foreground">暂无业务通知记录，不代表已发送或已读。</p>}
    {!query.isError && records.map(item => <WorkflowNotificationRecord key={item.notificationId} notification={item} />)}
  </section>
}
