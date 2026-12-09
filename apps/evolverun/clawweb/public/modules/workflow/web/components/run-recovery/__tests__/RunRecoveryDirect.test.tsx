import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { RecoveryDirectPreview, RecoveryItem } from '../../../types/run-recovery'
import { RunRecoveryEntry } from '../RunRecoveryEntry'

vi.mock('../../../hooks/callback-compensation/useCallbackCompensationIdentity', () => ({
  useCallbackCompensationIdentity: () => ({ actorId: 'operator', scopeKey: 'test', generation: 1 }),
}))

const base = '/api/workflows/wf%2Fa/run-recoveries'
const entryName = '批量重跑 / 重试'
const previewButton = '预览失败运行'
const nextButton = '下一步：确认发送'
const ready: RecoveryItem = {
  flowId: 'run-1', completedAt: Date.parse('2026-12-02T07:54:00Z') / 1000,
  nodeId: 'node-a', status: 'ready', detail: null, round: 0, newFlowId: null,
}
const next: RecoveryItem = { ...ready, flowId: 'run-2', nodeId: 'node-b' }
const skipped: RecoveryItem = { ...ready, flowId: 'run-3', nodeId: null, status: 'skipped', detail: '有多个失败节点，需单独选择' }
const sent = (item: RecoveryItem) => Response.json({ ...item, status: 'sent', round: 1 })
let preview: RecoveryDirectPreview
let continuationPages: Map<string, Response | Promise<Response>>
let legacyPreview: Record<string, unknown> | undefined
let capabilities: Record<string, unknown>
let send: (input: { flowId: string; snapshot: string }) => Response | Promise<Response>
let network: ReturnType<typeof vi.fn>

beforeEach(() => {
  capabilities = { allowed: true, directSend: true, singleRoundOnly: true, deliveryMode: 'openclaw-message' }
  preview = { items: [ready, skipped, next], snapshot: { 'run-1': 'ticket-one', 'run-2': 'ticket-two' }, hasMore: false, continuation: null, expiresAt: Date.now() + 60_000 }
  continuationPages = new Map()
  legacyPreview = undefined
  send = ({ flowId }) => sent(flowId === ready.flowId ? ready : next)
  network = vi.fn(async (url: string, init: RequestInit) => {
    if (url === base + '/capabilities' && !init.method) return Response.json(capabilities)
    if (url === base + '/preview' && init.method === 'POST') {
      const { continuation, paging } = JSON.parse(init.body as string)
      if (continuation === undefined) {
        if (legacyPreview) return paging ? Response.json({ code: 'INVALID_RECOVERY_SCOPE' }, { status: 400 }) : Response.json(legacyPreview)
        return Response.json(preview)
      }
      const page = continuationPages.get(continuation)
      if (!page) throw new Error(`Unexpected continuation: ${continuation}`)
      continuationPages.delete(continuation)
      return page
    }
    if (url === base + '/send' && init.method === 'POST') return send(JSON.parse(init.body as string))
    throw new Error(`Unexpected fetch: ${url}`)
  })
  vi.stubGlobal('fetch', network)
})

afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals() })

function setup() {
  const client = new QueryClient()
  const user = userEvent.setup()
  const view = render(<QueryClientProvider client={client}><MemoryRouter><RunRecoveryEntry workflowId="wf/a" /></MemoryRouter></QueryClientProvider>)
  return { user, ...view }
}

async function open(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole('button', { name: entryName }))
  return within(screen.getByRole('dialog', { name: entryName }))
}

async function confirm(user: ReturnType<typeof userEvent.setup>, dialog: ReturnType<typeof within>) {
  await user.click(dialog.getByRole('button', { name: previewButton }))
  await dialog.findByRole('region', { name: '预览运行清单' })
  await user.click(dialog.getByRole('button', { name: nextButton }))
  await user.click(dialog.getByRole('checkbox'))
  await user.click(dialog.getByRole('button', { name: '确认并发送' }))
}

const calls = (suffix: string) => network.mock.calls.filter(([url]) => url === base + suffix)
const continuationBodies = () => calls('/preview').slice(1).map(([, init]) => JSON.parse(init.body))
const sends = () => calls('/send').map(([, init]) => JSON.parse(init.body))
const row = (dialog: ReturnType<typeof within>, flowId: string) => within(dialog.getByRole('row', { name: new RegExp(flowId) }))

function holdResponse() {
  let release!: (response: Response) => void
  const response = new Promise<Response>(resolve => { release = resolve })
  return { response, finish: (result: Response) => act(async () => { release(result) }) }
}

describe('browser-only direct recovery', () => {
  it.each([
    { mode: 'retry', selected: /重试失败节点/, description: '在原 Bot 的新会话中发送重试命令，只针对原 Run 的失败节点。' },
    { mode: 'rerun', selected: /从头重跑/, description: '在原 Bot 的新会话中，按原工作流和启动参数重新发起整条运行。无法还原启动输入时不会发送。' },
  ])('explains and submits the fresh host’s $mode separately; an unknown item is not resent', async ({ mode, selected, description }) => {
    capabilities.retryInNewSession = true
    const item = { ...ready, nodeId: mode === 'retry' ? ready.nodeId : null }
    preview = { ...preview, items: [item], snapshot: { 'run-1': 'ticket-one' } }
    send = () => { throw new TypeError('connection lost') }
    const { user } = setup()
    const dialog = await open(user)
    const radio = dialog.getByRole('radio', { name: selected })
    expect(radio).toHaveAccessibleName(expect.stringContaining(description))
    await user.click(radio)
    await user.click(dialog.getByRole('button', { name: previewButton }))
    await dialog.findByRole('region', { name: '预览运行清单' })
    const body = JSON.parse(calls('/preview')[0][1].body)
    expect(body).toMatchObject({ mode, maxRounds: 1, paging: true })
    if (mode === 'retry') expect(body.retryDelivery).toBe('new-session-message')
    else expect(body).not.toHaveProperty('retryDelivery')
    await user.click(dialog.getByRole('button', { name: nextButton }))
    expect(dialog.getByText(/「已发送」仅表示/)).toHaveTextContent(description)
    expect(dialog.getByText(/「已发送」仅表示/)).not.toHaveTextContent('原会话')
    expect(sends()).toEqual([])
    await user.click(dialog.getByRole('checkbox'))
    await user.click(dialog.getByRole('button', { name: '确认并发送' }))
    expect(await dialog.findByText('「已发送」仅表示命令已提交投递，不代表工作流执行成功。发送结果不明时不会自动重发。')).toBeVisible()
    expect(row(dialog, item.flowId).getByText('待人工确认')).toBeVisible()
    expect(sends()).toEqual([{ flowId: 'run-1', snapshot: 'ticket-one' }])
  })

  it('never falls back to a legacy preview after a fresh-session capability read', async () => {
    capabilities.retryInNewSession = true
    legacyPreview = { ...preview }
    const { user } = setup()
    const dialog = await open(user)
    await user.click(dialog.getByRole('button', { name: previewButton }))
    expect(await dialog.findByRole('alert')).toBeVisible()
    expect(dialog.getByRole('button', { name: nextButton })).toBeDisabled()
    expect(calls('/preview')).toHaveLength(1)
    expect(sends()).toEqual([])
  })

  it('previews without sends, requires acknowledgment and final click, then uses one ticket per ready row sequentially', async () => {
    const first = holdResponse()
    send = ({ flowId }) => flowId === ready.flowId ? first.response : Response.json({ ...next, status: 'failed', round: 1 })
    const setItem = vi.spyOn(Storage.prototype, 'setItem')
    const { user } = setup()
    const dialog = await open(user)
    expect(dialog.getByRole('radio', { name: /重试失败节点/ })).toHaveAccessibleName(expect.stringContaining('向原会话发送失败节点重试命令'))
    fireEvent.change(dialog.getByLabelText('开始时间'), { target: { value: '2026-12-02T14:00' } })
    fireEvent.change(dialog.getByLabelText('结束时间'), { target: { value: '2026-12-02T16:00' } })
    expect(dialog.queryByLabelText('最多轮次')).not.toBeInTheDocument()
    expect(dialog.getByRole('button', { name: nextButton })).toBeDisabled()
    await user.click(dialog.getByRole('button', { name: previewButton }))
    expect(await dialog.findByText(skipped.detail!)).toBeVisible()
    expect(calls('/preview')[0][1]).toMatchObject({ method: 'POST', body: JSON.stringify({
      mode: 'retry', from: '2026-12-02T06:00:00.000Z', to: '2026-12-02T08:00:00.000Z', maxRounds: 1, intervalSeconds: 60, paging: true,
    }), credentials: 'include', headers: { 'x-run-recovery-csrf': '1', 'Content-Type': 'application/json' } })
    expect(sends()).toEqual([])
    await user.click(dialog.getByRole('button', { name: nextButton }))
    const start = dialog.getByRole('button', { name: '确认并发送' })
    expect(start).toBeDisabled()
    await user.click(dialog.getByRole('checkbox'))
    expect(sends()).toEqual([])
    await user.click(start)
    expect(sends()).toEqual([{ flowId: 'run-1', snapshot: 'ticket-one' }])
    expect(row(dialog, 'run-1').getByText('发送中')).toBeVisible()
    expect(row(dialog, 'run-2').getByText('待发送')).toBeVisible()
    await first.finish(sent(ready))
    expect(await dialog.findByText('重试失败节点 · 发送已结束')).toBeVisible()
    expect(sends()).toEqual([{ flowId: 'run-1', snapshot: 'ticket-one' }, { flowId: 'run-2', snapshot: 'ticket-two' }])
    expect(calls('/send')[1][1]).toMatchObject({ credentials: 'include', redirect: 'error', headers: { 'x-run-recovery-csrf': '1' } })
    expect(row(dialog, 'run-1').getByText('已发送')).toBeVisible()
    expect(row(dialog, 'run-2').getByText('发送失败')).toBeVisible()
    expect(row(dialog, 'run-3').getByText('跳过')).toBeVisible()
    expect(dialog.getByText(/不代表工作流执行成功/)).toBeVisible()
    expect(dialog.queryByText('已恢复')).not.toBeInTheDocument()
    expect(dialog.getByRole('status')).toHaveTextContent('已发送1')
    expect(network.mock.calls.filter(([url]) => url.includes('/batches'))).toEqual([])
    expect(setItem).not.toHaveBeenCalled()
  })

  it('confirms an all-skipped sample once, advances through later pages sequentially, and reports cumulative results', async () => {
    const firstSend = holdResponse()
    const laterSkipped: RecoveryItem = { ...skipped, flowId: 'run-4' }
    const [secondPage, thirdPage, fourthPage] = ['opaque-page-2', 'opaque-page-3', 'opaque-page-4']
    preview = { ...preview, items: [skipped], snapshot: {}, hasMore: true, continuation: secondPage }
    continuationPages.set(secondPage, Response.json({
      ...preview, items: [ready], snapshot: { 'run-1': 'page-two-ticket' }, continuation: thirdPage,
    }))
    continuationPages.set(thirdPage, Response.json({ ...preview, items: [laterSkipped], continuation: fourthPage }))
    continuationPages.set(fourthPage, Response.json({
      ...preview, items: [next], snapshot: { 'run-2': 'page-four-ticket' }, hasMore: false, continuation: null,
    }))
    send = ({ flowId }) => flowId === ready.flowId ? firstSend.response : sent(next)

    const { user } = setup()
    const dialog = await open(user)
    await user.click(dialog.getByRole('button', { name: previewButton }))
    const sample = within(await dialog.findByRole('region', { name: '预览运行清单' }))
    expect(sample.getByRole('row', { name: /run-3/ })).toHaveTextContent('跳过')
    expect(calls('/preview')).toHaveLength(1)
    expect(sends()).toEqual([])

    const nextStep = dialog.getByRole('button', { name: nextButton })
    expect(nextStep).toBeEnabled()
    await user.click(nextStep)
    const start = dialog.getByRole('button', { name: '确认并发送' })
    expect(start).toBeDisabled()
    expect(calls('/preview')).toHaveLength(1)
    expect(sends()).toEqual([])
    await user.click(dialog.getByRole('checkbox'))
    expect(start).toBeEnabled()
    expect(calls('/preview')).toHaveLength(1)
    expect(sends()).toEqual([])

    await user.click(start)
    await waitFor(() => expect(sends()).toEqual([{ flowId: 'run-1', snapshot: 'page-two-ticket' }]))
    expect(continuationBodies()).toEqual([{ continuation: secondPage }])
    await firstSend.finish(sent(ready))

    expect(await dialog.findByRole('heading', { name: '重试失败节点 · 发送已结束' })).toBeVisible()
    expect(continuationBodies()).toEqual([
      { continuation: secondPage }, { continuation: thirdPage }, { continuation: fourthPage },
    ])
    expect(sends()).toEqual([
      { flowId: 'run-1', snapshot: 'page-two-ticket' }, { flowId: 'run-2', snapshot: 'page-four-ticket' },
    ])
    expect(row(dialog, next.flowId).getByText('已发送')).toBeVisible()
    const summary = within(dialog.getByRole('region', { name: /累计进度/ })).getByRole('status')
    expect(summary).toHaveTextContent(/已发送\s*2\b/)
    expect(summary).toHaveTextContent(/跳过\s*2\b/)
  })

  it('does not schedule later sends or previews when stopped during a continuation fetch', async () => {
    const later = holdResponse()
    preview = { ...preview, items: [ready], snapshot: { 'run-1': 'ticket-one' }, hasMore: true, continuation: 'opaque-page-2' }
    continuationPages.set('opaque-page-2', later.response)
    const { user } = setup()
    const dialog = await open(user)
    await confirm(user, dialog)
    await waitFor(() => expect(continuationBodies()).toEqual([{ continuation: 'opaque-page-2' }]))
    expect(sends()).toEqual([{ flowId: 'run-1', snapshot: 'ticket-one' }])

    await user.click(dialog.getByRole('button', { name: '停止后续发送' }))
    // A response can still arrive after stop. It must not trigger either a send or another preview.
    await later.finish(Response.json({
      ...preview, items: [next], snapshot: { 'run-2': 'ticket-two' }, continuation: 'opaque-page-3',
    }))
    expect(await dialog.findByRole('heading', { name: '重试失败节点 · 发送已停止' })).toBeVisible()
    expect(sends()).toEqual([{ flowId: 'run-1', snapshot: 'ticket-one' }])
    expect(continuationBodies()).toEqual([{ continuation: 'opaque-page-2' }])
  })

  it.each([
    { problem: 'a null snapshot on an all-skipped page', page: { items: [skipped], snapshot: null, continuation: 'opaque-page-3' } },
    { problem: 'a missing continuation token', page: { continuation: null } },
    { problem: 'a replayed continuation token', page: { continuation: 'opaque-page-2' } },
    { problem: 'a replayed run with a fresh ticket', page: {
      items: [next, ready], snapshot: { 'run-2': 'ticket-two', 'run-1': 'replayed-ticket' }, hasMore: false, continuation: null,
    } },
  ])('fails closed on a later page with $problem', async ({ page }) => {
    preview = { ...preview, items: [ready], snapshot: { 'run-1': 'ticket-one' }, hasMore: true, continuation: 'opaque-page-2' }
    continuationPages.set('opaque-page-2', Response.json({ ...preview, items: [next], snapshot: { 'run-2': 'ticket-two' }, ...page }))
    const { user } = setup()
    const dialog = await open(user)
    await confirm(user, dialog)
    expect(await dialog.findByRole('alert')).toBeVisible()
    expect(await dialog.findByRole('heading', { name: '重试失败节点 · 发送已停止' })).toBeVisible()
    expect(sends()).toEqual([{ flowId: 'run-1', snapshot: 'ticket-one' }])
    expect(continuationBodies()).toEqual([{ continuation: 'opaque-page-2' }])
  })

  it('falls back to an old server’s fixed preview only on a structured unsupported scope error', async () => {
    const { continuation: _cursor, ...legacy } = preview
    legacyPreview = legacy
    const { user } = setup()
    const dialog = await open(user)
    await confirm(user, dialog)
    expect(await dialog.findByRole('heading', { name: '重试失败节点 · 发送已结束' })).toBeVisible()
    expect(calls('/preview').map(([, init]) => JSON.parse(init.body))).toEqual([
      expect.objectContaining({ paging: true }), expect.not.objectContaining({ paging: expect.anything() }),
    ])
    expect(sends().map(item => item.flowId)).toEqual(['run-1', 'run-2'])
  })

  it('explains the old server limit without enabling confirmation for its inspection-only sample', async () => {
    legacyPreview = { items: [skipped], snapshot: null, hasMore: true, expiresAt: preview.expiresAt }
    const { user } = setup()
    const dialog = await open(user)
    await user.click(dialog.getByRole('button', { name: previewButton }))
    expect(await dialog.findByRole('alert')).toHaveTextContent('该服务版本暂不支持分批发送')
    expect(dialog.getByRole('button', { name: nextButton })).toBeDisabled()
    expect(sends()).toEqual([])
  })

  it('stops without falling back or resending if a continuation reaches an old host', async () => {
    preview = { ...preview, items: [ready], snapshot: { 'run-1': 'ticket-one' }, hasMore: true, continuation: 'opaque-page-2' }
    continuationPages.set('opaque-page-2', Response.json({ code: 'INVALID_RECOVERY_SCOPE' }, { status: 400 }))
    const { user } = setup()
    const dialog = await open(user)
    await confirm(user, dialog)
    expect(await dialog.findByRole('heading', { name: '重试失败节点 · 发送已停止' })).toBeVisible()
    expect(dialog.getByRole('alert')).toHaveTextContent('请先核对已发送结果')
    expect(calls('/preview')).toHaveLength(2)
    expect(row(dialog, ready.flowId).getByText('已发送')).toBeVisible()
    expect(sends()).toEqual([{ flowId: 'run-1', snapshot: 'ticket-one' }])
  })

  it('keeps an earlier unknown run and its node identifiable after later pages finish, without resending', async () => {
    preview = { ...preview, items: [ready], snapshot: { 'run-1': 'ticket-one' }, hasMore: true, continuation: 'opaque-page-2' }
    continuationPages.set('opaque-page-2', Response.json({ ...preview, items: [next], snapshot: { 'run-2': 'ticket-two' }, hasMore: false, continuation: null }))
    send = ({ flowId }) => flowId === ready.flowId ? Response.json({ ...ready, status: 'unknown', round: 1 }) : sent(next)
    const { user } = setup()
    const dialog = await open(user)
    await confirm(user, dialog)
    expect(await dialog.findByRole('heading', { name: '重试失败节点 · 发送已结束' })).toBeVisible()
    await user.click(dialog.getByText(/前序批次待人工确认（1 条）/))
    const pending = within(dialog.getByRole('region', { name: '前序批次待人工确认清单' }))
    expect(row(pending, ready.flowId).getByText('node-a')).toBeVisible()
    expect(sends().map(item => item.flowId)).toEqual(['run-1', 'run-2'])
  })

  it('refuses missing or inherited tickets rather than using an object prototype property', async () => {
    preview = { ...preview, items: [{ ...ready, flowId: 'constructor' }], snapshot: { other: 'not-its-ticket' } }
    const { user } = setup()
    const dialog = await open(user)
    await user.click(dialog.getByRole('button', { name: previewButton }))
    expect(await dialog.findByRole('alert')).toHaveTextContent('无法预览失败运行')
    expect(dialog.getByRole('button', { name: nextButton })).toBeDisabled()
    expect(sends()).toEqual([])
  })

  it('explains what to do when every previewed run was skipped', async () => {
    preview = { ...preview, items: [skipped], snapshot: {} }
    const { user } = setup()
    const dialog = await open(user)
    await user.click(dialog.getByRole('button', { name: previewButton }))
    expect(await dialog.findByText(/没有符合条件的运行可发送/)).toHaveTextContent('请查看各条运行的跳过原因，或调整失败完成时间范围')
    expect(row(dialog, 'run-3').getByText(skipped.detail!)).toBeVisible()
    expect(dialog.getByRole('button', { name: nextButton })).toBeDisabled()
    expect(sends()).toEqual([])
  })

  it.each(['timeout', 'mismatched flow', 'mismatched node', 'mismatched completion', 'run succeeded', 'nonterminal', 'receipt envelope', 'malformed item'])
    ('marks %s unknown, never retries it, and proceeds with the next independent row', async kind => {
      send = ({ flowId }) => {
        if (flowId === next.flowId) return sent(next)
        const receipt = { ...ready, status: 'sent', round: 1 }
        if (kind === 'timeout') throw new DOMException('private timeout detail', 'TimeoutError')
        if (kind === 'mismatched flow') return Response.json({ ...receipt, flowId: next.flowId })
        if (kind === 'mismatched node') return Response.json({ ...receipt, nodeId: next.nodeId })
        if (kind === 'mismatched completion') return Response.json({ ...receipt, completedAt: ready.completedAt + 1 })
        if (kind === 'run succeeded') return Response.json({ ...receipt, status: 'succeeded' })
        if (kind === 'nonterminal') return Response.json({ ...receipt, status: 'awaiting' })
        if (kind === 'receipt envelope') return Response.json({ item: receipt })
        return Response.json({ ...receipt, detail: { message: 'not text' } })
      }
      const { user } = setup()
      const dialog = await open(user)
      await confirm(user, dialog)
      await dialog.findByText('重试失败节点 · 发送已结束')
      expect(row(dialog, 'run-1').getByText('待人工确认')).toBeVisible()
      expect(row(dialog, 'run-2').getByText('已发送')).toBeVisible()
      expect(dialog.getByRole('status')).toHaveTextContent('已发送1')
      expect(sends().map(body => body.flowId)).toEqual(['run-1', 'run-2'])
    })

  it('stops queued requests without cancelling or misreporting the in-flight send', async () => {
    const first = holdResponse()
    send = () => first.response
    const { user } = setup()
    const dialog = await open(user)
    await confirm(user, dialog)
    await user.click(dialog.getByRole('button', { name: '停止后续发送' }))
    expect(row(dialog, 'run-2').getByText('已停止')).toBeVisible()
    expect(calls('/send')[0][1].signal.aborted).toBe(false)
    await first.finish(sent(ready))
    expect(await dialog.findByText('重试失败节点 · 发送已停止')).toBeVisible()
    expect(row(dialog, 'run-1').getByText('已发送')).toBeVisible()
    expect(sends()).toHaveLength(1)
    expect(network.mock.calls.filter(([url]) => url.endsWith('/stop'))).toEqual([])
  })

  it.each(['close button', 'escape', 'unmount'])('does not dispatch the next row after %s', async action => {
    const first = holdResponse()
    send = () => first.response
    const { user, unmount } = setup()
    const dialog = await open(user)
    await confirm(user, dialog)
    if (action === 'unmount') unmount()
    else if (action === 'escape') await user.keyboard('{Escape}')
    else await user.click(dialog.getByRole('button', { name: '关闭批量恢复窗口' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(calls('/send')[0][1].signal.aborted).toBe(true)
    await first.finish(sent(ready))
    expect(sends()).toHaveLength(1)
    if (action !== 'unmount') {
      const reopened = await open(user)
      expect(reopened.getByRole('button', { name: previewButton })).toBeEnabled()
      expect(reopened.queryByRole('region', { name: '发送明细' })).not.toBeInTheDocument()
      expect(sends()).toHaveLength(1)
    }
  })

  it.each([401, 403])('denies and stops on a %s response', async status => {
    send = () => Response.json({ code: 'RECOVERY_ADMIN_REQUIRED' }, { status })
    const { user } = setup()
    await confirm(user, await open(user))
    await screen.findByRole('button', { name: '重新检查批量恢复权限' })
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(sends()).toHaveLength(1)
  })

  it('cannot confirm an expired preview', async () => {
    preview.expiresAt = Date.now() - 1
    const { user } = setup()
    const dialog = await open(user)
    await user.click(dialog.getByRole('button', { name: previewButton }))
    expect(await dialog.findByRole('alert')).toHaveTextContent('预览已过期')
    expect(dialog.getByRole('button', { name: nextButton })).toBeDisabled()
    expect(sends()).toEqual([])
  })

  it('does not send another row if the preview expired while a request was in flight', async () => {
    const first = holdResponse()
    send = () => first.response
    const { user } = setup()
    const dialog = await open(user)
    await confirm(user, dialog)
    vi.spyOn(Date, 'now').mockReturnValue(preview.expiresAt)
    await first.finish(sent(ready))
    expect(await dialog.findByRole('alert')).toHaveTextContent('预览已过期')
    expect(row(dialog, 'run-1').getByText('已发送')).toBeVisible()
    expect(row(dialog, 'run-2').getByText('已停止')).toBeVisible()
    expect(sends()).toHaveLength(1)
  })

  it.each(['expired at admission', 'expired at final recheck'])('stops on server expiry even before the browser deadline: %s', async kind => {
    const admission = kind === 'expired at admission'
    send = () => admission ? Response.json({ code: 'RECOVERY_PREVIEW_EXPIRED' }, { status: 410 })
      : Response.json({ ...ready, status: 'skipped', round: 1, detail: '预览已过期，未发送此项。' })
    const { user } = setup()
    const dialog = await open(user)
    await confirm(user, dialog)
    await waitFor(() => expect(dialog.getByRole('alert')).toHaveTextContent('预览已过期'))
    expect(row(dialog, 'run-1').getByText(admission ? '已停止' : '跳过')).toBeVisible()
    expect(row(dialog, 'run-2').getByText('已停止')).toBeVisible()
    expect(sends()).toHaveLength(1)
  })
})
