import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { notificationQueryKey } from '../../../api/dingtalk-notifications'
import { attempt, BASE, FLOW, harness, json, lifecycleNotification } from './test-support'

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

async function openConfirmation() {
  await screen.findByRole('article', { name: '节点完成通知' })
  await userEvent.click(screen.getByRole('button', { name: '重发钉钉', exact: true }))
  return screen.getByRole('dialog', { name: '确认重发钉钉通知' })
}

function targetValue(dialog: HTMLElement, label: string) {
  return within(dialog).getByText(label, { exact: true }).parentElement!.querySelector('dd')!
}

describe('historical receipt targets versus current resend targets', () => {
  it.each(['user', 'group'] as const)('does not relabel an old %s receipt as a new target, and confirms current targets only for resend', async (targetType) => {
    const original = lifecycleNotification({ recordKey: `opaque-${targetType}`, targetType,
      recipients: ['historical-target'], resendRecipients: ['current-target'],
      attempts: [attempt({ attemptId: 'historical-attempt', processQueryKey: 'historical-receipt' })] })
    const h = harness([original])
    const queried = { ...original, attempts: [attempt({ attemptId: 'historical-attempt', processQueryKey: 'historical-receipt',
      readStatus: targetType === 'user' ? 'read' as const : 'unknown' as const, queryAt: 1795500100,
      ...(targetType === 'group' ? { readUserCount: 4, pagesQueried: 1, hasMore: false } : { readAt: 1795500099 }) })] }
    h.setAction(async () => { h.setItems([queried]); return json({ notification: queried }) })
    const row = await screen.findByRole('article', { name: '节点完成通知' })
    await userEvent.click(within(row).getByRole('button', { name: '查询已读状态' }))
    await waitFor(() => expect(within(row).getByRole('button', { name: '查询已读状态' })).toBeEnabled())
    expect(h.posts()).toHaveLength(1)
    expect(h.posts()[0][0]).toBe(`${BASE}/notification-1/query-read`)
    expect(JSON.parse(String(h.posts()[0][1]?.body))).toEqual({ attemptId: 'historical-attempt' })
    const header = row.querySelector('header')!
    expect(header).toHaveTextContent('最近一次发送对象：historical-target')
    expect(header).not.toHaveTextContent('current-target')
    const reading = within(row).getByText('03 阅读状态').parentElement!
    expect(within(reading).getByText(targetType === 'user' ? '已读' : '已读 4 人', { exact: true })).toBeInTheDocument()
    if (targetType === 'group') expect(within(reading).getByText('阅读状态未知')).toBeInTheDocument()

    const dialog = await openConfirmation()
    expect(targetValue(dialog, '原通知对象（历史记录）')).toHaveTextContent(/^historical-target$/)
    expect(targetValue(dialog, '当前重发对象')).toHaveTextContent(/^current-target$/)
    expect(within(dialog).getByText('historical-attempt', { exact: true })).toBeInTheDocument()
    const submit = within(dialog).getByRole('button', { name: '确认重发', exact: true })
    await userEvent.type(within(dialog).getByRole('textbox'), '按当前配置补发摘要')
    expect(submit).toBeDisabled()
    await userEvent.click(within(dialog).getByRole('checkbox', { name: /我已核对原通知与当前重发对象/ }))
    const resent = { ...queried, recipients: ['current-target'], attempts: [...queried.attempts,
      attempt({ attemptId: 'new-attempt', processQueryKey: 'new-receipt' })] }
    h.setAction(async () => { h.setItems([resent]); return json({ notification: resent }) })
    await userEvent.click(submit)
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(h.posts()).toHaveLength(2)
    expect(h.posts()[1][0]).toBe(`${BASE}/notification-1/resend`)
    expect(JSON.parse(String(h.posts()[1][1]?.body))).toEqual({ attemptId: 'historical-attempt', reason: '按当前配置补发摘要', idempotencyKey: expect.any(String) })
    const cached = h.client.getQueryData<{ items: typeof resent[] }>(notificationQueryKey(FLOW))!.items[0]
    expect(cached.recipients).toEqual(['current-target'])
    expect(cached.attempts[0]).toEqual(queried.attempts[0])
    expect(row.querySelector('header')).toHaveTextContent('最近一次发送对象：current-target')
    expect(row.textContent).not.toContain('must-not-render')
    expect(row.textContent).not.toContain('https://example.invalid')
    h.client.clear()
  })

  it.each([true, false])('clarifies retained attempt A after latest attempt B changes targets (current targets provided: %s)', async (includeCurrentTargets) => {
    const clarification = '上述历史对象仅对应最近一次发送记录；保留意图的原 attempt 不是该记录，其原始对象未单独提供，不能据此归属阅读证据。'
    const originalAttempt = attempt({ attemptId: 'attempt-A', processQueryKey: 'receipt-A', readStatus: 'read', readAt: 1795500099 })
    const original = lifecycleNotification({ recordKey: 'retained-target-history', recipients: ['original-A-target'],
      attempts: [originalAttempt] })
    const h = harness([original])
    try {
      const firstDialog = await openConfirmation()
      expect(firstDialog).not.toHaveTextContent(clarification)
      await userEvent.type(within(firstDialog).getByRole('textbox'), '  核对后补发原事件  ')
      await userEvent.click(within(firstDialog).getByRole('checkbox'))
      const newer = { ...original, recipients: ['latest-B-target'],
        ...(includeCurrentTargets ? { resendRecipients: ['current-C-target'] } : {}),
        attempts: [originalAttempt, attempt({ attemptId: 'attempt-B', processQueryKey: 'receipt-B', readStatus: 'unknown' })] }
      // Only HTTP supplies the newer record; the real mutation invalidates/refetches it after an ambiguous response.
      h.setAction(async () => {
        h.setItems([newer])
        return json({ code: 'UNKNOWN_PRIVATE_ERROR', error: 'private-error-payload', accessToken: 'must-not-render',
          message: 'https://example.invalid/action?token=private' }, 500)
      })
      await userEvent.click(within(firstDialog).getByRole('button', { name: '确认重发', exact: true }))
      expect(await within(firstDialog).findByRole('alert')).toHaveTextContent('结果未知')
      expect(h.posts()).toHaveLength(1)
      const firstBody = String(h.posts()[0][1]?.body)
      expect(h.posts()[0][0]).toBe(`${BASE}/notification-1/resend`)
      expect(JSON.parse(firstBody)).toEqual({ attemptId: 'attempt-A', reason: '核对后补发原事件', idempotencyKey: expect.any(String) })
      await waitFor(() => expect(h.client.getQueryData(notificationQueryKey(FLOW))).toEqual({ items: [newer] }))
      await userEvent.click(within(firstDialog).getByRole('button', { name: '取消' }))

      const dialog = await openConfirmation()
      expect(targetValue(dialog, '原通知对象（历史记录）')).toHaveTextContent(/^latest-B-target$/)
      if (includeCurrentTargets) expect(targetValue(dialog, '当前重发对象')).toHaveTextContent(/^current-C-target$/)
      else expect(within(dialog).queryByText('当前重发对象', { exact: true })).not.toBeInTheDocument()
      expect(targetValue(dialog, '原 attempt')).toHaveTextContent(/^attempt-A$/)
      const retainedNotice = within(dialog).getByText(/保留上次重发意图；理由已锁定，重试复用同一幂等键。/)
      expect(retainedNotice.tagName).toBe('P')
      expect(retainedNotice).toHaveTextContent(clarification)
      expect(within(dialog).getByRole('textbox')).toHaveValue('核对后补发原事件')
      expect(within(dialog).getByRole('textbox')).toHaveAttribute('readonly')
      expect(within(dialog).getByRole('checkbox')).not.toBeChecked()
      const retry = within(dialog).getByRole('button', { name: '以原幂等键重试' })
      expect(retry).toBeDisabled()

      const row = screen.getByRole('article', { name: '节点完成通知' })
      expect(row.querySelector('header')).toHaveTextContent('最近一次发送对象：latest-B-target')
      const reading = within(row).getByText('03 阅读状态').parentElement!
      expect(within(reading).getByText('阅读状态未知', { exact: true })).toBeInTheDocument()
      expect(within(reading).queryByText('已读', { exact: true })).not.toBeInTheDocument()
      const oldEvidence = within(row.querySelector('details')!).getByText('attempt-A', { exact: true, selector: 'dd' }).closest('details')!
      expect(oldEvidence).toHaveTextContent('receipt-A')
      expect(oldEvidence).toHaveTextContent('已读')
      for (const target of ['latest-B-target', 'current-C-target']) expect(oldEvidence).not.toHaveTextContent(target)
      expect(dialog).not.toHaveTextContent('original-A-target')
      expect(dialog).not.toHaveTextContent('receipt-A')

      await userEvent.click(within(dialog).getByRole('checkbox'))
      await userEvent.click(retry)
      expect(await within(dialog).findByRole('alert')).toHaveTextContent('结果未知')
      expect(h.posts()).toHaveLength(2)
      expect(h.posts()[1][0]).toBe(`${BASE}/notification-1/resend`)
      expect(String(h.posts()[1][1]?.body)).toBe(firstBody)
      expect(h.client.getQueryData<{ items: typeof newer[] }>(notificationQueryKey(FLOW))!.items[0].attempts[0]).toEqual(originalAttempt)
      for (const secret of ['must-not-render', 'https://example.invalid', 'token=private', 'UNKNOWN_PRIVATE_ERROR', 'private-error-payload']) {
        expect(document.body.textContent).not.toContain(secret)
      }
    } finally { h.client.clear() }
  })

  it('retains older-host explanation without pretending historical recipients are current resend targets', async () => {
    const h = harness([lifecycleNotification({ recipients: ['old-recipient'], resendRecipients: undefined })])
    const dialog = await openConfirmation()
    expect(targetValue(dialog, '原通知对象（历史记录）')).toHaveTextContent('old-recipient')
    expect(within(dialog).queryByText('当前重发对象', { exact: true })).not.toBeInTheDocument()
    expect(within(dialog).getByText(/按工作流当前通知配置的目标补发原事件摘要/)).toBeInTheDocument()
    expect(within(dialog).getByRole('checkbox', { name: /我已核对原事件与当前通知配置/ })).not.toBeChecked()
    expect(h.posts()).toHaveLength(0)
    h.client.clear()
  })

  it('shows an explicitly empty current target list without falling back to old recipients or overriding capability revocation', async () => {
    const original = lifecycleNotification({ recipients: ['old-recipient'], resendRecipients: ['current-recipient'] })
    const h = harness([original])
    const dialog = await openConfirmation()
    await userEvent.type(within(dialog).getByRole('textbox'), '核对当前补发对象')
    await userEvent.click(within(dialog).getByRole('checkbox'))
    act(() => h.client.setQueryData(notificationQueryKey(FLOW), { items: [{ ...original, resendRecipients: [], canResend: false, resendBlockedReason: 'WORKFLOW_RECIPIENTS_UNAVAILABLE' }] }))
    await waitFor(() => expect(targetValue(dialog, '当前重发对象')).toHaveTextContent(/^无可用重发对象$/))
    expect(targetValue(dialog, '原通知对象（历史记录）')).toHaveTextContent(/^old-recipient$/)
    expect(within(dialog).getByRole('button', { name: '确认重发', exact: true })).toBeDisabled()
    fireEvent.submit(dialog.querySelector('form')!)
    expect(h.posts()).toHaveLength(0)
    h.client.clear()
  })
})
