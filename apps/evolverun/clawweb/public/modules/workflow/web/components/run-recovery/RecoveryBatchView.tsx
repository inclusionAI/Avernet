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
  dispatching: ['发送中', 'primary'], awaiting: ['待确认', 'primary'], succeeded: ['已恢复', 'success'],
  failed: ['仍失败', 'error'], unknown: ['待人工确认', 'warning'], stopped: ['已停止', 'neutral'],
}

export function RecoveryCounts({ counts }: { counts: [label: string, count: number, tone?: string][] }) {
  return <div className="flex flex-wrap gap-2" role="status">
    {counts.map(([label, count, tone]) => <Badge tone={tone} key={label} className="gap-1">{label}<b>{count}</b></Badge>)}
  </div>
}

export function RecoveryItems({ items, mode, preview = false }: { items: RecoveryItem[]; mode: RecoveryMode; preview?: boolean }) {
  return <div role="region" tabIndex={0} aria-label={preview ? '预览运行清单' : '批次运行明细'}
    className="max-h-52 overflow-auto rounded-lg border border-border focus-visible:outline focus-visible:outline-2 focus-visible:outline-ring">
    <table className="w-full text-left text-xs [&_td]:px-3 [&_td]:py-2 [&_th]:px-3 [&_th]:py-2">
      <thead className="sticky top-0 bg-muted text-muted-foreground"><tr>
        <th scope="col">{preview ? 'Run ID' : '原 Run ID'}</th>
        {preview && <th scope="col" className="whitespace-nowrap">失败完成时间</th>}
        {(mode === 'retry' || !preview) && <th scope="col">{mode === 'retry' ? '失败节点' : '新 Run ID'}</th>}
        {!preview && <th scope="col" className="whitespace-nowrap">最近轮次</th>}
        <th scope="col" className="whitespace-nowrap">{preview ? '处理结果' : '当前结果'}</th>
      </tr></thead>
      <tbody className="divide-y divide-border">{items.map(item => {
        const [label, tone] = itemStatus[item.status] ?? ['状态未知', 'warning']
        return <tr key={item.flowId}>
          <td className="break-all font-mono"><Link className="text-primary hover:underline" to={`/runs/${encodeURIComponent(item.flowId)}?from=workspace`}>{item.flowId}</Link></td>
          {preview && <td className="whitespace-nowrap font-mono">{formatRecoveryTime(item.completedAt * 1000)}</td>}
          {(mode === 'retry' || !preview) && <td className="break-all font-mono">{mode === 'rerun' && item.newFlowId
            ? <Link className="text-primary hover:underline" to={`/runs/${encodeURIComponent(item.newFlowId)}?from=workspace`}>{item.newFlowId}</Link>
            : item.nodeId ?? '—'}</td>}
          {!preview && <td>{item.round > 0 ? item.round : '—'}</td>}
          <td><Badge tone={tone} className="whitespace-nowrap">{label}</Badge>
            {item.detail && <p className="mt-1 break-words text-muted-foreground [overflow-wrap:anywhere]">{item.detail}</p>}
          </td>
        </tr>
      })}</tbody>
    </table>
  </div>
}

export function RecoveryBatchView({ batch }: { batch: RecoveryBatch }) {
  const { items, mode, currentRound, maxRounds, nextRoundAt, stopRequested, status } = batch
  const running = status === 'running'
  const counts = (states: RecoveryItemStatus[]) => items.filter(item => states.includes(item.status)).length
  const activeCount = counts(['ready', 'queued', 'dispatching', 'awaiting'])
  const sending = counts(['queued', 'dispatching']) > 0
  const waiting = running && !stopRequested && nextRoundAt !== null
  const batchLabel = status === 'stopped' ? '批次已停止' : status === 'completed' ? '批次已结束'
    : stopRequested ? '已请求停止后续轮次' : waiting ? '等待下一轮' : '批次运行中'
  return <div className="space-y-3">
    <div className="flex flex-wrap items-start justify-between gap-2">
      <div className="min-w-0">
        <h3 className="text-base font-semibold">{recoveryModeName[mode]} · 批次详情</h3>
        <p className="break-all text-xs text-muted-foreground">
          <code>{batch.batchId}</code> · {formatRecoveryTime(batch.from)} 至 {formatRecoveryTime(batch.to)}（{recoveryTimeZone}）
        </p>
      </div>
      <Badge tone={running ? 'primary' : 'neutral'}>{batchLabel}</Badge>
    </div>
    <div className="space-y-1">
      <p className="text-xs text-muted-foreground">当前轮次 {currentRound} / {maxRounds} · 间隔 {batch.intervalSeconds / 60} 分钟</p>
      <progress aria-label="已结束轮次" className="h-2 w-full appearance-none overflow-hidden rounded-full bg-muted [&::-moz-progress-bar]:bg-primary [&::-webkit-progress-bar]:bg-muted [&::-webkit-progress-value]:bg-primary" max={maxRounds}
        value={Math.max(0, running && !waiting ? currentRound - 1 : currentRound)} />
    </div>
    {waiting && <p className="text-xs text-primary">下轮预计：{formatRecoveryTime(nextRoundAt)}（{recoveryTimeZone}）</p>}
    <RecoveryCounts counts={[
      ['已恢复', counts(['succeeded']), 'success'], ['处理中 / 待发送', activeCount],
      ['仍失败', counts(['failed']), 'error'], ['待人工确认', counts(['unknown']), 'warning'],
      ['跳过', counts(['skipped'])], ['已停止', counts(['stopped'])],
    ]} />
    <div className="grid gap-2 sm:grid-cols-3" aria-label="轮次进度">
      {Array.from({ length: maxRounds }, (_, index) => {
        const round = index + 1
        const active = running && !waiting && round === currentRound
        return <div key={round} className={`flex items-center justify-between gap-2 rounded-md border p-2 text-xs ${active ? 'border-primary/30 bg-primary/5' : 'border-border'}`}>
          <span>第 {round} 轮</span>
          <Badge tone={active ? 'primary' : 'neutral'}>{active ? (sending ? '发送中' : '核对结果中') : round <= currentRound ? '已结束' : running ? '未开始' : '未执行'}</Badge>
        </div>
      })}
    </div>
    <RecoveryItems mode={mode} items={items} />
    <p className="text-xs text-muted-foreground">Bot 消息回执不等于恢复成功；以运行最终状态为准。停止会阻止尚未发送的请求；已发送的请求不会取消，仍会核对结果。</p>
  </div>
}
