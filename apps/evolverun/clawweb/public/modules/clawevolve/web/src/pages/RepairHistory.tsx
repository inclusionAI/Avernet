import React, { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { runtimeRepairApi, type RuntimeRepairTask } from '../api/runtime-repair'
import { Icon } from './evolve/common'
import { formatStepTime } from './evolve/helpers'

type Evidence = RuntimeRepairTask['evidence'][number]
type Entry = RuntimeRepairTask['timeline'][number]

const sources: Record<string, string> = {
  runtime_inspect: '检查运行环境', trajectory_read: '读取执行轨迹', session_read: '读取原会话',
  logs_search: '查询日志', retry_message: '重试消息', apply_action: '执行操作',
  reconcile_write: '核实写入结果', knowledge_read: '查阅手册',
}
const operations: Record<string, string> = {
  fs_list: '列出目录', fs_stat: '检查文件或目录', fs_read: '读取文件',
  shell: '执行命令', mcp_list: '检查 MCP 配置',
}
const events: Record<string, string> = {
  created: '创建任务', handbook: '查阅手册', assessment: '问题评估', message: '消息处理',
  observation: '核验结果', plan: '制定方案', owner_decision: '负责人反馈', operation: '执行操作',
  waiting: '等待处理', resumed: '继续修复', execution: '任务执行', notification: '发送通知',
  result: '修复结果', annotation: '效果反馈', termination: '结束任务',
}

function parseExcerpt(text: string): unknown {
  // The server caps excerpts at 2,000 characters, sometimes midway through JSON.
  try { return JSON.parse(text) }
  catch { return text }
}

const output = 'mt-2 max-h-64 overflow-auto whitespace-pre-wrap break-all rounded-md bg-muted p-3 text-xs leading-5'

function ToolRecord({ taskId, callId }: { taskId: string; callId: string }) {
  const call = useMutation({ mutationFn: () => runtimeRepairApi.toolCall(taskId, callId) })
  if (call.isSuccess) return <details className="min-w-0 max-w-full" open>
    <summary className="cursor-pointer text-primary">调用记录</summary>
    <pre className={output}>{JSON.stringify(call.data, null, 2)}</pre>
  </details>
  return <div>
    <button className="text-primary hover:underline" disabled={call.isPending} onClick={() => call.mutate()}>
      {call.isPending ? '正在读取…' : '查看调用记录'}
    </button>
    {call.error && <p role="alert" className="text-destructive">{call.error.message}</p>}
  </div>
}

function EvidenceDetails({ taskId, item, number, excerpt }: Reference & { taskId: string; excerpt: unknown }) {
  const [expanded, setExpanded] = useState(false)
  return <>
    <div className="mt-1 flex flex-wrap items-start gap-x-4 text-xs leading-6">
      <button className="inline-flex items-center gap-1 text-primary hover:underline" aria-expanded={expanded}
        onClick={() => setExpanded(!expanded)}>
        {expanded ? '收起证据' : '查看证据'} {number}
        <Icon name="arrow" className={'size-3 ' + (expanded ? '-rotate-90' : 'rotate-90')} />
      </button>
      {item.tool_call_id && <ToolRecord taskId={taskId} callId={item.tool_call_id} />}
    </div>
    {expanded && <div className="mt-2">
      <p className="break-all text-xs text-muted-foreground">{item.source} · {item.location}</p>
      <pre className={output}>{typeof excerpt === 'string' ? item.excerpt : JSON.stringify(excerpt, null, 2)}</pre>
    </div>}
  </>
}

type Reference = { item: Evidence; number: number }

function CallStatus({ status }: { status: unknown }) {
  switch (status) {
    case 'succeeded':
    case 'success': return <span className="text-xs text-success">调用成功</span>
    case 'failed': return <span className="text-xs text-destructive">调用失败</span>
    case 'unknown': return <span className="text-xs text-warning-foreground">调用结果未知</span>
    case 'canceled': return <span className="text-xs text-muted-foreground">调用已取消</span>
    default: return null
  }
}

function HistoryRow({ taskId, event, reference }: {
  taskId: string; event?: Entry; reference?: Reference
}) {
  const item = reference?.item
  const excerpt = item && parseExcerpt(item.excerpt)
  const data = excerpt && typeof excerpt === 'object' ? excerpt as Record<string, unknown> : {}
  const source = item?.source ?? event?.payload.tool_name
  const operation = typeof data.operation === 'string' && operations[data.operation]
  const title = operation || (source && sources[source]) || (event && events[event.kind]) || '检查记录'
  const status = event?.payload.status ?? data.status
  const time = event?.at_ms ?? (typeof data.recorded_at_ms === 'number' ? data.recorded_at_ms : undefined)
  const summary = event?.summary
  return <li id={item && 'evidence-' + item.evidence_id} tabIndex={item ? -1 : undefined}
    className="group relative flex scroll-mt-8 gap-3 pb-5 last:pb-0 target:bg-primary/5">
    <span aria-hidden className="absolute inset-y-0 left-3 border-l border-border group-last:hidden" />
    <span className="relative grid size-6 shrink-0 place-items-center rounded-full bg-muted text-muted-foreground">
      <Icon name={item ? 'code' : 'clock'} className="size-3.5" />
    </span>
    <div className="min-w-0 flex-1">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="font-medium">{title}</span>
        {source && <CallStatus status={status} />}
        {typeof data.durationMs === 'number' && <span className="text-xs text-muted-foreground">{data.durationMs} ms</span>}
        {time != null && <time className="ml-auto text-xs tabular-nums text-muted-foreground">{formatStepTime(time)}</time>}
      </div>
      {summary && summary !== source && summary !== title &&
        <p className="whitespace-pre-wrap text-muted-foreground">{summary}</p>}
      {status === 'failed' && data.operation === 'fs_stat' && typeof data.stderr === 'string' &&
        data.stderr.includes('No such file or directory') && <p className="text-muted-foreground">未找到目标文件或目录</p>}
      {event?.payload.feedback && <p>{event.payload.feedback}</p>}
      {reference && <EvidenceDetails taskId={taskId} excerpt={excerpt} {...reference} />}
    </div>
  </li>
}

export function RepairHistory({ task }: { task: RuntimeRepairTask }) {
  const remaining = new Map(task.evidence.map((item, i) => [item.evidence_id, { item, number: i + 1 }]))
  const rows = task.timeline.map(event => {
    const id = event.payload.evidence_id
    const reference = id ? remaining.get(id) : undefined
    if (id) remaining.delete(id)
    return <HistoryRow key={event.event_id} taskId={task.taskId} event={event} reference={reference} />
  })
  return <ol>
    {rows}
    {Array.from(remaining, ([id, reference]) =>
      <HistoryRow key={id} taskId={task.taskId} reference={reference} />)}
  </ol>
}
