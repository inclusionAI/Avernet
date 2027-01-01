import { useEffect, useState } from 'react'
import { guardianRsiExperimentApi, type GuardianRsiExperimentView } from '../api/guardian-rsi-experiment'

const panel = 'rounded-2xl border border-input bg-card p-5 shadow-sm'

type Props = { workflowId?: string; globalMode?: boolean }

function percent(value: number | null): string {
  return value == null ? '—' : `${(value * 100).toFixed(1)}%`
}

function interval(value: GuardianRsiExperimentView['overall']['rescueRate']['confidenceInterval']): string {
  return value ? `[${percent(value.lower)}, ${percent(value.upper)}]` : '—'
}

export default function GuardianRsiExperimentPaperView({ workflowId, globalMode = false }: Props) {
  const [experiment, setExperiment] = useState<GuardianRsiExperimentView | null>(null)
  const [error, setError] = useState('')
  const scope = globalMode ? { scope: 'all' as const } : workflowId ? { workflowId } : null

  useEffect(() => {
    let active = true
    setExperiment(null)
    setError('')
    if (!scope) return () => { active = false }
    void guardianRsiExperimentApi.get(scope)
      .then(result => { if (active) setExperiment(result.experiment) })
      .catch(cause => { if (active) setError(cause instanceof Error ? cause.message : String(cause)) })
    return () => { active = false }
  }, [globalMode, workflowId])

  if (!scope) return null
  if (error) return <section className={`${panel} mt-6`} aria-label="Guardian RSI Experiment Paper View"><p className="text-sm text-destructive">证据包加载失败：{error}</p></section>
  if (!experiment) return <section className={`${panel} mt-6`} aria-label="Guardian RSI Experiment Paper View"><p role="status" className="text-sm text-muted-foreground">正在加载实验 Paper View…</p></section>

  const exportParams = { ...scope }
  const paired = experiment.pairedComparison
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
  </section>
}
