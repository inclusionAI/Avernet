import type { NodeExecution } from '@avernet/clawweb-shared/web/types'
import { readNodeNotification } from '../utils/workflow-notifications'
import WorkflowNotificationRecord from './WorkflowNotificationRecord'

export default function NotificationNodeDetails({ node }: { node: NodeExecution }) {
  const output = readNodeNotification(node)
  return <section aria-label="通知详情" className="space-y-2 text-xs text-foreground">
    <h4 className="font-semibold text-muted-foreground">通知详情</h4>
    {output.status === 'missing' && <p className="text-muted-foreground">通知未记录，无法判断发送成功或失败。</p>}
    {output.status === 'invalid' && <p role="alert" className="text-destructive">通知输出记录无效，无法判断发送成功或失败。</p>}
    {output.status === 'recorded' && <WorkflowNotificationRecord notification={output.notification} />}
  </section>
}
