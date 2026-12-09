import { useQuery } from '@tanstack/react-query'
import { readOnlyJson } from './read-only-json'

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
export interface WorkflowNotificationsResponse { notifications: WorkflowNotification[] }
export interface WorkflowNotificationResponse { notification: WorkflowNotification }

export const workflowNotificationsKey = (flowId: string) => ['workflow-notifications', flowId] as const
export const workflowNotificationKey = (id: string) => ['workflow-notification', id] as const

const targetIdentity = (target: { targetType: string; targetId: string }) => JSON.stringify([target.targetType, target.targetId])
const hasDuplicates = (values: string[]) => new Set(values).size !== values.length

// A malformed successful HTTP response is an error, never an empty notification list.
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

/** Both the run tab and node expansion read the same persisted business records. No browser writes. */
export function useWorkflowNotifications(flowId: string) {
  return useQuery({
    queryKey: workflowNotificationsKey(flowId),
    queryFn: async ({ signal }) => {
      const result = await readOnlyJson<WorkflowNotificationsResponse>(`/api/runs/${encodeURIComponent(flowId)}/notifications`, signal)
      if (!Array.isArray(result?.notifications)) throw new Error('通知列表响应格式无效')
      result.notifications.forEach(assertNotification)
      if (result.notifications.some(item => item.flowId !== flowId)) throw new Error('通知运行关联无效')
      return result
    },
    enabled: !!flowId, retry: false, staleTime: 5000,
  })
}

export function useWorkflowNotification(id: string) {
  return useQuery({
    queryKey: workflowNotificationKey(id),
    queryFn: async ({ signal }) => {
      const result = await readOnlyJson<WorkflowNotificationResponse>(`/api/notifications/${encodeURIComponent(id)}`, signal)
      assertNotification(result?.notification)
      if (result.notification.notificationId !== id) throw new Error('通知关联无效')
      return result
    },
    enabled: !!id, retry: false, staleTime: 5000,
  })
}
