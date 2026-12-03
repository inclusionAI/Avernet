import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { notificationQueryKey } from '../../../api/dingtalk-notifications'
import { attempt, BASE, deferred, FLOW, harness, json, notification } from './test-support'

const dialogMethods = ['showModal', 'close'] as const
const nativeDialogMethods = dialogMethods.map((method) => Object.getOwnPropertyDescriptor(HTMLDialogElement.prototype, method))
beforeAll(() => {
  Object.defineProperty(HTMLDialogElement.prototype, 'showModal', { configurable: true, value(this: HTMLDialogElement) { this.open = true } })
  Object.defineProperty(HTMLDialogElement.prototype, 'close', { configurable: true, value(this: HTMLDialogElement) { this.open = false } })
})
afterAll(() => {
  dialogMethods.forEach((method, index) => {
    const original = nativeDialogMethods[index]
    if (original) Object.defineProperty(HTMLDialogElement.prototype, method, original)
    else Reflect.deleteProperty(HTMLDialogElement.prototype, method)
  })
})
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

async function card() { return screen.findByRole('article', { name: '人工审批通知' }) }
async function openConfirmation() {
  await card()
  await userEvent.click(screen.getByRole('button', { name: '重发钉钉', exact: true }))
  return screen.getByRole('dialog', { name: '确认重发钉钉通知' })
}
async function fillConfirmation(dialog: HTMLElement) {
  await userEvent.type(within(dialog).getByRole('textbox', { name: /重发理由/ }), '收件人请求再次提醒')
  await userEvent.click(within(dialog).getByRole('checkbox'))
}

describe('DingTalk notification evidence', () => {
  it('shows honest empty history without fabricating send, unread or delivery evidence', async () => {
    harness([])
    expect(await screen.findByText(/旧运行可能未采集发送审计/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '重发钉钉' })).not.toBeInTheDocument()
    expect(screen.queryByText('已读', { exact: true })).not.toBeInTheDocument()
  })

  it('shares the flow API and filters inline evidence to the matching node only', async () => {
    const h = harness([notification(), notification({ notificationId: 'other', nodeId: 'other', title: '其他节点通知' })], { nodeId: 'review' })
    await card()
    expect(screen.queryByText('其他节点通知')).not.toBeInTheDocument()
    expect(screen.getByRole('region', { name: '节点钉钉通知' })).toBeInTheDocument()
    expect(h.fetchMock.mock.calls[0][0]).toBe(BASE)
    expect(screen.queryByRole('searchbox')).not.toBeInTheDocument()
    h.client.clear()
  })

  it.each(['accepted', 'partial', 'rejected', 'unknown'] as const)('keeps %s separate from delivery and read status', async (outcome) => {
    const h = harness([notification({ attempts: [attempt({ outcome, readStatus: 'unread' })] })])
    const row = await card()
    expect(within(row).getByText('送达未知')).toBeInTheDocument()
    expect(within(row).getByText('未读', { exact: true })).toBeInTheDocument()
    expect(within(row).queryByText('已送达', { exact: true })).not.toBeInTheDocument()
    h.client.clear()
  })

  it('renders request/response and audit evidence as safe text, hides credentials and action links', async () => {
    const h = harness([notification({ title: '<img src=x onerror=alert(1)>', attempts: [attempt({ response: { error: '<svg onload=alert(1)>' } })] })])
    const row = await screen.findByRole('article')
    expect(row.querySelector('img,svg,a')).toBeNull()
    expect(row.textContent).not.toContain('must-not-render')
    expect(row.textContent).not.toContain('https://example.invalid')
    expect(row.textContent).toContain('[链接已隐藏]')
    expect(row.textContent).toContain('发送请求（脱敏 JSON）')
    expect(row.textContent).toContain('钉钉返回（脱敏 JSON）')
    expect(row.textContent).toContain('send_response')
    h.client.clear()
  })

  it('does not manufacture a missing attempt and disables both actions with explanation', async () => {
    const h = harness([notification({ attempts: [] })])
    await card()
    expect(screen.getByRole('button', { name: '查询已读状态' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '重发钉钉' })).toBeDisabled()
    expect(screen.getByText(/历史数据未采集不等于未发送/)).toBeInTheDocument()
    h.client.clear()
  })

  it('uses server gates for missing receipts, permission and ended approvals', async () => {
    const h = harness([notification({ canQuery: false, queryBlockedReason: 'NO_PROCESS_QUERY_KEY', canResend: false, resendBlockedReason: 'CARD_NOT_PENDING' })])
    await card()
    expect(screen.getByRole('button', { name: '查询已读状态' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '重发钉钉' })).toBeDisabled()
    expect(screen.getByText('未保存钉钉回执，无法查询阅读状态。')).toBeInTheDocument()
    expect(screen.getByText('审批已结束或不再待处理，禁止重发原动作链接。')).toBeInTheDocument()
    expect(h.posts()).toHaveLength(0)
    h.client.clear()
  })

  it('preserves read-only child-run evidence without allowing query or resend mutations', async () => {
    const h = harness([notification()], { readOnly: true })
    await card()
    expect(screen.getByRole('button', { name: '查询已读状态' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '重发钉钉' })).toBeDisabled()
    expect(screen.getByText('只读视图不能发起阅读状态查询。')).toBeInTheDocument()
    expect(screen.getByText('只读视图不能重发通知。')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '查询已读状态' }))
    fireEvent.click(screen.getByRole('button', { name: '重发钉钉' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(h.posts()).toHaveLength(0)
    h.client.clear()
  })

  it('queries only the current attempt, blocks double clicks and invalidates the actual archive/log keys', async () => {
    const h = harness()
    const reply = deferred<Response>()
    h.setAction(() => reply.promise)
    const invalidate = vi.spyOn(h.client, 'invalidateQueries')
    await card()
    await userEvent.dblClick(screen.getByRole('button', { name: '查询已读状态' }))
    expect(h.posts()).toHaveLength(1)
    expect(h.posts()[0][0]).toBe(`${BASE}/notification-1/query-read`)
    expect(JSON.parse(String(h.posts()[0][1]?.body))).toEqual({ attemptId: 'attempt-1' })
    expect(screen.getByRole('button', { name: '重发钉钉' })).toBeDisabled()
    const updated = notification({ attempts: [attempt({ readStatus: 'read', queryAt: 1795500100 })] })
    h.setItems([updated])
    await act(async () => reply.resolve(json({ notification: updated })))
    expect(await screen.findByText('已读', { exact: true })).toBeInTheDocument()
    for (const queryKey of [notificationQueryKey(FLOW), ['run-archive', FLOW], ['run-timeline', FLOW], ['run', FLOW]]) {
      expect(invalidate).toHaveBeenCalledWith({ queryKey })
    }
    h.client.clear()
  })

  it('keeps failed queries unknown, preserves the old attempt and does not invent unread', async () => {
    const h = harness([notification({ attempts: [attempt({ readStatus: 'read' })] })])
    await card()
    await userEvent.click(screen.getByRole('button', { name: '查询已读状态' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('当前阅读状态未知')
    expect(screen.getByText('阅读状态未知', { exact: true })).toBeInTheDocument()
    expect(screen.queryByText('未读', { exact: true })).not.toBeInTheDocument()
    expect(h.client.getQueryData<{ items: ReturnType<typeof notification>[] }>(notificationQueryKey(FLOW))?.items[0].attempts[0].readStatus).toBe('read')
    h.client.clear()
  })

  it('keeps a successful but unsupported read query unknown rather than unread', async () => {
    const h = harness()
    const updated = notification({ attempts: [attempt({ readStatus: 'unknown', queryAt: 1795500100 })] })
    h.setItems([updated])
    h.setAction(async () => json({ notification: updated }))
    await card()
    await userEvent.click(screen.getByRole('button', { name: '查询已读状态' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '查询已读状态' })).toBeEnabled())
    expect(screen.getByText('阅读状态未知', { exact: true })).toBeInTheDocument()
    expect(screen.queryByText('未读', { exact: true })).not.toBeInTheDocument()
    h.client.clear()
  })

  it('supports search and accepted-state filtering without making any send requests', async () => {
    const h = harness([notification(), notification({ notificationId: 'failed', title: '失败消息', recipients: ['staff-2'], attempts: [attempt({ outcome: 'rejected' })] })])
    await card()
    await userEvent.type(screen.getByRole('searchbox'), 'staff-2')
    expect(screen.queryByRole('article', { name: '人工审批通知' })).not.toBeInTheDocument()
    expect(screen.getByRole('article', { name: '失败消息' })).toBeInTheDocument()
    await userEvent.clear(screen.getByRole('searchbox'))
    await userEvent.selectOptions(screen.getByRole('combobox'), 'accepted')
    expect(screen.queryByRole('article', { name: '失败消息' })).not.toBeInTheDocument()
    expect(h.posts()).toHaveLength(0)
    h.client.clear()
  })
})

describe('confirmed resend and focus', () => {
  it('requires a 4–180 character reason and explicit risk acknowledgement', async () => {
    const h = harness()
    const dialog = await openConfirmation()
    const submit = within(dialog).getByRole('button', { name: '确认重发', exact: true })
    expect(submit).toBeDisabled()
    await userEvent.type(within(dialog).getByRole('textbox'), '三个字')
    await userEvent.click(within(dialog).getByRole('checkbox'))
    expect(submit).toBeDisabled()
    await userEvent.type(within(dialog).getByRole('textbox'), '四')
    expect(submit).toBeEnabled()
    expect(within(dialog).getByRole('textbox')).toHaveAttribute('maxlength', '180')
    expect(h.posts()).toHaveLength(0)
    h.client.clear()
  })

  it('creates one request under double submission, preserves old attempts and restores a usable focus target', async () => {
    const h = harness()
    const reply = deferred<Response>()
    h.setAction(() => reply.promise)
    const dialog = await openConfirmation()
    await fillConfirmation(dialog)
    const submit = within(dialog).getByRole('button', { name: '确认重发', exact: true })
    await userEvent.dblClick(submit)
    fireEvent.submit(dialog.querySelector('form')!)
    expect(h.posts()).toHaveLength(1)
    const body = JSON.parse(String(h.posts()[0][1]?.body))
    expect(body).toEqual({ attemptId: 'attempt-1', reason: '收件人请求再次提醒', idempotencyKey: expect.stringMatching(/^[0-9a-f-]{36}$/) })
    expect(h.posts()[0][0]).toBe(`${BASE}/notification-1/resend`)
    expect(within(dialog).getByRole('heading')).toHaveFocus()
    const updated = notification({ canResend: false, resendBlockedReason: 'RATE_LIMITED', attempts: [attempt(), attempt({ attemptId: 'attempt-2', processQueryKey: 'receipt-2' })] })
    h.setItems([updated])
    await act(async () => reply.resolve(json({ notification: updated })))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(screen.getByRole('heading', { name: '人工审批通知' })).toHaveFocus()
    expect(screen.getByText('2 次发送')).toBeInTheDocument()
    expect(screen.getByText('操作过于频繁或仍在冷却中，请稍后刷新状态。')).toBeInTheDocument()
    expect(screen.getByRole('article').textContent).toContain('receipt-1')
    expect(screen.getByRole('article').textContent).toContain('receipt-2')
    h.client.clear()
  })

  it('retains the exact idempotent body after an ambiguous error and reopening the dialog', async () => {
    const h = harness()
    let dialog = await openConfirmation()
    await fillConfirmation(dialog)
    await userEvent.click(within(dialog).getByRole('button', { name: '确认重发', exact: true }))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('结果未知')
    const first = String(h.posts()[0][1]?.body)
    await userEvent.click(within(dialog).getByRole('button', { name: '取消' }))
    expect(screen.getByRole('button', { name: '重发钉钉' })).toHaveFocus()
    dialog = await openConfirmation()
    expect(within(dialog).getByRole('textbox')).toHaveValue('收件人请求再次提醒')
    expect(within(dialog).getByRole('textbox')).toHaveAttribute('readonly')
    await userEvent.click(within(dialog).getByRole('checkbox'))
    await userEvent.click(within(dialog).getByRole('button', { name: '以原幂等键重试' }))
    await within(dialog).findByRole('alert')
    expect(h.posts()).toHaveLength(2)
    expect(String(h.posts()[1][1]?.body)).toBe(first)
    h.client.clear()
  })

  it('preserves the unresolved original intent when the entire panel is unmounted and reopened', async () => {
    const firstView = harness()
    const dialog = await openConfirmation()
    await fillConfirmation(dialog)
    await userEvent.click(within(dialog).getByRole('button', { name: '确认重发', exact: true }))
    await within(dialog).findByRole('alert')
    const originalBody = String(firstView.posts()[0][1]?.body)
    firstView.unmount()
    const refreshed = notification({ attempts: [attempt(), attempt({ attemptId: 'attempt-new' })] })
    firstView.client.setQueryData(notificationQueryKey(FLOW), { items: [refreshed] })
    const nextView = harness([refreshed], { client: firstView.client })
    const retryDialog = await openConfirmation()
    expect(within(retryDialog).getByRole('textbox')).toHaveValue('收件人请求再次提醒')
    await userEvent.click(within(retryDialog).getByRole('checkbox'))
    await userEvent.click(within(retryDialog).getByRole('button', { name: '以原幂等键重试' }))
    await within(retryDialog).findByRole('alert')
    expect(String(nextView.posts()[0][1]?.body)).toBe(originalBody)
    nextView.client.clear()
  })

  it('honors a server resend prohibition arriving while confirmation is open', async () => {
    const h = harness()
    const dialog = await openConfirmation()
    await fillConfirmation(dialog)
    act(() => h.client.setQueryData(notificationQueryKey(FLOW), { items: [notification({ canResend: false, resendBlockedReason: 'CARD_NOT_PENDING' })] }))
    await waitFor(() => expect(within(dialog).getByRole('button', { name: '确认重发', exact: true })).toBeDisabled())
    expect(within(dialog).getByText('审批已结束或不再待处理，禁止重发原动作链接。')).toBeInTheDocument()
    fireEvent.submit(dialog.querySelector('form')!)
    expect(h.posts()).toHaveLength(0)
    h.client.clear()
  })

  it('handles native Escape/cancel and returns focus without sending', async () => {
    const h = harness()
    const dialog = await openConfirmation()
    expect(within(dialog).getByRole('textbox')).toHaveFocus()
    fireEvent(dialog, new Event('cancel', { bubbles: false, cancelable: true }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(screen.getByRole('button', { name: '重发钉钉' })).toHaveFocus()
    expect(h.posts()).toHaveLength(0)
    h.client.clear()
  })
})
