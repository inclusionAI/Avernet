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
const flowRun: Extract<AbnormalRunItem, { kind: 'flow-no-running-node' }> = {
  kind: 'flow-no-running-node', runId: 'idle/run', workflowVersion: -1, engine: null,
  flow: {
    startedAt: snapshot.observedAt - 43534, elapsedSeconds: 43534, runningNodeCount: 0, hasNodeHistory: true,
    lastFinishedNode: { id: 'report_01', title: '产出分析报告', attempt: 4, completedAt: snapshot.observedAt - 120 },
  },
}
const defaultParams = { limit: '20', kind: 'all', flowThresholdSeconds: '21600' }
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
  expect(tabs.map((tab) => tab.textContent)).toEqual(['运行列表', '节点分析', '异常流程', '上下文压缩'])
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
  expect(Object.fromEntries(urlForRequest(0).searchParams)).toEqual(defaultParams)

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

it('renders flow start and elapsed time separately from recent node evidence and distinguishes missing history', async () => {
  const noHistory = { ...flowRun, runId: 'no-history', flow: { ...flowRun.flow, hasNodeHistory: false, lastFinishedNode: null } }
  const noValidCompletion = { ...flowRun, runId: 'no-completion', flow: { ...flowRun.flow, lastFinishedNode: null } }
  request.mockResolvedValueOnce(Response.json({
    ...snapshot, flowThresholdSeconds: 21600,
    items: [{ ...item, kind: 'node-long-running' }, flowRun, noHistory, noValidCompletion],
  }))
  mount()
  const panel = await openAbnormalRuns()
  const table = within(await panel.findByRole('table'))
  const row = (runId: string) => within(table.getByRole('row', { name: new RegExp(runId) }))
  const flow = row(flowRun.runId)
  expect(flow.getByRole('link', { name: flowRun.runId })).toHaveAttribute('href', '/runs/idle%2Frun?from=workspace')
  for (const text of ['运行中', '无运行节点', '0 个节点在运行', '最近结束的节点', '产出分析报告', 'report_01', '流程耗时', '12 小时 5 分 34 秒', '未绑定发布版本']) {
    expect(flow.getByText(text)).toBeVisible()
  }
  expect(flow.getByText(/第 4 次/).querySelector('time')).toHaveAttribute('datetime', new Date(flowRun.flow.lastFinishedNode!.completedAt * 1000).toISOString())
  expect(flow.getByText('流程开始').parentElement?.querySelector('time')).toHaveAttribute('datetime', new Date(flowRun.flow.startedAt * 1000).toISOString())
  expect(row(item.runId).getByText('节点耗时')).toBeVisible()
  expect(row(item.runId).getByText('共 3 个节点命中')).toBeVisible()
  expect(row(noHistory.runId).getByText('尚无节点执行记录')).toBeVisible()
  expect(row(noValidCompletion.runId).getByText('有节点执行记录，但没有有效的节点结束记录')).toBeVisible()
})

it('selects flow threshold presets and validates and applies custom half-hour input without sending drafts', async () => {
  request.mockImplementation(async () => Response.json({ ...snapshot, items: [] }))
  mount()
  const user = userEvent.setup()
  const panel = await openAbnormalRuns()
  await panel.findByText('暂无异常流程')
  const group = within(panel.getByRole('group', { name: '异常类型' }))
  expect(group.getByRole('button', { name: '全部异常' })).toHaveAttribute('aria-pressed', 'true')
  const select = panel.getByRole('combobox', { name: '流程运行阈值' })
  expect(select).toHaveValue('6')
  expect(within(select).getAllByRole('option').map(option => option.textContent)).toEqual(['1 小时', '3 小时', '6 小时', '12 小时', '24 小时', '自定义'])
  for (const [index, hours] of [1, 3, 12, 24, 6].entries()) {
    await user.selectOptions(select, String(hours))
    await panel.findByText('暂无异常流程')
    expect(Object.fromEntries(urlForRequest(index + 1).searchParams)).toEqual({ ...defaultParams, flowThresholdSeconds: String(hours * 3600) })
  }

  await user.selectOptions(select, 'custom')
  const custom = panel.getByRole('spinbutton', { name: '自定义小时数' })
  expect(custom).toHaveAttribute('min', '0.5')
  expect(custom).toHaveAttribute('max', '168')
  expect(custom).toHaveAttribute('step', '0.5')
  expect(custom).toHaveValue(6)
  const apply = panel.getByRole('button', { name: '应用' })
  for (const value of ['', '0', '168.5', '1.25']) {
    await user.clear(custom)
    if (value) await user.type(custom, value)
    await user.click(apply)
    expect(panel.getByRole('alert')).toHaveTextContent('请输入 0.5–168 小时，步长 0.5 小时。')
    expect(custom).toHaveAttribute('aria-invalid', 'true')
    expect(custom).toHaveAccessibleDescription('请输入 0.5–168 小时，步长 0.5 小时。')
    expect(custom).toHaveFocus()
    expect(request).toHaveBeenCalledTimes(6)
  }
  await user.clear(custom)
  await user.type(custom, '0.5')
  expect(request).toHaveBeenCalledTimes(6)
  await user.keyboard('{Enter}')
  await panel.findByText('暂无异常流程')
  expect(urlForRequest(6).searchParams.get('flowThresholdSeconds')).toBe('1800')
  expect(panel.queryByRole('alert')).not.toBeInTheDocument()
  await user.clear(custom)
  await user.type(custom, '168')
  await user.click(apply)
  await panel.findByText('暂无异常流程')
  expect(urlForRequest(7).searchParams.get('flowThresholdSeconds')).toBe('604800')
})

it('starts at page one on threshold, kind, and submitted search changes, without showing cached evidence across scans', async () => {
  const nextCursor = 'previous-filter-cursor'
  const paged = (runId: string, next: string | null = nextCursor) => Response.json({ ...snapshot, items: [{ ...item, runId }], nextCursor: next })
  let complete!: (value: Response) => void
  request.mockResolvedValueOnce(paged('default-first'))
    .mockResolvedValueOnce(paged('default-second', null))
    .mockResolvedValueOnce(paged('threshold-first'))
    .mockResolvedValueOnce(paged('threshold-second', null))
    .mockResolvedValueOnce(Response.json({ ...snapshot, items: [flowRun], nextCursor }))
    .mockResolvedValueOnce(Response.json({ ...snapshot, items: [{ ...flowRun, runId: 'flow-second' }], nextCursor: null }))
    .mockResolvedValueOnce(Response.json({ ...snapshot, items: [{ ...flowRun, runId: 'matching-flow' }], nextCursor }))
    .mockResolvedValueOnce(paged('node-search-first'))
    .mockResolvedValueOnce(paged('node-first'))
    .mockImplementationOnce(() => new Promise(resolve => { complete = resolve }))

  mount()
  const user = userEvent.setup()
  const panel = await openAbnormalRuns()
  const kind = within(panel.getByRole('group', { name: '异常类型' }))
  const next = () => user.click(panel.getByRole('button', { name: '下一页' }))
  const threshold = panel.getByRole('combobox', { name: '流程运行阈值' })

  await panel.findByText('default-first')
  await next()
  await panel.findByText('default-second')
  expect(urlForRequest(1).searchParams.get('cursor')).toBe(nextCursor)
  await user.selectOptions(threshold, '3')
  await panel.findByText('threshold-first')
  expect(Object.fromEntries(urlForRequest(2).searchParams)).toEqual({ ...defaultParams, flowThresholdSeconds: '10800' })
  expect(panel.getByRole('button', { name: '上一页' })).toBeDisabled()
  await next()
  await panel.findByText('threshold-second')
  expect(urlForRequest(3).searchParams.get('flowThresholdSeconds')).toBe('10800')
  expect(urlForRequest(3).searchParams.get('cursor')).toBe(nextCursor)

  const flowKind = kind.getByRole('button', { name: '流程运行过久（无运行节点）' })
  flowKind.focus()
  await user.keyboard('{Enter}')
  await panel.findByText(flowRun.runId)
  const flowParams = { ...defaultParams, kind: 'flow-no-running-node', flowThresholdSeconds: '10800' }
  expect(Object.fromEntries(urlForRequest(4).searchParams)).toEqual(flowParams)
  expect(panel.getByRole('columnheader', { name: '流程已运行' })).toBeVisible()
  expect(panel.getByRole('searchbox')).toHaveAttribute('placeholder', '搜索 Run ID / 最近结束的节点名称或 ID')
  await next()
  await panel.findByText('flow-second')
  await user.type(panel.getByRole('searchbox'), '  flow  {Enter}')
  await panel.findByText('matching-flow')
  expect(Object.fromEntries(urlForRequest(6).searchParams)).toEqual({ ...flowParams, query: 'flow' })

  await user.click(kind.getByRole('button', { name: '节点运行过久' }))
  await panel.findByText('node-search-first')
  expect(Object.fromEntries(urlForRequest(7).searchParams)).toEqual({ limit: '20', query: 'flow' })
  expect(panel.queryByRole('combobox', { name: '流程运行阈值' })).not.toBeInTheDocument()
  expect(panel.getByRole('columnheader', { name: '节点已运行' })).toBeVisible()
  await user.click(panel.getByRole('button', { name: '清空搜索' }))
  await panel.findByText('node-first')

  await user.click(kind.getByRole('button', { name: '全部异常' }))
  expect(panel.getByRole('combobox', { name: '流程运行阈值' })).toHaveValue('3')
  expect(panel.getByRole('status')).toHaveTextContent('正在扫描异常流程')
  expect(panel.queryByRole('table')).not.toBeInTheDocument()
  expect(Object.fromEntries(urlForRequest(9).searchParams)).toEqual({ ...defaultParams, flowThresholdSeconds: '10800' })
  complete(Response.json({}, { status: 403 }))
  expect(await panel.findByRole('alert')).toHaveTextContent('无权查看异常流程（403）')
  expect(panel.queryByText('threshold-first')).not.toBeInTheDocument()
})

it('hints that older replicas may reject flow filters and allows a manual switch to the legacy node scan', async () => {
  const nextCursor = 'legacy-node-cursor'
  request.mockImplementation(async (input) => {
    const params = new URL(input, window.location.origin).searchParams
    if (params.has('kind') || params.has('flowThresholdSeconds')) {
      return Response.json({ error: 'Invalid abnormal runs query' }, { status: 400 })
    }
    return Response.json(params.has('cursor')
      ? { ...snapshot, items: [{ ...item, runId: 'legacy-second' }] }
      : { ...snapshot, nextCursor })
  })
  mount()
  const user = userEvent.setup()
  const panel = await openAbnormalRuns()
  const group = within(panel.getByRole('group', { name: '异常类型' }))
  const nodeTab = group.getByRole('button', { name: '节点运行过久' })
  const allTab = group.getByRole('button', { name: '全部异常' })
  const flowTab = group.getByRole('button', { name: '流程运行过久（无运行节点）' })

  expect(await panel.findByRole('alert')).toHaveTextContent('当前服务端可能尚不支持此筛选。可切换到「节点运行过久」继续排查')
  expect(allTab).toHaveAttribute('aria-pressed', 'true')
  expect(panel.queryByRole('table')).not.toBeInTheDocument()
  expect(request).toHaveBeenCalledTimes(1)

  await user.click(flowTab)
  expect(await panel.findByRole('alert')).toHaveTextContent('当前服务端可能尚不支持此筛选')
  expect(flowTab).toHaveAttribute('aria-pressed', 'true')
  expect(Object.fromEntries(urlForRequest(1).searchParams)).toEqual({ ...defaultParams, kind: 'flow-no-running-node' })
  expect(request).toHaveBeenCalledTimes(2)
  await user.click(nodeTab)
  expect(await panel.findByRole('link', { name: item.runId })).toBeVisible()
  expect(nodeTab).toHaveAttribute('aria-pressed', 'true')
  expect(panel.queryByRole('alert')).not.toBeInTheDocument()
  expect(Object.fromEntries(urlForRequest(2).searchParams)).toEqual({ limit: '20' })

  await user.click(panel.getByRole('button', { name: '下一页' }))
  expect(await panel.findByRole('link', { name: 'legacy-second' })).toBeVisible()
  expect(Object.fromEntries(urlForRequest(3).searchParams)).toEqual({ limit: '20', cursor: nextCursor })
  expect(request).toHaveBeenCalledTimes(4)
})

it('retains generic 400 handling for a stale flow-enabled cursor and refreshes without it', async () => {
  request.mockResolvedValueOnce(Response.json({ ...snapshot, nextCursor: 'stale-cursor' }))
    .mockResolvedValueOnce(Response.json({ error: 'Invalid abnormal runs cursor' }, { status: 400 }))
    .mockResolvedValueOnce(Response.json(snapshot))
  mount()
  const panel = await openAbnormalRuns()
  await userEvent.click(await panel.findByRole('button', { name: '下一页' }))
  const alert = await panel.findByRole('alert')
  expect(alert).toHaveTextContent('异常流程加载失败')
  expect(alert).toHaveTextContent('请点击刷新，从第一页重新扫描。')
  expect(alert).not.toHaveTextContent('当前服务端可能尚不支持此筛选')
  expect(Object.fromEntries(urlForRequest(1).searchParams)).toEqual({ ...defaultParams, cursor: 'stale-cursor' })
  expect(request).toHaveBeenCalledTimes(2)

  await userEvent.click(panel.getByRole('button', { name: '刷新' }))
  expect(await panel.findByRole('link', { name: item.runId })).toBeVisible()
  expect(Object.fromEntries(urlForRequest(2).searchParams)).toEqual(defaultParams)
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
  expect(Object.fromEntries(urlForRequest(1).searchParams)).toEqual({ ...defaultParams, query: literal })
  await userEvent.click(panel.getByRole('button', { name: '下一页' }))
  await panel.findByText(second.runId)
  expect(Object.fromEntries(urlForRequest(2).searchParams)).toEqual({ ...defaultParams, query: literal, cursor: nextCursor })
  expect(panel.getByText('第 2 页')).toBeVisible()
  expect(panel.queryByText(/个节点命中/)).not.toBeInTheDocument()
  expect(panel.getByRole('button', { name: '下一页' })).toBeDisabled()

  await userEvent.click(panel.getByRole('button', { name: '上一页' }))
  await panel.findByText(item.runId)
  expect(Object.fromEntries(urlForRequest(3).searchParams)).toEqual({ ...defaultParams, query: literal })
  await userEvent.click(panel.getByRole('button', { name: '下一页' }))
  await panel.findByText(second.runId)
  await userEvent.type(search, '-draft')
  await userEvent.click(panel.getByRole('button', { name: '刷新' }))
  await panel.findByText(item.runId)
  expect(Object.fromEntries(urlForRequest(5).searchParams)).toEqual({ ...defaultParams, query: literal })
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

  await userEvent.click(panel.getByRole('button', { name: '流程运行过久（无运行节点）' }))
  await panel.findByText('暂无异常流程')
  await userEvent.type(panel.getByRole('searchbox'), '报告{Enter}')
  expect(await panel.findByText('没有匹配的异常流程')).toBeVisible()
  expect(panel.getByText('请检查 Run ID 或最近结束的节点名称、节点 ID，也可清空搜索。')).toBeVisible()
  expect(Object.fromEntries(urlForRequest(5).searchParams)).toEqual({ ...defaultParams, kind: 'flow-no-running-node', query: '报告' })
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
    expect(panel.getByRole('combobox', { name: '流程运行阈值' })).toBeDisabled()
    expect(panel.getByRole('searchbox')).toBeDisabled()
    for (const button of within(panel.getByRole('group', { name: '异常类型' })).getAllByRole('button')) {
      expect(button).toBeDisabled()
      await userEvent.click(button)
    }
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
