import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import type { FlowRun, NodeExecution } from '@avernet/clawweb-shared/web/types'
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
beforeEach(() => { network = vi.fn(); vi.stubGlobal('fetch', network) })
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
  return { user: userEvent.setup(), client, records, update: (next: typeof props) => rerender(view({ ...props, ...next })) }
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
    expect(screen.getByTitle('重跑：重新发送原始命令到 Bot')).toBeDisabled()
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

  it('shows rerun as sent, never uses a legacy message ID as a Run ID', async () => {
    network.mockResolvedValue(Response.json({ ok: true, flowId: flow, newFlowId: 'legacy-message-id' }))
    const { user } = setup([node('review')])
    await user.click(screen.getByTitle('重跑：重新发送原始命令到 Bot'))
    expect(await screen.findByText(/重跑命令已受理，尚未确认新 Run/)).toBeInTheDocument()
    expect(screen.queryByText('legacy-message-id')).not.toBeInTheDocument()
    expect(screen.getByTitle('重跑：重新发送原始命令到 Bot')).toBeDisabled()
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

const allowed = { allowed: true } as const
const allowedRetry = (failedNodeIds = ['review'], expectedEpoch = 0) => ({ ...allowed, failedNodeIds, expectedEpoch })
const deny = (reason: string) => ({ allowed: false, reason })
const unverified = '未能验证此运行的恢复能力，请刷新运行详情后重试。'

// The capability-only fixture rejects unexpected writes, including ones ignored by the UI.
function capabilityRead(respond: () => Response | Promise<Response>) {
  network.mockImplementation(async (url: string, init?: RequestInit) => {
    if (!url.endsWith('/recovery-capabilities') || (init?.method ?? 'GET') !== 'GET' || init?.body !== undefined) {
      throw new Error('Only a capability read is expected')
    }
    return respond()
  })
}

function expectReadOnlyCalls(total: number) {
  expect(network).toHaveBeenCalledTimes(total)
  for (const [url, init] of network.mock.calls) {
    expect(url).toMatch(/\/recovery-capabilities$/)
    expect(init).toEqual(expect.objectContaining({ method: 'GET', cache: 'no-store', credentials: 'include', redirect: 'error' }))
    expect(init.body).toBeUndefined()
    const headers = new Headers(init.headers)
    expect(headers.has('x-run-recovery-csrf')).toBe(false)
    expect(headers.has('authorization')).toBe(false)
  }
}

describe('Run Detail opt-in capability checks', () => {
  it.each([
    [{ rerun: allowed, retry: deny('retry_protocol_unavailable') }, 'retry', /无法确认原 Bot 支持失败节点重试/],
    [{ rerun: deny('invalid_source'), retry: allowedRetry() }, 'rerun', /缺少可安全恢复的原始运行信息/],
  ] as const)('keeps both buttons visible while checking and only enables the explicitly allowed action', async (decisions, denied, reason) => {
    let resolve!: (value: Response) => void
    capabilityRead(() => new Promise(accept => { resolve = accept }))
    const { user } = setup([node('review')], { verifyRecoveryCapabilities: true })
    for (const button of [rerunAction(), retryAction()]) {
      expect(button).toBeDisabled()
      expect(button).toHaveAccessibleDescription('正在验证此运行的恢复能力…')
      await user.click(button)
    }
    resolve(Response.json({ flowId: flow, ...decisions }))
    const disabled = denied === 'rerun' ? rerunAction() : retryAction()
    const enabled = denied === 'rerun' ? retryAction() : rerunAction()
    await waitFor(() => expect(enabled).toBeEnabled())
    expect(disabled).toBeDisabled()
    expect(disabled).toHaveAccessibleDescription(reason)
    await user.click(disabled)
    if (denied === 'rerun') {
      await user.click(enabled)
      expect(submit()).toBeEnabled()
    }
    expectReadOnlyCalls(1)
    expect(network.mock.calls[0][0]).toBe('/api/runs/flow%2F1/recovery-capabilities')
  })

  it('sends only the mocked rerun against the original run when retry is unavailable', async () => {
    network.mockImplementation(async (url: string, init: RequestInit) => {
      if (url === '/api/runs/flow%2F1/recovery-capabilities' && init.method === 'GET') {
        return Response.json({ flowId: flow, rerun: allowed, retry: deny('retry_protocol_unavailable') })
      }
      if (url === '/api/runs/flow%2F1/rerun' && init.method === 'POST') {
        return Response.json({ ok: true, flowId: flow, messageId: 'receipt-not-a-run', newFlowId: null })
      }
      throw new Error('Unexpected recovery request')
    })
    const { user } = setup([node('review')], { verifyRecoveryCapabilities: true })
    await waitFor(() => expect(rerunAction()).toBeEnabled())
    await user.click(retryAction())
    await user.click(rerunAction())
    expect(await screen.findByText(/重跑命令已受理，尚未确认新 Run/)).toBeVisible()
    expect(screen.queryByText('receipt-not-a-run')).not.toBeInTheDocument()
    expect(network.mock.calls.map(([url, init]) => [url, init.method, init.body])).toEqual([
      ['/api/runs/flow%2F1/recovery-capabilities', 'GET', undefined],
      ['/api/runs/flow%2F1/rerun', 'POST', '{}'],
    ])
  })

  it('rechecks after a refused retry and leaves rerun available when only retry becomes unsupported', async () => {
    let retry: ReturnType<typeof allowedRetry> | ReturnType<typeof deny> = allowedRetry(['review'], 7)
    network.mockImplementation(async (url: string, init: RequestInit) => {
      if (url === '/api/runs/flow%2F1/recovery-capabilities' && init.method === 'GET') {
        return Response.json({ flowId: flow, rerun: allowed, retry })
      }
      if (url === '/api/runs/flow%2F1/retry' && init.method === 'POST') {
        retry = deny('retry_protocol_unavailable')
        return Response.json({ error: 'retry_protocol_unavailable' }, { status: 503 })
      }
      throw new Error('Unexpected recovery request')
    })
    const { user } = setup([node('review')], { verifyRecoveryCapabilities: true, run: { ...run, retry_epoch: 7 } })
    await waitFor(() => expect(retryAction()).toBeEnabled())
    await user.click(retryAction())
    await user.click(submit())
    expect(await screen.findByRole('alert')).toHaveTextContent('未发送重试请求')
    await waitFor(() => expect(retryAction()).toHaveAccessibleDescription(/无法确认原 Bot 支持失败节点重试/))
    expect(retryAction()).toBeDisabled()
    expect(rerunAction()).toBeEnabled()
    expect(screen.queryByRole('form', { name: '重试失败节点' })).not.toBeInTheDocument()
    expect(network.mock.calls.map(([url, init]) => [url, init.method, init.body])).toEqual([
      ['/api/runs/flow%2F1/recovery-capabilities', 'GET', undefined],
      ['/api/runs/flow%2F1/retry', 'POST', '{"nodeId":"review","expectedEpoch":7}'],
      ['/api/runs/flow%2F1/recovery-capabilities', 'GET', undefined],
    ])
  })

  it.each([
    ['non-200 success status', () => Response.json({ flowId: flow, rerun: allowed, retry: allowedRetry() }, { status: 202 })],
    ['missing endpoint', () => new Response(null, { status: 404 })],
    ['server failure', () => Response.json({ message: 'private diagnostic' }, { status: 503 })],
    ['login HTML', () => new Response('<html>login</html>')],
    ['network error', () => Promise.reject(new TypeError('offline'))],
    ['wrong run', () => Response.json({ flowId: 'another-run', rerun: allowed, retry: allowedRetry() })],
    ['incomplete answer', () => Response.json({ flowId: flow, rerun: allowed })],
    ['missing retry metadata', () => Response.json({ flowId: flow, rerun: allowed, retry: allowed })],
    ['invalid retry generation', () => Response.json({ flowId: flow, rerun: allowed, retry: allowedRetry(['review'], -1) })],
    ['empty retry node list', () => Response.json({ flowId: flow, rerun: allowed, retry: allowedRetry([]) })],
    ['truthy flag', () => Response.json({ flowId: flow, rerun: allowed, retry: { allowed: 'true' } })],
    ['contradictory flag', () => Response.json({ flowId: flow, rerun: { ...allowed, reason: 'launch_unverified' }, retry: allowedRetry() })],
    ['unrecognized reason', () => Response.json({ flowId: flow, rerun: allowed, retry: deny('private diagnostic') })],
  ] as const)('fails closed for both actions with %s', async (_name, response) => {
    capabilityRead(response)
    const { user } = setup([node('review')], { verifyRecoveryCapabilities: true })
    await screen.findByText(unverified)
    for (const button of [rerunAction(), retryAction()]) {
      expect(button).toBeDisabled()
      expect(button).toHaveAccessibleDescription(unverified)
      await user.click(button)
    }
    expect(screen.queryByText(/private diagnostic/)).not.toBeInTheDocument()
    expectReadOnlyCalls(1)
  })

  it('shows the verified run denial without exposing arbitrary diagnostics', async () => {
    capabilityRead(() => Response.json({ flowId: flow, rerun: deny('launch_unverified'), retry: deny('launch_unverified') }))
    setup([node('review')], { verifyRecoveryCapabilities: true })
    await screen.findByText('无法验证此运行的原始启动来源。')
    expect(rerunAction()).toBeDisabled()
    expect(retryAction()).toBeDisabled()
    expectReadOnlyCalls(1)
  })

  it('limits retries to the intersection of server-verified nodes and the displayed failed nodes', async () => {
    capabilityRead(() => Response.json({ flowId: flow, rerun: allowed, retry: allowedRetry(['review', 'not-displayed'], 3) }))
    const { update, user } = setup([node('review'), node('loop-alias')], {
      verifyRecoveryCapabilities: true, run: { ...run, retry_epoch: 3 },
    })
    await waitFor(() => expect(retryAction()).toBeEnabled())
    await user.click(retryAction())
    expect(screen.getByText('review')).toBeVisible()
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument()
    expect(screen.queryByText(/not-displayed|loop-alias/)).not.toBeInTheDocument()
    update({ nodes: [node('loop-alias')] })
    expect(retryAction()).toBeDisabled()
    expect(retryAction()).toHaveAccessibleDescription(/没有服务端确认可重试的失败节点/)
    expect(rerunAction()).toBeEnabled()
    expectReadOnlyCalls(1)
  })

  it('does not retarget a stale detail to the server generation or block an allowed rerun', async () => {
    capabilityRead(() => Response.json({ flowId: flow, rerun: allowed, retry: allowedRetry(['review'], 4) }))
    const { user } = setup([node('review')], { verifyRecoveryCapabilities: true, run: { ...run, retry_epoch: 3 } })
    await waitFor(() => expect(rerunAction()).toBeEnabled())
    expect(retryAction()).toBeDisabled()
    expect(retryAction()).toHaveAccessibleDescription(/重试代次与当前详情不一致/)
    await user.click(retryAction())
    expect(screen.queryByRole('form', { name: '重试失败节点' })).not.toBeInTheDocument()
    expectReadOnlyCalls(1)
  })

  it('cannot bypass local retry eligibility even with a positive server decision', async () => {
    capabilityRead(() => Response.json({ flowId: flow, rerun: allowed, retry: allowedRetry() }))
    setup([], { verifyRecoveryCapabilities: true })
    await waitFor(() => expect(rerunAction()).toBeEnabled())
    expect(retryAction()).toBeDisabled()
    expect(retryAction()).toHaveAccessibleDescription(/没有可重试的失败节点/)
    expectReadOnlyCalls(1)
  })

  it('never continues to use old permission after revalidation or restores a stale retry confirmation', async () => {
    let resolve!: (value: Response) => void
    capabilityRead(() => Response.json({ flowId: flow, rerun: allowed, retry: allowedRetry() }))
    const { client, user } = setup([node('review')], { verifyRecoveryCapabilities: true })
    await waitFor(() => expect(retryAction()).toBeEnabled())
    await user.click(retryAction())
    const form = screen.getByRole('form', { name: '重试失败节点' })
    capabilityRead(() => new Promise(accept => { resolve = accept }))
    act(() => { void client.invalidateQueries({ queryKey: ['single-run-recovery-capabilities'] }) })
    await waitFor(() => expect(form).not.toBeInTheDocument())
    expect(rerunAction()).toBeDisabled()
    expect(retryAction()).toBeDisabled()
    fireEvent.submit(form)
    resolve(Response.json({ error: 'forbidden', message: 'private diagnostic' }, { status: 403 }))
    await screen.findByText('没有权限恢复此运行。')
    expect(rerunAction()).toBeDisabled()
    expect(retryAction()).toBeDisabled()
    capabilityRead(() => Response.json({ flowId: flow, rerun: allowed, retry: allowedRetry() }))
    await act(async () => { await client.invalidateQueries({ queryKey: ['single-run-recovery-capabilities'] }) })
    await waitFor(() => expect(retryAction()).toBeEnabled())
    expect(screen.queryByRole('form', { name: '重试失败节点' })).not.toBeInTheDocument()
    expectReadOnlyCalls(3)
  })

  it('drops prior decisions when the displayed retry generation or run changes', async () => {
    capabilityRead(() => Response.json({ flowId: flow, rerun: allowed, retry: allowedRetry(['review'], 1) }))
    const { update } = setup([node('review')], { verifyRecoveryCapabilities: true, run: { ...run, retry_epoch: 1 } })
    await waitFor(() => expect(retryAction()).toBeEnabled())
    let oldResolve!: (value: Response) => void
    capabilityRead(() => new Promise(accept => { oldResolve = accept }))
    update({ run: { ...run, retry_epoch: 2 } })
    expect(retryAction()).toBeDisabled()
    const nextFlow = 'different-run'
    capabilityRead(() => Response.json({ flowId: nextFlow, rerun: deny('launch_unverified'), retry: deny('launch_unverified') }))
    update({ run: { ...run, flow_id: nextFlow, retry_epoch: 2 } })
    await act(async () => { oldResolve(Response.json({ flowId: flow, rerun: allowed, retry: allowedRetry() })) })
    await screen.findByText('无法验证此运行的原始启动来源。')
    expect(rerunAction()).toBeDisabled()
    expect(retryAction()).toBeDisabled()
    expectReadOnlyCalls(3)
  })

  it('never checks capabilities in legacy, explicitly disabled, or read-only mode', async () => {
    const { update, user } = setup([node('review')])
    expect(rerunAction()).toBeEnabled()
    expect(retryAction()).toBeEnabled()
    await user.click(retryAction())
    expect(submit()).toBeEnabled()
    update({ verifyRecoveryCapabilities: true, recoveryExecutionEnabled: false })
    expect(retryAction()).toBeDisabled()
    expect(rerunAction()).toBeDisabled()
    update({ verifyRecoveryCapabilities: true, readOnly: true })
    expect(screen.queryByRole('group', { name: '运行操作' })).not.toBeInTheDocument()
    expect(network).not.toHaveBeenCalled()
  })
})
