import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { useCompressionBenchDetail } from '../../../../api/hooks'
import ExperimentResults from '../ExperimentResults'

const version = 'tracecomp-offline-v1'
const base = { algorithm_id: 'typed-compact', algorithm_version: version, split_name: 'test', input_tokens: 1000, output_tokens: 400, task_success: 1 }
const cases = [
  { ...base, case_id: 'a', status: 'failed', task_success: 0 },
  { ...base, case_id: 'b', output_tokens: 200, status: 'succeeded' },
  { ...base, case_id: 'c', output_tokens: 0, input_tokens: 0, task_success: null, algorithm_version: 'v2' },
  { ...base, case_id: 'd', split_name: 'train', output_tokens: 1200 },
  { ...base, case_id: 'e', algorithm_id: 'full', output_tokens: 1000 },
]
const metrics = [
  { metric_name: 'task_success', metric_level: 'algorithm', metric_value: 1 },
  { metric_name: '  =SUM(1,2)', metric_level: 'case', case_id: 'sample-b', metric_value: -2, ci_upper: 0, sample_count: 0 },
]
const region = (name: string) => within(screen.getByRole('region', { name }))
const onSelectCase = vi.fn()
function Harness() {
  const { data } = useCompressionBenchDetail('run-1')
  return data?.available && <ExperimentResults data={data} caseOffset={0} metricOffset={0}
    onSelectCase={onSelectCase} onCasePageChange={vi.fn()} onMetricPageChange={vi.fn()} />
}
async function setup() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ run: { bench_run_id: 'run-1' }, cases, casesHasMore: true, metrics }))))
  render(<QueryClientProvider client={client}><Harness /></QueryClientProvider>)
  await screen.findByRole('tab', { name: '算法对比', selected: true })
}
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks(); onSelectCase.mockClear() })

describe('ExperimentResults', () => {
  it('links the two series, gauge and table without folding versions, splits, unknowns or negative savings into zero', async () => {
    await setup()
    expect(screen.getByText(/对比仅基于部分 case/)).toBeInTheDocument()
    const chart = region('压缩效果对比')
    expect(chart.getAllByRole('button')).toHaveLength(4)
    const gauge = region('Token 分析')
    const select = gauge.getByRole('combobox', { name: '选择分析算法' })
    fireEvent.click(chart.getByRole('button', { name: /typed-compact tracecomp-offline-v1.*test.*70.0% .*50.0%/ }))
    expect(select).toHaveDisplayValue(/typed-compact tracecomp-offline-v1.*test/)
    expect(gauge.getByText('300')).toBeVisible()
    const train = within(select).getByRole('option', { name: /train/ }) as HTMLOptionElement
    fireEvent.change(select, { target: { value: train.value } })
    expect(gauge.getByText('-20.0%')).toBeVisible()
    expect(chart.getByRole('button', { name: /train/, pressed: true })).toBeVisible()
    fireEvent.click(chart.getByRole('button', { name: /v2.*缩减率 — .*任务成功率 —/ }))
    expect(gauge.getByText('平均缩减率 (n=0)')).toBeVisible()
    for (const [name, heading] of [['核心指标', '任务成功'], ['Token 用量', '输出 token'], ['质量与恢复', '恢复耗时'], ['全部指标', '下一步动作保真度']]) {
      fireEvent.click(screen.getByRole('button', { name }))
      expect(screen.getByRole('columnheader', { name: heading })).toBeVisible()
    }
    expect(screen.getByRole('cell', { name: '70.0% (n=2)' })).toBeVisible()
  })

  it('drills down to the exact algorithm group, filters the page, and reports a single case to the parent', async () => {
    await setup()
    fireEvent.click(screen.getByRole('button', { name: /查看 Case：typed-compact tracecomp-offline-v1.*test/ }))
    expect(screen.getByRole('tab', { name: 'Case 明细', selected: true })).toHaveFocus()
    const table = within(screen.getByRole('table', { name: '实验 case 明细列表' }))
    expect(table.getAllByRole('row')).toHaveLength(3)
    fireEvent.change(screen.getByLabelText('Case 状态'), { target: { value: '已完成' } })
    expect(table.getAllByRole('row')).toHaveLength(2)
    fireEvent.click(table.getByRole('button', { name: '查看 case' }))
    expect(onSelectCase).toHaveBeenCalledWith('b')
    expect(region('选中 case 详情').getByText('80.0%')).toBeVisible()
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'missing' } })
    expect(screen.getByText('没有匹配的记录')).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: '清除筛选' }))
    expect(screen.getAllByRole('row')).toHaveLength(cases.length + 1)
  })

  it('keeps original metric scope and exports just the matching rows with formula protection', async () => {
    await setup()
    fireEvent.keyDown(screen.getByRole('tab', { name: '算法对比' }), { key: 'End' })
    expect(screen.getByRole('tab', { name: '指标记录', selected: true })).toHaveFocus()
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'sample-b' } })
    fireEvent.click(screen.getByRole('button', { name: '查看指标' }))
    expect(region('选中指标详情').getByText('[—, 0]')).toBeVisible()
    const create = vi.fn((_file: Blob) => 'blob:export')
    const revoke = vi.fn()
    vi.stubGlobal('URL', class extends URL { static createObjectURL = create; static revokeObjectURL = revoke })
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    vi.useFakeTimers()
    fireEvent.click(screen.getByRole('button', { name: '导出当前页 CSV' }))
    vi.advanceTimersByTime(1000)
    expect(revoke).toHaveBeenCalledWith('blob:export')
    vi.useRealTimers()
    const reader = new FileReader()
    const csv = await new Promise(resolve => { reader.onload = () => resolve(reader.result); reader.readAsText(create.mock.calls[0][0]) })
    expect(csv).toContain(`"'=SUM(1,2)","case","-2"`)
    expect(csv).not.toContain('task_success')
  })
})
