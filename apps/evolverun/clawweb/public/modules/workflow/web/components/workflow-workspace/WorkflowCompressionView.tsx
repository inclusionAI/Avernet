import { useMemo, useState } from 'react'
import { WorkflowCompressionDashboard } from '../CompressionPanel'

type CompressionDays = 1 | 'yesterday' | 7 | 30

function getWindow(days: CompressionDays, nowSec: number): { from: number; to: number } {
  const now = new Date(nowSec * 1000)
  now.setHours(0, 0, 0, 0)
  const startOfToday = Math.floor(now.getTime() / 1000)
  if (days === 1) return { from: startOfToday, to: nowSec }
  if (days === 'yesterday') return { from: startOfToday - 86_400, to: startOfToday - 1 }
  return { from: nowSec - days * 86_400, to: nowSec }
}

export default function WorkflowCompressionView({ workflowId }: { workflowId: string }) {
  const [days, setDays] = useState<CompressionDays>(7)
  const [nowSec] = useState(() => Math.floor(Date.now() / 1000))
  const window = useMemo(() => getWindow(days, nowSec), [days, nowSec])

  return (
    <div className="space-y-4" aria-label="工作流上下文压缩大盘">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-blue-100 bg-blue-50/60 px-4 py-3">
        <div>
          <p className="text-sm font-semibold text-slate-900">工作流实例压缩大盘</p>
          <p className="mt-1 text-xs text-slate-500">按当前工作流的全部运行实例聚合；未观测实例会单独标记，不会被当成零压缩。</p>
        </div>
        <div className="flex items-center gap-1" aria-label="上下文压缩时间范围">
          {([1, 'yesterday', 7, 30] as const).map((value) => (
            <button
              key={value}
              type="button"
              onClick={() => setDays(value)}
              className={`rounded-md px-3 py-1.5 text-xs font-medium transition ${days === value ? 'bg-primary text-primary-foreground' : 'bg-white text-slate-500 ring-1 ring-slate-200 hover:bg-slate-50'}`}
            >
              {value === 1 ? '今天' : value === 'yesterday' ? '昨天' : `近 ${value} 天`}
            </button>
          ))}
        </div>
      </div>
      <WorkflowCompressionDashboard workflowId={workflowId} from={window.from} to={window.to} />
    </div>
  )
}
