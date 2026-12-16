import React from 'react'
import { useQuery } from '@tanstack/react-query'
import { runtimeRepairApi, type RuntimeRepairTask } from '../api/runtime-repair'
import { formatStepTime } from './evolve/helpers'

type Fields = Record<string, unknown>
const fields = (value: unknown): Fields =>
  value && typeof value === 'object' && !Array.isArray(value) ? value as Fields : {}
const list = (value: unknown): unknown[] => Array.isArray(value) ? value : []
const text = (value: unknown) => typeof value === 'string' ? value.trim() : ''
const maskedFields = /password|passwd|token|secret|credential|authorization|cookie|api[-_]?key|private[-_]?key|access[-_]?key|^(headers|env|args)$/i

function mask(value: string) {
  return value.replace(/-----BEGIN [^-]*PRIVATE KEY-----[\s\S]*?(?:-----END [^-]*PRIVATE KEY-----|$)/g, '••••')
    .replace(/(https?:\/\/)[^/\s@]+@/gi, '$1')
    .replace(/\b(Bearer|Basic)\s+[^\s"']+/gi, '$1 ••••')
    .replace(/((?:password|passwd|token|secret|api[-_]?key|authorization|cookie)["']?\s*[:=]\s*).*/gi, '$1••••')
}

function maskConfigText(value: string) {
  return mask(value.replace(/(https?:\/\/[^?\s]+)\?\S+/gi, '$1'))
}

function pretty(value: string, log = false) {
  try {
    const data = JSON.parse(value)
    if (data && typeof data === 'object') {
      return JSON.stringify(data, (key, v) => {
        if (maskedFields.test(key)) return '••••'
        if (typeof v !== 'string') return v
        return maskConfigText(v)
      }, 2)
    }
  } catch {
    // Incomplete structured output may end mid-secret. Do not render it as plain text.
    if (!log && /^\s*(?:\{|"?\[\s*[{"\]])/.test(value)) return '内容不完整，无法安全展示。'
  }
  return mask(value)
}

function messageText(value: unknown): string {
  return Array.isArray(value) ? value.map(part => text(fields(part).text) || text(fields(part).content)).filter(Boolean).join('\n') : text(value)
}

function conversationPreview(value: unknown): string {
  const preview = text(value)
  if (!preview.startsWith('[') && !preview.startsWith('{')) return preview
  try {
    const parsed = JSON.parse(preview)
    const turns = Array.isArray(parsed) ? parsed : [parsed]
    return turns.map(turn => messageText(fields(turn).content ?? fields(turn).parts)).filter(Boolean).join('\n') ||
      '该片段没有可展示的会话文本。'
  } catch {
    return '预览内容不完整，请查看原会话。'
  }
}

function Messages({ rows }: { rows: unknown[] }) {
  const roles: Record<string, string> = { user: '用户', assistant: '助手', toolResult: '工具结果', tool: '工具结果', system: '系统' }
  return <>{rows.map((row, i) => {
    const record = fields(fields(row).record ?? row)
    const msg = fields(record.message ?? record)
    const content = messageText(msg.content) || text(msg.text)
    const time = record.timestamp ?? msg.timestamp ?? record.at_ms
    if (!content) return <p key={i} className="text-muted-foreground">此条记录没有可展示的文本</p>
    return <div key={i} className="border-l-2 border-border pl-3">
      <div className="flex items-center gap-3 text-xs text-muted-foreground">
        <strong>{roles[text(msg.role)] || '记录'}</strong>
        {(typeof time === 'number' || typeof time === 'string') && <time>{formatStepTime(time)}</time>}
      </div>
      <p className="mt-1 whitespace-pre-wrap">{pretty(content)}</p>
    </div>
  })}</>
}

const output = 'max-h-80 overflow-auto whitespace-pre-wrap break-all text-xs leading-5'

function FileContents({ body }: { body: string }) {
  const formatted = pretty(body)
  let services: [string, unknown][] = []
  let partial = false
  try {
    services = Object.entries(fields(fields(JSON.parse(formatted)).mcpServers))
  } catch {
    // Record redaction can replace a whole member, leaving a bare marker and a suffix.
    // Discard that entire line. Only the service list may be shown from this projection.
    const projection = body.replace(/^[ \t]*\[REDACTED_SECRET_TEXT\].*$/gm, line =>
      line.trimEnd().endsWith(',') ? '"":null,' : '"":null')
    if (projection !== body) {
      try {
        const servers = fields(fields(JSON.parse(pretty(projection))).mcpServers)
        services = Object.entries(servers).filter(([name, value]) => name && value && typeof value === 'object')
        partial = true
      } catch { /* Other malformed or truncated JSON stays hidden. */ }
    }
  }
  if (!services.length) return <div>
    <p className="mb-1 text-muted-foreground">文件内容</p>
    <pre className={output}>{formatted}</pre>
  </div>
  return <div>
    {partial && <p className="text-warning-foreground">部分配置已脱敏，仅展示可识别的服务。</p>}
    <p className="text-muted-foreground">MCP 服务（{services.length}）</p>
    <ul className="my-2 max-h-72 divide-y divide-border overflow-auto rounded-md border border-border bg-card px-3">
      {services.map(([name, service]) => <li key={name} className="py-2">
        <p className="font-medium">{maskConfigText(text(fields(service).description) || name)}</p>
        {text(fields(service).description) && <code className="break-all text-muted-foreground">{maskConfigText(name)}</code>}
      </li>)}
    </ul>
    {!partial && <details>
      <summary className="cursor-pointer text-primary">查看脱敏配置</summary>
      <pre className={output}>{formatted}</pre>
    </details>}
  </div>
}

function Reconciliation({ task, data }: { task: RuntimeRepairTask; data: Fields }) {
  const links = [data.sourceToolCallId, ...list(data.evidenceToolCallIds)]
  return <div className="flex flex-wrap gap-2">
    <strong>原写入{data.outcome === 'applied' ? '已应用' : data.outcome === 'not_applied' ? '未应用' : '结果未知'}</strong>
    {links.map((id, i) => {
      const index = task.evidence.findIndex(entry => id && entry.tool_call_id === id)
      if (index < 0) return null
      return <a className="text-primary hover:underline" key={i}
        href={'#evidence-' + encodeURIComponent(task.evidence[index].evidence_id)}>
        {i === 0 ? '原操作' : '支持证据'} {index + 1}
      </a>
    })}
  </div>
}

function Contents({ task, data, source }: { task: RuntimeRepairTask; data: Fields; source: string }) {
  const file = data.operation === 'fs_read'
  const path = file && text(list(data.evidenceLocators)[0])
  const trace = fields(data.trace)
  const content = text(data.content)
  let messages = list(data.messages)
  if (source === 'trajectory_read' && content) {
    try {
      const parsed = JSON.parse(content)
      const rows = list(fields(parsed).messages ?? parsed)
      if (rows.some(row => fields(row).role || fields(row).record)) messages = rows
      else if (fields(parsed).role) messages = [parsed]
    } catch { /* A trace may also be a plain text fragment. */ }
  }
  if (!messages.length && !content && list(data.observations).length) {
    messages = list(data.observations).map(row => {
      const step = fields(row)
      return { timestamp: step.startTimeMs, content: text(step.name) || text(step.type) }
    })
  }
  if (source === 'trajectory_read' && !messages.length && !content) {
    messages = list(data.traces).flatMap(row => {
      const entry = fields(row)
      const input = conversationPreview(entry.inputPreview)
      const reply = conversationPreview(entry.outputPreview)
      if (!input && !reply) return [{ role: 'record', timestamp: entry.startTimeMs, content: text(entry.name) }]
      return [
        { role: 'user', timestamp: entry.startTimeMs, content: input },
        { role: 'assistant', timestamp: entry.endTimeMs, content: reply },
      ].filter(turn => turn.content)
    })
  }
  const errors = text(data.stderr) || text(data.error) || text(fields(data.error).message)
  const body = text(data.stdout) || content || text(data.summary) || text(data.message) || text(data.output)
  const logs = list(data.entries)
  const traceTime = trace.startTimeMs
  const coverage = fields(data.readCoverage)
  const search = fields(data.searchCoverage)
  const sources = fields(data.sourceCoverage)
  const unavailable = list(sources.unavailableSources)
  const partial = list(data.traces).length || unavailable.length || list(sources.coveredSources).some(row => fields(row).status === 'partial') ||
    search.complete === false || search.hasMore || search.outputTruncated || search.limitReached ||
    data.truncated || data.has_more || data.hasMore || data.outputTruncated || Number(data.content_offset) > 0 || coverage.hasMore || coverage.outputTruncated || coverage.completeFile === false ||
    data.next_content_offset != null && data.next_content_offset !== -1
  return <>
    {path && <div><p className="mb-1 text-muted-foreground">文件路径</p><code className="break-all">{mask(path)}</code></div>}
    {errors && <p className="whitespace-pre-wrap text-destructive">{mask(errors)}</p>}
    {Boolean(partial) && <p className="text-warning-foreground">仅展示部分内容</p>}
    {source === 'reconcile_write' && <Reconciliation task={task} data={data} />}
    {Boolean(search.limitReached) && <p>已达到文件搜索匹配上限</p>}
    {unavailable.map((row, i) => <p key={i}>未能读取日志源 {mask(text(fields(row).name))}（{mask(text(fields(row).reason) || '原因未知')}）</p>)}
    {messages.length ? <Messages rows={messages} /> : source === 'logs_search' && Array.isArray(data.entries) && (logs.length || !body) ?
      <div><p>本次读取 {logs.length} 条日志</p>
        {logs.map((row, i) => <pre className={output} key={i}>{pretty(text(row) || text(fields(row).message) || text(fields(row).content), true)}</pre>)}
      </div> : file && body ? <FileContents body={body} /> : body ? <div>
        <p className="mb-1 text-muted-foreground">{source === 'trajectory_read' ? '轨迹片段' : '执行结果'}</p>
        {source === 'trajectory_read' && typeof traceTime === 'number' && <time>{formatStepTime(traceTime)}</time>}
        <pre className={output}>{pretty(body)}</pre>
      </div> : trace.inputPreview || trace.outputPreview ?
        <Messages rows={[{ role: 'user', timestamp: trace.startTimeMs, content: trace.inputPreview },
          { role: 'assistant', timestamp: trace.endTimeMs, content: trace.outputPreview }]} /> :
        !errors && <p>本次检查没有返回可展示的内容</p>}
  </>
}

export function RepairEvidence({ task, item, excerpt }: {
  task: RuntimeRepairTask; item: RuntimeRepairTask['evidence'][number]; excerpt: unknown
}) {
  const { taskId } = task
  const brokenJson = typeof excerpt === 'string' && /^\s*(?:\{|\[\s*(?:[{"\[]|$))/.test(item.excerpt)
  const incomplete = brokenJson || item.excerpt.length >= 2000
  const full = useQuery({
    queryKey: ['repair-evidence', taskId, item.tool_call_id],
    queryFn: () => runtimeRepairApi.toolCall(taskId, item.tool_call_id),
    enabled: incomplete && Boolean(item.tool_call_id), retry: false, staleTime: Infinity,
  })
  const fetched = fields(full.data).result
  const fallback = incomplete && fetched == null
  const result = !incomplete || (fallback && !brokenJson) ? excerpt : fetched
  return <div className="mt-2 space-y-3 rounded-lg border border-border bg-muted/40 p-4 text-xs leading-5">
    {fallback && (full.isFetching ? <p>正在读取证据…</p> : <p>证据摘要不完整，暂时无法读取详细内容。</p>)}
    {result != null && <Contents task={task} source={item.source} data={typeof result === 'string' ? { content: result } : fields(result)} />}
  </div>
}
