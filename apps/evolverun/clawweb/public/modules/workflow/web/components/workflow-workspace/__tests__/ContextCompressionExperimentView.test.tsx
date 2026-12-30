import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import ContextCompressionExperimentView from '../ContextCompressionExperimentView'

const apiPath = '/api/bench/compression/runs'
const run = {
  bench_run_id: 'bench-1', experiment_name: '摘要算法回归实验', status: 'completed',
  suite: 'tracecomp-offline-v1', scene: '预发评测池', dataset_name: 'tool-outputs', dataset_version: '2026-12',
  model: 'benchmark-model', case_count: 12, algorithm_count: 2,
}
const caseA = {
  case_id: 'case-a', bench_run_id: 'bench-1', case_index: 1, status: 'succeeded',
  algorithm_id: 'summary', algorithm_version: 'v1', split_name: 'test',
  input_tokens: 1000, output_tokens: 400, saved_tokens: 600, compression_ratio: '0.4', duration_ms: 80,
  task_success: 1, next_action_fidelity: '0.92', tool_argument_accuracy: '0.75', schema_validity: 1,
  recovery_success: 1, unsafe_replay: 0, restore_latency_ms: 12,
}
const metricA = {
  metric_id: 'metric-a', bench_run_id: 'bench-1', case_id: 'case-a', algorithm_id: 'summary',
  metric_name: 'task_success', metric_level: 'case', metric_value: 1, metric_unit: 'ratio',
  aggregation: 'raw', split_name: 'test', sample_count: 1,
}
const metricB = {
  metric_id: 'metric-b', bench_run_id: 'bench-1', algorithm_id: 'summary',
  metric_name: 'task_success', metric_level: 'algorithm', metric_value: '0.625', metric_unit: 'ratio',
  aggregation: 'mean', split_name: 'test', sample_count: 8, ci_lower: '0.4', ci_upper: '0.82', dimension_key: 'tools',
}
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })

function setupFetch(resolve: (url: URL, init?: RequestInit) => Response | Promise<Response>) {
  const request = vi.fn(async (input: string | URL, init?: RequestInit) => resolve(new URL(input, window.location.origin), init))
  vi.stubGlobal('fetch', request)
  return request
}

function LocationProbe() {
  const { search } = useLocation()
  return <output aria-label="location">{search}</output>
}

function renderView(search = '?tab=compression-experiment') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[`/workflows/workspace${search}`]}>
        <ContextCompressionExperimentView />
        <LocationProbe />
      </MemoryRouter>
    </QueryClientProvider>,
  )
  return client
}

const pager = (name: string) => within(screen.getByRole('navigation', { name: `${name}分页` }))
const tab = (name: string) => screen.getByRole('tab', { name })

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('ContextCompressionExperimentView', () => {
  it('integrates results, all metric columns, and every detail tab without fabricating progress', async () => {
    setupFetch((url) => url.pathname === apiPath ? json({ runs: [run], hasMore: false }) : json({
      run,
      cases: [caseA, {
        ...caseA, case_id: 'case-missing', input_tokens: null, output_tokens: null, saved_tokens: null,
        duration_ms: 0, task_success: null, next_action_fidelity: null, unsafe_replay: 0,
      }, {
        ...caseA, case_id: 'case-train', split_name: 'train', input_tokens: 200, output_tokens: 80,
        saved_tokens: null, task_success: 0,
      }, {
        ...caseA, case_id: 'case-v2', algorithm_version: 'v2', input_tokens: 0, output_tokens: 40,
      }],
      metrics: [metricA, metricB],
    }))
    renderView('?workflowId=legacy-workflow&tab=compression-experiment')

    const summary = await screen.findByRole('region', { name: '上下文压缩实验运行详情' })
    expect(summary).toHaveTextContent(/已完成.*执行位置 预发评测池/)
    expect(summary).toHaveTextContent('tracecomp-offline-v1')
    expect(summary).toHaveTextContent('离线合成数据执行，不调用真实模型，不运行真实工作流')
    expect(screen.queryByText(/进度/)).not.toBeInTheDocument()

    await screen.findByRole('tablist', { name: '运行详情视图' })
    fireEvent.click(screen.getByRole('button', { name: '全部指标' }))
    const allMetrics = screen.getByRole('region', { name: '算法对比' })
    const row = within(allMetrics).getAllByRole('row')[1]
    expect(within(row).getByRole('rowheader', { name: 'summary' })).toBeInTheDocument()
    expect(within(row).getAllByRole('cell').map(cell => cell.textContent).slice(3, -1)).toEqual([
      '60.0% (n=1)', '1 (n=1)', '40 ms (n=2)', '1,000 (n=1)', '400 (n=1)', '600 (n=1)',
      '40.0% (n=1)', '—', '—', '—', '—', '0.92 (n=1)', '0.75 (n=2)',
      '1 (n=2)', '1 (n=2)', '0 (n=2)', '12 ms (n=2)',
    ])

    fireEvent.click(tab('Case 明细'))
    const selectedCase = await screen.findByRole('region', { name: '选中 case 详情' })
    for (const label of ['Token 缩减率', '任务成功', '耗时', '输入 token', '输出 token', '节省 token', 'Token 保留率', '下一步动作保真度', '工具参数准确度', 'Schema 有效性', '恢复成功', '不安全重放', '恢复耗时']) {
      expect(within(selectedCase).getByText(label)).toBeInTheDocument()
    }
    expect(selectedCase).toHaveTextContent('60.0%')
    expect(selectedCase).toHaveTextContent('1,000')
    expect(selectedCase).toHaveTextContent('400')
    expect(selectedCase).toHaveTextContent('600')
    expect(selectedCase).toHaveTextContent('12 ms')
    const cases = screen.getByRole('table', { name: '实验 case 明细列表' })
    const caseRow = within(cases).getByRole('row', { name: /^case-a / })
    expect(within(caseRow).getAllByRole('cell')[7]).toHaveTextContent(/^—$/)

    fireEvent.click(tab('指标记录'))
    const metrics = await screen.findByRole('region', { name: '实验指标记录' })
    const caseMetric = within(within(metrics).getByRole('row', { name: /^task_success case/ }))
    expect(caseMetric.getAllByRole('cell', { name: '1' })).toHaveLength(2)
    expect(caseMetric.getByRole('cell', { name: 'raw' })).toBeInTheDocument()
    const algorithmMetric = within(within(metrics).getByRole('row', { name: /^task_success algorithm/ }))
    for (const value of ['0.625', 'ratio', 'mean', 'summary', 'test', 'tools', '8', '[0.4, 0.82]']) {
      expect(algorithmMetric.getByRole('cell', { name: value })).toBeInTheDocument()
    }

    const list = screen.getByRole('region', { name: '上下文压缩实验运行列表' })
    expect(list).toHaveTextContent('tool-outputs')
    expect(list).toHaveTextContent('2026-12')
    expect(list).toHaveTextContent('benchmark-model')
    expect(screen.getByRole('complementary', { name: '上下文压缩实验发起' })).toHaveTextContent('发起实验')
  })

  it('pages runs, cases, and metrics through their real endpoints with independent offsets', async () => {
    const nextRun = { ...run, bench_run_id: 'bench-2', experiment_name: '第二页实验' }
    const request = setupFetch((url) => {
      const offset = url.searchParams.get('offset')
      switch (url.pathname) {
        case apiPath: return offset === '200' ? json({ runs: [nextRun], hasMore: false }) : json({ runs: [run], hasMore: true })
        case `${apiPath}/bench-1`: return json({ run, cases: [caseA, {}], metrics: [metricA], casesHasMore: true, metricsHasMore: true })
        case `${apiPath}/bench-1/cases`: return json({ cases: [{ ...caseA, case_id: 'case-page-two' }], hasMore: false })
        case `${apiPath}/bench-1/metrics`: return json({ metrics: [{ ...metricB, metric_name: 'metric_page_two' }], hasMore: false })
        case `${apiPath}/bench-2`: return json({ run: nextRun, cases: [], metrics: [] })
        default: throw new Error(`Unexpected URL ${url}`)
      }
    })
    renderView()
    await screen.findByRole('tablist', { name: '运行详情视图' })
    fireEvent.click(tab('Case 明细'))
    await screen.findByText(/Case 明细仅显示当前页/)

    fireEvent.click(pager('Case').getByRole('button', { name: '下一页' }))
    expect(await screen.findAllByText('case-page-two')).toHaveLength(2)
    expect(pager('Case').getByRole('button', { name: '下一页' })).toBeDisabled()
    expect(request).toHaveBeenCalledWith(`${apiPath}/bench-1/cases?offset=2&limit=2`, { credentials: 'include' })
    fireEvent.click(screen.getByRole('button', { name: '查看 case' }))
    expect(screen.getByLabelText('location')).toHaveTextContent('benchCaseId=case-page-two')

    fireEvent.click(tab('指标记录'))
    await screen.findByText(/指标记录仅显示当前页/)
    fireEvent.click(pager('指标').getByRole('button', { name: '下一页' }))
    expect(await screen.findByText('metric_page_two')).toBeInTheDocument()
    expect(request).toHaveBeenCalledWith(`${apiPath}/bench-1/metrics?offset=1&limit=1`, { credentials: 'include' })
    expect(screen.getByLabelText('location')).toHaveTextContent('benchCaseOffset=2')
    expect(screen.getByLabelText('location')).toHaveTextContent('benchMetricOffset=1')
    fireEvent.click(tab('Case 明细'))
    fireEvent.click(pager('Case').getByRole('button', { name: '上一页' }))
    expect(await screen.findAllByText('case-a')).toHaveLength(2)

    fireEvent.click(pager('运行列表').getByRole('button', { name: '下一页' }))
    expect(await screen.findByRole('heading', { name: '第二页实验' })).toBeInTheDocument()
    expect(screen.getByLabelText('location')).toHaveTextContent('benchRunOffset=200')
    expect(screen.getByLabelText('location')).not.toHaveTextContent(/bench(Case|Metric)/)
    expect(pager('运行列表').getByRole('button', { name: '下一页' })).toBeDisabled()

    fireEvent.click(screen.getByRole('button', { name: '近 30 天' }))
    expect(await screen.findByRole('heading', { name: '摘要算法回归实验' })).toBeInTheDocument()
    expect(screen.getByLabelText('location').textContent).toBe('?tab=compression-experiment&benchDays=30')
  })

  it('keeps metric rows readable when a case page fails and lets the user return', async () => {
    setupFetch((url) => url.pathname === apiPath ? json({ runs: [run] })
      : url.pathname.endsWith('/cases') ? json({}, 500)
        : json({ run, cases: [caseA], metrics: [metricA], casesHasMore: true }))
    renderView()
    await screen.findByRole('region', { name: '算法对比' })
    fireEvent.click(tab('Case 明细'))
    await screen.findByRole('navigation', { name: 'Case分页' })
    fireEvent.click(pager('Case').getByRole('button', { name: '下一页' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/Case\s*分页加载失败/)
    fireEvent.click(pager('Case').getByRole('button', { name: '上一页' }))
    expect(await screen.findByRole('region', { name: '实验 case 明细' })).toBeInTheDocument()

    fireEvent.click(tab('指标记录'))
    expect(await screen.findByRole('region', { name: '实验指标记录' })).toHaveTextContent('task_success')
  })

  it.each(['cases', 'metrics'])('shows a partial page only for %s when the other detail flag is false', async (part) => {
    setupFetch((url) => url.pathname === apiPath ? json({ runs: [run], hasMore: false }) : json({
      run, cases: [caseA], metrics: [metricA], casesHasMore: part === 'cases', metricsHasMore: part === 'metrics',
    }))
    renderView()
    await screen.findByRole('tablist', { name: '运行详情视图' })
    if (part === 'cases') {
      expect(screen.getByRole('tab', { name: '算法对比' })).toHaveAttribute('aria-selected', 'true')
      expect(screen.getByRole('navigation', { name: 'Case分页' })).toBeInTheDocument()
    } else {
      fireEvent.click(screen.getByRole('tab', { name: '指标记录' }))
      expect(screen.getByRole('navigation', { name: '指标分页' })).toBeInTheDocument()
    }
  })

  it.each([
    { status: 500, title: '实验运行详情加载失败' },
    { status: 404, title: '实验运行详情暂不可用' },
    { status: 503, title: '实验运行详情暂不可用' },
    { status: 200, title: '实验运行详情加载失败' },
  ])('does not represent a failed or malformed detail (HTTP $status) as empty', async ({ status, title }) => {
    setupFetch((url) => url.pathname === apiPath ? json({ runs: [run] }) : json({}, status))
    renderView()
    expect(await screen.findByText(title)).toBeInTheDocument()
    expect(screen.getByRole('region', { name: '上下文压缩实验运行列表' })).toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: /Case|指标/ })).not.toBeInTheDocument()
  })

  it('loads an explicit detail deep link even when it is outside the current list, and shows valid empty detail', async () => {
    const request = setupFetch((url) => url.pathname === apiPath ? json({ runs: [] }) : json({ run, cases: [], metrics: [] }))
    renderView('?tab=compression-experiment&benchRunId=bench-1')
    await screen.findByText('暂无上下文压缩实验运行')
    expect(screen.getByRole('complementary', { name: '上下文压缩实验发起' })).toHaveTextContent('还没有实验')
    fireEvent.click(tab('Case 明细'))
    expect(await screen.findByText('暂无 case 明细')).toBeInTheDocument()
    fireEvent.click(tab('指标记录'))
    expect(await screen.findByText('暂无指标记录')).toBeInTheDocument()
    expect(request).toHaveBeenCalledWith(`${apiPath}/bench-1`, { credentials: 'include' })
  })

  it('makes the empty-state launch prominent and moves the list upper bound to the newly created run', async () => {
    let firstList = true
    const newRun = { ...run, bench_run_id: 'bench-new', experiment_name: '新实验', status: 'pending' }
    const request = setupFetch((url, init) => {
      if (url.pathname === '/api/bench/compression/executor') return json({ available: true, executor: '预发评测池' })
      if (url.pathname === apiPath && init?.method === 'POST') return json({ runId: 'bench-new', status: 'pending' }, 202)
      if (url.pathname === apiPath) {
        const first = firstList
        firstList = false
        return first ? json({ runs: [], hasMore: false }) : json({ runs: [newRun], hasMore: false })
      }
      return json({ run: newRun, cases: [], metrics: [] })
    })
    let nowMs = 1_800_000_000_000
    vi.spyOn(Date, 'now').mockImplementation(() => nowMs)
    renderView()

    expect(await screen.findByText('暂无上下文压缩实验运行')).toBeInTheDocument()
    expect(screen.getByRole('complementary', { name: '上下文压缩实验发起' })).toHaveTextContent('发起实验')
    await act(async () => {
      fireEvent.click(screen.getAllByRole('button', { name: '发起实验' })[0])
    })
    const dialog = await screen.findByRole('dialog', { name: '发起实验' })
    expect(await within(dialog).findByText('预发评测池')).toBeInTheDocument()
    nowMs += 500_000

    const submit = within(dialog).getByRole('button', { name: '提交实验' })
    await act(async () => {
      fireEvent.click(submit)
    })
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())

    const listCalls = request.mock.calls
      .filter(([url, init]) => new URL(String(url), window.location.origin).pathname === apiPath && init?.method !== 'POST')
      .map(([url]) => new URL(String(url), window.location.origin))
    expect(listCalls.length).toBeGreaterThanOrEqual(2)
    expect(Number(listCalls.at(-1)!.searchParams.get('to'))).toBeGreaterThan(Number(listCalls[0].searchParams.get('to')))
    expect(screen.getByLabelText('location').textContent).toBe('?tab=compression-experiment&benchRunId=bench-new')
    const list = screen.getByRole('region', { name: '上下文压缩实验运行列表' })
    expect(list).toHaveTextContent('新实验')
    expect(list).toHaveTextContent('待运行')
    expect(list).toHaveTextContent('bench-new')
    expect(listCalls.map(url => url.searchParams.get('offset'))).toEqual(expect.arrayContaining(['0']))
    expect(listCalls.every(url => url.searchParams.get('offset') === '0')).toBe(true)
  })

  it('polls running lists and details every two seconds, then stops at a terminal status', async () => {
    const finishedRun = { ...run, status: 'completed' }
    let listCalls = 0
    let detailCalls = 0
    const request = setupFetch((url) => {
      if (url.pathname === apiPath) {
        listCalls += 1
        return json({ runs: [listCalls === 1 ? { ...run, status: 'running' } : finishedRun], hasMore: false })
      }
      detailCalls += 1
      return json({ run: detailCalls === 1 ? { ...run, status: 'running' } : finishedRun, cases: [], metrics: [] })
    })
    renderView()

    expect(await screen.findAllByText('运行中')).not.toHaveLength(0)
    await waitFor(() => expect(screen.getByRole('region', { name: '上下文压缩实验运行详情' })).toHaveTextContent('运行中'))
    await act(async () => {
      await new Promise(resolve => setTimeout(resolve, 2_100))
    })
    expect(await screen.findByRole('region', { name: '上下文压缩实验运行详情' })).toHaveTextContent('已完成')
    expect(request.mock.calls.filter(([url]) => new URL(String(url), window.location.origin).pathname === apiPath)).toHaveLength(2)
    expect(request.mock.calls.filter(([url]) => new URL(String(url), window.location.origin).pathname === `${apiPath}/bench-1`)).toHaveLength(2)

    const callsAfterTerminal = request.mock.calls.length
    await act(async () => {
      await new Promise(resolve => setTimeout(resolve, 2_100))
    })
    expect(request.mock.calls).toHaveLength(callsAfterTerminal)
    expect(screen.getByRole('region', { name: '上下文压缩实验运行详情' })).toHaveTextContent('已完成')
  })
})
