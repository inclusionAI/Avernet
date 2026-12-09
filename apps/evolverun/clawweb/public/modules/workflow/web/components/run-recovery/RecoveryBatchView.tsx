import { Link } from 'react-router-dom'
import { Badge } from '../callback-compensation/primitives'
import type { RecoveryBatch, RecoveryItem, RecoveryItemStatus, RecoveryMode } from '../../types/run-recovery'

export const recoveryModeName = { retry: '重试失败节点', rerun: '从头重跑' }
export const recoveryTimeZone = '北京时间 UTC+8'
const timeFormatter = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
})
export function formatRecoveryTime(value: number | string) {
  const date = new Date(value)
  return Number.isFinite(date.getTime()) ? timeFormatter.format(date) : '—'
}

const itemStatus: Record<RecoveryItemStatus, [string, string]> = {
  ready: ['待发送', 'success'], skipped: ['跳过', 'warning'], queued: ['待发送', 'primary'],
  dispatching: ['发送中', 'primary'], awaiting: ['待确认', 'primary'], sent: ['已发送', 'primary'], succeeded: ['已恢复', 'success'],
  failed: ['仍失败', 'error'], unknown: ['待人工确认', 'warning'], stopped: ['已停止', 'neutral'],
}

type RecoveryCount = [label: string, count: number, tone?: string]
const failureLabel = (messageDelivery: boolean) => messageDelivery ? '失败' : itemStatus.failed[0]

function receiptCounts(sent: number, succeeded: number, messageDelivery: boolean): RecoveryCount[] {
  const counts: RecoveryCount[] = []
  if (messageDelivery || sent > 0) counts.push(['已发送', sent, 'primary'])
  if (!messageDelivery || succeeded > 0) counts.push(['已恢复', succeeded, 'success'])
  return counts
}

export function RecoveryCounts({ counts }: { counts: RecoveryCount[] }) {
  return <div className="flex flex-wrap gap-2" role="status">
    {counts.map(([label, count, tone]) => <Badge tone={tone} key={label} className="gap-1">{label}<b>{count}</b></Badge>)}
  </div>
}

export function RecoveryItems({ items, mode, preview, rangePage = false, messageDelivery = false, direct = false, regionLabel }: {
  items: RecoveryItem[]; mode: RecoveryMode; preview?: 'executable' | 'read-only'; rangePage?: boolean; messageDelivery?: boolean; direct?: boolean; regionLabel?: string
}) {
  const showTime = preview || direct
  const showTarget = mode === 'retry' || (!preview && !direct)
  const showRound = !preview && !rangePage && !direct
  return <div role="region" tabIndex={0} aria-label={regionLabel ?? (preview ? '预览运行清单' : direct ? '发送明细' : rangePage ? '当前批次运行明细' : '批次运行明细')}
    className="max-h-52 overflow-auto rounded-lg border border-border focus-visible:outline focus-visible:outline-2 focus-visible:outline-ring">
    <table className="w-full text-left text-xs [&_td]:px-3 [&_td]:py-2 [&_th]:px-3 [&_th]:py-2">
      <thead className="sticky top-0 bg-muted text-muted-foreground"><tr>
        <th scope="col">{preview ? 'Run ID' : '原 Run ID'}</th>
        {showTime && <th scope="col" className="whitespace-nowrap">失败完成时间</th>}
        {showTarget && <th scope="col">{mode === 'retry' ? '失败节点' : '新 Run ID'}</th>}
        {showRound && <th scope="col" className="whitespace-nowrap">最近轮次</th>}
        <th scope="col" className="whitespace-nowrap">{preview === 'read-only' ? '诊断说明' : preview ? '处理结果' : '当前结果'}</th>
      </tr></thead>
      <tbody className="divide-y divide-border">{items.map(item => {
        const [label, tone] = itemStatus[item.status] ?? ['状态未知', 'warning']
        return <tr key={item.flowId}>
          <td className="break-all font-mono"><Link className="text-primary hover:underline" to={`/runs/${encodeURIComponent(item.flowId)}?from=workspace`}>{item.flowId}</Link></td>
          {showTime && <td className="whitespace-nowrap font-mono">{formatRecoveryTime(item.completedAt * 1000)}</td>}
          {showTarget && <td className="break-all font-mono">{mode === 'retry' ? item.nodeId ?? '—'
            : item.newFlowId && item.status !== 'sent'
              ? <Link className="text-primary hover:underline" to={`/runs/${encodeURIComponent(item.newFlowId)}?from=workspace`}>{item.newFlowId}</Link>
              : '—'}</td>}
          {showRound && <td>{item.round > 0 ? item.round : '—'}</td>}
          <td>{preview === 'read-only'
            ? <p className="break-words text-muted-foreground [overflow-wrap:anywhere]">{item.detail || '—'}</p>
            : <><Badge tone={tone} className="whitespace-nowrap">{item.status === 'failed' ? (direct ? '发送失败' : failureLabel(messageDelivery)) : label}</Badge>
              {item.status !== 'sent' && item.detail && <p className="mt-1 break-words text-muted-foreground [overflow-wrap:anywhere]">{item.detail}</p>}
            </>}</td>
        </tr>
      })}</tbody>
    </table>
  </div>
}

type BatchRange = NonNullable<RecoveryBatch['range']>

function RecoveryRangeProgress({ batch, range, messageDelivery }: { batch: RecoveryBatch; range: BatchRange; messageDelivery: boolean }) {
  const { items, mode, status, stopRequested } = batch
  const { page, hasMore, previous } = range
  const count = (...states: RecoveryItemStatus[]) => items.filter(item => states.includes(item.status)).length
  const scanned = previous.scanned + items.length
  return <>
    <section aria-label="整个范围的累计进度" className="space-y-2 rounded-lg border border-primary/20 bg-primary/5 p-3">
      <h4 className="text-sm font-medium">整个所选范围（自动分批）</h4>
      <p className="text-xs tabular-nums text-muted-foreground">当前第 {page} 批 · 本批发现 {items.length} 条 · 累计已扫描 {scanned} 条</p>
      <p className="text-xs text-muted-foreground">{hasMore
        ? stopRequested || status === 'stopped' ? '范围未扫描完，范围总数未知；下方统计仅包含已扫描的运行。'
          : '范围总数未知：服务端会自动扫描后续批次，无需再次确认。'
        : `范围扫描已结束，共扫描 ${scanned} 条运行。${status === 'running' ? (messageDelivery && !count('awaiting') ? '已发现项仍在处理中。' : '已发现项的结果仍在核对。') : ''}`}</p>
      <RecoveryCounts counts={[
        ...receiptCounts((previous.sent ?? 0) + count('sent'), previous.succeeded + count('succeeded'), messageDelivery),
        [failureLabel(messageDelivery), previous.failed + count('failed'), 'error'],
        ['待人工确认', previous.unknown + count('unknown'), 'warning'], ['跳过', previous.skipped + count('skipped')],
        ['当前批次处理中 / 待发送', count('ready', 'queued', 'dispatching', 'awaiting')], ['当前批次已停止', count('stopped')],
      ]} />
    </section>
    {items.length ? <RecoveryItems mode={mode} items={items} rangePage messageDelivery={messageDelivery} />
      : <p className="text-xs text-muted-foreground">当前批次没有运行明细。</p>}
  </>
}

export function RecoveryBatchView({ batch, singleRoundOnly = false, range, messageDelivery = false }: {
  batch: RecoveryBatch; singleRoundOnly?: boolean; range?: BatchRange; messageDelivery?: boolean
}) {
  const { items, mode, currentRound, maxRounds, nextRoundAt, stopRequested, status } = batch
  const running = status === 'running'
  const counts = (states: RecoveryItemStatus[]) => items.filter(item => states.includes(item.status)).length
  const activeCount = counts(['ready', 'queued', 'dispatching', 'awaiting'])
  const sending = counts(['queued', 'dispatching']) > 0
  const observing = !messageDelivery || counts(['awaiting']) > 0
  const waiting = !range && running && !stopRequested && nextRoundAt !== null
  const rangeLabel = messageDelivery ? '范围发送' : '范围执行'
  const batchLabel = range
    ? status === 'stopped' ? `${rangeLabel}已停止` : status === 'completed' ? `${rangeLabel}已结束`
      : stopRequested ? '已请求停止后续发送' : `${rangeLabel}中`
    : status === 'stopped' ? '批次已停止' : status === 'completed' ? messageDelivery ? '批次发送已结束' : '批次已结束'
      : stopRequested ? (singleRoundOnly ? '已请求停止未发送请求' : '已请求停止后续轮次')
      : waiting ? '等待下一轮' : '批次运行中'
  return <div className="space-y-3">
    <div className="flex flex-wrap items-start justify-between gap-2">
      <div className="min-w-0">
        <h3 className="text-base font-semibold">{recoveryModeName[mode]} · {range ? `${rangeLabel}${running ? '进度' : '结果'}` : '批次详情'}</h3>
        <p className="break-all text-xs text-muted-foreground">
          <code>{batch.batchId}</code> · {formatRecoveryTime(batch.from)} 至 {formatRecoveryTime(batch.to)}（{recoveryTimeZone}）
        </p>
      </div>
      <Badge tone={running ? 'primary' : 'neutral'}>{batchLabel}</Badge>
    </div>
    {range ? <RecoveryRangeProgress batch={batch} range={range} messageDelivery={messageDelivery} /> : <>
      <div className="space-y-1">
        <p className="text-xs text-muted-foreground">当前轮次 {currentRound} / {maxRounds}{!singleRoundOnly && ` · 间隔 ${batch.intervalSeconds / 60} 分钟`}</p>
        <progress aria-label="已结束轮次" className="h-2 w-full appearance-none overflow-hidden rounded-full bg-muted [&::-moz-progress-bar]:bg-primary [&::-webkit-progress-bar]:bg-muted [&::-webkit-progress-value]:bg-primary" max={maxRounds}
          value={Math.max(0, running && !waiting ? currentRound - 1 : currentRound)} />
      </div>
      {waiting && <p className="text-xs text-primary">下轮预计：{formatRecoveryTime(nextRoundAt)}（{recoveryTimeZone}）</p>}
      <RecoveryCounts counts={[
        ...receiptCounts(counts(['sent']), counts(['succeeded']), messageDelivery), ['处理中 / 待发送', activeCount],
        [failureLabel(messageDelivery), counts(['failed']), 'error'], ['待人工确认', counts(['unknown']), 'warning'],
        ['跳过', counts(['skipped'])], ['已停止', counts(['stopped'])],
      ]} />
      <div className="grid gap-2 sm:grid-cols-3" aria-label="轮次进度">
        {Array.from({ length: maxRounds }, (_, index) => {
          const round = index + 1
          const active = running && !waiting && round === currentRound
          return <div key={round} className={`flex items-center justify-between gap-2 rounded-md border p-2 text-xs ${active ? 'border-primary/30 bg-primary/5' : 'border-border'}`}>
            <span>第 {round} 轮</span>
            <Badge tone={active ? 'primary' : 'neutral'}>{active ? (sending ? '发送中' : observing ? '核对结果中' : '处理中') : round <= currentRound ? '已结束' : running ? '未开始' : '未执行'}</Badge>
          </div>
        })}
      </div>
      <RecoveryItems mode={mode} items={items} messageDelivery={messageDelivery} />
    </>}
    <p className="text-xs text-muted-foreground">{messageDelivery ? '「已发送」仅表示命令已提交投递，不代表工作流执行成功。' : 'Bot 消息回执不等于恢复成功；以运行最终状态为准。'}{range
      ? '停止会阻止当前批次尚未发送的请求及后续批次的发送；已发送的请求不会取消'
      : '停止会阻止尚未发送的请求；已发送的请求不会取消'}{messageDelivery
      ? (observing ? '。历史批次中待确认的请求仍会核对运行结果。' : '。发送结果不明时不会自动重发。')
      : '，仍会核对结果。'}</p>
  </div>
}
