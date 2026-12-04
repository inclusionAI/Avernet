import { useState } from 'react'
import { Link } from 'react-router-dom'
import type { AbnormalRunItem } from '../../../shared/abnormal-runs.js'
import { useAbnormalRuns } from '../../api/abnormal-runs'
import { formatTime } from '../../utils/time'
import EmptyState from '../EmptyState'

const secondaryButton = 'shrink-0 rounded-md border border-input bg-background px-3 py-2 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring disabled:cursor-not-allowed disabled:opacity-50'
const headingCell = 'whitespace-nowrap px-4 py-2.5 text-left text-xs font-medium text-muted-foreground'
const dataCell = 'px-4 py-3 align-top text-xs'

function formatElapsed(seconds: number) {
  if (!Number.isInteger(seconds)) return `${seconds} 秒`
  const hours = Math.floor(seconds / 3600)
  const minutes = Math.floor((seconds % 3600) / 60)
  return `${hours ? `${hours} 小时 ` : ''}${minutes} 分 ${seconds % 60} 秒`
}

function AbnormalRunRow({ item }: { item: AbnormalRunItem }) {
  const { runId, node, matchCount, workflowVersion, engine } = item
  return (
    <tr className="transition-colors hover:bg-muted/60">
      <td className={dataCell}>
        <Link
          to={`/runs/${encodeURIComponent(runId)}?from=workspace`}
          title="查看运行详情"
          className="whitespace-nowrap rounded-sm font-mono font-medium text-primary underline-offset-4 hover:underline focus-visible:outline-2 focus-visible:outline-ring"
        >{runId}</Link>
      </td>
      <td className={`${dataCell} min-w-40`}>
        {node.title && <p className="break-all font-medium text-foreground">{node.title}</p>}
        <p className={`break-all font-mono ${node.title ? 'mt-0.5 text-muted-foreground' : 'text-foreground'}`}>{node.id}</p>
        {matchCount > 1 && <p className="mt-1 text-warning-foreground">共 {matchCount} 个节点命中</p>}
      </td>
      <td className={`${dataCell} whitespace-nowrap tabular-nums text-foreground`}>第 {node.attempt} 次</td>
      <td className={`${dataCell} whitespace-nowrap tabular-nums text-muted-foreground`}>
        <time dateTime={new Date(node.startedAt * 1000).toISOString()}>{formatTime(node.startedAt)}</time>
      </td>
      <td className={`${dataCell} whitespace-nowrap font-semibold tabular-nums text-warning-foreground`}>{formatElapsed(node.elapsedSeconds)}</td>
      <td className={`${dataCell} whitespace-nowrap tabular-nums text-muted-foreground`}>
        {workflowVersion === -1 ? '未绑定发布版本' : (workflowVersion ?? '—')}
      </td>
      <td className={`${dataCell} whitespace-nowrap font-mono text-muted-foreground`}>{engine ?? '—'}</td>
    </tr>
  )
}

export default function AbnormalRunsPanel({ workflowId }: { workflowId: string }) {
  const [searchInput, setSearchInput] = useState('')
  const [query, setQuery] = useState('')
  const [cursors, setCursors] = useState<string[]>([])
  const cursor = cursors.at(-1) ?? null
  const { data, fetchStatus, isFetchedAfterMount, isError, error, refetch } = useAbnormalRuns(workflowId, query, cursor)
  const isScanning = fetchStatus !== 'idle'
  const status = !isScanning && error && 'status' in error ? error.status : undefined
  const accessDenied = status === 401 || status === 403
  // Never show cached evidence before a fresh read, including a scan paused offline.
  const scan = isFetchedAfterMount && !isScanning && !isError ? data : undefined
  const thresholdSeconds = isFetchedAfterMount ? data?.thresholdSeconds : undefined
  const threshold = thresholdSeconds === undefined ? null
    : thresholdSeconds % 60 === 0 ? `${thresholdSeconds / 60} 分钟` : `${thresholdSeconds} 秒`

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
          <h3 className="text-sm font-semibold text-foreground">长时间运行排查</h3>
          <p className="mt-1 text-xs leading-5 text-muted-foreground">
            流程和节点均在运行，且节点本次尝试{threshold === null ? '已达到服务端耗时阈值' : <>已运行至少 <strong className="font-semibold text-warning-foreground">{threshold}</strong></>}。仅供排查，不代表引擎已超时。
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2 text-xs text-muted-foreground">
          <span className="tabular-nums">
            扫描时间：{scan ? <time dateTime={new Date(scan.observedAt * 1000).toISOString()}>{formatTime(scan.observedAt)}</time> : '—'}
          </span>
          <button type="button" className={secondaryButton} disabled={isScanning || accessDenied} aria-busy={isScanning} onClick={() => showFirstPage(query)}>刷新</button>
        </div>
      </header>

      <form
        aria-label="异常流程搜索"
        onSubmit={(event) => { event.preventDefault(); if (!accessDenied) showFirstPage(searchInput.trim()) }}
        className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-3"
      >
        <input
          type="search"
          maxLength={120}
          aria-label="搜索异常流程"
          placeholder="搜索 Run ID / 节点名称 / 节点 ID"
          value={searchInput}
          onChange={(event) => setSearchInput(event.target.value)}
          disabled={accessDenied}
          className="min-w-0 flex-1 basis-56 rounded-md border border-input bg-background px-3 py-2 text-xs text-foreground placeholder:text-muted-foreground focus-visible:outline-2 focus-visible:outline-ring disabled:opacity-50 sm:max-w-sm"
        />
        <button type="submit" disabled={accessDenied} className="rounded-md bg-primary px-3 py-2 text-xs font-medium text-primary-foreground transition-opacity hover:opacity-90 focus-visible:outline-2 focus-visible:outline-ring disabled:opacity-50">搜索</button>
        <button
          type="button"
          disabled={accessDenied || (!searchInput && !query)}
          onClick={() => { setSearchInput(''); if (query) showFirstPage('') }}
          className="rounded-md px-3 py-2 text-xs text-muted-foreground hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring disabled:opacity-50"
        >清空搜索</button>
      </form>

      {isError && !isScanning ? (
        <div role="alert" className="px-4 py-10 text-center text-sm text-foreground">
          <p className="font-medium">{status === 403 ? '无权查看异常流程（403）' : status === 401 ? '登录身份未确认（401）' : status === 503 ? '异常流程扫描暂不可用（503）' : '异常流程加载失败'}</p>
          <p className="mt-1 text-xs text-muted-foreground">{status === 403 ? '请核对当前账号权限，确认后重新打开异常流程标签页。' : status === 401 ? '请重新登录后再打开此页。' : '请点击刷新，从第一页重新扫描。'}</p>
        </div>
      ) : !scan ? (
        <p role="status" className="px-4 py-10 text-center text-sm text-muted-foreground">{fetchStatus === 'paused' ? '等待网络恢复…' : '正在扫描异常流程…'}</p>
      ) : (
        <>
          {scan.items.length === 0 ? (
            <EmptyState
              title={cursor !== null ? '此页暂无结果' : query ? '没有匹配的异常流程' : '暂无异常流程'}
              description={cursor !== null ? '可返回上一页或刷新，获取最新扫描结果。' : query ? '请检查 Run ID、节点名称或节点 ID，或清空搜索。' : '本次扫描未发现达到排查阈值的运行。'}
            />
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full divide-y divide-border" aria-label="异常流程扫描结果">
                <thead className="bg-muted/50">
                  <tr>
                    {['Run ID', '耗时最长的命中节点', '尝试', '节点开始时间', '已运行', '版本', '引擎'].map((label) => (
                      <th key={label} scope="col" className={headingCell}>{label}</th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y divide-border">
                  {scan.items.map((item) => <AbnormalRunRow key={item.runId} item={item} />)}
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
