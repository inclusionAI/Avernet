import { useMutation, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query'
import { fetchJson } from '@avernet/clawweb-shared/web/api/client'
import { readOnlyJson } from './read-only-json'

export interface DingTalkAuditEvent {
  id: number
  event: string
  timestamp: number
  level: string
  data: Record<string, unknown>
}

export interface DingTalkAttempt {
  attemptId: string
  requestedAt: number
  responseAt?: number
  httpStatus?: number
  outcome: 'accepted' | 'partial' | 'rejected' | 'unknown'
  processQueryKey?: string
  readStatus: 'read' | 'unread' | 'unknown'
  readAt?: number
  queryAt?: number
  readUserCount?: number
  pagesQueried?: number
  hasMore?: boolean
  request?: Record<string, unknown>
  response?: Record<string, unknown>
  events: DingTalkAuditEvent[]
}

export interface DingTalkNotification {
  recordKey?: string
  notificationId: string
  nodeId: string | null
  cardId: string | null
  purpose: string
  lifecycleEvent?: string
  title: string
  targetType: 'user' | 'group'
  recipients: string[]
  resendRecipients?: string[]
  robotCode?: string
  attempts: DingTalkAttempt[]
  canQuery: boolean
  queryBlockedReason?: string
  canResend: boolean
  resendBlockedReason?: string
}

export interface ResendIntent {
  attemptId: string
  reason: string
  idempotencyKey: string
}

type NotificationList = { items: DingTalkNotification[] }
type NotificationResult = { notification: DingTalkNotification }
type NotificationAction = { kind: 'query-read'; attemptId: string } | ({ kind: 'resend' } & ResendIntent)

/** A logical notification can have independent private/group transport records. */
export const notificationIdentity = (notification: Pick<DingTalkNotification, 'recordKey' | 'notificationId'>) => notification.recordKey ?? notification.notificationId

export const notificationQueryKey = (flowId: string) => ['dingtalk-notifications', flowId] as const
export const notificationActionKey = (flowId: string, identity: string) => ['dingtalk-notification-action', flowId, identity] as const
const intentKey = (flowId: string, id: string) => ['dingtalk-resend-intent', flowId, id] as const
const endpoint = (flowId: string) => `/api/runs/${encodeURIComponent(flowId)}/dingtalk-notifications`

/** One unresolved intent survives dialog/view changes; retries must not change its body or key. */
export function getResendIntent(client: QueryClient, flowId: string, id: string) {
  return client.getQueryData<ResendIntent>(intentKey(flowId, id))
}

export function retainResendIntent(client: QueryClient, flowId: string, id: string, attemptId: string, reason: string): ResendIntent {
  const existing = getResendIntent(client, flowId, id)
  if (existing) return existing
  const intent = { attemptId, reason: reason.trim(), idempotencyKey: crypto.randomUUID() }
  // This is in-memory request bookkeeping, not a new persistence/outbox mechanism.
  client.setQueryDefaults(intentKey(flowId, id), { gcTime: Infinity })
  client.setQueryData(intentKey(flowId, id), intent)
  return intent
}

export function useDingTalkNotifications(flowId: string) {
  return useQuery({
    queryKey: notificationQueryKey(flowId),
    queryFn: ({ signal }) => readOnlyJson<NotificationList>(endpoint(flowId), signal),
    enabled: !!flowId,
    retry: false,
    staleTime: 5000,
  })
}

async function performAction(flowId: string, id: string, action: NotificationAction): Promise<NotificationResult> {
  const { kind, ...body } = action
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), 30_000)
  try {
    return await fetchJson<NotificationResult>(`${endpoint(flowId)}/${encodeURIComponent(id)}/${kind}`, {
      method: 'POST', body: JSON.stringify(body), signal: controller.signal,
    })
  } finally { clearTimeout(timer) }
}

/** Keep the route ID unchanged while isolating mutations and unresolved intents by record. */
export function useDingTalkNotificationAction(flowId: string, id: string, identity = id) {
  const client = useQueryClient()
  return useMutation({
    mutationKey: notificationActionKey(flowId, identity),
    mutationFn: (action: NotificationAction) => performAction(flowId, id, action),
    // Never automatically repeat a send, including after an ambiguous timeout.
    retry: false,
    onSuccess: ({ notification }, action) => {
      // A mismatched response must not overwrite a sibling record or clear its intent.
      if (notification.notificationId !== id || (notification.recordKey ?? identity) !== identity) return
      client.setQueryData<NotificationList>(notificationQueryKey(flowId), (old) => old && ({
        items: old.items.map((item) => notificationIdentity(item) === identity
          ? notification.recordKey === undefined && item.recordKey !== undefined
            ? { ...notification, recordKey: item.recordKey } : notification
          : item),
      }))
      if (action.kind === 'resend' && getResendIntent(client, flowId, identity)?.idempotencyKey === action.idempotencyKey) {
        client.removeQueries({ queryKey: intentKey(flowId, identity), exact: true })
      }
    },
    // Even an error may have appended server-side audit evidence. Do not alter archive UI.
    onSettled: async () => {
      await Promise.all([
        notificationQueryKey(flowId), ['run-archive', flowId], ['run-timeline', flowId], ['run', flowId],
      ].map((queryKey) => client.invalidateQueries({ queryKey })))
    },
  })
}
