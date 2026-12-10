import { useParams } from 'react-router-dom'
import { useWorkflowNotification } from '../api/workflow-notifications'
import NotificationReadError from '../components/NotificationReadError'
import WorkflowNotificationRecord from '../components/WorkflowNotificationRecord'
import { buttonClass } from '../components/dingtalk-notifications/evidence'

/** Uses the host's existing authentication shell and the reader API's exact run ACL. */
export default function NotificationDetail() {
  const { id = '' } = useParams<{ id: string }>()
  const query = useWorkflowNotification(id)
  return <div className="mx-auto max-w-5xl space-y-4 px-4 py-6 text-foreground sm:px-6">
    <header className="space-y-1">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h1 className="text-lg font-semibold">通知详情</h1>
        <button type="button" className={buttonClass} disabled={query.isFetching || !id} onClick={() => { void query.refetch() }}>刷新通知记录</button>
      </div>
      <p className="text-xs text-muted-foreground">只读消息快照与发送记录；收件人仍需具有对应运行的访问权限。</p>
    </header>
    {!id && <p role="alert">缺少通知 ID，请检查链接。</p>}
    {query.isLoading && <p role="status" className="text-sm text-muted-foreground">加载通知记录…</p>}
    {query.isError && <NotificationReadError error={query.error} busy={query.isFetching} retry={() => { void query.refetch() }} />}
    {!query.isError && query.data && <WorkflowNotificationRecord notification={query.data.notification} detail />}
  </div>
}
