import { useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import {
  useCompressionBench,
  useCompressionBenchDetail,
  type CompressionBenchCase,
  type CompressionBenchMetric,
  type CompressionBenchRun,
} from '../../api/hooks'

const DAY_SECONDS = 86_400

type ExperimentDays = 1 | 'yesterday' | 7 | 30

type AlgorithmComparisonRow = {
  algorithmId: string
  caseCount: number
  metricCount: number
  inputTokens: number | null
  outputTokens: number | null
  savedTokens: number | null
  averageRatio: number | null
  averageDurationMs: number | null
  averageQuality: number | null
}

function getWindow(days: ExperimentDays, nowSec: number): { from: number; to: number } {
  const now = new Date(nowSec * 1000)
  now.setHours(0, 0, 0, 0)
  const startOfToday = Math.floor(now.getTime() / 1000)
  if (days === 1) return { from: startOfToday, to: nowSec }
  if (days === 'yesterday') return { from: startOfToday - DAY_SECONDS, to: startOfToday - 1 }
  return { from: nowSec - days * DAY_SECONDS, to: nowSec }
}

function formatNumber(value: number | null | undefined): string {
  return value == null ? '—' : Math.round(value).toLocaleString('zh-CN')
}

function formatRatio(value: number | null | undefined): string {
  return value == null ? '—' : `${(value * 100).toFixed(1)}%`
}

function formatTimestamp(value: string | number | null | undefined): string {
  if (value == null) return '时间未知'
  const numeric = typeof value === 'number' ? value : Number(value)
  const date = Number.isFinite(numeric)
    ? new Date(numeric < 10_000_000_000 ? numeric * 1000 : numeric)
    : new Date(value)
  return Number.isNaN(date.getTime()) ? '时间未知' : date.toLocaleString('zh-CN', { hour12: false })
}

function statusLabel(status: string | null | undefined): string {
  if (!status) return '未标注'
  const labels: Record<string, string> = {
    succeeded: '已完成',
    success: '已完成',
    completed: '已完成',
    running: '运行中',
    pending: '待运行',
    failed: '失败',
    cancelled: '已取消',
  }
  return labels[status] ?? status
}

function runTitle(run: CompressionBenchRun): string {
  return run.name || run.runId
}

function caseTitle(item: CompressionBenchCase): string {
  return item.name || item.caseId
}

function scoped<T extends { runId?: string }>(items: T[], runId: string | undefined): T[] {
  if (!runId) return items
  const withRun = items.filter((item) => item.runId === runId)
  return withRun.length > 0 ? withRun : items.filter((item) => item.runId == null)
}

function metricNumber(metric: CompressionBenchMetric, field: 'ratio' | 'savedTokens' | 'durationMs' | 'quality'): number | null {
  if (field === 'ratio' && metric.compressionRatio != null) return metric.compressionRatio
  if (field === 'savedTokens' && metric.savedTokens != null) return metric.savedTokens
  if (field === 'durationMs' && metric.durationMs != null) return metric.durationMs
  if (field === 'quality' && metric.qualityScore != null) return metric.qualityScore
  const name = (metric.metricName ?? '').toLowerCase()
  if (metric.value == null) return null
  if (field === 'ratio' && (name.includes('ratio') || name.includes('压缩比'))) return metric.value
  if (field === 'savedTokens' && (name.includes('saved') || name.includes('节省'))) return metric.value
  if (field === 'durationMs' && (name.includes('duration') || name.includes('latency') || name.includes('耗时'))) return metric.value
  if (field === 'quality' && (name.includes('quality') || name.includes('score') || name.includes('质量'))) return metric.value
  return null
}

function average(values: number[]): number | null {
  return values.length > 0 ? values.reduce((sum, value) => sum + value, 0) / values.length : null
}

function buildAlgorithmComparison(cases: CompressionBenchCase[], metrics: CompressionBenchMetric[]): AlgorithmComparisonRow[] {
  const byAlgorithm = new Map<string, { cases: Set<string>; metrics: CompressionBenchMetric[] }>()
  for (const item of cases) {
    if (!item.algorithmId) continue
    const bucket = byAlgorithm.get(item.algorithmId) ?? { cases: new Set<string>(), metrics: [] }
    bucket.cases.add(item.caseId)
    byAlgorithm.set(item.algorithmId, bucket)
  }
  for (const metric of metrics) {
    if (!metric.algorithmId) continue
    const bucket = byAlgorithm.get(metric.algorithmId) ?? { cases: new Set<string>(), metrics: [] }
    bucket.metrics.push(metric)
    byAlgorithm.set(metric.algorithmId, bucket)
  }
  return [...byAlgorithm.entries()].map(([algorithmId, bucket]) => ({
    algorithmId,
    caseCount: bucket.cases.size,
    metricCount: bucket.metrics.length,
    inputTokens: bucket.metrics.some((metric) => metric.inputTokens != null)
      ? bucket.metrics.reduce((sum, metric) => sum + (metric.inputTokens ?? 0), 0)
      : null,
    outputTokens: bucket.metrics.some((metric) => metric.outputTokens != null)
      ? bucket.metrics.reduce((sum, metric) => sum + (metric.outputTokens ?? 0), 0)
      : null,
    savedTokens: bucket.metrics.some((metric) => metric.savedTokens != null)
      ? bucket.metrics.reduce((sum, metric) => sum + (metric.savedTokens ?? 0), 0)
      : average(bucket.metrics.map((metric) => metricNumber(metric, 'savedTokens')).filter((value): value is number => value != null)),
    averageRatio: average(bucket.metrics.map((metric) => metricNumber(metric, 'ratio')).filter((value): value is number => value != null)),
    averageDurationMs: average(bucket.metrics.map((metric) => metricNumber(metric, 'durationMs')).filter((value): value is number => value != null)),
    averageQuality: average(bucket.metrics.map((metric) => metricNumber(metric, 'quality')).filter((value): value is number => value != null)),
  })).sort((a, b) => a.algorithmId.localeCompare(b.algorithmId))
}

function MetricCard({ label, value, note }: { label: string; value: string; note?: string }) {
  return (
    <div className="rounded-xl border border-slate-200 bg-white px-3 py-3">
      <p className="text-[11px] font-medium text-slate-500">{label}</p>
      <p className="mt-1 text-xl font-semibold tabular-nums text-slate-950">{value}</p>
      {note && <p className="mt-1 text-[10px] text-slate-400">{note}</p>}
    </div>
  )
}

function State({ title, detail, tone = 'neutral' }: { title: string; detail: string; tone?: 'neutral' | 'error' }) {
  return (
    <div className={`rounded-xl border px-5 py-10 text-center ${tone === 'error' ? 'border-rose-100 bg-rose-50' : 'border-dashed border-slate-200 bg-slate-50'}`}>
      <p className={`text-sm font-medium ${tone === 'error' ? 'text-rose-700' : 'text-slate-600'}`}>{title}</p>
      <p className={`mt-1 text-xs ${tone === 'error' ? 'text-rose-500' : 'text-slate-400'}`}>{detail}</p>
    </div>
  )
}

function RunList({ runs, selectedRunId, onSelect }: { runs: CompressionBenchRun[]; selectedRunId?: string; onSelect: (runId: string) => void }) {
  return (
    <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-[0_1px_2px_rgba(15,23,42,0.04)]" aria-label="上下文压缩实验运行列表">
      <div className="mb-3 flex flex-wrap items-end justify-between gap-2">
        <div>
          <h2 className="text-sm font-semibold text-slate-950">实验运行列表</h2>
          <p className="mt-1 text-xs text-slate-500">来自 cm_context_compression_bench_runs；点击运行查看指标和 case 明细。</p>
        </div>
        <span className="text-[11px] text-slate-400">{runs.length} 次运行</span>
      </div>
      <div className="overflow-x-auto rounded-xl border border-slate-200">
        <table className="min-w-[780px] w-full divide-y divide-slate-100 text-left text-[11px]">
          <caption className="sr-only">上下文压缩实验运行列表</caption>
          <thead className="bg-slate-50 text-slate-500">
            <tr>
              <th className="px-3 py-2 font-medium">实验运行</th>
              <th className="px-3 py-2 font-medium">工作流</th>
              <th className="px-3 py-2 font-medium">状态</th>
              <th className="px-3 py-2 font-medium">case 数</th>
              <th className="px-3 py-2 font-medium">算法数</th>
              <th className="px-3 py-2 font-medium">创建时间</th>
              <th className="px-3 py-2 font-medium" />
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100 bg-white text-slate-600">
            {runs.map((run) => (
              <tr key={run.runId} className={run.runId === selectedRunId ? 'bg-blue-50/70' : 'hover:bg-slate-50'}>
                <td className="px-3 py-2">
                  <p className="font-medium text-slate-800">{runTitle(run)}</p>
                  {run.name && <p className="mt-0.5 font-mono text-[10px] text-slate-400">{run.runId}</p>}
                </td>
                <td className="px-3 py-2 font-mono">{run.workflowId || '全局实验'}</td>
                <td className="px-3 py-2"><span className="rounded-full bg-slate-100 px-2 py-0.5 font-medium text-slate-600">{statusLabel(run.status)}</span></td>
                <td className="px-3 py-2 tabular-nums">{formatNumber(run.caseCount)}</td>
                <td className="px-3 py-2 tabular-nums">{formatNumber(run.algorithmCount)}</td>
                <td className="px-3 py-2 text-slate-500">{formatTimestamp(run.createdAt ?? run.startedAt)}</td>
                <td className="px-3 py-2 text-right">
                  <button type="button" onClick={() => onSelect(run.runId)} className="rounded-md border border-slate-200 px-2 py-1 font-medium text-blue-600 hover:border-blue-200 hover:bg-blue-50">
                    查看详情
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  )
}

function RunDetail({ run, cases, metrics, onSelectCase, selectedCaseId }: {
  run: CompressionBenchRun
  cases: CompressionBenchCase[]
  metrics: CompressionBenchMetric[]
  onSelectCase: (caseId: string) => void
  selectedCaseId?: string
}) {
  const algorithms = useMemo(() => buildAlgorithmComparison(cases, metrics), [cases, metrics])
  const selectedCase = cases.find((item) => item.caseId === selectedCaseId) ?? cases[0]
  const selectedCaseMetrics = selectedCase ? metrics.filter((metric) => !metric.caseId || metric.caseId === selectedCase.caseId) : []

  return (
    <section className="space-y-4" aria-label="上下文压缩实验运行详情">
      <div className="rounded-2xl border border-blue-100 bg-blue-50/60 p-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <p className="text-[10px] font-medium uppercase tracking-[0.16em] text-blue-600">实验运行详情</p>
            <h2 className="mt-1 text-base font-semibold text-slate-950">{runTitle(run)}</h2>
            <p className="mt-1 font-mono text-xs text-slate-500">{run.runId}</p>
            {run.description && <p className="mt-2 text-xs text-slate-600">{run.description}</p>}
          </div>
          <span className="rounded-full bg-white px-2.5 py-1 text-xs font-medium text-slate-600 ring-1 ring-inset ring-blue-100">{statusLabel(run.status)}</span>
        </div>
        <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <MetricCard label="case 数" value={formatNumber(run.caseCount ?? cases.length)} note="cm_context_compression_cases" />
          <MetricCard label="metric 数" value={formatNumber(metrics.length)} note="cm_context_compression_metrics" />
          <MetricCard label="算法数" value={formatNumber(run.algorithmCount ?? algorithms.length)} note="参与本次实验的算法" />
          <MetricCard label="完成时间" value={formatTimestamp(run.completedAt)} note={`开始 ${formatTimestamp(run.startedAt)}`} />
        </div>
      </div>

      <section className="rounded-2xl border border-slate-200 bg-white p-5" aria-label="算法对比">
        <div className="mb-3">
          <h3 className="text-sm font-semibold text-slate-950">算法对比</h3>
          <p className="mt-1 text-xs text-slate-500">按本次实验的结构化 metrics 聚合，不展示 prompt、工具输出或压缩正文。</p>
        </div>
        {algorithms.length === 0 ? <State title="暂无算法指标" detail="当前运行还没有可用于比较的结构化 metrics。" /> : (
          <div className="overflow-x-auto rounded-xl border border-slate-200">
            <table className="min-w-[860px] w-full divide-y divide-slate-100 text-left text-[11px]">
              <caption className="sr-only">本次实验的算法对比</caption>
              <thead className="bg-slate-50 text-slate-500">
                <tr>
                  <th className="px-3 py-2 font-medium">算法</th>
                  <th className="px-3 py-2 font-medium">case 数</th>
                  <th className="px-3 py-2 font-medium">metric 数</th>
                  <th className="px-3 py-2 font-medium">输入 / 输出 token</th>
                  <th className="px-3 py-2 font-medium">节省 token</th>
                  <th className="px-3 py-2 font-medium">平均压缩比</th>
                  <th className="px-3 py-2 font-medium">平均耗时</th>
                  <th className="px-3 py-2 font-medium">质量分</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100 bg-white text-slate-600">
                {algorithms.map((algorithm) => (
                  <tr key={algorithm.algorithmId}>
                    <td className="px-3 py-2 font-medium text-slate-800">{algorithm.algorithmId}</td>
                    <td className="px-3 py-2 tabular-nums">{formatNumber(algorithm.caseCount)}</td>
                    <td className="px-3 py-2 tabular-nums">{formatNumber(algorithm.metricCount)}</td>
                    <td className="px-3 py-2 tabular-nums">{formatNumber(algorithm.inputTokens)} / {formatNumber(algorithm.outputTokens)}</td>
                    <td className="px-3 py-2 tabular-nums">{formatNumber(algorithm.savedTokens)}</td>
                    <td className="px-3 py-2 tabular-nums">{formatRatio(algorithm.averageRatio)}</td>
                    <td className="px-3 py-2 tabular-nums">{algorithm.averageDurationMs == null ? '—' : `${formatNumber(algorithm.averageDurationMs)} ms`}</td>
                    <td className="px-3 py-2 tabular-nums">{algorithm.averageQuality == null ? '—' : algorithm.averageQuality.toFixed(2)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="rounded-2xl border border-slate-200 bg-white p-5" aria-label="实验 case 明细">
        <div className="mb-3 flex flex-wrap items-end justify-between gap-2">
          <div>
            <h3 className="text-sm font-semibold text-slate-950">case 明细</h3>
            <p className="mt-1 text-xs text-slate-500">来自 cm_context_compression_cases；选择一条查看对应 metrics。</p>
          </div>
          <span className="text-[11px] text-slate-400">{cases.length} 个 case</span>
        </div>
        {cases.length === 0 ? <State title="暂无 case 明细" detail="当前实验运行没有返回可展示的 case。" /> : (
          <div className="overflow-x-auto rounded-xl border border-slate-200">
            <table className="min-w-[820px] w-full divide-y divide-slate-100 text-left text-[11px]">
              <caption className="sr-only">实验 case 明细列表</caption>
              <thead className="bg-slate-50 text-slate-500">
                <tr>
                  <th className="px-3 py-2 font-medium">case</th>
                  <th className="px-3 py-2 font-medium">算法</th>
                  <th className="px-3 py-2 font-medium">状态</th>
                  <th className="px-3 py-2 font-medium">输入 → 输出 token</th>
                  <th className="px-3 py-2 font-medium">节省</th>
                  <th className="px-3 py-2 font-medium">压缩比</th>
                  <th className="px-3 py-2 font-medium" />
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100 bg-white text-slate-600">
                {cases.map((item) => (
                  <tr key={item.caseId} className={item.caseId === selectedCase?.caseId ? 'bg-blue-50/70' : 'hover:bg-slate-50'}>
                    <td className="px-3 py-2">
                      <p className="font-medium text-slate-800">{caseTitle(item)}</p>
                      {item.name && <p className="mt-0.5 font-mono text-[10px] text-slate-400">{item.caseId}</p>}
                    </td>
                    <td className="px-3 py-2">{item.algorithmId || '未标注算法'}</td>
                    <td className="px-3 py-2">{statusLabel(item.status)}</td>
                    <td className="px-3 py-2 tabular-nums">{formatNumber(item.inputTokens)} → {formatNumber(item.outputTokens)}</td>
                    <td className="px-3 py-2 tabular-nums">{formatNumber(item.savedTokens)}</td>
                    <td className="px-3 py-2 tabular-nums">{formatRatio(item.compressionRatio)}</td>
                    <td className="px-3 py-2 text-right"><button type="button" onClick={() => onSelectCase(item.caseId)} className="rounded-md border border-slate-200 px-2 py-1 font-medium text-blue-600 hover:border-blue-200 hover:bg-blue-50">查看 case</button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {selectedCase && (
          <div className="mt-4 rounded-xl border border-blue-100 bg-blue-50/50 p-4" aria-label="选中 case 详情">
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div>
                <p className="text-[10px] font-medium uppercase tracking-[0.14em] text-blue-600">选中 case</p>
                <h4 className="mt-1 text-sm font-semibold text-slate-900">{caseTitle(selectedCase)}</h4>
                <p className="mt-0.5 font-mono text-[11px] text-slate-500">{selectedCase.caseId}</p>
              </div>
              <span className="rounded-full bg-white px-2 py-0.5 text-[10px] font-medium text-slate-600 ring-1 ring-inset ring-blue-100">{statusLabel(selectedCase.status)}</span>
            </div>
            <div className="mt-3 grid gap-2 sm:grid-cols-3 lg:grid-cols-6">
              <MetricCard label="算法" value={selectedCase.algorithmId || '—'} />
              <MetricCard label="输入 token" value={formatNumber(selectedCase.inputTokens)} />
              <MetricCard label="输出 token" value={formatNumber(selectedCase.outputTokens)} />
              <MetricCard label="节省 token" value={formatNumber(selectedCase.savedTokens)} />
              <MetricCard label="压缩比" value={formatRatio(selectedCase.compressionRatio)} />
              <MetricCard label="耗时" value={selectedCase.durationMs == null ? '—' : `${formatNumber(selectedCase.durationMs)} ms`} />
            </div>
            {selectedCaseMetrics.length > 0 && (
              <div className="mt-3 overflow-x-auto rounded-lg border border-blue-100 bg-white">
                <table className="min-w-[520px] w-full text-left text-[11px]">
                  <caption className="sr-only">选中 case 的结构化 metrics</caption>
                  <thead className="bg-slate-50 text-slate-500"><tr><th className="px-3 py-2 font-medium">metric</th><th className="px-3 py-2 font-medium">值</th><th className="px-3 py-2 font-medium">算法</th></tr></thead>
                  <tbody className="divide-y divide-slate-100 text-slate-600">
                    {selectedCaseMetrics.map((metric, index) => (
                      <tr key={metric.metricId ?? `${metric.metricName ?? 'metric'}-${index}`}>
                        <td className="px-3 py-2">{metric.metricName || '结构化指标'}</td>
                        <td className="px-3 py-2 tabular-nums">{metric.value == null ? '—' : `${metric.value}${metric.unit ? ` ${metric.unit}` : ''}`}</td>
                        <td className="px-3 py-2">{metric.algorithmId || selectedCase.algorithmId || '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}
      </section>
    </section>
  )
}

export default function ContextCompressionExperimentView({ workflowId }: { workflowId: string }) {
  const [days, setDays] = useState<ExperimentDays>(7)
  const [nowSec] = useState(() => Math.floor(Date.now() / 1000))
  const [searchParams, setSearchParams] = useSearchParams()
  const window = useMemo(() => getWindow(days, nowSec), [days, nowSec])
  const query = useCompressionBench({ workflowId, from: window.from, to: window.to })
  const selectedRunId = searchParams.get('benchRunId') ?? undefined
  const selectedCaseId = searchParams.get('benchCaseId') ?? undefined
  const runs = query.data?.runs ?? []
  const selectedRun = runs.find((run) => run.runId === selectedRunId) ?? runs[0]
  const detailQuery = useCompressionBenchDetail(selectedRun?.runId)
  const cases = detailQuery.data?.cases ?? []
  const metrics = detailQuery.data?.metrics ?? []

  const selectRun = (runId: string) => {
    setSearchParams((current) => {
      current.set('benchRunId', runId)
      current.delete('benchCaseId')
      return current
    })
  }
  const selectCase = (caseId: string) => {
    setSearchParams((current) => {
      current.set('benchCaseId', caseId)
      return current
    })
  }

  return (
    <div className="space-y-4" aria-label="上下文压缩实验">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-blue-100 bg-blue-50/60 px-4 py-3">
        <div>
          <p className="text-sm font-semibold text-slate-900">上下文压缩实验</p>
          <p className="mt-1 text-xs text-slate-500">独立查看实验运行、算法对比与 case 明细；只展示结构化 benchmark 指标，不展示原始内容。</p>
        </div>
        <div className="flex items-center gap-1" aria-label="上下文压缩实验时间范围">
          {([1, 'yesterday', 7, 30] as const).map((value) => (
            <button key={value} type="button" onClick={() => setDays(value)} className={`rounded-md px-3 py-1.5 text-xs font-medium transition ${days === value ? 'bg-primary text-primary-foreground' : 'bg-white text-slate-500 ring-1 ring-slate-200 hover:bg-slate-50'}`}>
              {value === 1 ? '今天' : value === 'yesterday' ? '昨天' : `近 ${value} 天`}
            </button>
          ))}
        </div>
      </div>

      {query.isLoading || (selectedRun && detailQuery.isLoading && !detailQuery.data) ? (
        <div className="grid gap-3 sm:grid-cols-3"><div className="h-24 animate-pulse rounded-xl bg-slate-100" /><div className="h-24 animate-pulse rounded-xl bg-slate-100" /><div className="h-24 animate-pulse rounded-xl bg-slate-100" /></div>
      ) : query.isError ? (
        <State title="上下文压缩实验加载失败" detail={(query.error ?? detailQuery.error) instanceof Error ? (query.error ?? detailQuery.error)?.message : '未知错误'} tone="error" />
      ) : query.data?.available === false ? (
        <State title="上下文压缩实验暂不可用" detail={query.data.reason ?? '当前部署未提供 benchmark 读取 API。'} />
      ) : runs.length === 0 ? (
        <State title="暂无上下文压缩实验运行" detail="当前筛选范围没有 cm_context_compression_bench_runs 记录。" />
      ) : (
        <>
          <div className="grid gap-3 sm:grid-cols-3">
            <MetricCard label="实验运行" value={formatNumber(runs.length)} note="cm_context_compression_bench_runs" />
            <MetricCard label="case 明细" value={formatNumber(cases.length)} note="cm_context_compression_cases" />
            <MetricCard label="结构化 metrics" value={formatNumber(metrics.length)} note="cm_context_compression_metrics" />
          </div>
          <RunList runs={runs} selectedRunId={selectedRun?.runId} onSelect={selectRun} />
          {selectedRun && <RunDetail run={selectedRun} cases={cases} metrics={metrics} selectedCaseId={selectedCaseId} onSelectCase={selectCase} />}
        </>
      )}
    </div>
  )
}
