import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import ContextCompressionExperimentView from '../ContextCompressionExperimentView'

const apiPath = '/api/bench/compression/runs'
const run = {
  bench_run_id: 'bench-1', experiment_name: '摘要算法回归实验', status: 'completed',
  dataset_name: 'tool-outputs', dataset_version: '2026-12', model: 'benchmark-model', case_count: 12, algorithm_count: 2,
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

function setupFetch(resolve: (url: URL) => Response | Promise<Response>) {
  const request = vi.fn(async (input: string) => resolve(new URL(input, window.location.origin)))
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
}

const region = (name: string) => within(screen.getByRole('region', { name }))
const pager = (name: string) => within(screen.getByRole('navigation', { name: `${name}分页` }))

// Use the actual workflow hooks and server's row shape (not widened metric fixtures).
afterEach(() => vi.unstubAllGlobals())

describe('ContextCompressionExperimentView', () => {
  it('uses a cross-workflow list, and compares numeric case fields by algorithm version and split', async () => {
    const request = setupFetch((url) => url.pathname === apiPath ? json({ runs: [run], hasMore: false }) : json({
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

    await screen.findByRole('region', { name: '算法对比' })
    const listUrl = new URL(request.mock.calls[0][0], window.location.origin)
    expect(listUrl.pathname).toBe(apiPath)
    expect(listUrl.searchParams.has('workflowId')).toBe(false)
    const list = region('上下文压缩实验运行列表')
    expect(list.getByText('tool-outputs')).toBeInTheDocument()
    expect(list.getByText('2026-12')).toBeInTheDocument()
    expect(list.getByText('benchmark-model')).toBeInTheDocument()
    expect(list.queryByText('全局实验')).not.toBeInTheDocument()

    const comparison = region('算法对比')
    expect(comparison.getAllByRole('row')).toHaveLength(4)
    const testV1 = within(comparison.getByRole('row', { name: /^summary v1 test/ }))
    for (const value of ['1,000 (n=1)', '400 (n=1)', '600 (n=1)', '40.0% (n=1)', '60.0% (n=1)', '40 ms (n=2)', '0.92 (n=1)', '0.75 (n=2)', '0 (n=2)']) {
      expect(testV1.getByRole('cell', { name: value })).toBeInTheDocument()
    }
    expect(within(comparison.getByRole('row', { name: /^summary v1 train/ })).getByRole('cell', { name: '120 (n=1)' })).toBeInTheDocument()
    expect(within(comparison.getByRole('row', { name: /^summary v2 test/ })).getAllByRole('cell', { name: '—' })).toHaveLength(2)

    const metrics = region('实验指标记录')
    expect(metrics.getAllByRole('rowheader', { name: 'task_success' })).toHaveLength(2)
    const caseMetric = within(metrics.getByRole('row', { name: /^task_success case/ }))
    expect(caseMetric.getByRole('cell', { name: 'raw' })).toBeInTheDocument()
    const algorithmMetric = within(metrics.getByRole('row', { name: /^task_success algorithm/ }))
    for (const value of ['0.625', 'ratio', 'mean', 'test', 'tools', '8', '[0.4, 0.82]']) {
      expect(algorithmMetric.getByRole('cell', { name: value })).toBeInTheDocument()
    }
    expect(region('实验 case 明细').queryByText('task_success')).not.toBeInTheDocument()
    expect(screen.queryByRole('navigation', { name: /分页/ })).not.toBeInTheDocument()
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
    await screen.findByText(/Case 明细仅显示当前页/)
    expect(screen.getByText(/对比仅基于部分 case/)).toBeInTheDocument()
    expect(screen.getByText(/指标记录仅显示当前页/)).toBeInTheDocument()

    fireEvent.click(pager('Case').getByRole('button', { name: '下一页' }))
    await region('实验指标记录').findByText('task_success')
    expect(await screen.findAllByText('case-page-two')).toHaveLength(2)
    expect(pager('Case').getByRole('button', { name: '下一页' })).toBeDisabled()
    expect(request).toHaveBeenCalledWith(`${apiPath}/bench-1/cases?offset=2&limit=2`, { credentials: 'include' })
    fireEvent.click(region('实验 case 明细').getByRole('button', { name: '查看 case' }))
    expect(screen.getByLabelText('location')).toHaveTextContent('benchCaseId=case-page-two')

    fireEvent.click(pager('指标').getByRole('button', { name: '下一页' }))
    expect(await screen.findByText('metric_page_two')).toBeInTheDocument()
    expect(request).toHaveBeenCalledWith(`${apiPath}/bench-1/metrics?offset=1&limit=1`, { credentials: 'include' })
    expect(screen.getByLabelText('location')).toHaveTextContent('benchCaseOffset=2')
    expect(screen.getByLabelText('location')).toHaveTextContent('benchMetricOffset=1')
    fireEvent.click(pager('Case').getByRole('button', { name: '上一页' }))
    expect(region('实验 case 明细').getAllByText('case-a')).toHaveLength(2)
    expect(screen.getByText('metric_page_two')).toBeInTheDocument()

    fireEvent.click(pager('运行列表').getByRole('button', { name: '下一页' }))
    expect(await screen.findByRole('heading', { name: '第二页实验' })).toBeInTheDocument()
    expect(region('上下文压缩实验运行列表').getByText('第二页实验')).toBeInTheDocument()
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
    await screen.findByRole('navigation', { name: 'Case分页' })
    fireEvent.click(pager('Case').getByRole('button', { name: '下一页' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Case 分页加载失败')
    expect(region('实验指标记录').getByText('task_success')).toBeInTheDocument()
    expect(screen.queryByText('暂无 case 明细')).not.toBeInTheDocument()
    fireEvent.click(pager('Case').getByRole('button', { name: '上一页' }))
    expect(await screen.findByRole('region', { name: '实验 case 明细' })).toBeInTheDocument()
  })

  it.each(['cases', 'metrics'])('shows a partial page only for %s when the other detail flag is false', async (part) => {
    setupFetch((url) => url.pathname === apiPath ? json({ runs: [run], hasMore: false }) : json({
      run, cases: [caseA], metrics: [metricA], casesHasMore: part === 'cases', metricsHasMore: part === 'metrics',
    }))
    renderView()
    await screen.findByRole('region', { name: '实验指标记录' })
    const paged = part === 'cases' ? 'Case' : '指标'
    const unpaged = part === 'cases' ? '指标' : 'Case'
    expect(pager(paged).getByRole('button', { name: '下一页' })).toBeEnabled()
    expect(screen.queryByRole('navigation', { name: `${unpaged}分页` })).not.toBeInTheDocument()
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
    expect(screen.queryByText('暂无 case 明细')).not.toBeInTheDocument()
    expect(screen.queryByText('暂无指标记录')).not.toBeInTheDocument()
  })

  it('loads an explicit detail deep link even when it is outside the current list, and shows valid empty detail', async () => {
    const request = setupFetch((url) => url.pathname === apiPath ? json({ runs: [] }) : json({ run, cases: [], metrics: [] }))
    renderView('?tab=compression-experiment&benchRunId=bench-1')
    expect(await screen.findByText('暂无 case 明细')).toBeInTheDocument()
    expect(screen.getByText('暂无指标记录')).toBeInTheDocument()
    expect(screen.getByText('暂无上下文压缩实验运行')).toBeInTheDocument()
    expect(request).toHaveBeenCalledWith(`${apiPath}/bench-1`, { credentials: 'include' })
  })
})
