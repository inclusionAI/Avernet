import React, { useEffect, useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { guardianRsiApi, type GuardianRepairEpisode as RepairEpisode, type GuardianRepairEpisodeListItem as RepairEpisodeListItem, type GuardianRepairEpisodeStats as RepairEpisodeStats, type GuardianRepairEpisodeDetail, type GuardianMechanismRevision } from '../api/guardian-rsi'
import GuardianRsiExperimentPaperView from '../components/GuardianRsiExperimentPaperView'

function percent(value: number): string {
  return `${(value * 100).toFixed(1)}%`
}

function time(value: number): string {
  try { return new Date(value).toLocaleString() } catch { return String(value) }
}

function duration(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value) || value < 0) return '—'
  if (value < 1000) return `${value} ms`
  return `${(value / 1000).toFixed(1)} s`
}

function signedPercent(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return '—'
  return `${value >= 0 ? '+' : ''}${(value * 100).toFixed(1)}%`
}

function resolutionLabel(value: RepairEpisode['resolution']): string {
  return ({ rescued: '已救回', failed: '修复失败', 'not-applied': '未应用', 'analysis-degraded': '分析降级' })[value]
}

function resolutionClass(value: RepairEpisode['resolution']): string {
  return value === 'rescued'
    ? 'bg-emerald-50 text-emerald-700'
    : value === 'failed'
      ? 'bg-red-50 text-red-700'
      : 'bg-amber-50 text-amber-700'
}

function StatCard({ label, value, detail, tone = 'blue' }: { label: string; value: string | number; detail: string; tone?: 'blue' | 'green' | 'amber' | 'violet' }) {
  const styles = {
    blue: 'border-blue-100 bg-blue-50/70 text-blue-950',
    green: 'border-emerald-100 bg-emerald-50/70 text-emerald-950',
    amber: 'border-amber-100 bg-amber-50/70 text-amber-950',
    violet: 'border-violet-100 bg-violet-50/70 text-violet-950',
  }[tone]
  return <div className={`rounded-2xl border p-4 ${styles}`}><p className="text-xs font-medium opacity-70">{label}</p><p className="mt-2 text-2xl font-semibold">{value}</p><p className="mt-1 text-xs opacity-70">{detail}</p></div>
}

type GuardianRsiDashboardProps = {
  /** The workspace owns the selected workflow; URL state is only a standalone fallback. */
  workflowId?: string
  globalMode?: boolean
}

export default function GuardianRsiDashboard(props: GuardianRsiDashboardProps = {}) {
  const [searchParams] = useSearchParams()
  const requestedWorkflowId = props.workflowId ?? searchParams.get('workflowId') ?? undefined
  const globalMode = props.globalMode ?? (searchParams.get('scope') === 'all')
  // Global scope is authoritative: ignore a stale workflowId left by the workspace shell.
  const workflowId = globalMode ? undefined : requestedWorkflowId
  const scopeKey = globalMode ? 'global' : workflowId ? `workflow:${workflowId}` : 'none'
  const [loadedStats, setLoadedStats] = useState<RepairEpisodeStats | null>(null)
  const [loadedMechanisms, setLoadedMechanisms] = useState<GuardianMechanismRevision[]>([])
  const [dataScopeKey, setDataScopeKey] = useState<string | null>(null)
  const [episodes, setEpisodes] = useState<RepairEpisodeListItem[]>([])
  const [error, setError] = useState('')
  const [mechanismError, setMechanismError] = useState('')
  const [loading, setLoading] = useState(true)
  const [selectedEpisodeId, setSelectedEpisodeId] = useState<string | null>(null)
  const [selectedEpisode, setSelectedEpisode] = useState<GuardianRepairEpisodeDetail | null>(null)
  const [detailRevision, setDetailRevision] = useState(0)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState('')

  useEffect(() => {
    let active = true
    let inFlight = false
    setLoadedStats(null)
    setLoadedMechanisms([])
    setDataScopeKey(null)
    setEpisodes([])
    setError('')
    setMechanismError('')
    setSelectedEpisodeId(null)
    setSelectedEpisode(null)
    setDetailError('')
    if (!workflowId && !globalMode) {
      setLoading(false)
      return () => { active = false }
    }
    const load = async () => {
      if (!active || inFlight) return
      inFlight = true
      setLoading(true)
      try {
        const query = globalMode ? { scope: 'all' as const } : { workflowId }
        const [statsResult, episodeResult] = await Promise.all([
          guardianRsiApi.getStats(query),
          guardianRsiApi.listEpisodes({ ...query, limit: 30 }),
        ])
        if (!active) return
        setLoadedStats(statsResult.stats)
        setEpisodes(episodeResult.episodes)
        setDetailRevision((revision) => revision + 1)
        setError('')
        setDataScopeKey(scopeKey)
        if (typeof guardianRsiApi.getMechanisms === 'function') {
          try {
            const mechanismResult = await guardianRsiApi.getMechanisms(query)
            if (active) {
              setLoadedMechanisms(mechanismResult.mechanisms)
              setMechanismError('')
            }
          } catch (cause) {
            if (active) {
              setLoadedMechanisms([])
              setMechanismError(cause instanceof Error ? cause.message : String(cause))
            }
          }
        } else {
          setLoadedMechanisms([])
          setMechanismError('')
        }
      } catch (cause) {
        if (active) {
          setLoadedStats(null)
          setLoadedMechanisms([])
          setEpisodes([])
          setDataScopeKey(null)
          setError(cause instanceof Error ? cause.message : String(cause))
        }
      } finally {
        inFlight = false
        if (active) setLoading(false)
      }
    }
    setLoading(true)
    void load()
    const timer = window.setInterval(() => { void load() }, 10_000)
    return () => { active = false; window.clearInterval(timer) }
  }, [globalMode, scopeKey, workflowId])

  const stats = dataScopeKey === scopeKey ? loadedStats : null
  const mechanisms = dataScopeKey === scopeKey ? loadedMechanisms : []
  const visibleEpisodes = dataScopeKey === scopeKey ? episodes : []
  useEffect(() => {
    if (!selectedEpisodeId || dataScopeKey !== scopeKey) return
    let active = true
    setDetailLoading(true)
    setDetailError('')
    const query = globalMode ? { scope: 'all' as const } : { workflowId }
    void guardianRsiApi.getEpisode(selectedEpisodeId, query)
      .then(result => { if (active) setSelectedEpisode(result.episode) })
      .catch(cause => { if (active) { setSelectedEpisode(null); setDetailError(cause instanceof Error ? cause.message : String(cause)) } })
      .finally(() => { if (active) setDetailLoading(false) })
    return () => { active = false }
  }, [dataScopeKey, detailRevision, globalMode, selectedEpisodeId, scopeKey, workflowId])
  const actionRows = useMemo(() => [...(stats?.byAction ?? [])].sort((a, b) => b.succeeded - a.succeeded), [stats])
  const runtimeRescueRate = stats?.rescueRate ?? (stats && (stats.rescued + stats.failed) > 0
    ? stats.rescued / (stats.rescued + stats.failed)
    : 0)

  return <main className="mx-auto max-w-7xl px-4 py-7 sm:px-6 lg:px-8">
    <div className="flex flex-wrap items-start justify-between gap-4">
      <div>
        <p className="text-xs font-medium uppercase tracking-[0.18em] text-blue-600">ClawMind × Workflow Guardian</p>
        <h1 className="mt-2 text-2xl font-semibold text-gray-950">Guardian RSI 运行时护航</h1>
        <p className="mt-2 max-w-3xl text-sm leading-6 text-gray-600">观察实时救援、验证 lesson 命中和后续失败。这里的“已救回”只代表当前运行被恢复，不等同于 Workflow 已发布新版本。</p>
      </div>
      <div className="rounded-xl border border-gray-200 bg-white px-3 py-2 text-xs text-gray-500">{workflowId ? `Workflow：${workflowId}` : globalMode ? '全局视图（仅管理员）' : '未指定 Workflow'} · 每 10 秒刷新</div>
    </div>

    {!workflowId && !globalMode && <div role="status" className="mt-5 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-800">请通过 <code className="rounded bg-amber-100 px-1">?workflowId=…</code> 打开一个 Workflow 的 Guardian RSI 视图；全局视图需要显式使用 <code className="rounded bg-amber-100 px-1">?scope=all</code> 且仅管理员可访问。</div>}
    {error && <div role="alert" className="mt-5 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">加载 Guardian RSI 数据失败：{error}</div>}
    {loading && !stats && <div role="status" className="mt-8 text-sm text-gray-500">正在加载运行时救援数据…</div>}

    {(stats || mechanisms.length > 0 || mechanismError) && <section aria-label="Guardian mechanism registry" className="mt-6 rounded-2xl border border-indigo-200 bg-indigo-50/50 p-5 shadow-sm">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div><h2 className="font-semibold text-gray-900">Guardian Mechanism Registry</h2><p className="mt-1 text-xs text-gray-600">当前可观测的 Guardian 策略版本；ClawWeb 只读展示，不执行自动晋升。</p></div>
        <span className="rounded-full bg-white px-2.5 py-1 text-xs font-medium text-indigo-700">{mechanisms.length} 个版本</span>
      </div>
      {mechanismError && <p role="status" className="mt-3 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">机制登记读取失败，已保留统计和救援记录：{mechanismError}</p>}
      <div className="mt-4 grid gap-3 md:grid-cols-2 xl:grid-cols-3">
        {mechanisms.map((mechanism) => <div key={`${mechanism.mechanismId}:${mechanism.revision}:${mechanism.workflowId ?? 'global'}`} className="rounded-xl border border-white bg-white px-4 py-3">
          <div className="flex items-center justify-between gap-3"><span className="font-mono text-sm text-gray-900">{mechanism.mechanismId}@{mechanism.revision}</span><span className="rounded-full bg-indigo-100 px-2 py-0.5 text-[11px] font-medium text-indigo-800">{mechanism.status}</span></div>
          <p className="mt-2 text-xs text-gray-500">范围：{mechanism.workflowId ?? '全局 baseline'}</p>
          <p className="mt-1 truncate font-mono text-[11px] text-gray-400" title={mechanism.policyDigest}>policy {mechanism.policyDigest}</p>
        </div>)}
        {mechanisms.length === 0 && <p className="text-sm text-gray-500">当前范围尚未注册 Guardian mechanism。</p>}
      </div>
    </section>}

    <GuardianRsiExperimentPaperView workflowId={workflowId} globalMode={globalMode} />

    {stats && <>
      <section className="mt-6 grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <StatCard label="Runtime Rescue Rate" value={percent(runtimeRescueRate)} detail={`${stats.rescued} 次救回 / ${stats.rescued + stats.failed} 次适用失败`} tone="green" />
        <StatCard label="Repair Success Rate" value={percent(stats.successRate)} detail={`${stats.succeeded} 次修复后成功 / ${stats.applied} 次已应用`} tone="blue" />
        <StatCard label="Lesson Precision" value={percent(stats.lessonPrecision)} detail={`${stats.lessonPrecisionNumerator} / ${stats.lessonPrecisionDenominator} 个 settled lesson 命中`} tone="violet" />
        <StatCard label="Failure-Signature Recurrence" value={percent(stats.failureSignatureRecurrenceRate)} detail={`${stats.failureSignatureRecurrenceNumerator} / ${stats.failureSignatureRecurrenceDenominator} 个救回后再次出现`} tone="amber" />
        <StatCard label="Time to Recovery" value={duration(stats.timeToRecoveryMs)} detail={`${stats.timeToRecoveryMsDenominator} 个可配对的 proposal → rescue`} tone="violet" />
        <StatCard label="Recovery P50 / P95" value={`${duration(stats.timeToRecoveryP50Ms)} / ${duration(stats.timeToRecoveryP95Ms)}`} detail="匹配 proposal → rescue 的恢复时延分位数" tone="violet" />
        <StatCard label="Learning Gain" value={signedPercent(stats.learningGain)} detail="candidate rescue rate − baseline rescue rate" tone="green" />
        <StatCard label="Blast Radius" value={`${stats.blastRadiusWorkflowCount ?? "—"} / ${stats.blastRadiusBotCount ?? "—"} / ${stats.blastRadiusRunCount ?? "—"}`} detail="workflow / bot / run 去重计数" tone="amber" />
        <StatCard label="Fallback Rate" value={percent(stats.fallbackRate)} detail={`${stats.fallbackNumerator} / ${stats.fallbackDenominator} 个 episode 分析降级`} tone="amber" />
        <StatCard label="Cost per Rescue" value={duration(stats.costPerRescueMs)} detail="以 Guardian analysis latency 作为计算成本代理" tone="blue" />
      </section>

      <section className="mt-6 grid gap-5 lg:grid-cols-[1.1fr_0.9fr]">
        <div className="rounded-2xl border border-gray-200 bg-white p-5 shadow-sm">
          <div className="flex items-center justify-between"><div><h2 className="font-semibold text-gray-900">Repair Action Pareto</h2><p className="mt-1 text-xs text-gray-500">按动作统计命中、应用与成功数量</p></div><span className="text-xs text-gray-400">总 episode：{stats.total}</span></div>
          <div className="mt-4 space-y-3">
            {actionRows.length === 0 && <p className="py-6 text-center text-sm text-gray-400">还没有 Guardian episode</p>}
            {actionRows.map((row) => <div key={row.action} className="rounded-xl bg-gray-50 px-3 py-2.5"><div className="flex items-center justify-between text-sm"><span className="font-mono text-gray-800">{row.action}</span><span className="text-gray-500">成功 {row.succeeded} / 应用 {row.applied} / 总计 {row.total}</span></div><div className="mt-2 h-1.5 overflow-hidden rounded-full bg-gray-200"><div className="h-full rounded-full bg-blue-500" style={{ width: `${row.total ? Math.min(100, row.succeeded / row.total * 100) : 0}%` }} /></div></div>)}
          </div>
        </div>
        <div className="rounded-2xl border border-gray-200 bg-white p-5 shadow-sm">
          <h2 className="font-semibold text-gray-900">RSI 闭环状态</h2>
          <div className="mt-4 space-y-3 text-sm">
            <div className="flex justify-between border-b border-gray-100 pb-3"><span className="text-gray-500">建议阶段</span><strong>{stats.proposed} 条</strong></div>
            <div className="flex justify-between border-b border-gray-100 pb-3"><span className="text-gray-500">结算阶段</span><strong>{stats.settled} 条</strong></div>
            <div className="flex justify-between border-b border-gray-100 pb-3"><span className="text-gray-500">救援成功</span><strong className="text-emerald-600">{stats.rescued} 条</strong></div>
            <div className="flex justify-between"><span className="text-gray-500">仍需慢环验证</span><strong>{stats.unverified} 条</strong></div>
          </div>
          <p className="mt-5 rounded-xl bg-indigo-50 px-3 py-2.5 text-xs leading-5 text-indigo-800">下一步：从 settled episode 生成离线 replay，经过 holdout 和 canary 后，才允许提升为 Workflow candidate 或 Guardian mechanism candidate。</p>
        </div>
      </section>

      <section className="mt-6 rounded-2xl border border-gray-200 bg-white shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-gray-100 px-5 py-4"><div><h2 className="font-semibold text-gray-900">最近 Repair Episodes</h2><p className="mt-1 text-xs text-gray-500">只展示脱敏运行证据，不展示 prompt、模型原始推理或业务 payload。</p></div><span className="text-xs text-gray-400">{visibleEpisodes.length} 条</span></div>
        <div className="overflow-x-auto"><table className="w-full min-w-[900px] text-left text-xs"><thead className="bg-gray-50 text-gray-500"><tr><th className="px-5 py-3 font-medium">时间</th><th className="px-5 py-3 font-medium">Workflow / Node</th><th className="px-5 py-3 font-medium">Failure signature</th><th className="px-5 py-3 font-medium">Action</th><th className="px-5 py-3 font-medium">Lesson</th><th className="px-5 py-3 font-medium">结果</th></tr></thead><tbody className="divide-y divide-gray-100">{visibleEpisodes.map((episode) => <tr key={episode.episodeId} className={`text-gray-700 ${selectedEpisodeId === episode.episodeId ? 'bg-blue-50/50' : ''}`}><td className="whitespace-nowrap px-5 py-3">{time(episode.createdAt)}</td><td className="px-5 py-3"><div className="font-medium">{episode.workflowId}</div><div className="mt-0.5 font-mono text-[11px] text-gray-400">{episode.nodeId} · attempt {episode.attempt}/{episode.maxAttempts}</div></td><td className="max-w-[260px] truncate px-5 py-3 font-mono text-[11px]" title={episode.failureSignature}>{episode.failureSignature}</td><td className="px-5 py-3 font-mono text-[11px]">{episode.action}</td><td className="px-5 py-3">{episode.lessonIdHit ?? <span className="text-gray-400">model fallback</span>}</td><td className="px-5 py-3"><button type="button" className="text-left" onClick={() => setSelectedEpisodeId(episode.episodeId)}><span className={`inline-flex rounded-full px-2 py-1 font-medium ${resolutionClass(episode.resolution)}`}>{resolutionLabel(episode.resolution)}</span><div className="mt-1 text-[11px] text-blue-600">查看脱敏详情</div></button><div className="mt-1 text-[11px] text-gray-400">{episode.phase} · {episode.executorType}</div></td></tr>)}{visibleEpisodes.length === 0 && <tr><td colSpan={6} className="px-5 py-12 text-center text-sm text-gray-400">暂无运行时数据；下一次 Guardian 分析完成后会显示在这里。</td></tr>}</tbody></table></div>
      </section>

      {selectedEpisodeId && <section aria-label="Repair Episode detail" className="mt-6 rounded-2xl border border-blue-200 bg-blue-50/40 p-5 shadow-sm">
        <div className="flex items-start justify-between gap-4"><div><h2 className="font-semibold text-gray-900">Repair Episode 脱敏详情</h2><p className="mt-1 text-xs text-gray-500">仅显示 allowlist telemetry；不包含 prompt、reasoning、业务 payload 或密钥。</p></div><button type="button" className="text-sm text-blue-700" onClick={() => { setSelectedEpisodeId(null); setSelectedEpisode(null) }}>关闭</button></div>
        {detailLoading && <p role="status" className="mt-4 text-sm text-gray-600">正在加载详情…</p>}
        {detailError && <p role="alert" className="mt-4 text-sm text-red-700">详情加载失败：{detailError}</p>}
        {selectedEpisode && <dl className="mt-4 grid gap-3 text-sm sm:grid-cols-2 lg:grid-cols-4"><div><dt className="text-xs text-gray-500">Episode</dt><dd className="mt-1 font-mono text-xs">{selectedEpisode.episodeId}</dd></div><div><dt className="text-xs text-gray-500">Workflow / Node</dt><dd className="mt-1">{selectedEpisode.workflowId} / {selectedEpisode.nodeId}</dd></div><div><dt className="text-xs text-gray-500">Resolution</dt><dd className="mt-1">{resolutionLabel(selectedEpisode.resolution)}</dd></div><div><dt className="text-xs text-gray-500">Analysis latency</dt><dd className="mt-1">{duration(selectedEpisode.analysisLatencyMs ?? 0)}</dd></div><div className="sm:col-span-2 lg:col-span-4"><dt className="text-xs text-gray-500">Failure signature</dt><dd className="mt-1 break-all font-mono text-xs">{selectedEpisode.failureSignature}</dd></div></dl>}
      </section>}
    </>}
  </main>
}
