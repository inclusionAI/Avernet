import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, renderHook, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import {
  getResendIntent, notificationActionKey, notificationIdentity, notificationQueryKey,
  useDingTalkNotificationAction, type DingTalkNotification,
} from '../../../api/dingtalk-notifications'
import { attempt, BASE, deferred, FLOW, harness, json, notification } from './test-support'

// Only fetch and jsdom's missing native dialog methods are replaced; app state stays real.
const methods = ['showModal', 'close'] as const
const originals = methods.map((method) => Object.getOwnPropertyDescriptor(HTMLDialogElement.prototype, method))
const clients = new Set<QueryClient>()
beforeAll(() => {
  Object.defineProperty(HTMLDialogElement.prototype, 'showModal', { configurable: true, value(this: HTMLDialogElement) { this.open = true } })
  Object.defineProperty(HTMLDialogElement.prototype, 'close', { configurable: true, value(this: HTMLDialogElement) { this.open = false } })
})
afterAll(() => {
  methods.forEach((method, index) => {
    const original = originals[index]
    if (original) Object.defineProperty(HTMLDialogElement.prototype, method, original)
    else Reflect.deleteProperty(HTMLDialogElement.prototype, method)
  })
})
afterEach(() => {
  cleanup()
  clients.forEach((client) => client.clear())
  clients.clear()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

const sharedId = 'same/notification ?审批#1'
function records(): DingTalkNotification[] {
  return [
    { title: '私聊运输记录', targetType: 'user' as const, recipient: 'staff-private', key: 'rk-81f0a07c', attemptId: 'attempt-private' },
    { title: '群聊甲运输记录', targetType: 'group' as const, recipient: 'group-alpha', key: 'rk-a94c2bd1', attemptId: 'attempt-group-alpha' },
    { title: '群聊乙运输记录', targetType: 'group' as const, recipient: 'group-beta', key: 'rk-c37e190b', attemptId: 'attempt-group-beta' },
  ].map(({ title, targetType, recipient, key, attemptId }) => notification({
    notificationId: sharedId, recordKey: key, title, targetType, recipients: [recipient],
    attempts: [attempt({ attemptId, processQueryKey: `receipt-${attemptId}` })],
  }))
}
function mount(items = records()) {
  const h = harness(items)
  clients.add(h.client)
  return h
}
async function row(item: DingTalkNotification) { return screen.findByRole('article', { name: item.title }) }
function queryButton(card: HTMLElement) { return within(card).getByRole('button', { name: '查询已读状态' }) }
function resendButton(card: HTMLElement) { return within(card).getByRole('button', { name: '重发钉钉', exact: true }) }
async function open(item: DingTalkNotification) {
  await userEvent.click(resendButton(await row(item)))
  return screen.getByRole('dialog', { name: '确认重发钉钉通知' })
}
async function fill(dialog: HTMLElement, reason: string) {
  await userEvent.type(within(dialog).getByRole('textbox'), reason)
  await userEvent.click(within(dialog).getByRole('checkbox'))
}
function body(post: ReturnType<ReturnType<typeof harness>['posts']>[number]) {
  return JSON.parse(String(post[1]?.body))
}
async function ambiguous(h: ReturnType<typeof harness>, item: DingTalkNotification, reason: string) {
  const dialog = await open(item)
  await fill(dialog, reason)
  await userEvent.click(within(dialog).getByRole('button', { name: '确认重发', exact: true }))
  expect(await within(dialog).findByRole('alert')).toHaveTextContent('结果未知')
  const sent = String(h.posts().at(-1)?.[1]?.body)
  await userEvent.click(within(dialog).getByRole('button', { name: '取消' }))
  return sent
}

describe('transport-scoped notification identity', () => {
  it('renders private and two group records without duplicate keys or leaking opaque identity and credentials', async () => {
    // Observe diagnostics without replacing console behavior.
    const errors = vi.spyOn(console, 'error')
    const warnings = vi.spyOn(console, 'warn')
    const items = records()
    const h = mount(items)
    await row(items[2])
    expect(screen.getAllByRole('article')).toHaveLength(3)
    for (const item of items) {
      const card = await row(item)
      expect(card).toHaveTextContent(item.recipients[0])
      expect(card).toHaveTextContent(item.attempts[0].attemptId)
      expect(card).toHaveTextContent('[链接已隐藏]')
      expect(card.querySelector('a')).toBeNull()
      expect(document.body.textContent).not.toContain(item.recordKey!)
    }
    for (const secret of ['must-not-render', 'https://example.invalid', 'token=private']) expect(document.body.textContent).not.toContain(secret)
    const diagnostics = [...errors.mock.calls, ...warnings.mock.calls].map((call) => call.join(' ')).join('\n')
    expect(diagnostics).not.toMatch(/same key|unique[\s\S]*key/i)
    expect(h.posts()).toHaveLength(0)
  })

  it.each([true, false])('updates only the selected group cache entry before list refetch can mask overbroad replacement (response recordKey: %s)', async (includeRecordKey) => {
    const items = records()
    const h = mount(items)
    await row(items[2])
    const updated = { ...items[1], attempts: [attempt({ ...items[1].attempts[0], readUserCount: 7, pagesQueried: 1, hasMore: false })] }
    const refetch = deferred<Response>()
    const initialFetch = h.fetchMock.getMockImplementation()!
    h.fetchMock.mockImplementation((input, init) => !init?.method || init.method === 'GET' ? refetch.promise : initialFetch(input, init))
    const { recordKey, ...withoutRecordKey } = updated
    const response = includeRecordKey ? updated : withoutRecordKey
    expect(Object.hasOwn(response, 'recordKey')).toBe(includeRecordKey)
    h.setAction(async () => json({ notification: response }))
    await userEvent.click(queryButton(await row(items[1])))
    await waitFor(() => {
      expect(h.client.getQueryData(notificationQueryKey(FLOW))).toEqual({ items: [items[0], updated, items[2]] })
      expect(h.client.getQueryState(notificationQueryKey(FLOW))?.fetchStatus).toBe('fetching')
    })
    const cached = h.client.getQueryData<{ items: DingTalkNotification[] }>(notificationQueryKey(FLOW))!.items
    expect(cached[1].recordKey).toBe(recordKey)
    expect(cached[0]).toEqual(items[0])
    expect(cached[2]).toEqual(items[2])
    expect(h.posts()).toHaveLength(1)
    expect(h.posts()[0][0]).toBe(`${BASE}/${encodeURIComponent(sharedId)}/query-read`)
    expect(body(h.posts()[0])).toEqual({ attemptId: items[1].attempts[0].attemptId })
    await act(async () => refetch.resolve(json({ items: [items[0], updated, items[2]] })))
    await waitFor(() => expect(queryButton(screen.getByRole('article', { name: items[1].title }))).toBeEnabled())
  })

  it('queries all three records independently while suppressing double clicks on each record', async () => {
    const items = records()
    const h = mount(items)
    const replies = items.map(() => deferred<Response>())
    h.setAction((_url, init) => replies[items.findIndex((item) => item.attempts[0].attemptId === JSON.parse(String(init.body)).attemptId)].promise)
    for (let index = 0; index < items.length; index++) {
      const card = await row(items[index])
      expect(queryButton(card)).toBeEnabled()
      expect(resendButton(card)).toBeEnabled()
      await userEvent.dblClick(queryButton(card))
      expect(h.posts()).toHaveLength(index + 1)
      expect(queryButton(card)).toBeDisabled()
      expect(resendButton(card)).toBeDisabled()
      expect(h.client.isMutating({ mutationKey: notificationActionKey(FLOW, items[index].recordKey!) })).toBe(1)
    }
    expect(h.posts().map(body)).toEqual(items.map((item) => ({ attemptId: item.attempts[0].attemptId })))
    await act(async () => replies.forEach((reply, index) => reply.resolve(json({ notification: items[index] }))))
    await waitFor(() => expect(h.client.isMutating()).toBe(0))
  })

  it('locks a pending resend only on its record and prevents duplicate form submissions', async () => {
    const items = records()
    const h = mount(items)
    const resendReply = deferred<Response>()
    const queryReply = deferred<Response>()
    h.setAction((url) => url.endsWith('/resend') ? resendReply.promise : queryReply.promise)
    const dialog = await open(items[1])
    await fill(dialog, '仅补发群聊甲记录')
    await userEvent.dblClick(within(dialog).getByRole('button', { name: '确认重发', exact: true }))
    fireEvent.submit(dialog.querySelector('form')!)
    expect(h.posts()).toHaveLength(1)
    expect(resendButton(await row(items[1]))).toBeDisabled()
    for (const item of [items[0], items[2]]) {
      expect(queryButton(await row(item))).toBeEnabled()
      expect(resendButton(await row(item))).toBeEnabled()
    }
    // Closing the modal does not remove the in-flight record lock.
    await userEvent.click(within(dialog).getByRole('button', { name: '取消' }))
    expect(queryButton(await row(items[1]))).toBeDisabled()
    await userEvent.dblClick(queryButton(await row(items[2])))
    expect(h.posts()).toHaveLength(2)
    expect(body(h.posts()[0])).toEqual({ attemptId: items[1].attempts[0].attemptId, reason: '仅补发群聊甲记录', idempotencyKey: expect.any(String) })
    expect(body(h.posts()[1])).toEqual({ attemptId: items[2].attempts[0].attemptId })
    await act(async () => {
      resendReply.resolve(json({ notification: items[1] }))
      queryReply.resolve(json({ notification: items[2] }))
    })
    await waitFor(() => expect(h.client.isMutating()).toBe(0))
  })

  it('isolates three unknown resend intents and reopens exact original bodies even after newer attempts', async () => {
    const items = records()
    const h = mount(items)
    const reasons = ['私聊原始补发理由', '群聊甲原始补发理由', '群聊乙原始补发理由']
    const sent: string[] = []
    for (let index = 0; index < items.length; index++) {
      const dialog = await open(items[index])
      expect(within(dialog).getByRole('textbox')).toHaveValue('')
      expect(within(dialog).getByRole('textbox')).not.toHaveAttribute('readonly')
      for (const prior of reasons.slice(0, index)) expect(dialog).not.toHaveTextContent(prior)
      await userEvent.click(within(dialog).getByRole('button', { name: '取消' }))
      sent.push(await ambiguous(h, items[index], reasons[index]))
    }
    const bodies = sent.map((value) => JSON.parse(value))
    expect(new Set(bodies.map((value) => value.idempotencyKey)).size).toBe(3)
    for (let index = 0; index < items.length; index++) {
      expect(bodies[index]).toEqual({ attemptId: items[index].attempts[0].attemptId, reason: reasons[index], idempotencyKey: expect.stringMatching(/^[0-9a-f-]{36}$/) })
      expect(getResendIntent(h.client, FLOW, items[index].recordKey!)).toEqual(bodies[index])
    }
    expect(getResendIntent(h.client, FLOW, sharedId)).toBeUndefined()
    const refreshed = items.map((item) => ({ ...item, attempts: [...item.attempts, attempt({ attemptId: `new-${item.recordKey}` })] }))
    h.setItems(refreshed)
    act(() => h.client.setQueryData(notificationQueryKey(FLOW), { items: refreshed }))
    for (let index = 0; index < items.length; index++) {
      const dialog = await open(items[index])
      expect(within(dialog).getByRole('textbox')).toHaveValue(reasons[index])
      expect(within(dialog).getByRole('textbox')).toHaveAttribute('readonly')
      expect(dialog).toHaveTextContent(items[index].attempts[0].attemptId)
      await userEvent.click(within(dialog).getByRole('checkbox'))
      await userEvent.click(within(dialog).getByRole('button', { name: '以原幂等键重试' }))
      await within(dialog).findByRole('alert')
      expect(String(h.posts().at(-1)?.[1]?.body)).toBe(sent[index])
      expect(h.posts().at(-1)?.[0]).toBe(`${BASE}/${encodeURIComponent(sharedId)}/resend`)
      await userEvent.click(within(dialog).getByRole('button', { name: '取消' }))
    }
    expect(h.posts()).toHaveLength(6)
  })

  it('clears only the successful group resend intent and retains both unresolved sibling intents', async () => {
    const items = records()
    const h = mount(items)
    const sent: string[] = []
    for (const item of items) sent.push(await ambiguous(h, item, `再次提醒${item.title}`))
    const updated = { ...items[1], attempts: [...items[1].attempts, attempt({ attemptId: 'resend-group-alpha' })] }
    h.setItems([items[0], updated, items[2]])
    h.setAction(async () => json({ notification: updated }))
    const dialog = await open(items[1])
    await userEvent.click(within(dialog).getByRole('checkbox'))
    await userEvent.click(within(dialog).getByRole('button', { name: '以原幂等键重试' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(String(h.posts()[3][1]?.body)).toBe(sent[1])
    expect(getResendIntent(h.client, FLOW, items[1].recordKey!)).toBeUndefined()
    for (const index of [0, 2]) {
      expect(getResendIntent(h.client, FLOW, items[index].recordKey!)).toEqual(JSON.parse(sent[index]))
      const siblingDialog = await open(items[index])
      expect(within(siblingDialog).getByRole('textbox')).toHaveValue(JSON.parse(sent[index]).reason)
      expect(within(siblingDialog).getByRole('textbox')).toHaveAttribute('readonly')
      await userEvent.click(within(siblingDialog).getByRole('button', { name: '取消' }))
    }
    const freshDialog = await open(items[1])
    expect(within(freshDialog).getByRole('textbox')).toHaveValue('')
    expect(within(freshDialog).getByRole('textbox')).not.toHaveAttribute('readonly')
  })

  it('preserves selected group dialog and draft across reordering same-ID records', async () => {
    const items = records()
    const h = mount(items)
    const dialog = await open(items[1])
    await fill(dialog, '排序后仍仅提醒群聊甲')
    act(() => h.client.setQueryData(notificationQueryKey(FLOW), { items: [items[2], items[0], items[1]] }))
    await waitFor(() => expect(screen.getAllByRole('article').map((card) => card.getAttribute('aria-label'))).toEqual([items[2].title, items[0].title, items[1].title]))
    expect(screen.getByRole('dialog')).toBe(dialog)
    expect(dialog.closest('article')).toHaveAccessibleName(items[1].title)
    expect(dialog).toHaveTextContent(items[1].recipients[0])
    expect(within(dialog).getByRole('textbox')).toHaveValue('排序后仍仅提醒群聊甲')
    expect(within(dialog).getByRole('checkbox')).toBeChecked()
    await userEvent.click(within(dialog).getByRole('button', { name: '确认重发', exact: true }))
    await within(dialog).findByRole('alert')
    expect(body(h.posts()[0]).attemptId).toBe(items[1].attempts[0].attemptId)
    expect(getResendIntent(h.client, FLOW, items[1].recordKey!)).toEqual(body(h.posts()[0]))
    for (const index of [0, 2]) expect(getResendIntent(h.client, FLOW, items[index].recordKey!)).toBeUndefined()
  })

  it('uses an optional opaque recordKey with nullish fallback instead of synthesizing target identities', () => {
    const legacy = notification({ notificationId: sharedId })
    expect(notificationIdentity(legacy)).toBe(sharedId)
    expect(notificationIdentity({ ...legacy, recordKey: undefined })).toBe(sharedId)
    expect(notificationIdentity({ ...legacy, recordKey: '' })).toBe('')
    for (const item of records()) expect(notificationIdentity(item)).toBe(item.recordKey)
  })

  it('preserves the two-argument legacy hook and encoded original flow/notification routes', async () => {
    const flowId = 'legacy/flow ?审批#1'
    const original = notification({ notificationId: sharedId })
    const updated = { ...original, attempts: [attempt({ readStatus: 'read' })] }
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
    clients.add(client)
    client.setQueryData(notificationQueryKey(flowId), { items: [original] })
    const fetchMock = vi.fn<typeof fetch>(async () => json({ notification: updated }))
    vi.stubGlobal('fetch', fetchMock)
    const { result } = renderHook(() => useDingTalkNotificationAction(flowId, sharedId), {
      wrapper: ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>,
    })
    await act(async () => { await result.current.mutateAsync({ kind: 'query-read', attemptId: 'attempt-1' }) })
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock.mock.calls[0][0]).toBe(`/api/runs/${encodeURIComponent(flowId)}/dingtalk-notifications/${encodeURIComponent(sharedId)}/query-read`)
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toEqual({ attemptId: 'attempt-1' })
    expect(client.getQueryData(notificationQueryKey(flowId))).toEqual({ items: [updated] })
    expect(client.getMutationCache().getAll()[0].options.mutationKey).toEqual(notificationActionKey(flowId, sharedId))
  })

  it('shares exactly one honest credential-blocking description between both disabled buttons', async () => {
    const blocked = { ...records()[1], canQuery: false, canResend: false, queryBlockedReason: 'ROBOT_CREDENTIALS_UNAVAILABLE', resendBlockedReason: 'ROBOT_CREDENTIALS_UNAVAILABLE' }
    const h = mount([blocked])
    const card = await row(blocked)
    const explanation = 'ClawWeb 当前无法取得与原消息机器人匹配的操作凭据，暂不能查询或重发；不代表原消息发送失败。'
    expect(within(card).getAllByText(explanation, { exact: true })).toHaveLength(1)
    const query = queryButton(card)
    const resend = resendButton(card)
    expect(query).toBeDisabled()
    expect(resend).toBeDisabled()
    expect(query).toHaveAccessibleDescription(explanation)
    expect(resend).toHaveAccessibleDescription(explanation)
    expect(query.getAttribute('aria-describedby')).toBeTruthy()
    expect(query.getAttribute('aria-describedby')).toBe(resend.getAttribute('aria-describedby'))
    fireEvent.click(query)
    fireEvent.click(resend)
    expect(h.posts()).toHaveLength(0)
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })
})
