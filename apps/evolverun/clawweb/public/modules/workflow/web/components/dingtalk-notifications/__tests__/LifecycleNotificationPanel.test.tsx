import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { getResendIntent, notificationQueryKey } from '../../../api/dingtalk-notifications'
import type { DingTalkAttempt } from '../../../api/dingtalk-notifications'
import { blockedReasonText } from '../evidence'
import { attempt, BASE, deferred, FLOW, harness, json, lifecycleNotification, notification } from './test-support'

// jsdom has no native modal/focus implementation; application hooks, actions and caches remain real.
const dialogMethods = ['showModal', 'close'] as const
const originals = dialogMethods.map((method) => Object.getOwnPropertyDescriptor(HTMLDialogElement.prototype, method))
beforeAll(() => {
  Object.defineProperty(HTMLDialogElement.prototype, 'showModal', { configurable: true, value(this: HTMLDialogElement) { this.open = true } })
  Object.defineProperty(HTMLDialogElement.prototype, 'close', { configurable: true, value(this: HTMLDialogElement) { this.open = false } })
})
afterAll(() => {
  dialogMethods.forEach((method, index) => {
    const original = originals[index]
    if (original) Object.defineProperty(HTMLDialogElement.prototype, method, original)
    else Reflect.deleteProperty(HTMLDialogElement.prototype, method)
  })
})
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

async function card() { return screen.findByRole('article', { name: '节点完成通知' }) }
async function openConfirmation() {
  await card()
  await userEvent.click(screen.getByRole('button', { name: '重发钉钉', exact: true }))
  return screen.getByRole('dialog', { name: '确认重发钉钉通知' })
}
async function fillConfirmation(dialog: HTMLElement) {
  await userEvent.type(within(dialog).getByRole('textbox'), '补发原事件摘要提醒')
  await userEvent.click(within(dialog).getByRole('checkbox'))
}
function readBlock(row: HTMLElement) {
  return within(row).getByText('03 阅读状态').parentElement!
}
const gates = ['ROBOT_CREDENTIALS_UNAVAILABLE', 'LIFECYCLE_EVENT_UNAVAILABLE', 'LIFECYCLE_EVENT_DISABLED',
  'LIFECYCLE_TARGET_UNAVAILABLE', 'LIFECYCLE_CONFIG_CHANGED', 'CARD_OR_ACCESS_CHANGED', 'MUTATION_FORBIDDEN'] as const

describe('lifecycle event evidence and server capabilities', () => {
  it('distinguishes start and completion of the same node, preferring the server title', async () => {
    const h = harness([
      lifecycleNotification({ notificationId: 'started', lifecycleEvent: 'node_started', title: '后端开始标题' }),
      lifecycleNotification({ notificationId: 'finished', lifecycleEvent: 'node_succeeded', title: '后端完成标题' }),
    ], { nodeId: 'review' })
    const started = await screen.findByRole('article', { name: '后端开始标题' })
    const finished = screen.getByRole('article', { name: '后端完成标题' })
    expect(within(started).getByRole('heading')).toHaveTextContent('后端开始标题')
    expect(within(started).getByText(/事件：节点开始/)).toBeInTheDocument()
    expect(within(finished).getByText(/事件：节点成功/)).toBeInTheDocument()
    expect(h.posts()).toHaveLength(0)
    h.client.clear()
  })

  it('uses lifecycleEvent only as a fallback title and tolerates older DTOs without it', async () => {
    const h = harness([
      lifecycleNotification({ title: '', lifecycleEvent: 'node_started' }),
      lifecycleNotification({ notificationId: 'legacy', title: '旧通知', lifecycleEvent: undefined }),
    ])
    expect(await screen.findByRole('article', { name: '节点开始' })).toBeInTheDocument()
    expect(screen.getByRole('article', { name: '旧通知' })).not.toHaveTextContent('事件：')
    h.client.clear()
  })

  it.each(gates)('shows identical %s blocking reasons once with both ARIA references intact', async (code) => {
    const h = harness([lifecycleNotification({ canQuery: false, canResend: false, queryBlockedReason: code, resendBlockedReason: code })])
    const row = await card()
    const query = within(row).getByRole('button', { name: '查询已读状态' })
    const resend = within(row).getByRole('button', { name: '重发钉钉' })
    const reason = blockedReasonText(code, '')
    expect(within(row).getAllByText(reason)).toHaveLength(1)
    expect(query).toBeDisabled()
    expect(resend).toBeDisabled()
    expect(query).toHaveAccessibleDescription(reason)
    expect(resend).toHaveAccessibleDescription(reason)
    expect(query.getAttribute('aria-describedby')).toBe(resend.getAttribute('aria-describedby'))
    fireEvent.click(query)
    fireEvent.click(resend)
    expect(h.posts()).toHaveLength(0)
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    h.client.clear()
  })

  it('retains separate descriptions for different blocked reasons without leaking unknown codes', async () => {
    const h = harness([lifecycleNotification({ canQuery: false, queryBlockedReason: 'NO_PROCESS_QUERY_KEY', canResend: false, resendBlockedReason: 'private-backend-exception' })])
    const row = await card()
    const query = within(row).getByRole('button', { name: '查询已读状态' })
    const resend = within(row).getByRole('button', { name: '重发钉钉' })
    expect(query).toHaveAccessibleDescription('未保存钉钉回执，无法查询阅读状态。')
    expect(resend).toHaveAccessibleDescription('服务端未允许补发；请核对当前通知配置与操作权限。')
    expect(query.getAttribute('aria-describedby')).not.toBe(resend.getAttribute('aria-describedby'))
    expect(row).not.toHaveTextContent('private-backend-exception')
    h.client.clear()
  })

  it.each(['user', 'group'] as const)('never enables a prohibited %s query when resend is available', async (targetType) => {
    const h = harness([lifecycleNotification({ targetType, canQuery: false, queryBlockedReason: 'NO_PROCESS_QUERY_KEY' })])
    await card()
    expect(screen.getByRole('button', { name: '查询已读状态' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '重发钉钉' })).toBeEnabled()
    fireEvent.click(screen.getByRole('button', { name: '查询已读状态' }))
    expect(h.posts()).toHaveLength(0)
    h.client.clear()
  })
})

describe('lifecycle read queries use the existing real action API', () => {
  it.each(['read', 'unread', 'unknown'] as const)('queries a private attempt and renders %s honestly', async (readStatus) => {
    const original = lifecycleNotification({ attempts: [attempt({ attemptId: 'old-attempt' }), attempt()] })
    const h = harness([original])
    const updated = { ...original, attempts: [original.attempts[0], attempt({ readStatus, readAt: readStatus === 'read' ? 1795500099 : undefined, queryAt: 1795500100 })] }
    h.setAction(async () => { h.setItems([updated]); return json({ notification: updated }) })
    const row = await card()
    await userEvent.click(within(row).getByRole('button', { name: '查询已读状态' }))
    const label = readStatus === 'read' ? '已读' : readStatus === 'unread' ? '未读' : '阅读状态未知'
    await waitFor(() => expect(within(readBlock(row)).getByText(label, { exact: true })).toBeInTheDocument())
    await waitFor(() => expect(screen.getByRole('button', { name: '查询已读状态' })).toBeEnabled())
    expect(h.posts()).toHaveLength(1)
    expect(h.posts()[0][0]).toBe(`${BASE}/notification-1/query-read`)
    expect(JSON.parse(String(h.posts()[0][1]?.body))).toEqual({ attemptId: 'attempt-1' })
    expect(row).toHaveTextContent('送达未知')
    expect(h.client.getQueryData<{ items: typeof updated[] }>(notificationQueryKey(FLOW))?.items[0].attempts[1].readAt).toBe(updated.attempts[1].readAt)
    h.client.clear()
  })

  it.each([
    { readUserCount: 3, pagesQueried: 2, hasMore: true },
    { readUserCount: 0, pagesQueried: 1, hasMore: false },
    { readUserCount: 5, pagesQueried: 1, hasMore: false },
  ])('shows a group query result %j without inferring whole-group read/unread', async (counts) => {
    const original = lifecycleNotification({ targetType: 'group', recipients: ['group-current'] })
    const h = harness([original])
    const updated = { ...original, attempts: [attempt({ readStatus: 'unknown', queryAt: 1795500100, ...counts })] }
    h.setAction(async () => { h.setItems([updated]); return json({ notification: updated }) })
    const row = await card()
    await userEvent.click(within(row).getByRole('button', { name: '查询已读状态' }))
    await waitFor(() => expect(within(readBlock(row)).getByText(`已读 ${counts.readUserCount} 人`)).toBeInTheDocument())
    const current = within(readBlock(row))
    expect(current.getByText('阅读状态未知', { exact: true })).toBeInTheDocument()
    expect(current.getByText(`已查询 ${counts.pagesQueried} 页`)).toBeInTheDocument()
    expect(current.getByText(counts.hasMore ? /部分查询：仍有更多已读记录/ : /无全员总数/)).toBeInTheDocument()
    expect(current.queryByText('未读', { exact: true })).not.toBeInTheDocument()
    expect(current.queryByText('已读', { exact: true })).not.toBeInTheDocument()
    expect(h.posts()).toHaveLength(1)
    expect(h.posts()[0][0]).toBe(`${BASE}/notification-1/query-read`)
    expect(JSON.parse(String(h.posts()[0][1]?.body))).toEqual({ attemptId: 'attempt-1' })
    fireEvent.click(within(row).getByText('发送上下文与 attempt 历史'))
    fireEvent.click(within(row).getByText(/第 1 次发送/))
    expect(within(row).getAllByText(`已读 ${counts.readUserCount} 人`)).toHaveLength(2)
    h.client.clear()
  })

  it('uses only the latest aggregate, then hides old group counts as a current result after a failed query', async () => {
    const counts: Partial<DingTalkAttempt> = { readUserCount: 8, pagesQueried: 2, hasMore: true }
    const h = harness([lifecycleNotification({ targetType: 'group', attempts: [attempt({ queryAt: 1795500050, ...counts })] })])
    const row = await card()
    expect(within(readBlock(row)).getByText('已读 8 人')).toBeInTheDocument()
    const updated = lifecycleNotification({ targetType: 'group', attempts: [attempt({ readUserCount: 2, pagesQueried: 1, hasMore: false, queryAt: 1795500100 })] })
    h.setAction(async () => { h.setItems([updated]); return json({ notification: updated }) })
    await userEvent.click(screen.getByRole('button', { name: '查询已读状态' }))
    await waitFor(() => expect(within(readBlock(row)).getByText('已读 2 人')).toBeInTheDocument())
    expect(within(readBlock(row)).queryByText('已读 8 人')).not.toBeInTheDocument()
    h.setAction(async () => json({ code: 'LIFECYCLE_CONFIG_CHANGED', detail: 'secret-backend-detail' }, 409))
    await userEvent.click(screen.getByRole('button', { name: '查询已读状态' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('工作流通知配置已变化')
    expect(screen.getByRole('alert')).toHaveTextContent('当前阅读状态未知')
    expect(row).not.toHaveTextContent('secret-backend-detail')
    expect(within(readBlock(row)).queryByText(/已读 \d+ 人/)).not.toBeInTheDocument()
    fireEvent.click(within(row).getByText('发送上下文与 attempt 历史'))
    fireEvent.click(within(row).getByText(/第 1 次发送/))
    expect(within(row).getByText('已读 2 人')).toBeInTheDocument()
    h.client.clear()
  })
})

describe('lifecycle resends are confirmed summaries, not recreated events', () => {
  it.each(['user', 'group'] as const)('confirms a %s summary resend with the unchanged request body and preserved history', async (targetType) => {
    const original = lifecycleNotification({ targetType, recipients: [targetType === 'group' ? 'original-group' : 'original-user'] })
    const h = harness([original])
    const reply = deferred<Response>()
    h.setAction(() => reply.promise)
    const dialog = await openConfirmation()
    expect(within(dialog).getByText(/按工作流当前通知配置的目标补发原事件摘要/)).toHaveTextContent('不重放历史敏感正文，也不表示事件重新发生')
    expect(within(dialog).getByText('原通知对象（历史记录）')).toBeInTheDocument()
    expect(within(dialog).queryByText(/仅待处理（pending）审批/)).not.toBeInTheDocument()
    expect(within(dialog).getByRole('textbox')).toHaveAccessibleDescription(/精确机器人凭据、目标、权限和幂等标识/)
    const submit = within(dialog).getByRole('button', { name: '确认重发', exact: true })
    expect(submit).toBeDisabled()
    await userEvent.type(within(dialog).getByRole('textbox'), '补发原事件摘要提醒')
    expect(submit).toBeDisabled()
    await userEvent.click(within(dialog).getByRole('checkbox'))
    await userEvent.dblClick(submit)
    expect(h.posts()).toHaveLength(1)
    expect(h.posts()[0][0]).toBe(`${BASE}/notification-1/resend`)
    expect(JSON.parse(String(h.posts()[0][1]?.body))).toEqual({ attemptId: 'attempt-1', reason: '补发原事件摘要提醒', idempotencyKey: expect.stringMatching(/^[0-9a-f-]{36}$/) })
    const updated = { ...original, attempts: [attempt(), attempt({ attemptId: 'attempt-resend', processQueryKey: 'receipt-resend' })] }
    h.setItems([updated])
    await act(async () => reply.resolve(json({ notification: updated })))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(screen.getByRole('heading', { name: '节点完成通知' })).toHaveFocus()
    expect(screen.getByText('2 次发送')).toBeInTheDocument()
    expect(getResendIntent(h.client, FLOW, original.notificationId)).toBeUndefined()
    h.client.clear()
  })

  it('keeps cardweb pending-approval restrictions instead of lifecycle summary wording', async () => {
    const h = harness([notification({ purpose: 'cardweb', title: '节点完成通知' })])
    const dialog = await openConfirmation()
    expect(within(dialog).getByText(/仅待处理（pending）审批可重发原动作链接/)).toHaveTextContent('已结束审批不能重发原动作链接')
    expect(within(dialog).queryByText(/补发原事件摘要/)).not.toBeInTheDocument()
    h.client.clear()
  })

  it.each(['LIFECYCLE_EVENT_DISABLED', 'LIFECYCLE_TARGET_UNAVAILABLE', 'LIFECYCLE_CONFIG_CHANGED', 'private-backend-detail'])('safely handles %s and retains the exact unresolved intent after reopening', async (code) => {
    const h = harness([lifecycleNotification()])
    h.setAction(async () => json({ code, message: 'must-not-render-private-message' }, 409))
    let dialog = await openConfirmation()
    await fillConfirmation(dialog)
    await userEvent.click(within(dialog).getByRole('button', { name: '确认重发', exact: true }))
    const alert = await within(dialog).findByRole('alert')
    expect(alert).toHaveTextContent('结果未知')
    if (code !== 'private-backend-detail') expect(alert).toHaveTextContent(blockedReasonText(code, ''))
    expect(alert).not.toHaveTextContent('private-backend-detail')
    expect(alert).not.toHaveTextContent('must-not-render-private-message')
    const firstBody = String(h.posts()[0][1]?.body)
    await userEvent.click(within(dialog).getByRole('button', { name: '取消' }))
    dialog = await openConfirmation()
    expect(within(dialog).getByRole('textbox')).toHaveAttribute('readonly')
    await userEvent.click(within(dialog).getByRole('checkbox'))
    await userEvent.click(within(dialog).getByRole('button', { name: '以原幂等键重试' }))
    await within(dialog).findByRole('alert')
    expect(h.posts()).toHaveLength(2)
    expect(String(h.posts()[1][1]?.body)).toBe(firstBody)
    h.client.clear()
  })

  it('honors lifecycle capability revocation even after a valid confirmation was entered', async () => {
    const h = harness([lifecycleNotification()])
    const dialog = await openConfirmation()
    await fillConfirmation(dialog)
    act(() => h.client.setQueryData(notificationQueryKey(FLOW), { items: [lifecycleNotification({ canResend: false, resendBlockedReason: 'LIFECYCLE_EVENT_DISABLED' })] }))
    await waitFor(() => expect(within(dialog).getByRole('button', { name: '确认重发', exact: true })).toBeDisabled())
    expect(within(dialog).getByRole('textbox')).toHaveAccessibleDescription(blockedReasonText('LIFECYCLE_EVENT_DISABLED', ''))
    fireEvent.submit(dialog.querySelector('form')!)
    expect(h.posts()).toHaveLength(0)
    h.client.clear()
  })
})

describe('ordinary run_logs archive cache invalidation', () => {
  it.each([
    { kind: 'query-read', failure: false }, { kind: 'query-read', failure: true },
    { kind: 'resend', failure: false }, { kind: 'resend', failure: true },
  ] as const)('invalidates real log caches after $kind (failure=$failure), without replacing logs or another run', async ({ kind, failure }) => {
    const original = lifecycleNotification()
    const h = harness([original])
    const archive = { runLogs: [{ id: 1, source: 'ordinary-run-log', message: 'preserve original logs' }] }
    const keys = [['run-archive', FLOW], ['run-timeline', FLOW], ['run', FLOW]]
    keys.forEach((key) => h.client.setQueryData(key, archive))
    h.client.setQueryData(['run-archive', 'other-flow'], archive)
    h.setAction(async () => json(failure ? { code: 'LIFECYCLE_CONFIG_CHANGED' } : { notification: original }, failure ? 409 : 200))
    if (kind === 'query-read') {
      await card()
      await userEvent.click(screen.getByRole('button', { name: '查询已读状态' }))
    } else {
      const dialog = await openConfirmation()
      await fillConfirmation(dialog)
      await userEvent.click(within(dialog).getByRole('button', { name: '确认重发', exact: true }))
    }
    await waitFor(() => keys.forEach((key) => expect(h.client.getQueryState(key)?.isInvalidated).toBe(true)))
    expect(h.posts()).toHaveLength(1)
    keys.forEach((key) => expect(h.client.getQueryData(key)).toEqual(archive))
    expect(h.client.getQueryState(['run-archive', 'other-flow'])?.isInvalidated).toBe(false)
    h.client.clear()
  })
})
