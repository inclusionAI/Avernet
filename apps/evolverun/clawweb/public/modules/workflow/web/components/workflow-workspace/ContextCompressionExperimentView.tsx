import { useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import CompressionLaunch from './CompressionLaunch'
import ExperimentResults from './compression-results/ExperimentResults'
import {
  useCompressionBench,
  useCompressionBenchDetail,
  type CompressionBenchDetail,
  type CompressionBenchPage,
  type CompressionBenchRun,
} from '../../api/hooks'

const DAY_SECONDS = 86_400
const RUN_PAGE_SIZE = 200
const MAX_OFFSET = 100_000
const panel = 'rounded-xl border border-border bg-card p-4'
const table = 'w-full whitespace-nowrap text-left text-xs [&_td]:px-3 [&_td]:py-2 [&_th]:px-3 [&_th]:py-2'
const tableHead = 'bg-muted text-muted-foreground'
const tableBody = 'divide-y divide-border tabular-nums'
const action = 'rounded-md border border-border px-2 py-1 font-medium text-primary hover:bg-primary/10'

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

function formatNumber(value: number | null | undefined): string {
  return value == null ? '—' : value.toLocaleString('zh-CN', { maximumFractionDigits: 6 })
}

function formatStatus(status: string | null | undefined): string {
  if (!status) return '未标注'
  const labels: Record<string, string> = {
    succeeded: '已完成', success: '已完成', completed: '已完成',
    running: '运行中', pending: '待运行', failed: '失败', cancelled: '已取消',
  }
  return labels[status] ?? status
}

function formatTimestamp(value: string | number | null | undefined): string {
  if (value == null) return '—'
  const numeric = Number(value)
  const date = Number.isFinite(numeric)
    ? new Date(numeric < 10_000_000_000 ? numeric * 1000 : numeric)
    : new Date(value)
  return Number.isNaN(date.getTime()) ? '—' : date.toLocaleString('zh-CN', { hour12: false })
}

function isFailed(status: string | null | undefined): boolean {
  return status === 'failed' || status === 'cancelled'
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
                <td className={isFailed(run.status) ? 'font-medium text-destructive' : undefined}>{formatStatus(run.status)}</td>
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

function RunSummary({ run }: { run: Extract<CompressionBenchDetail, { available: true }>['run'] }) {
  const failed = isFailed(run.status)
  return (
    <section className={panel} aria-label="上下文压缩实验运行详情">
      <p className="text-xs font-medium text-primary">实验运行详情</p>
      <h2 className="mt-1 font-semibold">{run.name || run.runId}</h2>
      {run.name && <p className="font-mono text-xs text-muted-foreground">{run.runId}</p>}
      <p className="mt-2 text-xs">
        <strong className={failed ? 'font-semibold text-destructive' : 'font-semibold'}>{formatStatus(run.status)}</strong>
        {!failed && <span className="text-muted-foreground"> · 开始 {formatTimestamp(run.startedAt)} · 完成 {formatTimestamp(run.completedAt)} · 执行位置 {run.scene ?? '—'}</span>}
      </p>
      {failed && (
        <p role="alert" className="mt-2 text-xs text-destructive">
          实验已结束为「{formatStatus(run.status)}」。运行详情和指标不会保留失败诊断；请由管理员检查 Worker 日志或使用相同配置重新提交复现，未成功的部分不会伪造进度或结果。
        </p>
      )}
      <dl className="mt-3 grid grid-cols-2 gap-2 text-xs sm:grid-cols-4">
        <div><dt className="text-muted-foreground">实验套件</dt><dd className="break-all">{run.suite ?? '—'}</dd></div>
        <div><dt className="text-muted-foreground">执行位置</dt><dd className="break-all">{run.scene ?? '—'}</dd></div>
        <div><dt className="text-muted-foreground">数据集</dt><dd className="break-all">{run.datasetName ?? '—'}{run.datasetVersion ? ` (${run.datasetVersion})` : ''}</dd></div>
        <div><dt className="text-muted-foreground">模型</dt><dd className="break-all">{run.model ?? '—'}</dd></div>
      </dl>
      <p className="mt-3 text-xs text-muted-foreground">
        本实验由离线合成数据执行，不调用真实模型，不运行真实工作流。
      </p>
    </section>
  )
}

function LaunchSidebar({ onCreated, empty }: { onCreated: (runId: string) => void; empty: boolean }) {
  return (
    <aside aria-label="上下文压缩实验发起" className="space-y-3">
      {empty && (
        <div className={`${panel} border-primary/40 bg-primary/5`}>
          <h2 className="text-sm font-semibold text-primary">还没有实验</h2>
          <p className="mt-1 text-xs text-muted-foreground">从这里发起首次实验。运行会使用离线合成数据，不调用真实模型。</p>
        </div>
      )}
      <section className={panel}>
        <h2 className="text-sm font-semibold">发起实验</h2>
        <p className="mt-1 mb-3 text-xs text-muted-foreground">提交到独立 TraceComp Worker，提交后自动选中新实验。</p>
        <CompressionLaunch onCreated={onCreated} />
      </section>
    </aside>
  )
}

export default function ContextCompressionExperimentView() {
  const [nowSec, setNowSec] = useState(() => Math.floor(Date.now() / 1000))
  const [searchParams, setSearchParams] = useSearchParams()
  const queryClient = useQueryClient()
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
  const emptyList = !query.isLoading && !query.isError && query.data?.available === true && list?.rows.length === 0 && !list.hasMore && runOffset === 0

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
  const selectCreatedRun = (runId: string) => {
    // A fresh run can be created after this view mounted. Move the request upper
    // bound forward before invalidating so the server includes it immediately.
    setNowSec(Math.floor(Date.now() / 1000))
    updateBenchRoute({
      benchRunId: runId,
      benchRunOffset: null,
      benchCaseId: null,
      benchCaseOffset: null,
      benchMetricOffset: null,
    })
    void queryClient.invalidateQueries({ queryKey: ['compression-bench-runs'] })
  }

  return (
    <div className="min-w-0 space-y-4" aria-label="上下文压缩实验">
      <header className={`${panel} flex flex-wrap items-center justify-between gap-3`}>
        <div className="min-w-0">
          <h1 className="text-lg font-semibold">上下文压缩实验</h1>
          <p className="mt-1 text-xs text-muted-foreground">
            跨工作流查看实验运行、结果指标和 case 明细。实验使用离线合成数据，不调用真实模型，不运行真实工作流。
          </p>
        </div>
        <div className="flex items-center gap-1" aria-label="上下文压缩实验时间范围">
          {([1, 'yesterday', 7, 30] as const).map((value) => (
            <button key={value} type="button" aria-pressed={days === value} onClick={() => selectDays(value)} className={`rounded-md px-3 py-1.5 text-xs font-medium ${days === value ? 'bg-primary text-primary-foreground' : 'text-muted-foreground hover:bg-muted'}`}>
              {value === 1 ? '今天' : value === 'yesterday' ? '昨天' : `近 ${value} 天`}
            </button>
          ))}
        </div>
      </header>
      <div className="grid min-w-0 gap-4 xl:grid-cols-[minmax(0,1fr)_18rem]">
        <div className="min-w-0 space-y-4">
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
            : detail.data && (
              <div className="space-y-4">
                <RunSummary run={detail.data.run} />
                <ExperimentResults
                  key={selectedRunId}
                  data={detail.data}
                  selectedCaseId={selectedCaseId}
                  onSelectCase={(caseId) => updateBenchRoute({ benchRunId: selectedRunId, benchCaseId: caseId })}
                  caseOffset={caseOffset}
                  metricOffset={metricOffset}
                  onCasePageChange={(offset) => updateBenchRoute({ benchRunId: selectedRunId, benchCaseId: null, benchCaseOffset: offset ? String(offset) : null })}
                  onMetricPageChange={(offset) => updateBenchRoute({ benchRunId: selectedRunId, benchMetricOffset: offset ? String(offset) : null })}
                />
              </div>
            ))}
        </div>
        <LaunchSidebar onCreated={selectCreatedRun} empty={emptyList} />
      </div>
    </div>
  )
}
