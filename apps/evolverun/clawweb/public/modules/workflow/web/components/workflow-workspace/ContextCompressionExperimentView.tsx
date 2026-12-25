import { useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import {
  useCompressionBench,
  useCompressionBenchCases,
  useCompressionBenchDetail,
  useCompressionBenchMetrics,
  type CompressionBenchCase,
  type CompressionBenchMetric,
  type CompressionBenchRun,
  type CompressionBenchDetail,
  type CompressionBenchPage,
} from '../../api/hooks'

const DAY_SECONDS = 86_400
const RUN_PAGE_SIZE = 200
const MAX_OFFSET = 100_000
const panel = 'rounded-xl border border-border bg-card p-4'
const table = 'w-full whitespace-nowrap text-left text-xs [&_td]:px-3 [&_td]:py-2 [&_th]:px-3 [&_th]:py-2'
const tableHead = 'bg-muted text-muted-foreground'
const tableBody = 'divide-y divide-border tabular-nums'
const action = 'rounded-md border border-border px-2 py-1 font-medium text-primary hover:bg-primary/10'
const columns: {
  label: string
  read: (item: CompressionBenchCase) => number | null | undefined
  format?: (value: number) => string
}[] = [
  { label: '输入 token', read: (item) => item.inputTokens },
  { label: '输出 token', read: (item) => item.outputTokens },
  { label: '节省 token', read: (item) => item.savedTokens ?? (item.inputTokens != null && item.outputTokens != null ? item.inputTokens - item.outputTokens : null) },
  { label: 'Token 保留率', read: tokenRetention, format: formatPercent },
  { label: 'Token 缩减率', read: (item) => { const retention = tokenRetention(item); return retention == null ? null : 1 - retention }, format: formatPercent },
  { label: '耗时', read: (item) => item.durationMs, format: formatMs },
  { label: '任务成功', read: (item) => item.taskSuccess },
  { label: '下一步动作保真度', read: (item) => item.nextActionFidelity },
  { label: '工具参数准确度', read: (item) => item.toolArgumentAccuracy },
  { label: 'Schema 有效性', read: (item) => item.schemaValidity },
  { label: '恢复成功', read: (item) => item.recoverySuccess },
  { label: '不安全重放', read: (item) => item.unsafeReplay },
  { label: '恢复耗时', read: (item) => item.restoreLatencyMs, format: formatMs },
]

type ExperimentDays = 1 | 'yesterday' | 7 | 30
const benchKeys = ['benchDays', 'benchRunId', 'benchCaseId', 'benchRunOffset', 'benchCaseOffset', 'benchMetricOffset'] as const
type BenchParams = Partial<Record<typeof benchKeys[number], string | null>>

function readOffset(params: URLSearchParams, key: string): number {
  const value = Number(params.get(key))
  return Number.isInteger(value) && value > 0 && value <= MAX_OFFSET ? value : 0
}

function getWindow(days: ExperimentDays, nowSec: number): { from: number; to: number } {
  const now = new Date(nowSec * 1000)
  now.setHours(0, 0, 0, 0)
  const startOfToday = Math.floor(now.getTime() / 1000)
  if (days === 1) return { from: startOfToday, to: nowSec }
  if (days === 'yesterday') {
    now.setDate(now.getDate() - 1)
    return { from: Math.floor(now.getTime() / 1000), to: startOfToday - 1 }
  }
  return { from: nowSec - days * DAY_SECONDS, to: nowSec }
}

function tokenRetention(item: CompressionBenchCase): number | null {
  return item.inputTokens != null && item.inputTokens > 0 && item.outputTokens != null
    ? item.outputTokens / item.inputTokens
    : null
}

function formatNumber(value: number | null | undefined): string {
  return value == null ? '—' : value.toLocaleString('zh-CN', { maximumFractionDigits: 6 })
}

function formatPercent(value: number): string {
  return `${(value * 100).toFixed(1)}%`
}

function formatMs(value: number): string {
  return `${formatNumber(value)} ms`
}

function formatTimestamp(value: string | number | null | undefined): string {
  if (value == null) return '—'
  const numeric = Number(value)
  const date = Number.isFinite(numeric)
    ? new Date(numeric < 10_000_000_000 ? numeric * 1000 : numeric)
    : new Date(value)
  return Number.isNaN(date.getTime()) ? '—' : date.toLocaleString('zh-CN', { hour12: false })
}

function statusLabel(status: string | null | undefined): string {
  if (!status) return '未标注'
  const labels: Record<string, string> = {
    succeeded: '已完成', success: '已完成', completed: '已完成',
    running: '运行中', pending: '待运行', failed: '失败', cancelled: '已取消',
  }
  return labels[status] ?? status
}

function State({ title, detail, tone }: { title: string; detail?: string; tone?: 'error' | 'loading' }) {
  return (
    <div role={tone === 'error' ? 'alert' : tone === 'loading' ? 'status' : undefined} className={`${panel} py-6 text-center text-sm`}>
      <p className={tone === 'error' ? 'font-medium text-destructive' : 'font-medium'}>{title}</p>
      {detail && <p className="mt-1 text-xs text-muted-foreground">{detail}</p>}
    </div>
  )
}

function Pager({ label, offset, limit, page, onChange }: {
  label: string; offset: number; limit: number; page?: CompressionBenchPage<unknown>; onChange: (offset: number) => void
}) {
  const hasMore = page?.available === true && page.hasMore
  const offsetLimitReached = offset + limit > MAX_OFFSET
  if (!hasMore && offset === 0) return null
  return (
    <nav aria-label={`${label}分页`} className="mt-3 flex items-center gap-2 text-xs">
      <button type="button" className={`${action} disabled:opacity-50`} disabled={offset === 0} onClick={() => onChange(Math.max(0, offset - limit))}>上一页</button>
      <span>第 {Math.floor(offset / limit) + 1} 页</span>
      <button type="button" className={`${action} disabled:opacity-50`} disabled={!hasMore || offsetLimitReached} onClick={() => onChange(offset + limit)}>下一页</button>
      {hasMore && offsetLimitReached && <span className="text-muted-foreground">已达到可翻页范围</span>}
    </nav>
  )
}

function RunList({ runs, partial, selectedRunId, onSelect }: { runs: CompressionBenchRun[]; partial: boolean; selectedRunId?: string; onSelect: (runId: string) => void }) {
  return (
    <section className={panel} aria-label="上下文压缩实验运行列表">
      <h2 className="mb-2 text-sm font-semibold">实验运行列表</h2>
      <p className="mb-3 text-xs text-muted-foreground">本页 {runs.length} 次运行。{partial && '运行列表仅显示当前页。'}</p>
      <div className="overflow-x-auto rounded-md border border-border">
        <table className={table}>
          <caption className="sr-only">上下文压缩实验运行列表</caption>
          <thead className={tableHead}>
            <tr>{['实验运行', '数据集', '模型', '状态', 'case 数', '算法数', '创建时间', '操作'].map(label => <th key={label} scope="col">{label}</th>)}</tr>
          </thead>
          <tbody className={tableBody}>
            {runs.map((run) => (
              <tr key={run.runId} className={run.runId === selectedRunId ? 'bg-primary/10' : undefined}>
                <td><p className="font-medium">{run.name || run.runId}</p>{run.name && <p className="font-mono text-muted-foreground">{run.runId}</p>}</td>
                <td>{run.datasetName ?? '—'}{run.datasetVersion && <p className="text-muted-foreground">{run.datasetVersion}</p>}</td>
                <td>{run.model ?? '—'}</td>
                <td>{statusLabel(run.status)}</td>
                <td>{formatNumber(run.caseCount)}</td>
                <td>{formatNumber(run.algorithmCount)}</td>
                <td>{formatTimestamp(run.createdAt ?? run.startedAt)}</td>
                <td><button type="button" aria-pressed={run.runId === selectedRunId} onClick={() => onSelect(run.runId)} className={action}>查看详情</button></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  )
}

function AlgorithmComparison({ cases, partial }: { cases: CompressionBenchCase[]; partial: boolean }) {
  const groups = useMemo(() => {
    const byAlgorithm = new Map<string, CompressionBenchCase[]>()
    for (const item of cases) {
      if (!item.algorithmId) continue
      const key = JSON.stringify([item.algorithmId, item.algorithmVersion ?? null, item.splitName ?? null])
      const group = byAlgorithm.get(key) ?? []
      group.push(item)
      byAlgorithm.set(key, group)
    }
    return [...byAlgorithm.entries()].sort(([a], [b]) => a.localeCompare(b))
  }, [cases])

  return (
    <section className={panel} aria-label="算法对比">
      <h3 className="text-sm font-semibold">算法对比</h3>
      <p className="my-2 text-xs text-muted-foreground">
        按算法、版本和 split 汇总当前页的 case。各列为有值 case 的均值，n 为该列样本数。
        保留率 = 输出 / 输入，缩减率 = 1 − 保留率，仅使用输入大于 0 且输出有值的 case。
        {partial && '对比仅基于部分 case，不代表整次实验。'}
      </p>
      {groups.length === 0 ? <State title="暂无可对比的 case" /> : (
        <div className="overflow-x-auto rounded-md border border-border">
          <table className={table}>
            <caption className="sr-only">按算法、版本和 split 汇总的 case 均值</caption>
            <thead className={tableHead}>
              <tr>{['算法', '版本', 'Split', '本页 case 数', ...columns.map(({ label }) => label)].map(label => <th key={label} scope="col">{label}</th>)}</tr>
            </thead>
            <tbody className={tableBody}>
              {groups.map(([key, items]) => (
                <tr key={key}>
                  <th scope="row" className="font-medium">{items[0].algorithmId}</th>
                  <td>{items[0].algorithmVersion ?? '—'}</td>
                  <td>{items[0].splitName ?? '—'}</td>
                  <td>{items.length}</td>
                  {columns.map(({ label, read, format = formatNumber }) => {
                    const values = items.map(read).filter((value): value is number => value != null)
                    const mean = values.length > 0 ? values.reduce((sum, value) => sum + value, 0) / values.length : null
                    return <td key={label}>{mean == null ? '—' : <>{format(mean)} <small className="text-muted-foreground">(n={values.length})</small></>}</td>
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}

function CaseDetails({ cases, partial, selectedCaseId, onSelectCase }: {
  cases: CompressionBenchCase[]; partial: boolean; selectedCaseId?: string; onSelectCase: (caseId: string) => void
}) {
  const selected = selectedCaseId ? cases.find(item => item.caseId === selectedCaseId) : cases[0]
  return (
    <section className={panel} aria-label="实验 case 明细">
      <h3 className="text-sm font-semibold">case 明细</h3>
      <p className="my-2 text-xs text-muted-foreground">本页 {cases.length} 条 case。{partial && 'Case 明细仅显示当前页。'}</p>
      {cases.length === 0 ? <State title="暂无 case 明细" /> : (
        <div className="overflow-x-auto rounded-md border border-border">
          <table className={table}>
            <caption className="sr-only">实验 case 明细列表</caption>
            <thead className={tableHead}>
              <tr>{['Case', '算法', '版本', 'Split', '状态', '输入 → 输出 token', '操作'].map(label => <th key={label} scope="col">{label}</th>)}</tr>
            </thead>
            <tbody className={tableBody}>
              {cases.map((item) => (
                <tr key={item.caseId} className={item.caseId === selected?.caseId ? 'bg-primary/10' : undefined}>
                  <td><p className="font-medium">{item.name || item.caseId}</p>{item.name && <p className="font-mono text-muted-foreground">{item.caseId}</p>}</td>
                  <td>{item.algorithmId ?? '—'}</td>
                  <td>{item.algorithmVersion ?? '—'}</td>
                  <td>{item.splitName ?? '—'}</td>
                  <td>{statusLabel(item.status)}</td>
                  <td>{formatNumber(item.inputTokens)} → {formatNumber(item.outputTokens)}</td>
                  <td><button type="button" aria-pressed={item.caseId === selected?.caseId} onClick={() => onSelectCase(item.caseId)} className={action}>查看 case</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {selected ? (
        <div className="mt-3 rounded-md bg-muted p-3" aria-label="选中 case 详情">
          <h4 className="text-sm font-semibold">{selected.name || selected.caseId}</h4>
          <dl className="mt-2 grid grid-cols-2 gap-2 text-xs sm:grid-cols-4">
            {columns.map(({ label, read, format = formatNumber }) => {
              const value = read(selected)
              return <div key={label}><dt className="text-muted-foreground">{label}</dt><dd className="tabular-nums">{value == null ? '—' : format(value)}</dd></div>
            })}
          </dl>
        </div>
      ) : selectedCaseId && <p className="mt-3 text-xs text-muted-foreground">已加载的 case 中未找到 {selectedCaseId}。</p>}
    </section>
  )
}

function MetricRecords({ metrics, partial }: { metrics: CompressionBenchMetric[]; partial: boolean }) {
  return (
    <section className={panel} aria-label="实验指标记录">
      <h3 className="text-sm font-semibold">指标记录</h3>
      <p className="my-2 text-xs text-muted-foreground">本页 {metrics.length} 条指标。每条记录按原层级和聚合方式展示，不跨层级汇总。{partial && '指标记录仅显示当前页。'}</p>
      {metrics.length === 0 ? <State title="暂无指标记录" /> : (
        <div className="overflow-x-auto rounded-md border border-border">
          <table className={table}>
            <caption className="sr-only">实验具名指标记录</caption>
            <thead className={tableHead}>
              <tr>{['指标名称', '层级', '值', '单位', '聚合方式', '算法', '基线算法', 'Case', 'Split', '维度', '样本数', '置信区间'].map(label => <th key={label} scope="col">{label}</th>)}</tr>
            </thead>
            <tbody className={tableBody}>
              {metrics.map((metric, index) => (
                <tr key={metric.metricId ?? index}>
                  <th scope="row" className="font-medium">{metric.metricName}</th>
                  <td>{metric.metricLevel ?? '—'}</td>
                  <td>{metric.value ?? '—'}</td>
                  <td>{metric.unit ?? '—'}</td>
                  <td>{metric.aggregation ?? '—'}</td>
                  <td>{metric.algorithmId ?? '—'}</td>
                  <td>{metric.baselineAlgorithmId ?? '—'}</td>
                  <td>{metric.caseId ?? '—'}</td>
                  <td>{metric.splitName ?? '—'}</td>
                  <td>{metric.dimensionKey ?? '—'}</td>
                  <td>{metric.sampleCount ?? '—'}</td>
                  <td>{metric.ciLower == null && metric.ciUpper == null ? '—' : `[${metric.ciLower ?? '—'}, ${metric.ciUpper ?? '—'}]`}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}

function RunDetail({ data, selectedCaseId, onSelectCase, caseOffset, metricOffset, onCasePageChange, onMetricPageChange }: {
  data: Extract<CompressionBenchDetail, { available: true }>
  selectedCaseId?: string
  onSelectCase: (caseId: string) => void
  caseOffset: number
  metricOffset: number
  onCasePageChange: (offset: number) => void
  onMetricPageChange: (offset: number) => void
}) {
  const { run, casePageSize, metricPageSize } = data
  const caseQuery = useCompressionBenchCases(run.runId, caseOffset, casePageSize)
  const metricQuery = useCompressionBenchMetrics(run.runId, metricOffset, metricPageSize)
  const casePage = caseOffset === 0 ? data.casePage : caseQuery.data
  const metricPage = metricOffset === 0 ? data.metricPage : metricQuery.data
  return (
    <section className="space-y-4" aria-label="上下文压缩实验运行详情">
      <div className={panel}>
        <p className="text-xs font-medium text-primary">实验运行详情</p>
        <h2 className="mt-1 font-semibold">{run.name || run.runId}</h2>
        {run.name && <p className="font-mono text-xs text-muted-foreground">{run.runId}</p>}
        <p className="mt-2 text-xs text-muted-foreground">{statusLabel(run.status)} · 开始 {formatTimestamp(run.startedAt)} · 完成 {formatTimestamp(run.completedAt)}</p>
      </div>
      <div className="space-y-4">
        {caseOffset > 0 && caseQuery.isError ? <State title="Case 分页加载失败" detail={caseQuery.error.message} tone="error" />
          : casePage?.available === false ? <State title="Case 分页暂不可用" detail={casePage.reason} />
          : casePage?.available ? <>
            <AlgorithmComparison cases={casePage.rows} partial={caseOffset > 0 || casePage.hasMore} />
            <CaseDetails cases={casePage.rows} partial={caseOffset > 0 || casePage.hasMore} selectedCaseId={selectedCaseId} onSelectCase={onSelectCase} />
          </> : <State title="正在加载 case 分页…" tone="loading" />}
        <Pager label="Case" offset={caseOffset} limit={casePageSize} page={casePage} onChange={onCasePageChange} />
      </div>
      <div>
        {metricOffset > 0 && metricQuery.isError ? <State title="指标分页加载失败" detail={metricQuery.error.message} tone="error" />
          : metricPage?.available === false ? <State title="指标分页暂不可用" detail={metricPage.reason} />
          : metricPage?.available ? <MetricRecords metrics={metricPage.rows} partial={metricOffset > 0 || metricPage.hasMore} />
          : <State title="正在加载指标分页…" tone="loading" />}
        <Pager label="指标" offset={metricOffset} limit={metricPageSize} page={metricPage} onChange={onMetricPageChange} />
      </div>
    </section>
  )
}

export default function ContextCompressionExperimentView() {
  const [nowSec] = useState(() => Math.floor(Date.now() / 1000))
  const [searchParams, setSearchParams] = useSearchParams()
  const dayParam = searchParams.get('benchDays')
  const days: ExperimentDays = dayParam === '1' ? 1 : dayParam === '30' ? 30 : dayParam === 'yesterday' ? 'yesterday' : 7
  const runOffset = readOffset(searchParams, 'benchRunOffset')
  const caseOffset = readOffset(searchParams, 'benchCaseOffset')
  const metricOffset = readOffset(searchParams, 'benchMetricOffset')
  const query = useCompressionBench({ ...getWindow(days, nowSec), offset: runOffset, limit: RUN_PAGE_SIZE })
  const list = query.data?.available ? query.data : undefined
  const selectedRunId = searchParams.get('benchRunId') || (query.isError ? undefined : list?.rows[0]?.runId)
  const selectedCaseId = searchParams.get('benchCaseId') ?? undefined
  const detail = useCompressionBenchDetail(selectedRunId)

  const updateBenchRoute = (changes: BenchParams) => {
    const next = new URLSearchParams({ tab: 'compression-experiment' })
    for (const key of benchKeys) {
      const value = key in changes ? changes[key] : searchParams.get(key)
      if (value) next.set(key, value)
    }
    setSearchParams(next)
  }
  const selectRun = (runId: string) => updateBenchRoute({ benchRunId: runId, benchCaseId: null, benchCaseOffset: null, benchMetricOffset: null })
  const selectDays = (value: ExperimentDays) => {
    if (value === days) return
    setSearchParams(value === 7 ? { tab: 'compression-experiment' } : { tab: 'compression-experiment', benchDays: String(value) })
  }

  return (
    <div className="space-y-4" aria-label="上下文压缩实验">
      <header className={`${panel} flex flex-wrap items-center justify-between gap-3`}>
        <div>
          <h1 className="text-lg font-semibold">上下文压缩实验</h1>
          <p className="mt-1 text-xs text-muted-foreground">跨工作流查看实验运行、算法对比、case 明细和指标记录。不展示原始内容。</p>
        </div>
        <div className="flex items-center gap-1" aria-label="上下文压缩实验时间范围">
          {([1, 'yesterday', 7, 30] as const).map((value) => (
            <button key={value} type="button" aria-pressed={days === value} onClick={() => selectDays(value)} className={`rounded-md px-3 py-1.5 text-xs font-medium ${days === value ? 'bg-primary text-primary-foreground' : 'text-muted-foreground hover:bg-muted'}`}>
              {value === 1 ? '今天' : value === 'yesterday' ? '昨天' : `近 ${value} 天`}
            </button>
          ))}
        </div>
      </header>
      {query.isLoading ? <State title="正在加载实验运行列表…" tone="loading" />
        : query.isError ? <State title="上下文压缩实验加载失败" detail={query.error.message} tone="error" />
        : query.data?.available === false ? <State title="上下文压缩实验暂不可用" detail={query.data.reason} />
        : list && (list.rows.length > 0 || list.hasMore) ? <RunList runs={list.rows} partial={list.hasMore || runOffset > 0} selectedRunId={selectedRunId} onSelect={selectRun} />
        : <State title="暂无上下文压缩实验运行" detail={runOffset === 0 ? '当前时间范围没有实验运行。' : '当前页没有实验运行。'} />}
      <Pager label="运行列表" offset={runOffset} limit={RUN_PAGE_SIZE} page={query.isError ? undefined : list} onChange={(offset) => updateBenchRoute({
        benchRunOffset: offset ? String(offset) : null, benchRunId: null, benchCaseId: null, benchCaseOffset: null, benchMetricOffset: null,
      })} />
      {selectedRunId && (detail.isLoading ? <State title="正在加载实验运行详情…" tone="loading" />
        : detail.isError ? <State title="实验运行详情加载失败" detail={detail.error.message} tone="error" />
        : detail.data?.available === false ? <State title="实验运行详情暂不可用" detail={detail.data.reason} />
        : detail.data && <RunDetail
          data={detail.data}
          selectedCaseId={selectedCaseId}
          caseOffset={caseOffset}
          metricOffset={metricOffset}
          onSelectCase={(caseId) => updateBenchRoute({ benchRunId: selectedRunId, benchCaseId: caseId })}
          onCasePageChange={(offset) => updateBenchRoute({ benchRunId: selectedRunId, benchCaseId: null, benchCaseOffset: offset ? String(offset) : null })}
          onMetricPageChange={(offset) => updateBenchRoute({ benchRunId: selectedRunId, benchMetricOffset: offset ? String(offset) : null })}
        />)}
    </div>
  )
}
