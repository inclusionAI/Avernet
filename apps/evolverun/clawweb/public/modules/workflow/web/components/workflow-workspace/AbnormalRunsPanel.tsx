import { useId, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  FLOW_THRESHOLD_DEFAULT_SECONDS, FLOW_THRESHOLD_MAX_SECONDS, FLOW_THRESHOLD_MIN_SECONDS,
  FLOW_THRESHOLD_STEP_SECONDS, NODE_THRESHOLD_SECONDS, isFlowThresholdSeconds,
  type AbnormalRunItem, type AbnormalRunKind,
} from '../../../shared/abnormal-runs.js'
import { useAbnormalRuns } from '../../api/abnormal-runs'
import { formatTime } from '../../utils/time'
import EmptyState from '../EmptyState'

const secondaryButton = 'shrink-0 rounded-md border border-input bg-background px-3 py-2 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring disabled:cursor-not-allowed disabled:opacity-50'
const field = 'rounded-md border border-input bg-background px-3 py-2 text-xs text-foreground focus-visible:outline-2 focus-visible:outline-ring disabled:opacity-50'
const headingCell = 'whitespace-nowrap px-4 py-2.5 text-left text-xs font-medium text-muted-foreground'
const dataCell = 'px-4 py-3 align-top text-xs'
const evidenceLabel = 'mt-0.5 text-muted-foreground'
const secondsPerHour = 3600
const thresholdPresets = [1, 3, 6, 12, 24]
const kinds: [AbnormalRunKind, string][] = [
  ['all', '全部异常'],
  ['node-long-running', '节点运行过久'],
  ['flow-no-running-node', '流程运行过久（无运行节点）'],
]

function formatElapsed(seconds: number) {
  if (!Number.isInteger(seconds)) return `${seconds} 秒`
  const hours = Math.floor(seconds / secondsPerHour)
  const minutes = Math.floor((seconds % secondsPerHour) / 60)
  return `${hours ? `${hours} 小时 ` : ''}${minutes} 分 ${seconds % 60} 秒`
}

function ScanTime({ value }: { value: number }) {
  return <time dateTime={new Date(value * 1000).toISOString()}>{formatTime(value)}</time>
}

function NodeIdentity({ title, id }: { title: string | null; id: string }) {
  return (
    <>
      {title && <p className="break-all font-medium text-foreground">{title}</p>}
      <p className={`break-all font-mono ${title ? evidenceLabel : 'text-foreground'}`}>{id}</p>
    </>
  )
}

function AbnormalRunRow({ item, mixed }: { item: AbnormalRunItem; mixed: boolean }) {
  const { runId, workflowVersion, engine } = item
  const isFlow = item.kind === 'flow-no-running-node'
  const evidence = isFlow ? item.flow : item.node
  const finished = isFlow ? item.flow.lastFinishedNode : null
  return (
    <tr className="transition-colors hover:bg-muted/60">
      <td className={dataCell}>
        <Link
          to={`/runs/${encodeURIComponent(runId)}?from=workspace`}
          title="查看运行详情"
          className="whitespace-nowrap rounded-sm font-mono font-medium text-primary underline-offset-4 hover:underline focus-visible:outline-2 focus-visible:outline-ring"
        >{runId}</Link>
      </td>
      <td className={dataCell}>
        <span className="inline-flex whitespace-nowrap rounded-full bg-primary/10 px-2 py-0.5 font-medium text-primary">运行中</span>
      </td>
      <td className={dataCell}>
        <span className={`inline-flex whitespace-nowrap rounded-full px-2 py-0.5 font-medium ${isFlow ? 'bg-warning/10 text-warning-foreground' : 'bg-secondary text-secondary-foreground'}`}>
          {isFlow ? '无运行节点' : '节点运行过久'}
        </span>
      </td>
      <td className={`${dataCell} min-w-40`}>
        {isFlow ? (
          <>
            <p className="font-medium text-foreground">{item.flow.runningNodeCount} 个节点在运行</p>
            {finished ? (
              <div className="mt-1">
                <p className="text-muted-foreground">最近结束的节点</p>
                <NodeIdentity {...finished} />
                <p className={`${evidenceLabel} tabular-nums`}>第 {finished.attempt} 次 · <ScanTime value={finished.completedAt} /> 结束</p>
              </div>
            ) : (
              <p className={evidenceLabel}>{item.flow.hasNodeHistory ? '有节点执行记录，但没有有效的节点结束记录' : '尚无节点执行记录'}</p>
            )}
          </>
        ) : (
          <>
            {mixed && <p className="text-muted-foreground">耗时最长的命中节点</p>}
            <NodeIdentity {...item.node} />
            <p className={`${evidenceLabel} tabular-nums`}>第 {item.node.attempt} 次</p>
            {item.matchCount > 1 && <p className="mt-1 text-warning-foreground">共 {item.matchCount} 个节点命中</p>}
          </>
        )}
      </td>
      <td className={`${dataCell} whitespace-nowrap tabular-nums`}>
        <p className="font-semibold text-warning-foreground">{formatElapsed(evidence.elapsedSeconds)}</p>
        {mixed && <p className={evidenceLabel}>{isFlow ? '流程耗时' : '节点耗时'}</p>}
      </td>
      <td className={`${dataCell} whitespace-nowrap tabular-nums text-muted-foreground`}>
        <ScanTime value={evidence.startedAt} />
        {mixed && <p className={evidenceLabel}>{isFlow ? '流程开始' : '节点开始'}</p>}
      </td>
      <td className={`${dataCell} whitespace-nowrap tabular-nums text-muted-foreground`}>
        {workflowVersion === -1 ? '未绑定发布版本' : (workflowVersion ?? '—')}
      </td>
      <td className={`${dataCell} whitespace-nowrap font-mono text-muted-foreground`}>{engine ?? '—'}</td>
    </tr>
  )
}

function FlowThresholdFilter({ value, disabled, onApply }: { value: number; disabled: boolean; onApply: (seconds: number) => void }) {
  const hours = value / secondsPerHour
  const [custom, setCustom] = useState(() => !thresholdPresets.includes(hours))
  const [draft, setDraft] = useState(String(hours))
  const [invalid, setInvalid] = useState(false)
  const input = useRef<HTMLInputElement>(null)
  const selectId = useId()
  const inputId = useId()
  const errorId = useId()
  const minHours = FLOW_THRESHOLD_MIN_SECONDS / secondsPerHour
  const maxHours = FLOW_THRESHOLD_MAX_SECONDS / secondsPerHour
  const stepHours = FLOW_THRESHOLD_STEP_SECONDS / secondsPerHour

  return (
    <form className="flex flex-wrap items-center gap-2" aria-label="流程运行阈值设置" noValidate onSubmit={(event) => {
      event.preventDefault()
      if (disabled || !custom || !input.current) return
      const seconds = input.current.valueAsNumber * secondsPerHour
      if (!isFlowThresholdSeconds(seconds)) {
        setInvalid(true)
        input.current.focus()
        return
      }
      onApply(seconds)
    }}>
      <label htmlFor={selectId} className="text-xs font-medium text-foreground">流程运行阈值</label>
      <select id={selectId} value={custom ? 'custom' : String(hours)} disabled={disabled} className={field} onChange={(event) => {
        const selected = event.target.value
        setCustom(selected === 'custom')
        setInvalid(false)
        if (selected === 'custom') setDraft(String(hours))
        else onApply(Number(selected) * secondsPerHour)
      }}>
        {thresholdPresets.map((preset) => <option key={preset} value={preset}>{preset} 小时</option>)}
        <option value="custom">自定义</option>
      </select>
      {custom && (
        <>
          <label htmlFor={inputId} className="text-xs text-muted-foreground">自定义小时数</label>
          <input
            ref={input} id={inputId} type="number" min={minHours} max={maxHours} step={stepHours} required
            value={draft} onChange={(event) => { setDraft(event.target.value); setInvalid(false) }}
            aria-invalid={invalid || undefined} aria-describedby={invalid ? errorId : undefined}
            disabled={disabled} className={`${field} w-24`}
          />
          <button type="submit" disabled={disabled} className={secondaryButton}>应用</button>
          {invalid && <p id={errorId} role="alert" className="basis-full text-xs text-destructive">请输入 {minHours}–{maxHours} 小时，步长 {stepHours} 小时。</p>}
        </>
      )}
    </form>
  )
}

export default function AbnormalRunsPanel({ workflowId }: { workflowId: string }) {
  const [kind, setKind] = useState<AbnormalRunKind>('all')
  const [flowThresholdSeconds, setFlowThresholdSeconds] = useState(FLOW_THRESHOLD_DEFAULT_SECONDS)
  const [searchInput, setSearchInput] = useState('')
  const [query, setQuery] = useState('')
  const [cursors, setCursors] = useState<string[]>([])
  const cursor = cursors.at(-1) ?? null
  const { data, fetchStatus, isFetchedAfterMount, isError, error, refetch } = useAbnormalRuns(workflowId, { kind, flowThresholdSeconds, query, cursor })
  const isScanning = fetchStatus !== 'idle'
  const status = !isScanning && error && 'status' in error ? error.status : undefined
  const accessDenied = status === 401 || status === 403
  // Never show cached evidence before a fresh read, including a scan paused offline.
  const scan = isFetchedAfterMount && !isScanning && !isError ? data : undefined
  const nodeSeconds = (isFetchedAfterMount ? data?.thresholdSeconds : undefined) ?? NODE_THRESHOLD_SECONDS
  const nodeThreshold = nodeSeconds % 60 === 0 ? `${nodeSeconds / 60} 分钟` : `${nodeSeconds} 秒`
  const flowThreshold = (scan?.flowThresholdSeconds ?? flowThresholdSeconds) / secondsPerHour
  const includesFlow = kind !== 'node-long-running'
  const includesNode = kind !== 'flow-no-running-node'
  const flowFilterRejected = status === 400 && includesFlow && cursor === null
  const errorHint = status === 403 ? '请核对当前账号权限，确认后重新打开异常流程标签页。'
    : status === 401 ? '请重新登录后再打开此页。'
    : flowFilterRejected ? '当前服务端可能尚不支持此筛选。可切换到「节点运行过久」继续排查，或稍后刷新重试。'
    : '请点击刷新，从第一页重新扫描。'
  const noSearchMatches = includesNode
    ? '请检查 Run ID、节点名称或节点 ID，或清空搜索。'
    : '请检查 Run ID 或最近结束的节点名称、节点 ID，也可清空搜索。'

  function showFirstPage(nextQuery: string) {
    if (cursor === null && nextQuery === query) {
      if (!isScanning) void refetch()
    } else {
      setCursors([])
      setQuery(nextQuery)
    }
  }

  return (
    <section aria-label="异常流程排查">
      <header className="flex flex-wrap items-center justify-between gap-x-6 gap-y-3 border-b border-border bg-muted/40 px-4 py-3.5">
        <div className="border-l-2 border-warning pl-3">
          <h3 className="text-sm font-semibold text-foreground">疑似卡住的流程</h3>
          <p className="mt-1 text-xs leading-5 text-muted-foreground">
            区分节点执行过久，以及没有节点在执行但流程迟迟未结束。仅供排查，不代表引擎已超时。
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2 text-xs text-muted-foreground">
          <span className="tabular-nums">
            扫描时间：{scan ? <ScanTime value={scan.observedAt} /> : '—'}
          </span>
          <button type="button" className={secondaryButton} disabled={isScanning || accessDenied} aria-busy={isScanning} onClick={() => showFirstPage(query)}>刷新</button>
        </div>
      </header>

      <div className="space-y-3 px-4 pt-3">
        <div role="group" aria-label="异常类型" className="inline-flex flex-wrap items-center gap-1 rounded-lg bg-muted p-1">
          {kinds.map(([value, label]) => (
            <button
              key={value} type="button" aria-pressed={kind === value} disabled={accessDenied}
              onClick={() => { if (value !== kind) { setCursors([]); setKind(value) } }}
              className={`rounded-md px-3 py-2 text-xs font-medium focus-visible:outline-2 focus-visible:outline-ring disabled:opacity-50 ${kind === value ? 'bg-background text-primary shadow-sm' : 'text-muted-foreground hover:text-foreground'}`}
            >{label}</button>
          ))}
        </div>
        {includesFlow && (
          <FlowThresholdFilter value={flowThresholdSeconds} disabled={accessDenied} onApply={(seconds) => {
            if (seconds !== flowThresholdSeconds) { setCursors([]); setFlowThresholdSeconds(seconds) }
          }} />
        )}
      </div>

      <form
        aria-label="异常流程搜索"
        onSubmit={(event) => { event.preventDefault(); if (!accessDenied) showFirstPage(searchInput.trim()) }}
        className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-3"
      >
        <input
          type="search"
          maxLength={120}
          aria-label="搜索异常流程"
          placeholder={includesNode ? '搜索 Run ID / 节点名称 / 节点 ID' : '搜索 Run ID / 最近结束的节点名称或 ID'}
          value={searchInput}
          onChange={(event) => setSearchInput(event.target.value)}
          disabled={accessDenied}
          className={`${field} min-w-0 flex-1 basis-56 placeholder:text-muted-foreground sm:max-w-sm`}
        />
        <button type="submit" disabled={accessDenied} className="rounded-md bg-primary px-3 py-2 text-xs font-medium text-primary-foreground transition-opacity hover:opacity-90 focus-visible:outline-2 focus-visible:outline-ring disabled:opacity-50">搜索</button>
        <button
          type="button"
          disabled={accessDenied || (!searchInput && !query)}
          onClick={() => { setSearchInput(''); if (query) showFirstPage('') }}
          className="rounded-md px-3 py-2 text-xs text-muted-foreground hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring disabled:opacity-50"
        >清空搜索</button>
      </form>

      <div className="space-y-1 border-b border-border bg-muted/40 px-4 py-2.5 text-xs leading-5 text-muted-foreground">
        {includesFlow && <p>无运行节点：流程仍在运行，当前运行节点为 0，且从流程开始算起已运行至少 <strong className="font-semibold text-warning-foreground">{flowThreshold} 小时</strong>。</p>}
        {includesNode && <p>节点运行过久：流程和节点均在运行，且节点本次尝试已运行至少 <strong className="font-semibold text-warning-foreground">{nodeThreshold}</strong>。</p>}
      </div>

      {isError && !isScanning ? (
        <div role="alert" className="px-4 py-10 text-center text-sm text-foreground">
          <p className="font-medium">{status === 403 ? '无权查看异常流程（403）' : status === 401 ? '登录身份未确认（401）' : status === 503 ? '异常流程扫描暂不可用（503）' : '异常流程加载失败'}</p>
          <p className="mt-1 text-xs text-muted-foreground">{errorHint}</p>
        </div>
      ) : !scan ? (
        <p role="status" className="px-4 py-10 text-center text-sm text-muted-foreground">{fetchStatus === 'paused' ? '等待网络恢复…' : '正在扫描异常流程…'}</p>
      ) : (
        <>
          {scan.items.length === 0 ? (
            <EmptyState
              title={cursor !== null ? '此页暂无结果' : query ? '没有匹配的异常流程' : '暂无异常流程'}
              description={cursor !== null ? '可返回上一页或刷新，获取最新扫描结果。' : query ? noSearchMatches : '本次扫描未发现达到排查阈值的运行。'}
            />
          ) : (
            <div role="region" aria-label="异常流程结果表，可横向滚动" tabIndex={0} className="overflow-x-auto focus-visible:outline-2 focus-visible:outline-ring">
              <table className="w-full divide-y divide-border" aria-label="异常流程扫描结果">
                <thead className="bg-muted/50">
                  <tr>
                    {['Run ID', '流程状态', '命中类型', kind === 'node-long-running' ? '耗时最长的命中节点' : '节点情况',
                      kind === 'all' ? '命中耗时' : includesFlow ? '流程已运行' : '节点已运行',
                      kind === 'all' ? '开始时间' : includesFlow ? '流程开始时间' : '节点开始时间', '版本', '引擎'].map((label) => (
                      <th key={label} scope="col" className={headingCell}>{label}</th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y divide-border">
                  {scan.items.map((item) => <AbnormalRunRow key={item.runId} item={item} mixed={kind === 'all'} />)}
                </tbody>
              </table>
            </div>
          )}
          {(cursor !== null || scan.nextCursor !== null) && (
            <nav aria-label="异常流程分页" className="flex flex-wrap items-center justify-end gap-2 border-t border-border px-4 py-2.5">
              <span className="mr-1 text-xs tabular-nums text-muted-foreground">第 {cursors.length + 1} 页</span>
              <button type="button" className={secondaryButton} disabled={cursor === null} onClick={() => setCursors(cursors.slice(0, -1))}>上一页</button>
              <button type="button" className={secondaryButton} disabled={scan.nextCursor === null} onClick={() => { if (scan.nextCursor !== null) setCursors([...cursors, scan.nextCursor]) }}>下一页</button>
            </nav>
          )}
        </>
      )}

      <p className="border-t border-border px-4 py-2.5 text-xs text-muted-foreground">只读视图 · 点击 Run ID 查看该次运行的详情，本页不会更改运行状态。</p>
    </section>
  )
}
