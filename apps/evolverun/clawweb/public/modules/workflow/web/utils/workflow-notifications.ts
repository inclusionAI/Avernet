import type { NodeExecution } from '@avernet/clawweb-shared/web/types'

export type NotificationDeliveryStatus = 'pending' | 'sending' | 'accepted' | 'partial' | 'rejected' | 'unknown'
export interface NotificationRecipient { targetType: 'user' | 'group'; targetId: string; name: string }
export interface NotificationSnapshot {
  schemaVersion: 1
  title: string
  summary?: string
  fields?: Array<{ label: string; value: string }>
  content?: string
  recipients: NotificationRecipient[]
}
export interface NotificationDelivery {
  targetKey: string
  targetType: 'user' | 'group'
  targetId: string
  targetName: string
  status: NotificationDeliveryStatus
  attemptId?: string | null
  receipt?: Record<string, unknown> | null
  updatedAt: number
}
export interface WorkflowNotification {
  notificationId: string
  flowId: string
  nodeId: string
  workflowId: string
  snapshot: NotificationSnapshot
  createdAt: number
  deliveries: NotificationDelivery[]
}
const targetIdentity = (target: { targetType: string; targetId: string }) => JSON.stringify([target.targetType, target.targetId])
const hasDuplicates = (values: string[]) => new Set(values).size !== values.length

// Reject malformed or contradictory saved output rather than displaying partial evidence.
function assertNotification(value: WorkflowNotification): void {
  if (!value || typeof value.notificationId !== 'string' || typeof value.flowId !== 'string'
    || typeof value.nodeId !== 'string' || typeof value.workflowId !== 'string'
    || !Number.isFinite(value.createdAt) || value.snapshot?.schemaVersion !== 1
    || typeof value.snapshot.title !== 'string' || !Array.isArray(value.snapshot.recipients)
    || !Array.isArray(value.deliveries)
    || value.snapshot.recipients.some(target => !target || !['user', 'group'].includes(target.targetType)
      || typeof target.targetId !== 'string' || typeof target.name !== 'string')
    || value.deliveries.some(target => !target || !['user', 'group'].includes(target.targetType)
      || typeof target.targetKey !== 'string' || typeof target.targetId !== 'string'
      || typeof target.targetName !== 'string' || !Number.isFinite(target.updatedAt)
      || !['pending', 'sending', 'accepted', 'partial', 'rejected', 'unknown'].includes(target.status))
    || (value.snapshot.summary !== undefined && typeof value.snapshot.summary !== 'string')
    || (value.snapshot.content !== undefined && typeof value.snapshot.content !== 'string')
    || (value.snapshot.fields !== undefined && (!Array.isArray(value.snapshot.fields)
      || value.snapshot.fields.some(field => !field || typeof field.label !== 'string' || typeof field.value !== 'string')))) {
    throw new Error('通知记录响应格式无效')
  }
  // v1 has one immutable snapshot target and at most one delivery per identity.
  // Do not let a first-match join conceal a contradictory second receipt.
  if (hasDuplicates(value.snapshot.recipients.map(targetIdentity))
    || hasDuplicates(value.deliveries.map(targetIdentity))
    || hasDuplicates(value.deliveries.map(target => target.targetKey))) {
    throw new Error('通知目标记录重复或矛盾')
  }
}

export type NodeNotificationOutput =
  | { status: 'recorded'; notification: WorkflowNotification }
  | { status: 'missing' | 'invalid' }

/** The tracker saves executor result.result directly in node_executions.output_json. No extra reads. */
export function readNodeNotification(node: Pick<NodeExecution, 'flow_id' | 'node_id' | 'output_json'>): NodeNotificationOutput {
  if (!node.output_json) return { status: 'missing' }
  try {
    const output: unknown = JSON.parse(node.output_json)
    if (output && typeof output === 'object' && '_truncated' in output && output._truncated === true) {
      return { status: 'invalid' }
    }
    if (!output || typeof output !== 'object' || !('notification' in output) || output.notification == null) {
      return { status: 'missing' }
    }
    const notification = output.notification as WorkflowNotification
    assertNotification(notification)
    if (notification.flowId !== node.flow_id || notification.nodeId !== node.node_id) return { status: 'invalid' }
    return { status: 'recorded', notification }
  } catch {
    return { status: 'invalid' }
  }
}
