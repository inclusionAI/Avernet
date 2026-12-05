import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import type { FlowRun, NodeExecution, RetrySourceBlocker } from '@avernet/clawweb-shared/web/types'
import RunSummaryHeader from '../RunSummaryHeader'

const flow = 'flow/1'
const run = {
  flow_id: flow, workflow_id: 'wf1', origin_bot_id: 'bot:owner', status: 'failed',
  succeeded_count: 0, failed_count: 1, total_token_usage: null,
} as FlowRun
const node = (nodeId: string, attempt = 1, status: NodeExecution['status'] = 'failed', started_at: string | null = null, id?: number) => ({
  flow_id: flow, node_id: nodeId, node_title: nodeId, status, attempt, started_at, id,
}) as NodeExecution & { id?: number }

let network: ReturnType<typeof vi.fn>
beforeEach(() => {
  network = vi.fn()
  vi.stubGlobal('fetch', network)
  vi.stubGlobal('confirm', vi.fn(() => true))
})
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals() })

function setup(nodes: NodeExecution[], props: Partial<Parameters<typeof RunSummaryHeader>[0]> = {}) {
  const records = { run: vi.fn(async () => ({})), nodes: vi.fn(async () => ([])), events: vi.fn(async () => ([])) }
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  function ObservedRun({ next }: { next: typeof props }) {
    useQuery({ queryKey: ['run', flow], queryFn: records.run })
    useQuery({ queryKey: ['nodes', flow, true], queryFn: records.nodes })
    useQuery({ queryKey: ['events', flow], queryFn: records.events })
    return <RunSummaryHeader run={run} nodeCount={nodes.length} nodes={nodes} {...next} />
  }
  const view = (next: typeof props) => <QueryClientProvider client={client}><MemoryRouter><ObservedRun next={next} /></MemoryRouter></QueryClientProvider>
  const { rerender } = render(view(props))
  return { user: userEvent.setup(), records, update: (next: typeof props) => rerender(view({ ...props, ...next })) }
}

const retryAction = () => screen.getByRole('button', { name: '重试失败节点' })
const rerunAction = () => screen.getByRole('button', { name: '🔄 重跑' })
const submit = () => screen.getByRole('button', { name: '确认重试' })

describe('RunSummaryHeader recovery actions', () => {
  it('defaults to the sole latest failed node, waits for submit, and refetches the current run, nodes, and events', async () => {
    let respond!: (value: Response) => void
    network.mockImplementation(() => new Promise<Response>(resolve => { respond = resolve }))
    const { user, records } = setup([
      node('fixed', 3, 'failed', '2026-12-02T06:00:00Z'), node('review'),
      node('fixed', 1, 'succeeded', '2026-12-02T07:00:00Z'), // manual retry reset the attempt count
    ])
    await user.click(retryAction())
    expect(screen.getByText('review')).toBeInTheDocument()
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument()
    expect(network).not.toHaveBeenCalled()
    const confirmation = submit()
    act(() => { fireEvent.click(confirmation); fireEvent.click(confirmation) })
    expect(await screen.findByRole('button', { name: '发送重试请求中…' })).toBeDisabled()
    expect(retryAction()).toHaveAccessibleDescription('正在发送恢复请求，请等待发送结果。')
    expect(rerunAction()).toBeDisabled()
    // A complete legacy detail without retry_epoch uses generation zero.
    expect(network).toHaveBeenCalledExactlyOnceWith('/api/runs/flow%2F1/retry', expect.objectContaining({
      method: 'POST', body: '{"nodeId":"review","expectedEpoch":0}',
      headers: expect.objectContaining({ 'Content-Type': 'application/json', 'x-run-recovery-csrf': '1' }),
    }))
    respond(Response.json({ ok: true, messageId: 'message-1' }))
    expect(await screen.findByText(/重试请求已受理，尚未确认/)).toBeInTheDocument()
    expect(retryAction()).toBeDisabled()
    await user.click(retryAction())
    expect(network).toHaveBeenCalledTimes(1)
    expect(screen.queryByRole('form', { name: '重试失败节点' })).not.toBeInTheDocument()
    for (const fetchRecord of Object.values(records)) expect(fetchRecord).toHaveBeenCalledTimes(2)
  })

  it('queues the exact node and retry generation without claiming it started', async () => {
    network.mockImplementation(async (url, init) => {
      if (init?.method !== 'POST') return Response.json({ status: 'queued', flowId: flow, requestId: url.split('/').at(-1) })
      const { nodeId, requestId } = JSON.parse(init.body)
      return Response.json({ ok: true, outcome: 'queued', flowId: flow, nodeId, requestId }, { status: 202 })
    })
    const { user } = setup([node('review')], { retryDelivery: 'run-id-mailbox', run: { ...run, retry_epoch: 3 } })
    await user.click(retryAction())
    expect(screen.getByRole('form', { name: '重试失败节点' })).toHaveTextContent('在原运行中重试：review')
    expect(screen.queryByText(/向原会话发送/)).not.toBeInTheDocument()
    await user.click(submit())
    expect(await screen.findByText(/已提交重试请求，等待/)).toBeInTheDocument()
    expect(retryAction()).toBeDisabled()
    expect(network.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1)
    expect(network.mock.calls[0][0]).toBe('/api/runs/flow%2F1/retry')
    expect(JSON.parse(network.mock.calls[0][1].body)).toEqual({ nodeId: 'review', expectedEpoch: 3,
      requestId: expect.stringMatching(/^web-retry-[0-9a-f-]{36}$/) })
  })

  it('does not accept a legacy chat receipt for a Run-ID submission or send again', async () => {
    network.mockResolvedValue(Response.json({ ok: true, outcome: 'sent', messageId: 'unexpected-message' }))
    const { user } = setup([node('review')], { retryDelivery: 'run-id-mailbox' })
    await user.click(retryAction())
    await user.click(submit())
    expect(await screen.findByText(/未确认重试请求是否提交/)).toBeInTheDocument()
    expect(retryAction()).toBeDisabled()
    expect(network.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1)
  })

  it('cannot unlock a queued Run-ID attempt by reopening the same Run view', async () => {
    network.mockImplementation(async (url, init) => {
      if (init?.method !== 'POST') return Response.json({ status: 'queued', flowId: flow, requestId: url.split('/').at(-1) })
      const { nodeId, requestId } = JSON.parse(init.body)
      return Response.json({ ok: true, outcome: 'queued', flowId: flow, nodeId, requestId }, { status: 202 })
    })
    const { user, update } = setup([node('review')], { retryDelivery: 'run-id-mailbox' })
    await user.click(retryAction())
    await user.click(submit())
    expect(await screen.findByText(/已提交重试请求，等待/)).toBeInTheDocument()
    update({ run: { ...run, flow_id: 'another' } })
    update({ run })
    expect(retryAction()).toBeDisabled()
    expect(screen.queryByRole('button', { name: /已核对/ })).not.toBeInTheDocument()
    expect(network.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1)
  })

  it('allows a new id only after the server confirms expiry of the exact retry', async () => {
    network.mockImplementation(async (url, init) => {
      if (init?.method !== 'POST') return Response.json({ flowId: flow, requestId: url.split('/').at(-1), status: 'expired' })
      const { nodeId, requestId } = JSON.parse(init.body)
      return Response.json({ ok: true, outcome: 'queued', flowId: flow, nodeId, requestId }, { status: 202 })
    })
    const { user } = setup([node('review')], { retryDelivery: 'run-id-mailbox' })
    await user.click(retryAction())
    await user.click(submit())
    expect(await screen.findByText(/重试请求已过期/)).toBeInTheDocument()
    expect(retryAction()).toBeEnabled()
    await user.click(retryAction())
    await user.click(submit())
    const posts = network.mock.calls.filter(([, init]) => init?.method === 'POST')
    expect(posts).toHaveLength(2)
    expect(JSON.parse(posts[1][1].body).requestId).not.toBe(JSON.parse(posts[0][1].body).requestId)
  })

  it('shows the delivery choice when picking among failed nodes and never converts an uncertain send into another request', async () => {
    network.mockRejectedValue(new TypeError('connection lost'))
    const { user } = setup([node('review'), node('audit')], { retryDelivery: 'new-session-message' })
    await user.click(retryAction())
    expect(screen.getByRole('form')).toHaveTextContent('在原 Bot 的新会话中发送重试命令')
    await user.selectOptions(screen.getByRole('combobox'), 'audit')
    await user.click(submit())
    expect(await screen.findByRole('status')).toHaveTextContent('重试请求结果未确认，Bot 可能已收到请求，不会自动重发。')
    expect(retryAction()).toBeDisabled()
    expect(network).toHaveBeenCalledTimes(1)
    expect(JSON.parse(network.mock.calls[0][1].body)).toEqual({ nodeId: 'audit', expectedEpoch: 0, retryDelivery: 'new-session-message' })
  })

  it('requires new confirmation if the chosen transport changes', async () => {
    const { user, update } = setup([node('review')])
    await user.click(retryAction())
    const oldForm = screen.getByRole('form', { name: '重试失败节点' })
    update({ retryDelivery: 'run-id-mailbox' })
    expect(oldForm).not.toBeInTheDocument()
    fireEvent.submit(oldForm)
    expect(network).not.toHaveBeenCalled()
  })

  it('requires a choice for multiple nodes and keeps errors truthful', async () => {
    network.mockResolvedValue(Response.json({ error: 'not_eligible', message: 'private route diagnostics' }, { status: 409 }))
    const time = '2026-12-02T07:00:00Z'
    const { user, records } = setup([node('first'), node('second'),
      node('superseded', 1, 'succeeded', time, 20), node('superseded', 3, 'failed', time, 19),
    ], { run: { ...run, retry_epoch: 3 } })
    await user.click(retryAction())
    expect(submit()).toBeDisabled()
    const picker = screen.getByRole('combobox', { name: '选择失败节点' })
    expect(screen.queryByRole('option', { name: 'superseded' })).not.toBeInTheDocument()
    await user.selectOptions(picker, 'second')
    expect(network).not.toHaveBeenCalled()
    await user.click(submit())
    expect(await screen.findByRole('alert')).toHaveTextContent('此运行或节点已不可重试')
    expect(screen.queryByText(/private route diagnostics/)).not.toBeInTheDocument()
    expect(screen.queryByText(/重试请求已受理/)).not.toBeInTheDocument()
    expect(submit()).toBeEnabled()
    expect(network.mock.calls[0][1].body).toBe('{"nodeId":"second","expectedEpoch":3}')
    for (const fetchRecord of Object.values(records)) expect(fetchRecord).toHaveBeenCalledTimes(1)
  })

  it.each([
    { description: 'only superseded failed attempts', source: run, nodes: [
      node('fixed', 3, 'failed', '2026-12-02T06:00:00Z'), node('fixed', 1, 'succeeded', '2026-12-02T07:00:00Z'),
    ], reason: '没有可重试的失败节点。' },
    { description: 'a non-terminal run with a failed node', source: { ...run, status: 'running' as const },
      nodes: [node('review')], reason: '仅失败的运行可重试节点。' },
    { description: 'a succeeded run', source: { ...run, status: 'succeeded' as const },
      nodes: [], reason: '仅失败的运行可重试节点。' },
    { description: 'a missing origin Bot', source: { ...run, origin_bot_id: null },
      nodes: [node('review')], reason: '运行记录缺少发起 Bot。' },
  ])('shows a disabled retry with a visible reason for $description', async ({ source, nodes, reason }) => {
    const { user } = setup(nodes, { run: source })
    expect(retryAction()).toBeDisabled()
    expect(retryAction()).toHaveAccessibleDescription(expect.stringContaining(reason))
    expect(screen.getByText(`重试失败节点：${reason}`)).toBeVisible()
    await user.click(retryAction())
    expect(screen.queryByRole('form', { name: '重试失败节点' })).not.toBeInTheDocument()
    expect(network).not.toHaveBeenCalled()
  })

  it.each([
    ['unverified_launch', '无法验证原始启动，不能在原会话中重试。请联系工作流负责人。'],
    ['__proto__', '无法确认重试来源，不能在原会话中重试。'],
  ])('blocks original-session retry for %s and leaves rerun available', async (blocker, reason) => {
    const { user } = setup([node('review')], { retrySourceBlocker: blocker as RetrySourceBlocker })
    expect(retryAction()).toBeDisabled()
    expect(retryAction()).toHaveAccessibleDescription(`重试失败节点：${reason}`)
    expect(screen.getByText(`重试失败节点：${reason}`)).toBeVisible()
    await user.click(retryAction())
    expect(screen.queryByRole('form', { name: '重试失败节点' })).not.toBeInTheDocument()
    expect(network).not.toHaveBeenCalled()

    network.mockResolvedValue(Response.json({ ok: true, outcome: 'sent', messageId: 'rerun-1', newFlowId: null }))
    expect(rerunAction()).toBeEnabled()
    await user.click(rerunAction())
    expect(await screen.findByRole('status')).toHaveTextContent('已发送')
    expect(network).toHaveBeenCalledExactlyOnceWith('/api/runs/flow%2F1/rerun', expect.objectContaining({ method: 'POST' }))
  })

  it('discards an open retry confirmation when the original route becomes invalid', async () => {
    const { user, update } = setup([node('review')])
    await user.click(retryAction())
    expect(submit()).toBeEnabled()
    const staleForm = screen.getByRole('form', { name: '重试失败节点' })

    update({ retrySourceBlocker: 'invalid_original_route' })
    expect(retryAction()).toBeDisabled()
    expect(retryAction()).toHaveAttribute('aria-expanded', 'false')
    expect(screen.getByText('重试失败节点：原会话路由无效，不能在原会话中重试。')).toBeVisible()
    expect(staleForm).not.toBeInTheDocument()
    fireEvent.submit(staleForm)
    expect(network).not.toHaveBeenCalled()

    update({ retrySourceBlocker: undefined })
    expect(retryAction()).toBeEnabled()
    expect(screen.queryByRole('form', { name: '重试失败节点' })).not.toBeInTheDocument()
    expect(network).not.toHaveBeenCalled()
  })

  it('confirms the current run and origin Bot, sends nothing on cancel and only one protected rerun on approval', async () => {
    const { user, update } = setup([])
    vi.mocked(window.confirm).mockReturnValueOnce(false)
    await user.click(rerunAction())
    expect(window.confirm).toHaveBeenCalledExactlyOnceWith(expect.stringContaining('确认重跑 flow/1？\n发起 Bot：bot:owner'))
    expect(network).not.toHaveBeenCalled()

    update({ run: { ...run, flow_id: 'flow/2', origin_bot_id: 'bot:other' } })
    network.mockResolvedValue(Response.json({ ok: true, outcome: 'sent', messageId: 'receipt-2', newFlowId: null }))
    await user.click(rerunAction())
    expect(window.confirm).toHaveBeenNthCalledWith(2, expect.stringContaining('确认重跑 flow/2？\n发起 Bot：bot:other'))
    expect(await screen.findByRole('status')).toHaveTextContent('重跑命令已发送，尚未确认新 Run。')
    expect(rerunAction()).toBeDisabled()
    await user.click(rerunAction())
    expect(window.confirm).toHaveBeenCalledTimes(2)
    expect(network).toHaveBeenCalledExactlyOnceWith('/api/runs/flow%2F2/rerun', expect.objectContaining({
      method: 'POST', body: '{}', redirect: 'error', credentials: 'include',
      headers: expect.objectContaining({ 'Content-Type': 'application/json', 'x-run-recovery-csrf': '1' }),
    }))
  })

  it('hides recovery actions in read-only detail even for an otherwise eligible run', () => {
    setup([node('review')], { readOnly: true })
    expect(screen.queryByRole('group', { name: '运行操作' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '重试失败节点' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '🔄 重跑' })).not.toBeInTheDocument()
  })

  it('keeps rerun and retry adjacent and blocks both when the environment disables recovery', async () => {
    const reason = '当前环境不支持重跑或重试失败节点。'
    const { user, update } = setup([node('review')], { recoveryExecutionEnabled: false })
    expect(rerunAction().nextElementSibling).toBe(retryAction())
    for (const action of [rerunAction(), retryAction()]) {
      expect(action).toBeDisabled()
      expect(action).toHaveAccessibleDescription(reason)
      await user.click(action)
    }
    expect(window.confirm).not.toHaveBeenCalled()
    expect(screen.getByText(reason)).toBeVisible()
    expect(screen.getByRole('button', { name: '🗑 删除' })).toBeEnabled()
    expect(screen.queryByRole('form', { name: '重试失败节点' })).not.toBeInTheDocument()
    expect(network).not.toHaveBeenCalled()

    update({ nodes: [] })
    expect(retryAction()).toHaveAccessibleDescription('重试失败节点：没有可重试的失败节点。')
    expect(rerunAction()).toHaveAccessibleDescription(`重跑：${reason}`)
  })

  it('discards an open confirmation if the environment disables recovery', async () => {
    const { user, update } = setup([node('review')])
    await user.click(retryAction())
    const form = screen.getByRole('form', { name: '重试失败节点' })
    update({ recoveryExecutionEnabled: false })
    expect(form).not.toBeInTheDocument()
    expect(retryAction()).toHaveAttribute('aria-expanded', 'false')
    fireEvent.submit(form)
    expect(network).not.toHaveBeenCalled()

    update({ recoveryExecutionEnabled: true })
    expect(retryAction()).toBeEnabled()
    expect(form).not.toBeInTheDocument()
    expect(screen.queryByRole('form', { name: '重试失败节点' })).not.toBeInTheDocument()
  })

  it.each([
    { outcome: 'legacy', receipt: { newFlowId: 'legacy-message-id' }, notice: '重跑命令已受理，尚未确认新 Run' },
    { outcome: 'accepted', receipt: { outcome: 'accepted', messageId: 'legacy-message-id' }, notice: '重跑命令已受理，尚未确认新 Run' },
    { outcome: 'sent', receipt: { outcome: 'sent', messageId: 'legacy-message-id', newFlowId: null }, notice: '已发送' },
  ])('displays the $outcome rerun receipt without linking a message ID as a Run ID', async ({ receipt, notice, outcome }) => {
    network.mockResolvedValue(Response.json({ ok: true, flowId: flow, ...receipt }))
    const { user } = setup([node('review')])
    await user.click(rerunAction())
    const feedback = await screen.findByRole('status')
    expect(feedback).toHaveTextContent(notice)
    if (outcome === 'sent') expect(feedback).toHaveTextContent('重跑命令已发送，尚未确认新 Run。')
    expect(screen.queryByText('legacy-message-id')).not.toBeInTheDocument()
    expect(rerunAction()).toBeDisabled()
    await waitFor(() => expect(network).toHaveBeenCalledExactlyOnceWith('/api/runs/flow%2F1/rerun', expect.objectContaining({
      method: 'POST', body: '{}', headers: expect.objectContaining({ 'Content-Type': 'application/json', 'x-run-recovery-csrf': '1' }),
    })))
  })

  it('does not retarget a pending confirmation when the sole failed node changes', async () => {
    const { user, update } = setup([node('first')])
    await user.click(retryAction())
    expect(submit()).toBeEnabled()
    update({ nodes: [node('second')] })
    expect(submit()).toBeDisabled()
    await user.click(submit())
    expect(network).not.toHaveBeenCalled()
    await user.selectOptions(screen.getByRole('combobox'), 'second')
    expect(submit()).toBeEnabled()
  })

  it('discards a stale confirmation even when the node and failed status are unchanged', async () => {
    network.mockResolvedValue(Response.json({ ok: true, messageId: 'message-1' }))
    const { user, update } = setup([node('review')], { run: { ...run, retry_epoch: 7 } })
    await user.click(retryAction())
    expect(submit()).toBeEnabled()
    const staleForm = screen.getByRole('form', { name: '重试失败节点' })

    update({ run: { ...run, retry_epoch: 8 } })
    expect(retryAction()).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByRole('button', { name: '确认重试' })).not.toBeInTheDocument()
    fireEvent.submit(staleForm)
    expect(network).not.toHaveBeenCalled()

    update({ run: { ...run, retry_epoch: 7 } })
    expect(screen.queryByRole('button', { name: '确认重试' })).not.toBeInTheDocument()
    update({ run: { ...run, retry_epoch: 8 } })
    await user.click(retryAction())
    await user.click(submit())
    await waitFor(() => expect(network).toHaveBeenCalledExactlyOnceWith('/api/runs/flow%2F1/retry', expect.objectContaining({
      method: 'POST', body: '{"nodeId":"review","expectedEpoch":8}',
    })))
  })

  it.each([null, -1, 1.5, Number.MAX_SAFE_INTEGER, Number.MAX_SAFE_INTEGER + 1, '3'])('does not treat an invalid epoch (%s) as legacy zero', async epoch => {
    const { user } = setup([node('review')], { run: { ...run, retry_epoch: epoch as number | null } })
    expect(retryAction()).toBeDisabled()
    expect(retryAction()).toHaveAccessibleDescription('重试失败节点：无法确认 Run 的重试代次，请刷新运行详情。')
    await user.click(retryAction())
    expect(screen.queryByRole('button', { name: '确认重试' })).not.toBeInTheDocument()
    expect(network).not.toHaveBeenCalled()
  })

  it.each([
    ['timeout', () => Promise.reject(new DOMException('timeout details', 'TimeoutError'))],
    ['uncertain dispatch', () => Promise.resolve(Response.json({ error: 'dispatch_uncertain' }, { status: 502 }))],
    ['malformed success', () => Promise.resolve(Response.json({ ok: true }))],
    ['mismatching sent receipt', () => Promise.resolve(Response.json({ ok: true, outcome: 'sent', nodeId: 'other', messageId: 'message-1' }))],
    ['unrecognized receipt outcome', () => Promise.resolve(Response.json({ ok: true, outcome: 'unknown', messageId: 'message-1' }))],
    ['native refusal with the wrong status', () => Promise.resolve(Response.json({ error: 'bot_run_unverified' }, { status: 502 }))],
    ['unrecognized 409', () => Promise.resolve(new Response('private proxy diagnostics', { status: 409 }))],
  ])('holds retry after %s until a newer generation is observed', async (_name, response) => {
    network.mockImplementation(response)
    const { user, update } = setup([node('review')], { run: { ...run, retry_epoch: 1 } })
    await user.click(retryAction())
    await user.click(submit())
    expect(await screen.findByText(/重试请求结果未确认，Bot 可能已收到/)).toHaveRole('status')
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(retryAction()).toBeDisabled()
    update({ run: { ...run, retry_epoch: 1 } })
    await user.click(retryAction())
    expect(network).toHaveBeenCalledTimes(1)
    expect(retryAction()).toBeDisabled()
    update({ run: { ...run, retry_epoch: 2 } })
    expect(retryAction()).toBeEnabled()
    expect(screen.queryByRole('form', { name: '重试失败节点' })).not.toBeInTheDocument()
    expect(network).toHaveBeenCalledTimes(1)
  })

  it('explains an unsupported Bot as a definitive rejection, not an uncertain dispatch', async () => {
    network.mockResolvedValue(Response.json({ error: 'retry_protocol_unavailable' }, { status: 503 }))
    const { user, records } = setup([node('review')])
    await user.click(retryAction())
    await user.click(submit())
    expect(await screen.findByRole('alert')).toHaveTextContent('原 Bot 不支持此重试协议，未发送重试请求')
    expect(submit()).toBeEnabled()
    for (const read of Object.values(records)) expect(read).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['retry', '无法在已确认的 Bot 上核实原运行或失败节点，未发送重试命令。'],
    ['rerun', '无法在已确认的 Bot 上核实原运行或原始启动输入，未发送重跑命令。'],
  ] as const)('reports a native %s verification refusal without showing private diagnostics or sending again', async (mode, expected) => {
    network.mockResolvedValue(Response.json({ error: 'bot_run_unverified', message: 'private Bot response' }, { status: 409 }))
    const { user } = setup([node('review')], { retryDelivery: 'new-session-message' })
    if (mode === 'retry') {
      await user.click(retryAction())
      await user.click(submit())
    } else await user.click(rerunAction())
    expect((await screen.findByRole('alert')).textContent.trim()).toBe(expected)
    expect(screen.queryByText(/private Bot response/)).not.toBeInTheDocument()
    expect(network).toHaveBeenCalledTimes(1)
  })

  it('reports an unavailable original session without an ambiguous send warning', async () => {
    network.mockResolvedValue(Response.json({ error: 'original_session_unavailable' }, { status: 409 }))
    const { user, records } = setup([node('review')])
    await user.click(retryAction())
    await user.click(submit())
    expect(await screen.findByRole('alert')).toHaveTextContent('无法确认原会话可用，未发送重试请求。')
    expect(screen.queryByText('已发送')).not.toBeInTheDocument()
    expect(network).toHaveBeenCalledTimes(1)
    for (const read of Object.values(records)) expect(read).toHaveBeenCalledTimes(1)
  })

  it('ends message-only retry feedback at 已发送 without polling execution or repeating the POST', async () => {
    vi.useFakeTimers()
    network.mockResolvedValue(Response.json({ ok: true, outcome: 'sent', flowId: flow, nodeId: 'review', messageId: 'message-1' }))
    const { records } = setup([node('review')])
    await act(() => vi.advanceTimersByTimeAsync(1))
    fireEvent.click(retryAction())
    fireEvent.click(submit())
    await act(() => vi.advanceTimersByTimeAsync(1))
    expect(screen.getByRole('status')).toHaveTextContent(/^已发送$/)
    expect(retryAction()).toBeDisabled()
    await act(() => vi.advanceTimersByTimeAsync(30_000))
    for (const read of Object.values(records)) expect(read).toHaveBeenCalledTimes(2)
    expect(retryAction()).toBeDisabled()
    expect(network).toHaveBeenCalledTimes(1)
  })

  it('observes a still-failed Run for a finite period without resending or unlocking', async () => {
    vi.useFakeTimers()
    network.mockResolvedValue(Response.json({ ok: true, messageId: 'message-1' }))
    const { records } = setup([node('review')])
    await act(() => vi.advanceTimersByTimeAsync(1))
    fireEvent.click(retryAction())
    fireEvent.click(submit())
    await act(() => vi.advanceTimersByTimeAsync(1))
    expect(retryAction()).toBeDisabled()
    await act(() => vi.advanceTimersByTimeAsync(10_001))
    for (const read of Object.values(records)) expect(read).toHaveBeenCalledTimes(5)
    await act(() => vi.advanceTimersByTimeAsync(30_000))
    for (const read of Object.values(records)) expect(read).toHaveBeenCalledTimes(5)
    expect(retryAction()).toBeDisabled()
    expect(network).toHaveBeenCalledTimes(1)
  })

})
