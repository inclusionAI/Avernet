import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render } from '@testing-library/react'
import { vi } from 'vitest'
import type { DingTalkAttempt, DingTalkNotification } from '../../../api/dingtalk-notifications'
import DingTalkNotificationPanel from '../NotificationPanel'

export const FLOW = 'flow-notifications'
export const BASE = `/api/runs/${FLOW}/dingtalk-notifications`
export function attempt(overrides: Partial<DingTalkAttempt> = {}): DingTalkAttempt {
  return { attemptId: 'attempt-1', requestedAt: 1795500000, responseAt: 1795500001, httpStatus: 200,
    outcome: 'accepted', processQueryKey: 'receipt-1', readStatus: 'unknown',
    request: { robotCode: 'robot-1', accessToken: 'must-not-render', markdown: '[审批](https://example.invalid/action?token=private)' },
    response: { processQueryKey: 'receipt-1', invalidStaffIdList: [] },
    events: [{ id: 1, event: 'send_response', timestamp: 1795500001, level: 'info', data: { outcome: 'accepted' } }], ...overrides }
}
export function notification(overrides: Partial<DingTalkNotification> = {}): DingTalkNotification {
  return { notificationId: 'notification-1', nodeId: 'review', cardId: 'card-1', purpose: 'approval', title: '人工审批通知',
    targetType: 'user', recipients: ['staff-1'], robotCode: 'robot-1', attempts: [attempt()], canQuery: true, canResend: true, ...overrides }
}
export function lifecycleNotification(overrides: Partial<DingTalkNotification> = {}): DingTalkNotification {
  return notification({ cardId: null, purpose: 'lifecycle', lifecycleEvent: 'node_succeeded', title: '节点完成通知', ...overrides })
}
export function json(value: unknown, status = 200) {
  return new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } })
}
export function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason: unknown) => void
  const promise = new Promise<T>((done, fail) => { resolve = done; reject = fail })
  return { promise, resolve, reject }
}
export function harness(initial = [notification()], options: { nodeId?: string; client?: QueryClient; readOnly?: boolean } = {}) {
  let items = initial
  let action: (url: string, init: RequestInit) => Promise<Response> = async () => json({ error: 'not configured' }, 500)
  const fetchMock = vi.fn<typeof fetch>(async (input, init) => {
    const url = String(input)
    if (url === `/api/runs/${FLOW}/notifications`) return json({ notifications: [] })
    if (!url.startsWith(BASE)) throw new Error(`Unexpected request: ${url}`)
    if (!init?.method || init.method === 'GET') return json({ items })
    return action(url, init)
  })
  vi.stubGlobal('fetch', fetchMock)
  const client = options.client ?? new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity, refetchOnWindowFocus: false }, mutations: { retry: false } } })
  const view = render(<QueryClientProvider client={client}><DingTalkNotificationPanel flowId={FLOW} nodeId={options.nodeId} readOnly={options.readOnly} /></QueryClientProvider>)
  return { ...view, client, fetchMock, setItems: (value: DingTalkNotification[]) => { items = value },
    setAction: (value: typeof action) => { action = value },
    posts: () => fetchMock.mock.calls.filter(([, init]) => init?.method === 'POST'),
  }
}
