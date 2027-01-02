import { useEffect, useState, type FormEvent } from 'react'
import { guardianRsiExperimentApi, type GuardianRsiExperimentView } from '../api/guardian-rsi-experiment'

import GuardianRsiPairEvidence from './GuardianRsiPairEvidence'

const panel = 'rounded-2xl border border-input bg-card p-5 shadow-sm'

type Props = { workflowId?: string; globalMode?: boolean }
type TimeRange = { fromMs?: number; toMs?: number; requestId: number }

function dateBoundary(value: string, endOfDay: boolean): number | undefined {
  if (!value) return undefined
  const normalized = value.length === 10
    ? `${value}T${endOfDay ? '23:59:59.999' : '00:00:00.000'}`
    : value
  const parsed = new Date(normalized).getTime()
  return Number.isFinite(parsed) ? parsed : undefined
}

function percent(value: number | null): string {
  return value == null ? '—' : `${(value * 100).toFixed(1)}%`
}

function interval(value: GuardianRsiExperimentView['overall']['rescueRate']['confidenceInterval']): string {
  return value ? `[${percent(value.lower)}, ${percent(value.upper)}]` : '—'
}

export default function GuardianRsiExperimentPaperView({ workflowId, globalMode = false }: Props) {
  if (!globalMode && !workflowId) return null
  return <ScopedPaperView key={globalMode ? 'global' : `workflow:${workflowId}`} workflowId={globalMode ? undefined : workflowId} globalMode={globalMode} />
}

function ScopedPaperView({ workflowId, globalMode }: Props) {
  const [result, setResult] = useState<{ key: string; experiment?: GuardianRsiExperimentView; error?: string } | null>(null)
  const [fromDate, setFromDate] = useState('')
  const [toDate, setToDate] = useState('')
  const [range, setRange] = useState<TimeRange>({ requestId: 0 })
  const [rangeError, setRangeError] = useState('')
  const baseScope = globalMode ? { scope: 'all' as const } : workflowId ? { workflowId } : null
  const scope = baseScope
    ? { ...baseScope, ...(range.fromMs === undefined ? {} : { fromMs: range.fromMs }), ...(range.toMs === undefined ? {} : { toMs: range.toMs }) }
    : null

  const requestKey = JSON.stringify([globalMode, globalMode ? null : workflowId, range.fromMs, range.toMs, range.requestId])
  const experiment = result?.key === requestKey ? result.experiment : null
  const error = result?.key === requestKey ? result.error : null

  useEffect(() => {
    let active = true
    if (!scope) return () => { active = false }
    void guardianRsiExperimentApi.get(scope)
      .then(result => { if (active) setResult({ key: requestKey, experiment: result.experiment }) })
      .catch(cause => { if (active) setResult({ key: requestKey, error: cause instanceof Error ? cause.message : String(cause) }) })
    return () => { active = false }
  }, [requestKey])

  if (!baseScope) return null
  const applyRange = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const fromMs = dateBoundary(fromDate, false)
    const toMs = dateBoundary(toDate, true)
    if ((fromDate && fromMs === undefined) || (toDate && toMs === undefined)) {
      setRangeError('请输入有效的时间范围')
      return
    }
    if (fromMs !== undefined && toMs !== undefined && fromMs > toMs) {
      setRangeError('开始时间不能晚于结束时间')
      return
    }
    setRangeError('')
    setRange(previous => ({
      requestId: previous.requestId + 1,
      ...(fromMs === undefined ? {} : { fromMs }),
      ...(toMs === undefined ? {} : { toMs }),
    }))
  }
  const clearRange = () => {
    setFromDate('')
    setToDate('')
    setRangeError('')
    setRange(previous => ({ requestId: previous.requestId + 1 }))
  }
  const rangeControls = <form onSubmit={applyRange} className="mt-4 flex flex-wrap items-end gap-3 rounded-xl border border-input bg-muted/40 px-3 py-3" aria-label="Guardian RSI experiment time range">
    <label className="text-xs text-muted-foreground">开始时间<input type="datetime-local" value={fromDate} onChange={event => setFromDate(event.target.value)} className="mt-1 block rounded-md border border-input bg-background px-2 py-1.5 text-sm text-foreground" /></label>
    <label className="text-xs text-muted-foreground">结束时间<input type="datetime-local" value={toDate} onChange={event => setToDate(event.target.value)} className="mt-1 block rounded-md border border-input bg-background px-2 py-1.5 text-sm text-foreground" /></label>
    <button type="submit" className="rounded-md bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground">重新查询</button>
    <button type="button" onClick={clearRange} className="rounded-md border border-input bg-background px-3 py-1.5 text-xs font-medium text-foreground">清除范围</button>
    <span className="text-[11px] text-muted-foreground">可精确到分钟；查询与证据导出使用同一时间范围</span>
    {rangeError && <span role="alert" className="basis-full text-xs text-destructive">{rangeError}</span>}
  </form>

  if (error) return <section className={`${panel} mt-6`} aria-label="Guardian RSI Experiment Paper View"><h2 className="font-semibold text-foreground">Experiment / Paper View</h2>{rangeControls}<p className="mt-3 text-sm text-destructive">证据包加载失败：{error}</p></section>
  if (!experiment) return <section className={`${panel} mt-6`} aria-label="Guardian RSI Experiment Paper View"><h2 className="font-semibold text-foreground">Experiment / Paper View</h2>{rangeControls}<p role="status" className="mt-3 text-sm text-muted-foreground">正在加载实验 Paper View…</p></section>

  const exportParams = { ...scope }
  const paired = experiment.pairedComparison
  const assignment = experiment.assignment ?? {
    source: 'derived-contract' as const,
    recorded: false,
    experimentId: null,
    manifestDigest: null,
    mechanismRevisionIds: [],
    consistent: false,
  }
  return <section className={`${panel} mt-6`} aria-label="Guardian RSI Experiment Paper View">
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div>
        <h2 className="font-semibold text-foreground">Experiment / Paper View</h2>
        <p className="mt-1 text-xs text-muted-foreground">只读证据包；未持久化的实验配置和未分组 episode 不会被补造。</p>
      </div>
      <div className="flex flex-wrap gap-2" aria-label="Guardian RSI evidence exports">
        {([
          ['json', 'JSON evidence package'],
          ['csv', 'CSV episodes'],
          ['manifest', 'Artifact manifest'],
          ['config', 'Experiment config'],
        ] as const).map(([format, label]) => <a key={format} href={guardianRsiExperimentApi.exportUrl({ ...exportParams, format })} download className="rounded-md border border-input px-2.5 py-1.5 text-xs font-medium text-primary hover:bg-muted">{label}</a>)}
      </div>
    </div>
    {rangeControls}
    <div className="mt-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
      <div className="rounded-xl bg-muted px-3 py-3"><p className="text-xs text-muted-foreground">Overall rescue rate</p><p className="mt-1 font-semibold">{percent(experiment.overall.rescueRate.value)}</p><p className="text-[11px] text-muted-foreground">95% CI {interval(experiment.overall.rescueRate.confidenceInterval)}</p></div>
      {(['baseline', 'candidate'] as const).map(arm => <div key={arm} className="rounded-xl bg-muted px-3 py-3"><p className="text-xs text-muted-foreground">{arm} rescue rate</p><p className="mt-1 font-semibold">{percent(experiment.cohorts[arm].rescueRate.value)}</p><p className="text-[11px] text-muted-foreground">95% CI {interval(experiment.cohorts[arm].rescueRate.confidenceInterval)}</p></div>)}
      <div className="rounded-xl bg-muted px-3 py-3"><p className="text-xs text-muted-foreground">Paired effect (candidate − baseline)</p><p className="mt-1 font-semibold">{percent(paired.effect)}</p><p className="text-[11px] text-muted-foreground">95% CI {interval(paired.confidenceInterval)}</p></div>
    </div>
    <div className="mt-3 flex flex-wrap gap-x-5 gap-y-1 text-xs text-muted-foreground">
      <span>availability: {experiment.availability.status}</span>
      <span>assigned: {experiment.availability.assignedEpisodes}</span>
      <span>unassigned: {experiment.availability.unassignedEpisodes}</span>
      <span>pairs: {paired.comparablePairCount}/{paired.pairCount}</span>
      <span>artifact refs: {experiment.references.artifactRefs.length}</span>
    </div>
    <GuardianRsiPairEvidence key={requestKey} pairs={paired.pairs} workflowId={baseScope.workflowId ?? null} />
    <div className="mt-3 rounded-xl border border-input bg-muted/50 px-3 py-2.5 text-xs text-muted-foreground" aria-label="Guardian RSI immutable experiment binding">
      <div className="flex flex-wrap gap-x-5 gap-y-1">
        <span>binding evidence: {assignment.recorded ? '已记录' : '未确认'}</span>
        <span>experimentId: <code>{assignment.experimentId ?? '—'}</code></span>
        <span>manifestDigest: <code>{assignment.manifestDigest ?? '—'}</code></span>
        <span>mechanism revisions: {assignment.mechanismRevisionIds.length || '—'}</span>
      </div>
      {assignment.source === 'inconsistent' && <p className="mt-1 text-destructive">检测到 episode 的不可变实验绑定不一致；统计仍只读展示，不视为可复现实验配置。</p>}
    </div>
  </section>
}
