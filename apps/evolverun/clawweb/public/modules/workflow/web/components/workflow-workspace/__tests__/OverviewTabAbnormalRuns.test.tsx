import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider, focusManager, onlineManager } from '@tanstack/react-query'
import { useEffect } from 'react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { AbnormalRunItem, AbnormalRunsResponse } from '../../../../shared/abnormal-runs.js'
import OverviewTab from '../OverviewTab'

const mocks = vi.hoisted(() => ({ history: vi.fn(), metrics: vi.fn(), useFlowRuns: vi.fn(), unmountCompensation: vi.fn() }))
vi.mock('../../../api/hooks', () => ({
  useFlowRuns: mocks.useFlowRuns,
  useWorkflowHealth: () => ({}),
  useAnalyzeRun: () => ({ isPending: false, isError: false }),
  useAnalysisProgress: () => ({}),
}))
vi.mock('@avernet/clawweb-shared/web/api/hooks', () => ({
  useFlowApprovals: () => ({}),
  useDeleteFlowRun: () => ({}),
}))
vi.mock('../../../hooks/useSingleRunRecovery', () => ({ useSingleRunRecovery: () => ({}) }))
vi.mock('../../callback-compensation/CallbackCompensation', () => ({
  CallbackCompensation: ({ visible }: { visible: boolean }) => {
    useEffect(() => () => { mocks.unmountCompensation() }, [])
    return visible ? <button type="button">回调补偿测试入口</button> : null
  },
}))
vi.mock('../../run-recovery/RunRecoveryEntry', () => ({ RunRecoveryEntry: () => null }))
vi.mock('../../NodeAnalysisPanel', () => ({ NodeAnalysisPanel: () => <p>节点分析面板</p> }))
vi.mock('../../SuccessTrendCard', () => ({ SuccessTrendCard: () => null }))
vi.mock('../../RunCountTrendCard', () => ({ RunCountTrendCard: () => null }))
vi.mock('../../AnalyzeRunBotModal', () => ({ default: () => null }))
vi.mock('../../AutoHealPanel', () => ({ default: () => null }))
vi.mock('../../ApprovalSlidePanel', () => ({ default: () => null }))

const workflow = {
  workflow_id: 'wf/调研', workflow_title: '技术调研', run_count: 1,
  last_status: 'running', last_run_at: 1, updated_at: 1,
}
const item: AbnormalRunItem = {
  runId: 'slow-run/1', workflowVersion: 7, engine: 'clawflow', matchCount: 3,
  node: { id: 'research_01', title: '资料调研', attempt: 2, startedAt: 1796349200, elapsedSeconds: 1894 },
}
const snapshot: AbnormalRunsResponse = {
  observedAt: item.node.startedAt + item.node.elapsedSeconds, thresholdSeconds: 1800, items: [item], nextCursor: null,
}
const request = vi.fn<(input: string, init?: RequestInit) => Promise<Response>>()

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: 2, retryDelay: 0, gcTime: Infinity } } })
  const app = (selected = workflow) => <QueryClientProvider client={client}><MemoryRouter><OverviewTab workflow={selected} /></MemoryRouter></QueryClientProvider>
  const view = render(app())
  return { selectWorkflow: (id: string) => view.rerender(app({ ...workflow, workflow_id: id })) }
}

function urlForRequest(index: number) {
  const [input, init] = request.mock.calls[index]
  expect(init?.method ?? 'GET').toBe('GET')
  expect(init?.body).toBeUndefined()
  return new URL(input, window.location.origin)
}

async function openAbnormalRuns() {
  await userEvent.click(screen.getByRole('button', { name: '异常流程' }))
  return within(screen.getByRole('region', { name: '异常流程排查' }))
}

beforeEach(() => {
  sessionStorage.clear()
  request.mockReset()
  mocks.history.mockClear()
  mocks.metrics.mockClear()
  mocks.unmountCompensation.mockClear()
  mocks.useFlowRuns.mockReset().mockImplementation(({ limit }) => limit === 1 ? {
    data: { statusCounts: { running: 1 } }, refetch: mocks.metrics,
  } : {
    data: { runs: [{ flow_id: 'ordinary-run', workflow_id: workflow.workflow_id, status: 'running', node_count: 0 }], total: 1 },
    refetch: mocks.history,
  })
  vi.stubGlobal('fetch', request)
})

afterEach(() => {
  cleanup()
  focusManager.setFocused(undefined)
  onlineManager.setOnline(true)
  vi.unstubAllGlobals()
})

it('hides the existing callback compensation trigger without discarding its mounted progress', async () => {
  request.mockResolvedValueOnce(Response.json(snapshot))
  mount()
  expect(screen.getByRole('button', { name: '回调补偿测试入口' })).toBeVisible()

  await openAbnormalRuns()
  expect(screen.queryByRole('button', { name: '回调补偿测试入口' })).not.toBeInTheDocument()
  await userEvent.click(screen.getByRole('button', { name: '运行列表' }))
  expect(screen.getByRole('button', { name: '回调补偿测试入口' })).toBeVisible()
  expect(mocks.unmountCompensation).not.toHaveBeenCalled()
})

it('loads only on open, suppresses normal run history, and shows read-only scan evidence with the existing detail link', async () => {
  let complete!: (value: Response) => void
  request.mockImplementationOnce(() => new Promise(resolve => { complete = resolve }))
  mount()
  const tabs = within(screen.getByRole('group', { name: '概览视图' })).getAllByRole('button')
  expect(tabs.map((tab) => tab.textContent)).toEqual(['运行列表', '节点分析', '异常流程'])
  expect(screen.getByText('ordinary-run')).toBeVisible()
  expect(request).not.toHaveBeenCalled()

  await userEvent.click(tabs[1])
  expect(screen.getByText('节点分析面板')).toBeVisible()
  await userEvent.click(screen.getByRole('button', { name: '刷新' }))
  expect(mocks.history).toHaveBeenCalledTimes(1)
  expect(mocks.metrics).toHaveBeenCalledTimes(1)
  expect(request).not.toHaveBeenCalled()

  const panel = await openAbnormalRuns()
  expect(tabs[2]).toHaveAttribute('aria-pressed', 'true')
  expect(panel.getByRole('status')).toHaveTextContent('正在扫描异常流程')
  expect(panel.getByRole('button', { name: '刷新' })).toBeDisabled()
  expect(screen.queryByText('ordinary-run')).not.toBeInTheDocument()
  expect(mocks.useFlowRuns).toHaveBeenLastCalledWith(expect.objectContaining({ enabled: false }))
  expect(urlForRequest(0).pathname).toBe(`/api/workflows/${encodeURIComponent(workflow.workflow_id)}/abnormal-runs`)
  expect(Object.fromEntries(urlForRequest(0).searchParams)).toEqual({ limit: '20' })

  complete(Response.json(snapshot))
  const table = await panel.findByRole('table', { name: '异常流程扫描结果' })
  const results = within(table)
  expect(results.getByRole('link', { name: item.runId })).toHaveAttribute('href', '/runs/slow-run%2F1?from=workspace')
  for (const text of ['耗时最长的命中节点', '资料调研', 'research_01', '共 3 个节点命中', '第 2 次', '31 分 34 秒', '7', 'clawflow']) {
    expect(results.getByText(text)).toBeVisible()
  }
  expect(panel.getByText('30 分钟')).toBeVisible()
  expect(panel.getByText(/扫描时间/).querySelector('time')).toHaveAttribute('datetime', new Date(snapshot.observedAt * 1000).toISOString())
  expect(panel.getByText(/只读视图/)).toBeVisible()
  expect(panel.queryByText(/超时配置/)).not.toBeInTheDocument()
  expect(panel.queryByRole('button', { name: /中止|停止|重跑|删除/ })).not.toBeInTheDocument()
})

it('submits literal search on Enter, navigates with opaque cursors, and refreshes the submitted search from page one', async () => {
  const nextCursor = 'opaque+/?=&'
  const second = { ...item, runId: 'second-run', matchCount: 1, node: { ...item.node, id: 'node_02', title: null } }
  request.mockImplementation(async (input) => {
    const params = new URL(input, window.location.origin).searchParams
    return Response.json(params.has('cursor') ? { ...snapshot, items: [second] } : { ...snapshot, nextCursor })
  })
  mount()
  const panel = await openAbnormalRuns()
  await panel.findByText(item.runId)
  const search = panel.getByRole('searchbox')
  const literal = '节点_%+&'
  await userEvent.type(search, literal)
  expect(request).toHaveBeenCalledTimes(1)
  await userEvent.keyboard('{Enter}')
  await waitFor(() => expect(panel.getByRole('button', { name: '下一页' })).toBeEnabled())
  expect(Object.fromEntries(urlForRequest(1).searchParams)).toEqual({ limit: '20', query: literal })
  await userEvent.click(panel.getByRole('button', { name: '下一页' }))
  await panel.findByText(second.runId)
  expect(Object.fromEntries(urlForRequest(2).searchParams)).toEqual({ limit: '20', query: literal, cursor: nextCursor })
  expect(panel.getByText('第 2 页')).toBeVisible()
  expect(panel.queryByText(/个节点命中/)).not.toBeInTheDocument()
  expect(panel.getByRole('button', { name: '下一页' })).toBeDisabled()

  await userEvent.click(panel.getByRole('button', { name: '上一页' }))
  await panel.findByText(item.runId)
  expect(Object.fromEntries(urlForRequest(3).searchParams)).toEqual({ limit: '20', query: literal })
  await userEvent.click(panel.getByRole('button', { name: '下一页' }))
  await panel.findByText(second.runId)
  await userEvent.type(search, '-draft')
  await userEvent.click(panel.getByRole('button', { name: '刷新' }))
  await panel.findByText(item.runId)
  expect(Object.fromEntries(urlForRequest(5).searchParams)).toEqual({ limit: '20', query: literal })
  expect(panel.getByRole('button', { name: '上一页' })).toBeDisabled()
  expect(mocks.history).not.toHaveBeenCalled()
  expect(mocks.metrics).not.toHaveBeenCalled()
})

it('distinguishes an empty scan from no search matches and shows the threshold supplied by the server', async () => {
  request.mockImplementation(async () => Response.json({ ...snapshot, thresholdSeconds: 1830, items: [] }))
  mount()
  const panel = await openAbnormalRuns()
  expect(await panel.findByText('暂无异常流程')).toBeVisible()
  expect(panel.getByText('1830 秒')).toBeVisible()
  await userEvent.type(panel.getByRole('searchbox'), 'missing{Enter}')
  expect(await panel.findByText('没有匹配的异常流程')).toBeVisible()
  await userEvent.click(panel.getByRole('button', { name: '清空搜索' }))
  expect(await panel.findByText('暂无异常流程')).toBeVisible()
  expect(urlForRequest(2).searchParams.has('query')).toBe(false)

  request.mockResolvedValueOnce(Response.json({}, { status: 503 }))
  await userEvent.click(panel.getByRole('button', { name: '刷新' }))
  expect(await panel.findByRole('alert')).toHaveTextContent('异常流程扫描暂不可用')
  expect(panel.getByText('1830 秒')).toBeVisible()
})

it.each([
  [401, '登录身份未确认（401）'],
  [403, '无权查看异常流程（403）'],
  [503, '异常流程扫描暂不可用（503）'],
  [500, '异常流程加载失败'],
] as const)('shows a distinct read error for %s without automatic retries or run-list fallback', async (status, message) => {
  request.mockResolvedValueOnce(Response.json({ error: 'raw upstream error' }, { status }))
  mount()
  const panel = await openAbnormalRuns()
  expect(await panel.findByRole('alert')).toHaveTextContent(message)
  expect(panel.queryByText('raw upstream error')).not.toBeInTheDocument()
  expect(panel.queryByRole('table')).not.toBeInTheDocument()
  expect(screen.queryByText('ordinary-run')).not.toBeInTheDocument()
  act(() => { focusManager.setFocused(false); focusManager.setFocused(true) })
  const refresh = panel.getByRole('button', { name: '刷新' })
  if (status === 401 || status === 403) {
    expect(refresh).toBeDisabled()
    await userEvent.click(refresh)
    expect(request).toHaveBeenCalledTimes(1)
  } else {
    expect(request).toHaveBeenCalledTimes(1)
    request.mockResolvedValueOnce(Response.json(snapshot))
    await userEvent.click(refresh)
    expect(await panel.findByText(item.runId)).toBeVisible()
    expect(request).toHaveBeenCalledTimes(2)
  }
})

it('cancels a pending scan when leaving the subtab and resets the view when changing workflows', async () => {
  request.mockImplementationOnce((_, init) => new Promise<Response>((_resolve, reject) => {
    init?.signal?.addEventListener('abort', () => reject(init.signal?.reason), { once: true })
  }))
  request.mockResolvedValueOnce(Response.json(snapshot))
  const { selectWorkflow } = mount()
  await openAbnormalRuns()
  const signal = request.mock.calls[0][1]?.signal
  expect(signal?.aborted).toBe(false)
  await userEvent.click(screen.getByRole('button', { name: '运行列表' }))
  expect(signal?.aborted).toBe(true)
  expect(request).toHaveBeenCalledTimes(1)
  expect(screen.getByText('ordinary-run')).toBeVisible()

  const panel = await openAbnormalRuns()
  await panel.findByText(item.runId)
  selectWorkflow('another-workflow')
  expect(screen.queryByRole('region', { name: '异常流程排查' })).not.toBeInTheDocument()
  expect(request).toHaveBeenCalledTimes(2)
  request.mockResolvedValueOnce(Response.json({ ...snapshot, items: [] }))
  await openAbnormalRuns()
  expect(await screen.findByText('暂无异常流程')).toBeVisible()
  expect(urlForRequest(2).pathname).toBe('/api/workflows/another-workflow/abnormal-runs')
})

it('enforces the 120 UTF-16 code unit search limit before sending the query', async () => {
  request.mockImplementation(async () => Response.json({ ...snapshot, items: [] }))
  mount()
  const panel = await openAbnormalRuns()
  await panel.findByText('暂无异常流程')
  const search = panel.getByRole('searchbox')
  const maxQuery = `${'节'.repeat(118)}💡`
  expect(search).toHaveAttribute('maxlength', '120')
  await userEvent.type(search, `${maxQuery}超{Enter}`)
  expect(search).toHaveValue(maxQuery)
  expect(await panel.findByText('没有匹配的异常流程')).toBeVisible()
  expect(urlForRequest(1).searchParams.get('query')).toBe(maxQuery)
})

it('rechecks permission after a 403 on re-entry without showing cached first-page evidence', async () => {
  let complete!: (value: Response) => void
  request.mockResolvedValueOnce(Response.json({ ...snapshot, nextCursor: 'second-page' }))
  request.mockResolvedValueOnce(Response.json({}, { status: 403 }))
  request.mockImplementationOnce(() => new Promise(resolve => { complete = resolve }))
  mount()
  const panel = await openAbnormalRuns()
  await userEvent.click(await panel.findByRole('button', { name: '下一页' }))
  expect(await panel.findByRole('alert')).toHaveTextContent('无权查看异常流程（403）')
  await userEvent.click(screen.getByRole('button', { name: '运行列表' }))
  expect(screen.queryByRole('region', { name: '异常流程排查' })).not.toBeInTheDocument()
  expect(request).toHaveBeenCalledTimes(2)

  act(() => onlineManager.setOnline(false))
  const reopened = await openAbnormalRuns()
  expect(reopened.getByRole('status')).toHaveTextContent('等待网络恢复')
  expect(reopened.queryByRole('table')).not.toBeInTheDocument()
  expect(reopened.getByText(/扫描时间/).querySelector('time')).toBeNull()
  expect(request).toHaveBeenCalledTimes(2)

  act(() => onlineManager.setOnline(true))
  await waitFor(() => expect(reopened.getByRole('status')).toHaveTextContent('正在扫描异常流程'))
  expect(reopened.queryByText(item.runId)).not.toBeInTheDocument()
  expect(reopened.getByText(/扫描时间/).querySelector('time')).toBeNull()
  expect(request).toHaveBeenCalledTimes(3)
  expect(urlForRequest(2).searchParams.has('cursor')).toBe(false)
  complete(Response.json({}, { status: 403 }))
  expect(await reopened.findByRole('alert')).toHaveTextContent('无权查看异常流程（403）')
  expect(reopened.queryByRole('table')).not.toBeInTheDocument()
  expect(reopened.getByText(/扫描时间/).querySelector('time')).toBeNull()
  expect(request).toHaveBeenCalledTimes(3)

  await userEvent.click(screen.getByRole('button', { name: '运行列表' }))
  request.mockResolvedValueOnce(Response.json({ ...snapshot, items: [{ ...item, runId: 'newly-authorized-run' }] }))
  const restored = await openAbnormalRuns()
  expect(await restored.findByText('newly-authorized-run')).toBeVisible()
  expect(restored.queryByText(item.runId)).not.toBeInTheDocument()
  expect(request).toHaveBeenCalledTimes(4)
})
