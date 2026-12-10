import type { NotificationDeliveryStatus, WorkflowNotification } from '../api/workflow-notifications'
import { formatTime } from '../utils/time'
import { redactEvidence } from './dingtalk-notifications/evidence'

export const notificationStatusLabel: Record<NotificationDeliveryStatus, string> = {
  pending: '待发送', sending: '发送中（受理未知）', accepted: '平台已受理',
  partial: '平台部分受理', rejected: '平台未受理', unknown: '受理状态未知',
}
const targetIdentity = (type: string, id: string) => `${type}\0${id}`

/** Display only the frozen snapshot and saved per-target receipts, never infer delivery/read. */
export default function WorkflowNotificationRecord({ notification, detail = false }: { notification: WorkflowNotification; detail?: boolean }) {
  const { snapshot, deliveries } = notification
  const targets = new Set(snapshot.recipients.map(target => targetIdentity(target.targetType, target.targetId)))
  const rows = [
    ...snapshot.recipients.map(target => ({
      ...target, delivery: deliveries.find(item => targetIdentity(item.targetType, item.targetId) === targetIdentity(target.targetType, target.targetId)),
    })),
    ...deliveries.filter(item => !targets.has(targetIdentity(item.targetType, item.targetId)))
      .map(delivery => ({ targetType: delivery.targetType, targetId: delivery.targetId, name: delivery.targetName, delivery })),
  ]
  const href = `/notifications/${encodeURIComponent(notification.notificationId)}`

  return <article aria-label={`业务通知：${snapshot.title}`} className="overflow-hidden rounded-md border border-border bg-card text-xs text-foreground">
    <header className="flex flex-wrap items-center justify-between gap-2 border-b border-border bg-muted px-3 py-2">
      <h5 className="break-words font-medium">{snapshot.title}</h5>
      <span className="text-muted-foreground">创建于 {formatTime(notification.createdAt)}</span>
    </header>
    <div className="space-y-3 px-3 py-3">
      <dl className="grid grid-cols-[auto_minmax(0,1fr)] items-baseline gap-x-4 gap-y-2">
        <dt className="text-muted-foreground">通知 ID</dt><dd className="break-all font-mono">{notification.notificationId}</dd>
        <dt className="text-muted-foreground">节点</dt><dd className="break-all">{notification.nodeId}</dd>
        {detail && <><dt className="text-muted-foreground">运行</dt><dd className="break-all"><a className="text-primary hover:underline" href={`/runs/${encodeURIComponent(notification.flowId)}`}>{notification.flowId}</a></dd>
          <dt className="text-muted-foreground">工作流</dt><dd className="break-all">{notification.workflowId}</dd></>}
        {!detail && <><dt className="text-muted-foreground">详情链接</dt><dd className="min-w-0"><a href={href} target="_blank" rel="noopener noreferrer" className="break-all text-primary hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">{href}</a></dd></>}
      </dl>
      <section aria-label="消息快照" className="space-y-2">
        <h6 className="font-semibold text-muted-foreground">消息快照（发送时保存）</h6>
        {snapshot.summary !== undefined && <p className="whitespace-pre-wrap break-words">{snapshot.summary}</p>}
        {!!snapshot.fields?.length && <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-2">
          {snapshot.fields.map((field, index) => <div key={index} className="contents"><dt className="whitespace-pre-wrap break-words text-muted-foreground">{field.label}</dt><dd className="whitespace-pre-wrap break-words">{field.value}</dd></div>)}
        </dl>}
        {snapshot.content !== undefined && <p className="whitespace-pre-wrap break-words">{snapshot.content}</p>}
        {snapshot.summary === undefined && !snapshot.fields?.length && snapshot.content === undefined && <p className="text-muted-foreground">仅标题通知，未配置额外消息内容。</p>}
      </section>
      <section aria-label="通知收件目标" className="space-y-2">
        <h6 className="font-semibold text-muted-foreground">收件目标与发送记录</h6>
        <p className="text-muted-foreground">平台受理不代表终端送达或已读。送达与阅读状态未知；打开详情不会改变状态。</p>
        <div className="overflow-x-auto rounded border border-border">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-border bg-muted"><tr>{['目标类型', '收件人 / 群', '平台受理', '送达 / 阅读', '发送尝试', '更新时间', '回执'].map(label => <th key={label} scope="col" className="whitespace-nowrap px-3 py-2 font-medium">{label}</th>)}</tr></thead>
            <tbody>{rows.map(({ targetType, targetId, name, delivery }) => <tr key={targetIdentity(targetType, targetId)} className="border-b border-border last:border-0">
              <td className="px-3 py-2 align-top">{targetType === 'user' ? '人员' : '群'}</td>
              <td className="px-3 py-2 align-top"><p className="break-words">{name}</p><p className="break-all font-mono text-muted-foreground">{targetId}</p></td>
              <td className="px-3 py-2 align-top">{delivery ? notificationStatusLabel[delivery.status] : '受理状态未知（无发送记录）'}</td>
              <td className="px-3 py-2 align-top">送达未知 / 阅读未知</td>
              <td className="break-all px-3 py-2 align-top font-mono">{delivery?.attemptId || '—'}</td>
              <td className="whitespace-nowrap px-3 py-2 align-top">{delivery ? formatTime(delivery.updatedAt) : '—'}</td>
              <td className="px-3 py-2 align-top">{delivery?.receipt ? <details><summary className="cursor-pointer whitespace-nowrap text-primary">查看回执</summary><pre className="mt-2 max-w-sm whitespace-pre-wrap break-all">{JSON.stringify(redactEvidence(delivery.receipt), null, 2)}</pre></details> : '未保存回执'}</td>
            </tr>)}</tbody>
          </table>
        </div>
        {rows.length === 0 && <p className="text-muted-foreground">未保存收件目标，状态未知。</p>}
      </section>
    </div>
  </article>
}
